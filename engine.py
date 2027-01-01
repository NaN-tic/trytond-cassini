import base64
import calendar
import codecs
import csv
from copy import copy, deepcopy
import io
import json
import math
import mimetypes
import re
import uuid
import zlib
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from time import time_ns
from xml.etree import ElementTree

from lxml import etree
from sql import Column, For
from sql.aggregate import Count
from trytond import backend
from trytond.model import ChatMixin, ModelSQL, ModelView, fields
from trytond.model.exceptions import AccessError
from trytond.model.fields.field import _set_value
from trytond.modules.xgettext import _
from trytond.pool import Pool
from trytond.protocols.jsonrpc import JSONEncoder
from trytond.pyson import PYSONDecoder, PYSONEncoder
from trytond.tools import is_instance_method, timezone
from trytond.tools.domain_inversion import eval_domain
from trytond.transaction import (
    Transaction, check_access, inactive_records, without_check_access)

from . import state
from .search import (
    COMMON_SEARCH_FIELDS as SEARCH_COMMON_SEARCH_FIELDS,
    convert_value, date_format, domain_defaults, format_timedelta, format_value,
    parse_date, parse_timedelta, quote, search_domain_parser, to_local_datetime,
    search_field_definitions, search_selection, time_format, to_server_datetime,
    valid_selection)
from werkzeug.wrappers import Response
from werkzeug.utils import secure_filename

from .state import CLIENT_VERSION, InterfaceState, decode_value, encode_value
from .widgets import (
    WidgetRenderer, binary_filename, dict_keys, invalid_dict_key,
    restore_empty_binaries, tree_column_keys)

SUPPORTED_VIEWS = {'tree', 'form', 'list-form', 'calendar', 'graph'}
COMMON_SEARCH_FIELDS = SEARCH_COMMON_SEARCH_FIELDS
TREE_RECORD_CHUNK_SIZE = 100
TREE_INITIAL_CELLS = 320
RECORD_COUNT_LIMIT = 1000
SHARED_TAB_VERSION = 1
SHARED_TAB_MAX_LENGTH = 65536


def encode_shared_tab(tab):
    """Encode the portable state of a window tab for a share URL."""
    if tab.get('kind') != 'window' or tab.get('relation_modal'):
        raise ValueError(_('Only window tabs can be shared'))
    names = (
        'model', 'title', 'domain', 'context_domain', 'domain_tabs',
        'active_domain', 'search', 'search_domain',
        'search_filters', 'active_only', 'order', 'default_order',
        'view_ids', 'view_types', 'view_type', 'limit')
    values = {
        name: tab.get(name)
        for name in names
        }
    values['default_order'] = tab.get(
        'default_order', tab.get('order'))
    values['version'] = SHARED_TAB_VERSION
    if tab.get('view_type') == 'form':
        record = tab.get('records', {}).get(tab.get('current_record'))
        if record and int(record.get('id') or 0) > 0:
            values['res_id'] = int(record['id'])
    raw = json.dumps(
        encode_value(values), ensure_ascii=False,
        separators=(',', ':')).encode()
    if len(raw) > SHARED_TAB_MAX_LENGTH:
        raise ValueError(_('The current filter is too large to share'))
    compressed = zlib.compress(raw, level=9)
    return base64.urlsafe_b64encode(compressed).rstrip(b'=').decode('ascii')


def decode_shared_tab(payload):
    """Decode and minimally validate portable window state."""
    if not payload or len(payload) > SHARED_TAB_MAX_LENGTH * 2:
        raise ValueError(_('Invalid shared tab'))
    try:
        encoded = payload.encode('ascii')
        encoded += b'=' * (-len(encoded) % 4)
        compressed = base64.b64decode(
            encoded, altchars=b'-_', validate=True)
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(
            compressed, SHARED_TAB_MAX_LENGTH + 1)
        if (len(raw) > SHARED_TAB_MAX_LENGTH
                or decompressor.unconsumed_tail
                or decompressor.unused_data
                or not decompressor.eof):
            raise ValueError
        values = json.loads(raw.decode())
    except (
            UnicodeError, ValueError, TypeError, json.JSONDecodeError,
            zlib.error):
        raise ValueError(_('Invalid shared tab'))
    if (not isinstance(values, dict)
            or values.get('version') != SHARED_TAB_VERSION
            or not isinstance(values.get('model'), str)):
        raise ValueError(_('Invalid shared tab'))
    return values


def evaluate(value, context, default=None):
    if value in (None, ''):
        return default
    if not isinstance(value, str):
        return value
    try:
        return PYSONDecoder(context).decode(value)
    except Exception:
        return default


def calendar_days(current, mode):
    if mode == 'day':
        return [current]
    if mode == 'week':
        first = current - timedelta(days=current.weekday())
        return [first + timedelta(days=i) for i in range(7)]
    return list(calendar.Calendar().itermonthdates(current.year, current.month))


def calendar_navigate(tab, root, direction):
    today = Pool().get('ir.date').today()
    current = date.fromisoformat(tab['calendar_date']) if tab.get('calendar_date') else today
    mode = tab.get('calendar_mode', root.get('mode', 'month'))
    if direction == 'today':
        current = today
    elif direction in ('previous', 'next'):
        step = 1 if direction == 'next' else -1
        if mode in {'day', 'week'}:
            current += timedelta(days=step * (7 if mode == 'week' else 1))
        else:
            current = (current.replace(day=1) + timedelta(days=32 if step > 0 else -1)
                ).replace(day=1)
    else:
        raise ValueError(_('Unknown calendar direction'))
    tab['calendar_date'] = current.isoformat()


def combine_domains(*domains):
    domains = [domain for domain in domains if domain]
    if not domains:
        return []
    if len(domains) == 1:
        return domains[0]
    return ['AND', *domains]


def menu_action_url(menu):
    """Return the external URL configured as a menu action, if any."""
    action = menu.action
    if action and action.__name__ == 'ir.action.url':
        return action.url
    return None


def chat_view(model, view_type, arch):
    """Resolve a field-only chat view using Tryton's field access rules."""
    pool = Pool()
    if (not isinstance(model, str) or view_type not in ('tree', 'form')
            or not isinstance(arch, str)):
        return
    try:
        Target = pool.get(model)
        parser = etree.XMLParser(
            resolve_entities=False, remove_blank_text=True)
        root = etree.fromstring(arch, parser)
    except (KeyError, ValueError, etree.XMLSyntaxError):
        return
    if (root.tag != view_type or root.getroottree().docinfo.doctype
            or not issubclass(Target, ModelView)
            or not pool.get('ir.model.access').check(
                model, 'read', raise_exception=False)):
        return
    # Accept layout and field selection, never actions or widget overrides.
    allowed = {'tree': {'editable'}, 'form': {'col'},
        'field': {'name', 'colspan'}, 'label': {'name'}, 'newline': set()}
    if view_type == 'tree':
        allowed['field'].add('optional')
    if (not root.findall('field') or root.getprevious() is not None
            or root.getnext() is not None):
        return
    for node in root.iter():
        if node is not root:
            if node.tag not in ('field', 'label', 'newline') or len(node):
                return
            if view_type == 'tree' and node.tag != 'field':
                return
            if (node.tag != 'newline'
                    and node.get('name') not in Target._fields):
                return
        if ((node.text or '').strip() or (node.tail or '').strip()
                or set(node.attrib) - allowed[node.tag]):
            return
        for key, value in node.attrib.items():
            if key in ('editable', 'optional') and value not in ('0', '1'):
                return
            if key in ('col', 'colspan') and not (
                    value.isdecimal() and len(value) <= 2 and int(value)):
                return
    # Tryton looks up optional columns by stored view ID. Inline views
    # have no ID, so restore their flags after access filtering.
    optional = [(node, node.attrib.pop('optional'))
        for node in root.findall('field[@optional]')]
    arch, fields = Target.parse_view(root, view_type,
        level=1 if view_type == 'tree' else 0)
    if optional:
        for node, value in optional:
            node.set('optional', value)
        arch = etree.tostring(root, encoding='unicode')
    if fields:
        return dict(model=model, type=view_type, view_id=None,
            arch=arch, fields=fields, field_childs=None)


class CassiniEngine:
    """Translate Tryton client semantics into a persistent state document."""

    def __init__(self, workspace):
        self.pool = Pool()
        self.open_urls = []
        self.pending_downloads = []
        self.opened_conversation = None
        Workspace = self.pool.get('cassini.workspace')
        # HTMX requests from different parts of the same workspace may arrive
        # concurrently. ModelSQL.lock uses NOWAIT, which turns a normal overlap
        # with a long-running request into a database error. A blocking row
        # lock serialises the state document so every request reads the latest
        # committed revision.
        if backend.name != 'sqlite':
            table = Workspace.__table__()
            cursor = Transaction().connection.cursor()
            cursor.execute(*table.select(
                    table.id,
                    where=table.id == workspace.id,
                    for_=For('UPDATE')))
        values, = Workspace.read(
            [workspace.id], ['state', 'revision'])
        workspace.revision = values['revision']
        self.workspace = workspace
        self.interface = InterfaceState(decode_value(values['state']))
        self.interface.workspace_id = workspace.id
        self.initial_tab_strip = self.tab_strip_state()
        if Transaction().check_access:
            for tab in list(self.interface.tabs):
                if not self.can_read_tab(tab):
                    self.interface.close(tab['id'])
                    continue
                trees = tab.get('document_trees', {})
                for slot, tree in list(trees.items()):
                    if not self.can_read_tab(tree):
                        del trees[slot]

    def readable_model(self, name):
        Model = self.pool.get(name)
        if name in {'cassini.workspace', 'www.session'} or 'read' not in Model.__rpc__:
            raise AccessError(_('This relation is not readable'))
        self.pool.get('ir.model.access').check(name)
        return Model

    def _can_read_view(self, Model, fields_):
        # Reuse Tryton's invalidation on changes to model and field access.
        name = Model.__name__
        groups = self.pool.get('res.user').get_groups()
        cache = Model._fields_view_get_cache
        key = ('cassini.readable', name, Transaction().user, groups, tuple(fields_))
        if not cache.get(key):
            self.pool.get('ir.model.field.access').check(name, fields_)
            Access = self.pool.get('ir.model.access')
            for field in fields_:
                if field in Model._fields and not Access.check_relation(name, field):
                    return False
            cache.set(key, True)
        return True

    def _can_read_records(self, Model, ids):
        if not self.pool.get('ir.rule').domain_get(Model.__name__):
            return True
        # Function-field searchers in record rules may depend on the user.
        ids = set(ids)
        with inactive_records():
            return not ids or Model.search(
                [('id', 'in', list(ids))], order=[], count=True) == len(ids)

    def can_read_tab(self, tab):
        # A saved workspace may predate a change to groups, access or rules.
        kind = tab.get('kind')
        if kind not in {'window', 'wizard', 'dashboard', 'board', 'document'}:
            return True
        try:
            context = self.context(decode_value(tab.get('context', {})),
                decode_value(tab.get('data', {})))
            with Transaction().set_context(context):
                if kind == 'board':
                    return all(self.can_read_tab(panel)
                        for panel in tab['panels'].values())
                if kind == 'document':
                    if not tab.get('attachment'):
                        return True
                    Attachment = self.readable_model('ir.attachment')
                    return (self._can_read_view(Attachment, ['name', 'type'])
                        and Attachment.search([('id', '=', tab['attachment'])],
                            limit=1, count=True) == 1)
                if kind == 'dashboard':
                    Dashboard = self.readable_model('babi.dashboard')
                    if not (self._can_read_view(Dashboard, ['name', 'view'])
                            and self._can_read_records(Dashboard, [tab['dashboard']])):
                        return False
                    items = list(tab.get('dashboard_items', []))
                    ids = set()
                    while items:
                        item = items.pop()
                        items.extend(item.get('children', []))
                        if item.get('widget'):
                            ids.add(item['widget'])
                    if not ids:
                        return True
                    Widget = self.readable_model('babi.widget')
                    return (self._can_read_view(Widget, ['chart'])
                        and self._can_read_records(Widget, ids))
                if kind == 'wizard':
                    Wizard = self.pool.get(tab['wizard_name'], type='wizard')
                    with Transaction().set_context(action_id=tab['action'].get('id')):
                        Wizard.check_access()
                    Model = self.pool.get(tab['model'])
                else:
                    Model = self.readable_model(tab['model'])
                form = tab.get('context_form')
                if form and not self._can_read_view(
                        self.pool.get(form['model']), form['view']['fields']):
                    return False
                if not self._can_read_view(Model, tab.get('view', {}).get('fields', {})):
                    return False
                return kind == 'wizard' or self._can_read_records(Model,
                    (row['id'] for row in tab.get('records', {}).values()
                        if row.get('id')))
        except (AccessError, KeyError):
            return False

    def tab_strip_state(self):
        return (self.interface.data['active_tab'], [
                (tab['id'], tab.get('title'), bool(tab.get('dirty')))
                for tab in self.interface.tabs])

    @property
    def user(self):
        return self.workspace.user

    def save(self):
        change = self.interface.data.get('assistant_change')
        if change and not change.get('windows_only'):
            from .draft import stamp
            # A partial field or screen update can invalidate the whole undo.
            if any(stamp(self.interface.get_tab(key)) != expected
                    for key, expected in change.get('after', {}).items()):
                self.expired_undo = change['revision']
                self.interface.data.pop('assistant_change')
        self.workspace.store(self.interface)

    def can_copy_tab(self, tab):
        return (tab.get('kind') in {'window', 'dashboard', 'url', 'document'}
            and not tab.get('relation_modal') and not tab.get('resource_relation')
            and self.can_read_tab(tab))

    def new_window(self, *, copy_tabs=False, active=None):
        source = self.workspace
        workspace = self.pool.get('cassini.workspace')(
            session=source.session, user=source.user, window=uuid.uuid4().hex,
            company_context=source.company_context, revision=0)
        interface = InterfaceState()
        shell = self.interface.component('shell', {})
        interface.data['components']['shell'] = {
            k: shell[k] for k in ('theme', 'auto_lock', 'mobile_auto_lock',
                'menu_width', 'help_width', 'compact') if k in shell}
        interface.component('shell').update(panel='none', user_menu=False)
        if copy_tabs:
            interface.data['startup_actions'] = []
            for tab in self.interface.tabs:
                if self.can_copy_tab(tab):
                    tab = tab.copy()
                    tab.pop('client_version', None)
                    tab.pop('chat_window', None)
                    interface.tabs.append(tab)
            if interface.tabs:
                active = active or self.interface.data.get('active_tab')
                interface.activate(active if interface.get_tab(active)
                    else interface.tabs[-1]['id'])
        workspace.store(interface)
        return workspace

    def context(self, extra=None, data=None):
        # Voyager has already populated the transaction with user preferences.
        context = {}
        if 'voyager_context' not in Transaction().context:
            User = self.pool.get('res.user')
            context.update(User.get_preferences(context_only=True))
        context.update(Transaction().context)
        context.update(extra or {})
        if data is not None:
            context.update({
                'active_model': data.get('model'),
                'active_id': data.get('id'),
                'active_ids': data.get('ids', []),
                })
        context['_user'] = Transaction().user
        if Transaction().check_access:
            context['_check_access'] = True
        return context

    def start_user_actions(self, action_ids):
        """Execute the login actions from the user preferences like Sao."""
        if 'startup_actions' in self.interface.data:
            return
        self.interface.data['startup_actions'] = list(action_ids or [])
        self._start_next_user_actions()
        self.save()

    def _start_next_user_actions(self):
        actions = self.interface.data.setdefault('startup_actions', [])
        while actions:
            action_id = actions.pop(0)
            opened = self.open_action(action_id)
            if (opened
                    and not isinstance(opened, Response)
                    and opened.get('kind') == 'wizard'):
                opened['startup_action'] = True
                break

    def open_menu(self, menu_id, *, reuse=True):
        Menu = self.pool.get('ir.ui.menu')
        if not Menu.search([('id', '=', int(menu_id))], limit=1):
            raise ValueError(_('Unknown menu item'))
        ActionKeyword = self.pool.get('ir.action.keyword')
        actions = ActionKeyword.get_keyword(
            'tree_open', ('ir.ui.menu', int(menu_id)))
        if not actions:
            raise ValueError(_('This menu does not define an action'))
        return self.open_action(actions[0], {
                'model': 'ir.ui.menu',
                'id': int(menu_id),
                'ids': [int(menu_id)],
                }, reuse=reuse)

    def open_resource(self, model_name, record_id, title=None):
        Model = self.readable_model(model_name)
        record_id = int(record_id)
        record, = Model.read([record_id], ['rec_name'])
        action = {
            'id': None,
            'name': title or record['rec_name'],
            'type': 'ir.action.act_window',
            'res_model': model_name,
            'res_id': record_id,
            'views': [],
            'domains': [],
            'pyson_domain': '[]',
            'pyson_context': '{}',
            'pyson_order': 'null',
            'pyson_search_value': '[]',
            'limit': 100,
            }
        return self.open_action(action, {
                'model': model_name,
                'id': record_id,
                'ids': [record_id],
                })

    def open_relation_modal(
            self, parent_tab_id, model_name, record_id, title=None,
            record_ids=None, origin=None):
        parent = self._tab(parent_tab_id)
        if parent.get('kind') not in {'window', 'wizard'}:
            raise ValueError(_('Unknown relation parent'))
        record_id = int(record_id)
        action = {
            'id': None,
            'name': title,
            'type': 'ir.action.act_window',
            'res_model': model_name,
            'res_id': record_id,
            'views': ([(origin['form_view_id'], 'form')]
                if origin and origin.get('form_view_id') else []),
            'domains': [],
            'pyson_domain': '[]',
            'pyson_context': '{}',
            'pyson_order': 'null',
            'pyson_search_value': '[]',
            'limit': 100,
            }
        tab = self._open_window(
            action, {
                'model': model_name,
                'id': record_id,
                'ids': [record_id],
                }, decode_value((origin or {}).get('context', {})), reuse=False, relation=True)
        if not title:
            values = tab['records'][str(record_id)]['values']
            tab['title'] = values.get('rec_name') or model_name
            tab['action']['name'] = tab['title']
        if record_ids:
            # Draft keys are local to the parent and have no database ID.
            tab['record_order'] = list(dict.fromkeys([*record_ids, str(record_id)]))
            tab['current_record'] = str(record_id)
            tab['selected'] = [str(record_id)]
            tab['relation_navigation'] = True
        tab['count'] = len(tab['record_order'])
        tab['return_tab'] = parent['id']
        if origin:
            tab['relation_origin'] = origin
            if 'parent_field' in origin:
                tab['relation_draft'] = True
                tab['relation_parent_field'] = origin['parent_field']
                tab['exclude_fields'] = origin['exclude_fields']
                if origin.get('readonly'):
                    tab['access'] = dict(tab['access'], write=False)
                else:
                    self._restore_relation_draft(tab, str(record_id))
        self.save()
        return tab

    def open_related(self, tab_id, resource):
        tab = self._tab(tab_id, kind='window')
        previous = None
        if tab.get('log_info') and resource in {'logs', 'events'}:
            previous = tab
            tab_id = previous['return_tab']
            tab = self._tab(tab_id, kind='window')
        key = tab.get('current_record')
        record = tab.get('records', {}).get(key)
        if not record or not record.get('id'):
            raise ValueError(_('Select a saved record first'))
        resources = {
            'attachments': ('ir.attachment', _('Attachments')),
            'notes': ('ir.note', _('Notes')),
            'logs': ('ir.model.log', _('Logs')),
            }
        event_action = None
        if resource in {'logs', 'events'}:
            event_action = next((item for item in
                decode_value(tab.get('toolbar', {})).get('relate', [])
                if item.get('res_model') == 'nantic.chat.event'), None)
            if event_action:
                resources['events'] = ('nantic.chat.event', _('Logs'))
        try:
            model_name, title = resources[resource]
        except KeyError:
            raise ValueError(_('Unknown related resource'))
        reference = '%s,%s' % (tab['model'], record['id'])
        Model = self.pool.get(tab['model'])
        rec_name = str(Model(record['id']).rec_name)
        action = {
            'id': None,
            'name': '%s (%s)' % (title, rec_name),
            'type': 'ir.action.act_window',
            'res_model': model_name,
            'views': [],
            'domains': [],
            'pyson_domain': json.dumps([
                    ('resource', '=', reference)]),
            'pyson_context': json.dumps({
                    'default_resource': reference}),
            'pyson_order': 'null',
            'pyson_search_value': '[]',
            'limit': 100,
            }
        data = {
                'model': tab['model'],
                'id': record['id'],
                'ids': [record['id']],
                }
        context = decode_value(tab.get('context', {})) if resource in {'logs', 'events'} else None
        if resource == 'events':
            action = dict(event_action, name=action['name'])
        related = self._open_window(action, data, context, reuse=False)
        related['relation_modal'] = True
        related['return_tab'] = tab['id']
        if resource in {'logs', 'events'}:
            if previous:
                self.interface.close(previous['id'])
            with Transaction().set_context(self.context(context)):
                info, = Model.read([record['id']], [
                        'create_uid.rec_name', 'create_date',
                        'write_uid.rec_name', 'write_date', 'xml_id'])
            info['model'] = tab['model']
            if event_action:
                if resource == 'events':
                    info['events'] = bool(related['record_order'])
                else:
                    with Transaction().set_context(self.context(context, data)), check_access():
                        Access = self.pool.get('ir.model.access')
                        Event = self.pool.get('nantic.chat.event')
                        info['events'] = (Access.check(Event.__name__, raise_exception=False)
                            and bool(Event.search([
                                        ('record_model', '=', tab['model']),
                                        ('record_id', '=', record['id']),
                                        ], limit=1, order=[])))
            info['history'] = tab.get('history')
            related['log_info'] = encode_value(info)
            self.save()
            return related
        if not self.interface.window_access(tab).get('write', True):
            related['access']['create'] = False
            related['access']['write'] = False
            related['access']['delete'] = False
        if resource == 'notes':
            Note = self.pool.get('ir.note')
            notes = Note.search([
                    ('resource', '=', reference),
                    ('unread', '=', True),
                    ])
            if notes:
                Note.write(notes, {'unread': False})
                self.load_tab(related)
        self._set_resource_relation(related, reference, title)
        self.save()
        return related

    def _set_resource_relation(self, tab, reference, title):
        """Use the shared one2many widget for resource records.

        Attachments and notes are linked through their ``resource`` reference,
        not through a field on every possible model.  The popup therefore owns
        a small virtual one2many field while retaining the regular resource
        model and its access rules.
        """
        field = 'resource_items'
        view = {
            'model': tab['model'],
            'arch': (
                '<form col="1"><field name="%s" '
                'mode="tree,form"/></form>' % field),
            'fields': {
                field: {
                    'type': 'one2many',
                    'string': title,
                    'relation': tab['model'],
                    'relation_field': 'resource',
                    },
                },
            }
        tab['resource_relation'] = {
            'field': field,
            'reference': reference,
            }
        tab.update({
                'view': encode_value(view),
                'view_type': 'form',
                'view_types': ['form'],
                'view_ids': [None],
                'records': {
                    'resource': {
                        'key': 'resource',
                        'id': None,
                        'values': encode_value({field: []}),
                        'baseline': encode_value({field: []}),
                        'dirty': [],
                        'new': False,
                        'deleted': False,
                        'x2many': {},
                        },
                    },
                'record_order': ['resource'],
                'current_record': 'resource',
                'selected': ['resource'],
                'dirty': False,
                })
        self.refresh_resource_relation(tab)

    def refresh_resource_relation(self, tab):
        """Refresh the virtual one2many list, preserving pending deletes."""
        relation = tab.get('resource_relation') or {}
        field = relation.get('field')
        record = tab.get('records', {}).get('resource')
        if not field or not record:
            return tab
        state = record.setdefault('x2many', {}).setdefault(field, {
                'view': 'tree',
                'current': None,
                'deleted': [],
                })
        deleted_ids = {
            item.get('id') if isinstance(item, dict) else int(item)
            for item in state.get('deleted', [])
            if (isinstance(item, dict) and item.get('id'))
            or str(item).lstrip('-').isdigit()
            }
        Resource = self.pool.get(tab['model'])
        resources = Resource.search([
                ('resource', '=', relation['reference']),
                ])
        values = decode_value(record.get('values', {}))
        values[field] = [
            resource.id for resource in resources
            if resource.id not in deleted_ids]
        record['values'] = encode_value(values)
        return tab

    def save_resource_relation(self, tab_id):
        """Persist changes from a virtual resource one2many field."""
        tab = self._tab(tab_id, kind='window')
        relation = tab.get('resource_relation')
        if not relation:
            return tab
        field = relation['field']
        record = tab['records']['resource']
        values = decode_value(record.get('values', {}))
        state = record.setdefault('x2many', {}).setdefault(field, {})
        deleted_ids = {
            item.get('id') if isinstance(item, dict) else int(item)
            for item in state.get('deleted', [])
            if (isinstance(item, dict) and item.get('id'))
            or str(item).lstrip('-').isdigit()
            }
        Resource = self.pool.get(tab['model'])
        creates = []
        writes = []
        for item in values.get(field, []):
            if not isinstance(item, dict):
                continue
            item_values = decode_value(item.get('values', item))
            item_values.pop('__key__', None)
            item_values = self._record_values(Resource, item_values)
            if item.get('id'):
                if item_values:
                    writes.append((item['id'], item_values))
            elif item_values:
                item_values['resource'] = relation['reference']
                creates.append(item_values)
        context = self.context(decode_value(tab.get('context', {})))
        with Transaction().set_context(context):
            if creates:
                Resource.create(creates)
            for resource_id, write_values in writes:
                Resource.write([Resource(resource_id)], write_values)
            if deleted_ids:
                resources = Resource.search([
                        ('id', 'in', list(deleted_ids)),
                        ('resource', '=', relation['reference']),
                        ])
                Resource.delete(resources)
        state['deleted'] = []
        self.refresh_resource_relation(tab)
        self.save()
        return tab

    def follow_action(self, action, data, context):
        """Forward a button/wizard action without reusing its caller's identity."""
        context = dict(context)
        for key in ('active_model', 'active_id', 'active_ids', 'action_id'):
            context.pop(key, None)
        action = self.action_value(action)
        if action['type'] == 'ir.action.report':
            self.pending_downloads.append(self.queue_report(action, data, context))
        else:
            self.open_action(action, data, context)

    def open_action(self, action, data=None, extra_context=None, *, reuse=True):
        data = data or {}
        action = self.action_value(action)
        action_type = action.get('type')
        if (action_type == 'ir.action.act_window' and not action.get('res_model')
                and any(kind == 'board' for _, kind in action.get('views') or [])):
            view_id = next(i for i, kind in action['views'] if kind == 'board')
            context = dict(extra_context or {})
            context.update(evaluate(action.get('pyson_context'),
                    self.context(context, data), {}) or {})
            tab = next((t for t in self.interface.tabs if reuse
                and t['kind'] == 'board' and t['view_id'] == view_id
                and t['context'] == encode_value(context)), None)
            if tab:
                self.interface.activate(tab['id'])
            else:
                tab = self.interface.add_tab({
                    'kind': 'board', 'title': action['name'], 'view_id': view_id,
                    'context': encode_value(context), 'model': 'ir.ui.view'})
            self._load_board(tab)
        elif action_type == 'ir.action.act_window':
            tab = self._open_window(action, data, extra_context, reuse=reuse)
        elif action_type == 'ir.action.wizard':
            tab = self._open_wizard(action, data, extra_context)
        elif action_type == 'ir.action.report':
            return self.execute_report(action, data, extra_context)
        elif action_type == 'ir.action.document':
            tab = self.interface.add_tab({
                    'kind': 'document',
                    'title': action.get('name') or 'Markdown',
                    'attachment': action.get('attachment'),
                    'markdown': '' if action.get('attachment') else action.get('markdown', ''),
                    })
        elif action_type == 'babi.action.dashboard':
            tab = self._open_dashboard(
                action, data, extra_context)
        elif action_type == 'ir.action.url':
            self.open_urls.append(action['url'])
            return None
        elif action_type == 'nantic.action.open_conversation':
            try:
                Conversation = self.pool.get(
                    'nantic.chat.conversation')
            except KeyError:
                raise ValueError(
                    _('Unsupported action type %s') % action_type)
            identifier = (
                action.get('identifier') or action.get('res_id'))
            conversations = Conversation.search([
                    ('identifier', '=', identifier),
                    ('create_uid', '=', Transaction().user),
                    ], limit=1)
            if not conversations:
                raise ValueError(_('Unknown conversation'))
            conversation, = conversations
            shell = self.interface.component('shell', {
                    'panel': 'none',
                    'theme': 'light',
                    'user_menu': False,
                    })
            shell['panel'] = 'help'
            shell['user_menu'] = False
            assistant = self.interface.component('assistant', {
                    'section': 'assistant',
                    'conversation': None,
                    'nan': None,
                    })
            assistant['section'] = 'assistant'
            assistant['conversation'] = conversation.identifier
            agent = conversation.get_agent_info()
            assistant['nan'] = agent.get('id') if agent else None
            conversation.mark_assistant_messages_as_read()
            self.opened_conversation = conversation
            tab = None
        else:
            raise ValueError(_('Unsupported action type %s') % action_type)
        self.save()
        return tab

    def _load_board(self, tab):
        View = self.pool.get('ir.ui.view')
        Window = self.pool.get('ir.action.act_window')
        context = decode_value(tab['context'])
        panels = {}
        active = {}
        for name, panel in tab.get('panels', {}).items():
            current = panel.get('current_record')
            record = panel['records'].get(current, {})
            active[name] = {'active_id': record.get('id'),
                'active_ids': self.selected_ids(panel, fallback=False)}
        with Transaction().set_context(context), check_access():
            # Read arch through the model for user-specific dashboard layouts.
            row, = View.read([tab['view_id']], ['type', 'arch'])
            if row['type'] != 'board':
                raise ValueError(_('Invalid shared tab'))
            root = ElementTree.fromstring(row['arch'])
            for node in root.iter():
                if node.tag not in {'action', 'link'}:
                    continue
                name = node.get('name')
                try:
                    action = Window.get(name)
                    if not action or not action.get('res_model'):
                        continue
                    self.readable_model(action['res_model'])
                    if node.tag == 'link':
                        node.set('id', str(action['id']))
                    elif name not in panels:
                        panel = panels[name] = self._open_window(
                            action, {}, context, reuse=False, board_actions=active)
                        previous = tab.get('panels', {}).get(name, {})
                        key = previous.get('current_record')
                        if key in panel['records']:
                            panel.update(current_record=key, selected=[key])
                except (KeyError, AccessError):
                    continue
        tab.update(view={'arch': ElementTree.tostring(root, encoding='unicode'),
                'fields': {}}, panels=panels, client_version=CLIENT_VERSION,
            view_loaded_at=time_ns() // 1_000_000)

    def _open_dashboard(self, action, data, extra_context):
        try:
            self.pool.get('babi.dashboard')
            self.pool.get('babi.widget')
        except KeyError:
            raise ValueError(_(
                'The Dashboard view requires the babi module.'))
        dashboard_id = action.get('dashboard')
        if not dashboard_id:
            raise ValueError(_('Unknown dashboard'))
        context = dict(extra_context or {})
        for tab in self.interface.tabs:
            if (
                    tab.get('kind') == 'dashboard'
                    and int(tab.get('dashboard') or 0) == int(dashboard_id)
                    and decode_value(tab.get('context', {})) == context):
                self.interface.activate(tab['id'])
                return tab
        tab = self.interface.add_tab({
                'kind': 'dashboard',
                'title': action.get('name') or _('Dashboard'),
                'dashboard': int(dashboard_id),
                'action': encode_value(action),
                'context': encode_value(context),
                'data': encode_value(data or {}),
                'dashboard_items': [],
                })
        self._load_dashboard(tab)
        return tab

    def _load_dashboard(self, tab):
        Dashboard = self.pool.get('babi.dashboard')
        Widget = self.pool.get('babi.widget')
        context = self.context(
            decode_value(tab.get('context', {})),
            decode_value(tab.get('data', {})))
        with Transaction().set_context(context):
            records = Dashboard.read(
                [int(tab['dashboard'])], ['name', 'view'])
            if not records:
                raise ValueError(_('Unknown dashboard'))
            dashboard = records[0]
            try:
                items = json.loads(dashboard.get('view') or '[]')
            except (TypeError, ValueError):
                items = []

            widget_ids = set()

            def collect(nodes):
                for node in nodes if isinstance(nodes, list) else []:
                    if not isinstance(node, dict):
                        continue
                    if node.get('widget'):
                        widget_ids.add(int(node['widget']))
                    collect(node.get('children', []))

            collect(items)
            charts = {
                record['id']: record.get('chart') or ''
                for record in Widget.read(
                    sorted(widget_ids), ['chart'])
                } if widget_ids else {}

        def prepare(nodes):
            result = []
            for node in nodes if isinstance(nodes, list) else []:
                if not isinstance(node, dict):
                    continue
                widget_id = int(node['widget']) if node.get('widget') else None
                try:
                    colspan = max(1, min(4, int(node.get('colspan') or 1)))
                except (TypeError, ValueError):
                    colspan = 1
                try:
                    height = max(120, min(
                            2000, int(node.get('height') or 450)))
                except (TypeError, ValueError):
                    height = 450
                result.append({
                        'widget': widget_id,
                        'colspan': colspan,
                        'height': height,
                        'chart': charts.get(widget_id, ''),
                        'children': prepare(node.get('children', [])),
                        })
            return result

        tab['title'] = dashboard.get('name') or tab['title']
        tab['dashboard_items'] = encode_value(prepare(items))
        tab['client_version'] = CLIENT_VERSION
        tab['view_loaded_at'] = time_ns() // 1_000_000
        return tab

    def action_value(self, action):
        if isinstance(action, int):
            Action = self.pool.get('ir.action')
            action = Action(action).get_action_value()
        return action

    @staticmethod
    def _same_window(tab, values, explicit_view_ids):
        """Match an existing window using Sao's ``Tab.Form.compare`` rules."""
        if (tab.get('kind') != 'window' or tab.get('relation_modal')
                or tab.get('chat_window') or tab.get('chat_arches')):
            return False
        try:
            view_index = tab.get('view_types', []).index(
                tab.get('view_type'))
        except ValueError:
            return False
        return (
            view_index <= 0
            and tab.get('model') == values['model']
            and tab.get('res_id') == values['res_id']
            and decode_value(tab.get('domain', [])) == values['domain']
            and tab.get('action', {}).get('context_model')
            == values.get('context_model')
            and decode_value(tab.get('base_context_domain',
                    tab.get('context_domain', []))) == values['context_domain']
            and tab.get('view_ids', []) == values['view_ids']
            and (
                explicit_view_ids
                or tab.get('view_types', ['tree', 'form'])
                == values['view_types'])
            and decode_value(tab.get('base_context',
                    tab.get('context', {}))) == values['context']
            and decode_value(tab.get('initial_search_value',
                    tab.get('search_value', []))) == values['search_value']
            and decode_value(tab.get(
                    'domain_tabs', [])) == values['domain_tabs'])

    def open_shared_window(self, values):
        """Replace the workspace tabs with one portable shared window."""
        model_name = values.get('model')
        if not isinstance(model_name, str) or not model_name:
            raise ValueError(_('Invalid shared tab'))
        self.readable_model(model_name)

        view_types = values.get('view_types')
        view_ids = values.get('view_ids')
        if not isinstance(view_types, list):
            view_types = []
        if not isinstance(view_ids, list):
            view_ids = []
        views = []
        View = self.pool.get('ir.ui.view')
        for index, view_type in enumerate(view_types):
            if view_type not in SUPPORTED_VIEWS:
                continue
            view_id = view_ids[index] if index < len(view_ids) else None
            if view_id is not None:
                try:
                    view_id = int(view_id)
                except (TypeError, ValueError):
                    view_id = None
                if view_id and not View.search([
                            ('id', '=', view_id),
                            ('model', '=', model_name),
                            ], limit=1):
                    view_id = None
            views.append((view_id, view_type))
        if not views:
            views = [(None, 'tree'), (None, 'form')]
        view_ids = [view_id for view_id, _view_type in views]
        view_types = [view_type for _view_id, view_type in views]
        view_type = values.get('view_type')
        if view_type not in view_types:
            view_type = view_types[0]
        view_id = view_ids[view_types.index(view_type)]

        domain = decode_value(values.get('domain') or [])
        context_domain = decode_value(values.get('context_domain') or [])
        search_value = decode_value(values.get('search_value') or [])
        search_domain = decode_value(values.get('search_domain') or [])
        for value in (domain, context_domain, search_value, search_domain):
            if not isinstance(value, list):
                raise ValueError(_('Invalid shared tab'))
        order = decode_value(values.get('order'))
        if order is not None and not isinstance(order, list):
            raise ValueError(_('Invalid shared tab'))
        default_order = decode_value(values.get('default_order'))
        if default_order is not None and not isinstance(default_order, list):
            raise ValueError(_('Invalid shared tab'))
        if 'default_order' not in values:
            default_order = order
        search_filters = decode_value(values.get('search_filters') or {})
        if not isinstance(search_filters, dict):
            raise ValueError(_('Invalid shared tab'))
        domain_tabs = decode_value(values.get('domain_tabs') or [])
        if not isinstance(domain_tabs, list):
            raise ValueError(_('Invalid shared tab'))
        domain_tabs = [
            {
                'name': str(domain_tab.get('name') or ''),
                'domain': domain_tab.get('domain') or [],
                'count': bool(domain_tab.get('count')),
                }
            for domain_tab in domain_tabs
            if (isinstance(domain_tab, dict)
                and isinstance(domain_tab.get('domain') or [], list))
            ]
        try:
            active_domain = int(values.get('active_domain') or 0)
        except (TypeError, ValueError):
            active_domain = 0
        if not 0 <= active_domain < len(domain_tabs):
            active_domain = 0
        try:
            limit = int(values.get('limit') or RECORD_COUNT_LIMIT)
        except (TypeError, ValueError):
            limit = RECORD_COUNT_LIMIT
        limit = max(1, min(limit, RECORD_COUNT_LIMIT))
        try:
            res_id = int(values.get('res_id') or 0) or None
        except (TypeError, ValueError):
            res_id = None
        search = values.get('search') or ''
        if not isinstance(search, str):
            raise ValueError(_('Invalid shared tab'))
        title = values.get('title') or model_name
        if not isinstance(title, str):
            title = model_name

        for existing in list(self.interface.tabs):
            if (existing.get('kind') == 'wizard'
                    and not existing.get('ended')):
                Wizard = self.pool.get(
                    existing['wizard_name'], type='wizard')
                Wizard.delete(existing['wizard_session'])
        self.interface.data['tabs'] = []
        self.interface.data['active_tab'] = None
        self.interface.data['startup_actions'] = []
        action = {
            'id': None,
            'name': title,
            'type': 'ir.action.act_window',
            'res_model': model_name,
            'res_id': res_id,
            'views': views,
            'domains': [],
            'pyson_domain': '[]',
            'pyson_context': '{}',
            'pyson_order': 'null',
            'pyson_search_value': '[]',
            'limit': limit,
            }
        tab = self.interface.add_tab({
                'kind': 'window',
                'title': title[:500],
                'action_id': None,
                'action': encode_value(action),
                'model': model_name,
                'res_id': res_id,
                'context': encode_value({}),
                'domain': encode_value(domain),
                'context_domain': encode_value(context_domain),
                'domain_tabs': encode_value(domain_tabs),
                'domain_counts': encode_value([]),
                'active_domain': active_domain,
                'search_value': encode_value(search_value),
                'order': encode_value(order),
                'default_order': encode_value(default_order),
                'view_ids': view_ids,
                'view_types': view_types,
                'view_type': view_type,
                'view_id': view_id,
                'limit': limit,
                'offset': 0,
                'search': search[:20000],
                'search_draft': search[:20000],
                'search_domain': encode_value(search_domain),
                'search_filters': encode_value(search_filters),
                'active_only': bool(values.get('active_only', True)),
                'records': {},
                'record_order': [],
                'selected': [],
                'current_record': None,
                'toolbar': {},
                'pages': {},
                'column_visibility': {},
                })
        self.load_tab(tab, ids=[res_id] if res_id else None)
        self.save()
        return tab

    def _open_window(
            self, action, data, extra_context, reuse=True, relation=False,
            chat_arches=None, board_actions=None):
        self.readable_model(action.get('res_model') or data.get('res_model'))
        base_context = self.context(extra_context, data)
        action_context = evaluate(
            action.get('pyson_context'), base_context, {}) or {}
        tab_context = dict(extra_context or {})
        tab_context.update(action_context)
        evaluation_context = self.context(tab_context, data)
        evaluation_context['context'] = evaluation_context

        views = action.get('views') or []
        view_ids = []
        view_types = []
        for view in views:
            view_id, view_type = view
            if view_type in SUPPORTED_VIEWS:
                view_ids.append(view_id)
                view_types.append(view_type)
        if not view_types:
            view_types = ['tree', 'form']
            view_ids = [None, None]
        if board_actions is not None:
            evaluation_context['_actions'] = board_actions
        domain = evaluate(
            action.get('pyson_domain'), evaluation_context, [])
        res_id = action.get('res_id') or data.get('res_id')
        # Wizards may return a list even when opening a single record.
        if isinstance(res_id, (list, tuple)):
            if len(res_id) == 1:
                res_id = res_id[0]
            else:
                domain = combine_domains(domain, [('id', 'in', list(res_id))])
                res_id = None
        if res_id and 'form' in view_types:
            index = view_types.index('form')
            view_types.insert(0, view_types.pop(index))
            view_ids.insert(0, view_ids.pop(index))

        context_domain = evaluate(
            action.get('context_domain'), evaluation_context, []) or []
        domain_tabs = [
            {
                'name': name,
                'domain': evaluate(
                    tab_domain, evaluation_context, []) or [],
                'count': bool(count),
                }
            for name, tab_domain, count in action.get('domains', [])
            ]
        search_value = evaluate(
            action.get('pyson_search_value'), evaluation_context, [])
        order = evaluate(
            action.get('pyson_order'), evaluation_context, None)
        window = {
                'kind': 'window',
                'title': action.get('name') or action.get('res_model'),
                'action_id': action.get('id'),
                'action': encode_value(action),
                'model': action.get('res_model') or data.get('res_model'),
                'res_id': res_id,
                'context': encode_value(tab_context),
                'domain': encode_value(domain),
                'context_domain': encode_value(context_domain),
                'domain_tabs': encode_value(domain_tabs),
                'domain_counts': encode_value([]),
                'active_domain': 0,
                'search_value': encode_value(search_value),
                'order': encode_value(order),
                'default_order': encode_value(order),
                'view_ids': view_ids,
                'view_types': view_types,
                'view_type': view_types[0],
                'view_id': view_ids[0],
                'limit': action.get('limit') or 1000,
                'offset': 0,
                'search': '',
                'search_draft': '',
                'search_domain': [],
                'search_filters': {},
                'active_only': True,
                'records': {},
                'record_order': [],
                'selected': [],
                'current_record': None,
                'toolbar': {},
                'pages': {},
                'column_visibility': {},
                }
        comparison = {
            'model': window['model'],
            'res_id': window['res_id'],
            'context': tab_context,
            'context_model': action.get('context_model'),
            'domain': domain,
            'context_domain': context_domain,
            'domain_tabs': domain_tabs,
            'search_value': search_value,
            'view_ids': view_ids,
            'view_types': view_types,
            }
        if reuse:
            for tab in self.interface.tabs:
                if self._same_window(tab, comparison, bool(views)):
                    self.interface.activate(tab['id'])
                    return tab

        if board_actions is not None:
            window.update(id=uuid.uuid4().hex, toolbar_loaded=True)
            self.load_tab(window)
            return window
        if chat_arches:
            window['chat_arches'] = chat_arches
        tab = self.interface.add_tab(window)
        if relation:
            # The dialog has its own actions and a known navigation group.
            tab.update(relation_modal=True, toolbar_loaded=True,
                count_exact=True, count_limited=False)
        self.load_tab(tab, ids=[res_id] if res_id else None,
            refresh_count=not relation)
        return tab

    def _context_form(self, tab, field_name=None, raw_value=None):
        """Apply a transient Tryton form to the report's search context."""
        action = decode_value(tab['action'])
        Model = self.pool.get(action['context_model'])
        base = tab.setdefault('base_context', tab['context'])
        tab.setdefault('base_context_domain', tab['context_domain'])
        context = self.context(decode_value(base))
        with Transaction().set_context(context):
            view = self._form_view(Model, None)
            names = [name for name in view['fields']
                if name in Model._fields and name != 'id']
            form = tab.setdefault('context_form', {
                    'id': tab['id'], 'model': Model.__name__,
                    'kind': 'context', 'pages': {}, 'context': base,
                    'record': {'key': 'context', 'new': True, 'id': None},
                    })
            form['view'] = encode_value(view)
            stored = form['record']
            if 'values' not in stored:
                values = Model.default_get(names)
                for name in names:
                    if 'default_' + name in context:
                        values[name] = context['default_' + name]
                        values.pop(name + '.', None)
                changed = set(names).intersection(values)
            else:
                values = decode_value(stored['values'])
                changed = set()
            record = Model(**self._record_values(Model, values))
            if field_name is not None:
                if field_name not in names:
                    raise ValueError(_('Unknown field %s') % field_name)
                definition = view['fields'][field_name]
                value = self.parse_value(
                    Model._fields[field_name], raw_value, definition,
                    values=values, view=view)
                setattr(record, field_name, value)
                changed.add(field_name)
            if changed:
                record.on_change(changed)
                self.apply_on_change_with(record, view, changed)
            for name, value in record._default_values.items():
                if name in names:
                    if values.get(name) != value:
                        values.pop(name + '.', None)
                    values[name] = value
            stored['values'] = encode_value(values)
            renderer = WidgetRenderer(form, stored, view, endpoint='context')
            params = {name: renderer.state_context[name] for name in names}
            invalid = []
            for name in names:
                definition = view['fields'][name]
                _readonly, required, invisible = renderer.states(definition, {})
                if invisible:
                    continue
                value = params[name]
                if value in (None, '', [], ()):
                    if required:
                        invalid.append(name)
                elif Model._fields[name]._type in {'many2one', 'one2one'}:
                    domain = renderer.relation_domain(definition)
                    if domain:
                        Relation = self.pool.get(definition['relation'])
                        if not Relation.search([
                                    ('id', '=', value), domain], limit=1):
                            invalid.append(name)
                elif definition.get('type') == 'dict':
                    if definition.get('schema_model') and any(
                            invalid_dict_key(key, value) for key in dict_keys(
                                definition, renderer.state_context, value,
                                screen_domain=renderer.screen_domain(name))):
                        invalid.append(name)
                elif not definition.get('relation'):
                    domain = renderer.evaluate(definition.get('domain'), [])
                    if domain and not eval_domain(domain, params):
                        invalid.append(name)
            form['invalid'] = invalid
        # Keep the action context separate for tab matching and subsequent
        # edits. Only field values, never the temporary record ID, are sent.
        effective = decode_value(base).copy()
        effective.update(params)
        effective['context_model'] = Model.__name__
        tab['context'] = encode_value(effective)

    def update_context_field(self, tab_id, field_name, raw_value):
        tab = self._tab(tab_id, kind='window')
        if not tab.get('context_form'):
            raise ValueError(_('Unknown field %s') % field_name)
        self._context_form(tab, field_name, raw_value)
        tab.update(offset=0, selected=[], current_record=None)
        self.load_tab(tab)
        self.save()
        return tab

    def _open_wizard(self, action, data, extra_context):
        Wizard = self.pool.get(action['wiz_name'], type='wizard')
        context = self.context(extra_context, data)
        context['action_id'] = action.get('id')
        active_tab = self.interface.active_tab
        return_tab = active_tab['id'] if active_tab else None
        if (active_tab and active_tab.get('kind') == 'wizard'
                and active_tab.get('ended')):
            return_tab = active_tab.get('return_tab')
        with Transaction().set_context(context):
            session_id, start_state, end_state = Wizard.create()
            # Wizard.execute checks the user's wizard and record access itself.
            # Its internal operations follow the wizard's RPC policy.
            with Transaction().set_context(
                    _check_access=Wizard.__rpc__['execute'].check_access):
                result = Wizard.execute(session_id, {}, start_state)
            if not result.get('view'):
                end_action = Wizard.delete(session_id)
                if end_action:
                    result.setdefault('actions', []).append((end_action, {}))
        tab = self.interface.add_tab({
                'kind': 'wizard',
                'title': action.get('name') or action['wiz_name'],
                'action': encode_value(action),
                'wizard_name': action['wiz_name'],
                'wizard_session': session_id,
                'wizard_state': start_state,
                'wizard_end_state': end_state,
                # PYSON and relation searches run after Wizard.execute has
                # returned. Retain the wizard keys without storing the session.
                'context': encode_value(dict(extra_context or {},
                        active_model=context['active_model'], active_id=context['active_id'],
                        active_ids=context['active_ids'], action_id=context['action_id'])),
                'data': encode_value(data),
                'window': bool(action.get('window')),
                'return_tab': return_tab,
                })
        self._apply_wizard_result(tab, result)
        if tab.get('ended'):
            self._reload_wizard_source(tab)
            self.interface.close(tab['id'])
            return self.interface.active_tab
        return tab

    @staticmethod
    def _on_change_values(record):
        # Tryton defaults describe One2Many rows as values for creation,
        # omitting the IDs of existing records returned by on_change_with.
        values = record._default_values
        for name, rows in values.items():
            if record._fields[name]._type != 'one2many' or not rows:
                continue
            # One2Many sets the reverse field in memory. The add/create
            # operation links the child once the parent has a real ID.
            reverse = record._fields[name].field
            for index, child in enumerate(getattr(record, name)):
                draft = rows[index]
                draft.pop(reverse, None)
                if child.id is not None and child.id >= 0:
                    rows[index] = ({'id': child.id, 'values': draft}
                        if draft else child.id)
        return values

    def _apply_wizard_result(self, tab, result):
        if result.get('view'):
            view = result['view']
            values = dict(view.get('defaults') or {})
            values.update(view.get('values') or {})
            fields_view = view['fields_view']
            Model = self.pool.get(fields_view['model'])
            context = self.context(
                decode_value(tab.get('context', {})),
                decode_value(tab.get('data', {})))
            context['action_id'] = tab['action'].get('id')
            with Transaction().set_context(context):
                record = Model(**self._record_values(Model, values))
                changed = set(values)
                if changed:
                    record.on_change(changed)
                self.apply_on_change_with(record, fields_view, changed)
                values.update(self._on_change_values(record))
            tab.update({
                    'wizard_state': view['state'],
                    'model': fields_view.get('model'),
                    'view': encode_value(fields_view),
                    'values': encode_value(values),
                    'buttons': encode_value(view.get('buttons') or []),
                    'ended': False,
                    })
        else:
            tab['ended'] = True
        first_download = len(self.pending_downloads)
        for action, data in result.get('actions', []):
            if isinstance(action, str):
                return_tab = self.interface.get_tab(tab.get('return_tab'))
                if return_tab and return_tab.get('kind') == 'window':
                    self.client_action(return_tab, action)
                continue
            self.follow_action(action, data or {}, decode_value(tab.get('context', {})))
        return self.pending_downloads[first_download:]

    def _reload_wizard_source(self, wizard_tab):
        source = self.interface.get_tab(wizard_tab.get('return_tab'))
        if not source or source.get('kind') != 'window':
            return
        data = decode_value(wizard_tab.get('data', {}))
        source_model = source.get('model')
        wizard_model = data.get('model')
        if not wizard_model or wizard_model == 'ir.ui.menu':
            return
        written = data.get('ids', [])
        if source_model != wizard_model:
            # Sao reloads the current parent when a wizard was launched from
            # one of its children.
            current = source.get('current_record')
            if not current or current not in source.get('records', {}):
                return
            written = [source['records'][current].get('id')]
        if source.get('on_write') and written and all(written):
            self._refresh_written(source, self._on_write_ids(source, written))
        if source.get('view_type') == 'form' and source.get('current_record'):
            key = source['current_record']
            if source['records'][key].get('id'):
                self._load_form_record(source, key, refresh_count=True)
        elif source.get('res_id') or source.get('relation_modal'):
            ids = [
                source['records'][key].get('id')
                for key in source.get('record_order', [])
                if key in source.get('records', {})
                and source['records'][key].get('id')
                ]
            self.load_tab(source, ids=ids)
        else:
            self.load_tab(source)

    def wizard_step(self, tab_id, button_state, values):
        tab = self._tab(tab_id, kind='wizard')
        startup_action = bool(tab.get('startup_action'))
        Wizard = self.pool.get(tab['wizard_name'], type='wizard')
        values = decode_value(values)
        Model = self.pool.get(tab['model'])
        for name in values.keys() & Model._fields.keys():
            if Model._fields[name]._type == 'one2many':
                values[name] = self._record_values(
                    Model, {name: values[name]})[name]
        data = {tab['wizard_state']: values}
        context = self.context(
            decode_value(tab.get('context', {})),
            decode_value(tab.get('data', {})))
        context['action_id'] = tab['action'].get('id')
        with Transaction().set_context(context):
            with Transaction().set_context(
                    _check_access=Wizard.__rpc__['execute'].check_access):
                result = Wizard.execute(
                    tab['wizard_session'], data, button_state)
            if not result.get('view'):
                end_action = Wizard.delete(tab['wizard_session'])
                if end_action:
                    result.setdefault('actions', []).append((end_action, {}))
        downloads = self._apply_wizard_result(tab, result)
        if tab.get('ended'):
            self._reload_wizard_source(tab)
            self.interface.close(tab_id)
            if startup_action:
                self._start_next_user_actions()
        self.save()
        return tab, downloads

    def queue_report(self, action, data, extra_context=None):
        key = uuid.uuid4().hex
        downloads = self.interface.data.setdefault('downloads', {})
        downloads[key] = {
            'action': encode_value(action),
            'data': encode_value(data),
            'context': encode_value(extra_context or {}),
            }
        return key

    def download_report(self, key):
        downloads = self.interface.data.setdefault('downloads', {})
        try:
            definition = downloads.pop(key)
        except KeyError:
            raise ValueError(_('This download is no longer available'))
        self.save()
        return self.execute_report(
            decode_value(definition['action']),
            decode_value(definition['data']),
            decode_value(definition['context']))

    def update_wizard_field(self, tab_id, field_name, raw_value):
        tab = self._tab(tab_id, kind='wizard')
        context = self.context(decode_value(tab.get('context', {})), decode_value(tab['data']))
        context['action_id'] = tab['action'].get('id')
        with Transaction().set_context(context):
            return self._update_wizard_field(tab, field_name, raw_value)

    def _update_wizard_field(self, tab, field_name, raw_value):
        view = decode_value(tab.get('view', {}))
        Model = self.pool.get(view['model'])
        definition = view.get('fields', {}).get(field_name)
        if not definition:
            raise ValueError(_('Unknown wizard field %s') % field_name)
        values = decode_value(tab.get('values', {}))
        field = Model._fields.get(field_name)
        value = self.parse_value(
            field, raw_value, definition, tab=tab, values=values, view=view)
        if field is None:
            # A StateView can declare keywords without model descriptors
            # or on_change methods, e.g. account.move.template.create.
            values[field_name] = value
            tab['values'] = encode_value(values)
            self.save()
            return tab, {field_name}
        record = Model(**self._record_values(Model, values))
        before = encode_value(self._on_change_values(record))
        setattr(record, field_name, value)
        record.on_change({field_name})
        self.apply_on_change_with(record, view, {field_name})
        changed = {name: value
            for name, value in self._on_change_values(record).items()
            if name not in before or encode_value(value) != before[name]}
        values.update(changed)
        tab['values'] = encode_value(values)
        tab['notice'] = encode_value(record.on_change_notify())
        self.save()
        return tab, set(changed) | {field_name}

    def _tab(self, tab_id, kind=None):
        tab = self.interface.get_tab(tab_id)
        if not tab:
            raise KeyError(_('Unknown tab %s') % tab_id)
        if kind and tab.get('kind') != kind:
            raise ValueError(_('Tab %s is not a %s tab') % (tab_id, kind))
        return tab

    def reopen_window(self, source):
        # Copy the view and its filters, never the draft or its record cache.
        self.readable_model(source['model'])
        keys = (
            'model', 'title', 'action_id', 'action', 'res_id', 'context',
            'base_context', 'base_context_domain', 'context_form', 'client_version',
            'domain', 'context_domain', 'domain_tabs', 'active_domain',
            'initial_search_value', 'search_value', 'search', 'search_domain',
            'search_filters', 'active_only', 'order', 'default_order',
            'view_ids', 'view_types', 'view_type', 'view_id', 'limit',
            'offset', 'chat_arches', 'column_visibility')
        values = {key: deepcopy(source[key]) for key in keys if key in source}
        values.update(records={}, record_order=[], selected=[], current_record=None,
            toolbar={}, pages={}, domain_counts=[], search_draft=source.get('search', ''))
        tab = self.interface.add_tab(values)
        record = source['records'].get(source.get('current_record'), {})
        if source['view_type'] == 'form' and record.get('id'):
            self.load_tab(tab, ids=[record['id']])
        else:
            self.load_tab(tab)
        self.save()
        return tab

    def activate_tab(self, tab_id):
        self.interface.activate(tab_id)
        tab = self._tab(tab_id)
        self.revalidate_tab(tab)
        self.save()
        return tab

    def close_tab(self, tab_id, *, closing_all=False):
        tab = self.interface.get_tab(tab_id)
        return_tab = (
            tab.get('return_tab')
            if tab and tab.get('relation_modal') else None)
        if tab and tab.get('kind') == 'wizard' and not tab.get('ended'):
            Wizard = self.pool.get(tab['wizard_name'], type='wizard')
            with Transaction().set_context(self.context(decode_value(tab['context']))):
                Wizard.delete(tab['wizard_session'])
        if tab and tab.get('view_type') == 'tree':
            self.save_tree_state(tab)
        self.interface.close(tab_id)
        if return_tab and self.interface.get_tab(return_tab):
            self.interface.activate(return_tab)
        # When closing all tabs, only persist the workspace at the next
        # unsaved record or when the preference change completes.
        if not closing_all:
            if self.interface.active_tab:
                self.revalidate_tab(self.interface.active_tab)
            self.save()
        return self.interface.active_tab

    def _load_form_record(self, tab, key, *, refresh_count=False):
        """Keep the group's navigation order but read just the visible form."""
        order = tab['record_order']
        drafts = {k: record for k, record in tab['records'].items()
            if record.get('new') or record.get('dirty')}
        self.load_tab(tab, ids=[int(key)], refresh_count=refresh_count)
        if tab.get('relation_draft'):
            if tab['relation_origin'].get('readonly'):
                tab['access'] = dict(tab['access'], write=False)
            elif key not in drafts:
                self._restore_relation_draft(tab, key)
        tab['records'].update(drafts)
        tab['record_order'] = order
        tab['current_record'] = key
        tab['selected'] = [key]
        tab['dirty'] = bool(drafts)

    def switch_view(self, tab_id, view_type):
        tab = self._tab(tab_id, kind='window')
        if view_type not in tab['view_types']:
            raise ValueError(_('View %s is not part of this action') % view_type)
        index = tab['view_types'].index(view_type)
        record_order = list(tab.get('record_order', []))
        record_key = tab.get('current_record')
        if record_key not in tab.get('records', {}):
            record_key = next((
                    key for key in record_order
                    if key in tab.get('records', {})), None)
        record = tab.get('records', {}).get(record_key, {})
        if tab['view_type'] == 'tree':
            self.save_tree_state(tab)
        change_period = (tab['view_type'] == 'calendar') != (view_type == 'calendar')
        if change_period:
            tab['offset'] = 0
        tab['view_type'] = view_type
        tab['view_id'] = tab['view_ids'][index]
        refresh_count = change_period or tab.get('count') is None
        if view_type == 'form' and record.get('id'):
            self._load_form_record(
                tab, record_key, refresh_count=refresh_count)
        else:
            # Include the form's current row even after navigating beyond
            # the first lazy chunk. Normal searches retain the small limit.
            position = (record_order.index(record_key) + 1
                if view_type == 'tree' and record_key in record_order else 0)
            self.load_tab(
                tab, refresh_count=refresh_count, reveal_position=position)
        self.save()
        return tab

    def switch_domain(self, tab_id, index, query):
        tab = self._tab(tab_id, kind='window')
        domains = decode_value(tab.get('domain_tabs', []))
        index = int(index)
        if index < 0 or index >= len(domains):
            raise ValueError(_('Unknown domain tab'))
        tab['active_domain'] = index
        # Keep structured filters and bookmarks when the text hasn't changed.
        if query != (tab.get('search') or ''):
            return self.search(tab_id, query)
        tab['search_draft'] = query
        tab['offset'] = 0
        self.load_tab(tab)
        self.save()
        return tab

    def _deferred_fields(self, Model, root, view, tab):
        hidden = set()
        if root.tag == 'tree':
            if root.get('editable') or view.get('field_childs'):
                return set()
            visibility = self.interface.column_visibility(view, tab)
            for node, key, _occurrence in tree_column_keys(root):
                name = node.get('name')
                field = Model._fields.get(name)
                if not field or field.loading != 'lazy':
                    continue
                if node.get('tree_invisible') == '1':
                    hidden.add(node)
                elif (isinstance(field, fields.One2Many)
                        and node.get('optional') == '1'
                        and not visibility.get(key)):
                    hidden.add(node)
        else:
            # When the first page can be hidden, its successor may be
            # visible from the start, so keep that notebook eager.
            for notebook in root.iter('notebook'):
                pages = notebook.findall('page')
                if (not pages or pages[0].get('states')
                        or pages[0].get('invisible')):
                    continue
                for page in pages[1:]:
                    hidden.update(node for node in page.iter('field')
                        if node.get('visible') != '1'
                        and node.get('name') in Model._fields
                        and Model._fields[node.get('name')].loading == 'lazy')
        if not hidden:
            return set()
        candidates = {node.get('name') for node in hidden}
        for node in root.iter():
            if (node.tag in {'field', 'prefix', 'suffix'}
                    and node not in hidden):
                candidates.discard(node.get('name'))
            for attr, value in node.attrib.items():
                if attr != 'name':
                    candidates.difference_update(re.findall(r'\w+', value))
        # Keep inputs to PYSON, on_change and other field computations.
        # relation_fields describes a different model. Its field names
        # do not establish dependencies on the parent row.
        metadata = {'name', 'string', 'help', 'selection', 'relation_fields'}
        for definition in view['fields'].values():
            for attr, value in definition.items():
                if attr not in metadata:
                    candidates.difference_update(re.findall(r'\w+', str(value)))
        candidates.discard('rec_name')
        return candidates

    def switch_page(self, tab_id, notebook, page):
        tab = self._tab(tab_id)
        for record in tab.get('records', {}).values():
            pending = record.get('deferred_fields')
            if not pending:
                continue
            Model = self.pool.get(tab['model'])
            context = self.context(decode_value(tab.get('context', {})))
            if not tab.get('active_only', True):
                context['active_test'] = False
            screen_width = self.interface.data.get('screen_width')
            if screen_width:
                context['screen_size'] = (int(screen_width), 0)
            with Transaction().set_context(context):
                row, = Model.read([record['id']], pending)
            del record['deferred_fields']
            for name, value in encode_value(row).items():
                record['baseline'][name] = value
                if name.rstrip('.') not in record['dirty']:
                    record['values'][name] = value
        tab.setdefault('pages', {})[notebook] = int(page)
        self.save()
        return tab

    def open_preferences(self, values):
        self.interface.data['preferences_open'] = True
        state = self.interface.component('preferences')
        if 'values' not in state:
            state['values'] = encode_value(values)
            state['pages'] = {}
            state['changed'] = []
        else:
            state.setdefault('changed', [])
        self.save()
        return state

    def close_preferences(self):
        self.interface.data['preferences_open'] = False
        self.interface.data['components'].pop('preferences', None)
        self.save()

    def update_preference(self, view, field_name, raw_value):
        User = self.pool.get('res.user')
        if field_name not in User._fields:
            raise ValueError(_('Unknown preference field %s') % field_name)
        state = self.interface.component('preferences')
        values = decode_value(state.get('values', {}))
        definition = view.get('fields', {}).get(field_name, {})
        if definition.get('type') != User._fields[field_name]._type:
            value = raw_value
            if definition.get('type') == 'selection':
                for key, label in definition.get('selection', []):
                    if str(key) == str(raw_value):
                        value = key
                        break
            values[field_name] = value
            state['values'] = encode_value(values)
            state['changed'] = sorted(
                set(state.get('changed', [])) | {field_name})
            self.save()
            return state, {field_name}
        value = self.parse_value(
            User._fields[field_name], raw_value, definition, values=values, view=view)
        record_values = self._record_values(User, values)
        for name in list(record_values):
            if (view.get('fields', {}).get(name, {}).get('type')
                    != User._fields[name]._type):
                # The preferences view deliberately exposes fields such as
                # language and action as selections instead of their model
                # field type. Those client values are not suitable for
                # instantiating an in-memory res.user record.
                record_values.pop(name)
        record = User(
            Transaction().user,
            **record_values)
        before = encode_value(self._on_change_values(record))
        setattr(record, field_name, value)
        record.on_change({field_name})
        self.apply_on_change_with(record, view, {field_name})
        changed = self._record_changes(record, before)
        values.update(changed)
        state['values'] = encode_value(values)
        changed_fields = set(changed) | {field_name}
        state['changed'] = sorted(
            set(state.get('changed', [])) | changed_fields)
        self.save()
        return state, changed_fields

    def _update_window_counts(
            self, tab, Model, view, refresh_count=True, exact=False):
        if tab.get('context_form'):
            context = dict(Transaction().context)
            context['context'] = context.copy()
            tab['context_domain'] = encode_value(evaluate(
                    tab['action'].get('context_domain'), context, []) or [])
        if tab.get('context_form', {}).get('invalid'):
            tab.update(count=0, count_exact=True, count_limited=False,
                domain_counts=[])
            return [('id', 'in', [])]
        base_domain = combine_domains(
            decode_value(tab.get('domain', [])),
            decode_value(tab.get('context_domain', [])),
            decode_value(tab.get('search_domain', [])))
        if tab.get('search') and not decode_value(
                tab.get('search_domain', [])):
            base_domain = combine_domains(
                base_domain, self._search_domain(tab, view))
        if tab.get('view_type') == 'calendar':
            # Apply the visible interval before counting and paginating. A
            # date end is inclusive, but a midnight datetime is exclusive.
            root = ElementTree.fromstring(view['arch'])
            current = (date.fromisoformat(tab['calendar_date']) if tab.get('calendar_date')
                else self.pool.get('ir.date').today())
            days = calendar_days(current, tab.get('calendar_mode', root.get('mode', 'month')))
            first, stop = days[0], days[-1] + timedelta(days=1)
            start, end = root.get('dtstart'), root.get('dtend')
            timed = view['fields'][start]['type'] != 'date'
            if timed:
                first, stop = [to_server_datetime(datetime.combine(day, time()),
                        Transaction().context) for day in (first, stop)]
            overlap = ['OR', (start, '>=', first)]
            if end and end != start:
                overlap.append((end, '>' if timed else '>=', first))
            base_domain = combine_domains(base_domain, [(start, '<', stop), overlap])
        # active_test=False allows both states. Like Sao, restrict the
        # records and every domain counter to archived records in this mode.
        if not tab.get('active_only', True) and 'active' in Model._fields:
            base_domain = combine_domains(base_domain, [('active', '=', False)])
        domain_tabs = decode_value(tab.get('domain_tabs', []))
        active_domain = []
        active_domain_index = 0
        if domain_tabs:
            active_domain_index = min(
                tab.get('active_domain', 0), len(domain_tabs) - 1)
            active_domain = domain_tabs[active_domain_index]['domain']
        domain = combine_domains(base_domain, active_domain)
        if refresh_count:
            offset = int(tab.get('offset') or 0)
            if exact:
                tab['count'] = Model.search_count(domain)
                tab['count_limited'] = False
            else:
                count = Model.search_count(
                    domain, offset=offset, limit=RECORD_COUNT_LIMIT + 1)
                tab['count'] = offset + count
                tab['count_limited'] = count > RECORD_COUNT_LIMIT
            tab['count_exact'] = not tab['count_limited']
            tab['domain_counts'] = encode_value([
                    (
                        min(tab['count'], RECORD_COUNT_LIMIT)
                        if index == active_domain_index
                        else Model.search_count(
                            combine_domains(
                                base_domain, domain_tab['domain']),
                            limit=RECORD_COUNT_LIMIT)
                    ) if domain_tab.get('count') else None
                    for index, domain_tab in enumerate(domain_tabs)
                    ])
        return domain

    def _form_view(self, Model, view_id):
        # Prefetched relation views can contain mapping proxies
        # which prevent Tryton from caching the whole form. Cache
        # the compact form with the same invalidation as its source.
        cache = Model._fields_view_get_cache
        key = ('cassini.form', Model.__name__, view_id,
            Transaction().user, self.pool.get('res.user').get_groups())
        view = cache.get(key)
        if view is None:
            view = dict(Model.fields_view_get(
                    view_id=view_id, view_type='form'))
            # x2many_view resolves each related view when displayed.
            view['fields'] = {
                name: {k: v for k, v in field.items() if k != 'views'}
                if 'views' in field else field
                for name, field in view['fields'].items()}
            view = cache.set(key, view)
        return view

    @staticmethod
    def _tree_read_batches(Model, ids, deferred):
        # Tryton prefetches related records across a whole read. A getter
        # using only singletons (e.g. template cost price) would otherwise
        # compute values for every variant of neighbouring templates too.
        # Counts only affect batching. Model.read provides all row values.
        multiple = set()
        for name in deferred:
            field = Model._fields[name]
            if (not isinstance(field, fields.One2Many)
                    or field.filter or field.datetime_field
                    or Transaction().context.get('_datetime')):
                continue
            Target = field.get_target()
            reverse = Target._fields[field.field]
            if (not issubclass(Target, ModelSQL) or Target._is_table_query()
                    or not isinstance(reverse, fields.Many2One)):
                continue
            table = Target.__table__()
            parent = Column(table, field.field)
            query = Target.search([(field.field, 'in', ids)],
                order=[], query=True)
            cursor = Transaction().connection.cursor()
            cursor.execute(*table.select(parent,
                    where=table.id.in_(query), group_by=parent,
                    having=Count(table.id) > 1))
            multiple.update(row[0] for row in cursor)
        if not multiple or len(multiple) == len(ids):
            return [ids]
        return [[i for i in ids if i not in multiple],
            [i for i in ids if i in multiple]]

    def load_tab(
            self, tab, ids=None, append=False, refresh_count=True,
            reveal_position=0):
        # Views are already cached by Tryton for the current user/context.
        # Do not retain a second copy in the persisted workspace: on large
        # forms serialising it on every request costs more than a cache hit.
        tab.pop('view_cache', None)
        tab.pop('tree_totals', None)
        if (tab.get('action', {}).get('context_model')
                and (not tab.get('context_form')
                    or tab.get('client_version') != CLIENT_VERSION)):
            self._context_form(tab)
        Model = self.pool.get(tab['model'])
        ModelAccess = self.pool.get('ir.model.access')
        tab['history'] = bool(getattr(Model, '_history', False))
        tab['access'] = ModelAccess.get_access(
            [tab['model']])[tab['model']]
        if tab.get('document_tree'):
            tab['access'] = dict(tab['access'], write=False, create=False, delete=False)
        context = self.context(decode_value(tab.get('context', {})))
        tab['search_context'] = encode_value(context)
        if not tab.get('active_only', True):
            context['active_test'] = False
        screen_width = self.interface.data.get('screen_width')
        if screen_width:
            context['screen_size'] = (int(screen_width), 0)
        with Transaction().set_context(context):
            view = decode_value(tab.get('view', {})) if append else None
            read_fields = tab.get('read_fields') if append else None
            arches = tab.get('chat_arches', {})
            if not view and tab['view_type'] in arches:
                view = chat_view(
                    tab['model'], tab['view_type'], arches[tab['view_type']])
                if not view:
                    raise ValueError(_('Invalid shared tab'))
            elif not view and tab['view_type'] == 'form':
                view = self._form_view(Model, tab.get('view_id'))
            elif not view:
                view = Model.fields_view_get(
                    view_id=tab.get('view_id'),
                    view_type=tab['view_type'])
            # An action's search_value seeds the editable search once.
            # Keep it for tab matching, never as a permanent domain.
            initial = tab.pop('search_value', None)
            if initial:
                tab['initial_search_value'] = initial
                if not tab.get('search') and not tab.get('search_domain'):
                    tab['search_domain'] = initial
                    tab['search'] = self.search_domain_text(
                        tab, view, decode_value(initial))
                    if not tab.get('search_draft'):
                        tab['search_draft'] = tab['search']
            if not append:
                tab['view'] = encode_value(view)
                tab['client_version'] = CLIENT_VERSION
                tab['view_loaded_at'] = time_ns() // 1_000_000
            if not append and not tab.get('toolbar_loaded'):
                tab['toolbar'] = encode_value(Model.view_toolbar_get())
                tab['toolbar_loaded'] = True
            if not read_fields:
                fields_names = list(view.get('fields', {}).keys())
                if tab['view_type'] == 'tree':
                    read_fields = WidgetRenderer.tree_read_fields(view, Model)
                else:
                    read_fields = [
                        name for name in fields_names
                        if name in Model._fields and name != 'id'
                        ]
            root = ElementTree.fromstring(view.get('arch') or '<form/>')
            if root.get('on_write') and tab['view_type'] not in arches:
                callbacks = tab.setdefault('on_write', [])
                if root.get('on_write') not in callbacks:
                    callbacks.append(root.get('on_write'))
            if (issubclass(Model, ModelSQL) and not Model._is_table_query()
                    and '_timestamp' not in read_fields):
                read_fields.append('_timestamp')
            if root.tag == 'tree' and root.get('tree_state') == '1' and not append:
                domain_key = json.dumps(decode_value(tab['domain']), cls=JSONEncoder)
                if tab.get('tree_state') != domain_key:
                    tab['tree_state'] = domain_key
                    with without_check_access():
                        expanded, selected = self.pool.get('ir.ui.view_tree_state').get(
                            tab['model'], domain_key, view.get('field_childs'))
                    tab['expanded'] = [str(path[-1]) for path in json.loads(expanded) if path]
                    if not tab.get('selected'):
                        tab['selected'] = [str(path[-1]) for path in json.loads(selected) if path]
            elif root.tag == 'tree' and root.get('tree_state') != '1':
                tab.pop('tree_state', None)
            for node in root.iter('field'):
                definition = view.get('fields', {}).get(
                    node.attrib.get('name'), {})
                for dependent in (
                        node.attrib.get('help_field'),
                        node.attrib.get('filename'),
                        definition.get('filename'),
                        node.attrib.get('symbol'),
                        definition.get('symbol')):
                    if (dependent in Model._fields
                            and dependent not in read_fields):
                        read_fields.append(dependent)
            if 'rec_name' not in read_fields:
                read_fields.append('rec_name')
            for name in list(read_fields):
                field = Model._fields.get(name)
                related_name = name + '.rec_name'
                if (field and field._type in {'many2one', 'one2one'}
                        and related_name not in read_fields):
                    read_fields.append(related_name)
                if (field and field._type == 'one2many'
                        and tab['view_type'] in {'form', 'list-form'}
                        and not field.readonly and name + '._timestamp' not in read_fields
                        and issubclass(field.get_target(), ModelSQL)
                        and not field.get_target()._is_table_query()
                        and ModelAccess.check_relation(tab['model'], name)):
                    read_fields.append(name + '._timestamp')
            tab['read_fields'] = read_fields

            domain = self._update_window_counts(
                tab, Model, view,
                refresh_count=refresh_count and not append)

            scope = tab.get('selection_scope')
            # Workspace storage already encodes typed search values. Compare
            # the restored domains, including equivalent tuple and list clauses.
            if scope and decode_value(scope['domain']) != decode_value(domain):
                tab.update(selected=[], current_record=None)
            if scope and (tab['view_type'] != 'tree' or not tab.get('selected')):
                tab.pop('selection_scope')
                scope = None
            loading_children = append and ids is not None
            search_offset = int(tab.get('offset') or 0)
            record_limit = int(tab.get('limit') or 1000)
            if tab.get('view_type') == 'tree':
                if append:
                    search_offset = int(
                        tab.get('tree_next_offset') or search_offset)
                    tree_end_offset = min(
                        int(tab.get('tree_end_offset') or 0),
                        int(tab.get('count') or 0))
                else:
                    tree_end_offset = min(
                        search_offset + record_limit,
                        int(tab.get('count') or 0))
                tab['tree_end_offset'] = tree_end_offset
                # Bound the initial DOM and the number of function field
                # reads on wide lists. Subsequent scrolls still fetch 100.
                chunk = TREE_RECORD_CHUNK_SIZE
                if not append:
                    if (not view.get('field_childs')
                            and not root.get('editable')
                            and not root.get('sequence')):
                        columns = sum(
                            node.tag in {'field', 'button'}
                            and node.get('tree_invisible') != '1'
                            for node in root)
                        chunk = min(chunk, max(
                            32, TREE_INITIAL_CELLS // max(1, columns)))
                    tab['tree_initial_limit'] = chunk
                    chunk = max(chunk, reveal_position)
                record_limit = min(
                    chunk,
                    max(0, tree_end_offset - search_offset))
            form_order = None
            pending_selection = set(tab.get('selected', [])) if append else set()
            if (not append and ids is None and tab['view_type'] == 'tree'
                    and record_limit < tree_end_offset - search_offset
                    and (len(tab.get('selected', [])) > record_limit
                        or any(key not in tab['records']
                            for key in tab.get('selected', [])))):
                # Revalidate a selection spanning several chunks on reload,
                # reordering or a domain change, without reading extra fields.
                group = Model.search(domain, offset=search_offset,
                    limit=tree_end_offset - search_offset,
                    order=decode_value(tab.get('order')))
                pending_selection = {str(int(r)) for r in group[record_limit:]}
                ids = group[:record_limit]
            elif ids is None and tab['view_type'] == 'form':
                # Form-first actions need the IDs for navigation, not a
                # page of fully computed records and their relations.
                group = Model.search(
                    domain, offset=search_offset, limit=record_limit,
                    order=decode_value(tab.get('order')))
                form_order = [str(int(record)) for record in group]
                current = tab.get('current_record')
                ids = ([int(current)] if current in form_order else group[:1])
            elif ids is None:
                ids = (
                    Model.search(
                        domain,
                        offset=search_offset,
                        limit=record_limit,
                        order=decode_value(tab.get('order')))
                    if record_limit else [])
            else:
                ids = [int(id_) for id_ in ids if id_]
                order = decode_value(tab.get('order'))
                if len(ids) > 1 and order:
                    ids = Model.search([
                            ('id', 'in', ids),
                            ], order=order)
            ids = [int(id_) for id_ in ids if id_]
            if tab.get('view_type') == 'tree' and not loading_children:
                tab['tree_next_offset'] = (
                    search_offset + len(ids)
                    if ids else int(tab.get('count') or 0))
            pending = []
            if (tab['view_type'] == 'form' and len(ids) == 1
                    and not tab.get('pages') and not tab.get('exclude_fields')
                    and not tab.get('relation_modal')):
                deferred = self._deferred_fields(Model, root, view, tab)
                pending = [name for name in read_fields
                    if name.split('.')[0] in deferred
                    and Model._fields[name.split('.')[0]]._type != 'binary']
                if pending:
                    read_fields = [n for n in read_fields if n not in pending]
            batches = [ids] if ids else []
            if tab['view_type'] == 'tree':
                deferred = self._deferred_fields(Model, root, view, tab)
                if deferred:
                    read_fields = [n for n in read_fields
                        if n.split('.')[0] not in deferred]
                    if len(ids) > 1 and any(
                            isinstance(Model._fields.get(n), fields.Function)
                            for n in read_fields if n != 'rec_name'):
                        batches = self._tree_read_batches(Model, ids, deferred)
            binary_context = {
                '%s.%s' % (Model.__name__, name): 'size'
                for name in read_fields
                if name in Model._fields
                and Model._fields[name]._type == 'binary'
                }
            with Transaction().set_context(binary_context):
                values = []
                for batch in batches:
                    values.extend(Model.read(batch, read_fields))
                if values:
                    by_id = {
                        row['id']: row for row in values}
                    values = [
                        by_id[record_id]
                        for record_id in ids if record_id in by_id
                        ]
                child_field = view.get('field_childs')
                if child_field in read_fields and tab.get('expanded'):
                    # Pagination limits roots. Only read the open branches,
                    # one level per query, even when restoring a deep tree.
                    expanded = set(tab['expanded'])
                    known = {row['id'] for row in values}
                    if append:
                        known.update(r['id'] for r in tab['records'].values())
                    level = values
                    while level:
                        children = list(dict.fromkeys(
                            child for row in level if str(row['id']) in expanded
                            for child in row.get(child_field, [])
                            if child not in known))
                        if not children:
                            break
                        known.update(children)
                        level = Model.read(children, read_fields)
                        values.extend(level)

            if binary_context:
                restore_empty_binaries(Model, values, read_fields)
        old_records = tab.get('records', {})
        records = dict(old_records) if append else {}
        order = (list(tab.get('record_order', [])) if append
            else form_order or [])
        ordered = set(order)
        for row in values:
            key = str(row['id'])
            old = old_records.get(key)
            if old and old.get('dirty'):
                records[key] = old
            else:
                # Edits replace values after decoding. The untouched nested
                # field values can be shared until the workspace is stored.
                encoded = encode_value(row)
                records[key] = {
                    'key': key,
                    'id': row['id'],
                    'values': encoded,
                    'baseline': encoded.copy(),
                    'dirty': [],
                    'new': False,
                    'deleted': False,
                    }
                if old and old.get('x2many') and tab['view_type'] == 'form':
                    # Keep navigation for this parent, never discarded edits
                    # or cached rows. The renderer checks keys against fresh rows.
                    records[key]['x2many'] = {
                        name: {k: state[k] for k in (
                                'view', 'current', 'selected', 'expanded', 'tree_state')
                            if k in state}
                        for name, state in old['x2many'].items()}
                if pending:
                    records[key]['deferred_fields'] = pending
            if key not in ordered:
                order.append(key)
                ordered.add(key)

        if not append:
            for key, record in old_records.items():
                if record.get('new') and key not in records:
                    records[key] = record
                    order.insert(0, key)
        tab['records'] = records
        tab['record_order'] = order
        if scope and not append:
            # Only the current page needs to be looked up again. The IDs
            # selected on the other pages remain the original snapshot.
            tab['selection_scope'] = dict(scope, page=order + sorted(pending_selection))
            if tab.get('current_record') not in records:
                selected = set(tab['selected'])
                tab['current_record'] = next((k for k in order if k in selected), None)
        else:
            tab['selected'] = [
                key for key in tab.get('selected', [])
                if key in records or key in pending_selection]
        if tab.get('current_record') not in records:
            tab['current_record'] = (
                order[0]
                if tab.get('view_type') != 'tree' and order else None)
        tab['dirty'] = any(record.get('dirty') for record in records.values())
        return tab

    def load_tree_records(self, tab_id):
        """Load the next visible chunk of a window tree."""
        tab = self._tab(tab_id, kind='window')
        if tab.get('view_type') != 'tree':
            raise ValueError(_('This tab is not a tree view'))
        # append=True preserves the existing prefix, including draft rows.
        previous_count = len(tab.get('record_order', []))
        if int(tab.get('tree_next_offset') or 0) < int(
                tab.get('tree_end_offset') or 0):
            self.load_tab(tab, append=True)
        loaded_keys = tab.get('record_order', [])[previous_count:]
        # The browser only needs the new rows, but selection, navigation
        # and a later reload need the order of every row already displayed.
        if loaded_keys:
            self.save()
        return tab, loaded_keys

    def count_records(self, tab_id):
        """Compute the unrestricted count for the current window domain."""
        tab = self._tab(tab_id, kind='window')
        Model = self.pool.get(tab['model'])
        context = self.context(decode_value(tab.get('context', {})))
        if not tab.get('active_only', True):
            context['active_test'] = False
        with Transaction().set_context(context):
            view = decode_value(tab.get('view', {}))
            self._update_window_counts(
                tab, Model, view, exact=True)
        self.save()
        return tab

    def revisions(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        Model = self.pool.get(tab['model'])
        if not getattr(Model, '_history', False):
            raise ValueError(_('This model does not keep revisions'))
        ids = self.selected_ids(tab)
        if not ids:
            raise ValueError(_('Select a saved record first'))
        tab['revisions'] = encode_value(Model.history_revisions(ids))
        tab['revision_open'] = True
        self.save()
        return tab

    def close_revisions(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        tab['revision_open'] = False
        self.save()
        return tab

    def set_revision(self, tab_id, index=None):
        tab = self._tab(tab_id, kind='window')
        context = decode_value(tab.get('context', {}))
        if index is None:
            context.pop('_datetime', None)
        else:
            revisions = decode_value(tab.get('revisions', []))
            index = int(index)
            if index < 0 or index >= len(revisions):
                raise ValueError(_('Unknown revision'))
            context['_datetime'] = revisions[index][0] + timedelta(
                milliseconds=1)
        tab['context'] = encode_value(context)
        tab.pop('toolbar_loaded', None)
        tab['revision_open'] = False
        self.load_tab(tab)
        self.save()
        return tab

    def revalidate_tab(self, tab):
        """Rebuild a pre-restart view on first display, keeping local edits."""
        if (tab.get('client_version') == CLIENT_VERSION
                and tab.get('view_loaded_at', 0) >= state.SERVER_STARTED):
            return False
        if tab.get('kind') == 'board':
            self._load_board(tab)
            return True
        if tab.get('kind') == 'dashboard':
            self._load_dashboard(tab)
            return True
        if (tab.get('kind') != 'window' or tab.get('relation_modal')
                or tab.get('resource_relation')):
            return False

        fresh = dict(tab)
        fresh.pop('toolbar_loaded', None)
        fresh.pop('client_version', None)
        records = tab.get('records', {})
        current = tab.get('current_record')
        # Read the new view's fields separately from any draft. Keep the
        # original baseline for optimistic locking, including its timestamp.
        fresh['records'] = {}
        if tab['view_type'] == 'form':
            record = records.get(current, {})
            ids = [record['id']] if record.get('id') else []
            self.load_tab(fresh, ids=ids, refresh_count=False)
            fresh['record_order'] = list(tab['record_order'])
        else:
            loaded = ((tab.get('tree_next_offset') or 0)
                - (tab.get('offset') or 0))
            self.load_tab(fresh, reveal_position=loaded,
                refresh_count=not tab.get('count_exact'))
        for key, old in records.items():
            row = fresh['records'].get(key)
            if old.get('new') or old.get('dirty'):
                if row:
                    for part in ('values', 'baseline'):
                        old[part] = {**row[part], **old[part]}
                fresh['records'][key] = old
                if key not in fresh['record_order']:
                    fresh['record_order'].insert(0, key)
            elif row and old.get('x2many'):
                row['x2many'] = old['x2many']
        if current in fresh['records']:
            fresh['current_record'] = current
        selected = set(fresh.get('selected', []))
        fresh['selected'] = [key for key in tab.get('selected', [])
            if key in fresh['records'] or key in selected]
        fresh['dirty'] = tab.get('dirty', False)
        tab.update(fresh)
        return True

    def refresh_visible(self, tab, deferred=False):
        """Revalidate a clean screen without losing drafts or paging."""
        if (tab.get('kind') != 'window' or tab.get('dirty')
                or tab.get('relation_modal') or tab.get('resource_relation')
                or tab.get('view_type') not in {'form', 'tree'}
                or tab.get('search_draft') != tab.get('search')
                or any(record.get('new') or record.get('dirty')
                    for record in tab.get('records', {}).values())):
            return False
        fresh = dict(tab)
        fresh.pop('toolbar_loaded', None)
        if tab['view_type'] == 'form':
            key = tab.get('current_record')
            if not key:
                return False
            self._load_form_record(fresh, key)
            old = tab['records'][key]
            row = fresh['records'].get(key)
            if (row and old.get('draft_identity')
                    and row['values'] == old['values']):
                row['draft_identity'] = old['draft_identity']
        else:
            if (tab.get('tree_next_offset', 0) - tab.get('offset', 0)
                    > tab.get('tree_initial_limit', TREE_RECORD_CHUNK_SIZE)):
                # Never collapse a lazy-loaded tree in the background.
                return False
            self.load_tab(fresh)
        # Tryton caches view definitions as mapping proxies with tuples.
        # The workspace JSON representation uses dictionaries and lists.
        keys = ('view', 'toolbar', 'access', 'records', 'record_order',
            'count', 'domain_counts', 'client_version', 'context_domain')
        if all(decode_value(fresh.get(key)) == tab.get(key)
                for key in keys):
            return deferred
        tab.update(fresh)
        self.save()
        return True

    def reload_tab(self, tab_id):
        tab = self._tab(tab_id)
        discarding = tab.get('dirty')
        if tab.get('kind') == 'board':
            self._load_board(tab)
        elif tab.get('kind') == 'dashboard':
            self._load_dashboard(tab)
        elif tab.get('kind') == 'window':
            key = tab.get('current_record')
            if (tab.get('view_type') == 'form' and key
                    and not tab['records'][key].get('new')):
                self._load_form_record(tab, key, refresh_count=True)
            else:
                self.load_tab(tab)
        else:
            raise ValueError(_('This tab can not be reloaded'))
        if discarding and not tab.get('dirty'):
            tab.pop('unlocked', None)
        self.save()
        return tab

    def search(self, tab_id, text):
        tab = self._tab(tab_id, kind='window')
        tab['search_bookmark'] = None
        tab['search'] = text or ''
        tab['search_draft'] = tab['search']
        tab['search_filters'] = {}
        view = decode_value(tab.get('view', {}))
        tab['search_domain'] = encode_value(
            self._search_domain(tab, view))
        tab['offset'] = 0
        self.load_tab(tab)
        self.save()
        return tab

    def update_search_draft(self, tab_id, text):
        tab = self._tab(tab_id, kind='window')
        if tab.get('search_draft') != (text or ''):
            tab['search_draft'] = text or ''
            self.save()
        return tab

    def advanced_search(self, tab_id, filters):
        tab = self._tab(tab_id, kind='window')
        tab['search_bookmark'] = None
        self.apply_filters(tab, decode_value(tab.get('view', {})), filters)
        tab['offset'] = 0
        self.load_tab(tab)
        self.save()
        return tab

    def apply_filters(self, tab, view, filters):
        definitions = search_field_definitions(view)
        domain = []
        search_filters = {}
        labels = []
        for name, values in filters.items():
            if name not in definitions:
                continue
            definition = definitions[name]
            title = definition.get('string') or name
            cleaned = {
                mode: str(value).strip()
                for mode, value in values.items()
                if str(value).strip()
                }
            if not cleaned:
                continue
            if definition.get('type') == 'timedelta' and cleaned.get('value'):
                context = decode_value(tab.get('search_context', {}))
                value = parse_timedelta(cleaned['value'], definition, context)
                domain.append((name, '=', value))
                labels.append('%s: %s' % (quote(title),
                        format_value(definition, value, context)))
                search_filters[name] = cleaned
                continue
            if definition.get('type') in {'date', 'datetime', 'timestamp', 'time'}:
                context = decode_value(tab.get('search_context', {}))
                bounds = {}
                for bound, operator in [('from', '>='), ('to', '<=')]:
                    if bound not in cleaned:
                        continue
                    value = convert_value(definition, cleaned[bound], context)
                    if value is None:
                        raise ValueError(_('Invalid date or time'))
                    domain.append((name, operator, value))
                    labels.append('%s: %s%s' % (
                        quote(title), operator,
                        format_value(definition, value, context)))
                    if isinstance(value, datetime):
                        value = to_local_datetime(value, context)
                    bounds[bound] = value.isoformat()
                search_filters[name] = bounds
                continue
            search_filters[name] = cleaned
            if cleaned.get('value'):
                raw_value = cleaned['value']
                if definition.get('type') == 'reference':
                    query = '%s: %s' % (quote(title), quote(raw_value))
                    domain.extend(search_domain_parser(tab, view).parse(query))
                    labels.append(query)
                elif definition.get('type') in {'selection', 'multiselection'}:
                    definition['selection'] = search_selection(
                        self.pool.get(tab['model']), definition)
                    value = next((key for key, _label in valid_selection(definition)
                            if str(key) == raw_value), raw_value)
                    if definition['type'] == 'multiselection':
                        domain.append((name, 'in', [value]))
                    else:
                        domain.append((name, '=', value))
                    labels.append('%s: %s' % (quote(title),
                            format_value(definition, value, {})))
                else:
                    domain.extend(self._search_leaf(
                            name, definition, raw_value))
                    labels.append('%s: %s' % (title, raw_value))
            if cleaned.get('from'):
                raw_value = cleaned['from']
                domain.extend(self._search_leaf(
                        name, definition, raw_value, '>='))
                labels.append('%s: >=%s' % (title, raw_value))
            if cleaned.get('to'):
                raw_value = cleaned['to']
                domain.extend(self._search_leaf(
                        name, definition, raw_value, '<='))
                labels.append('%s: <=%s' % (title, raw_value))
        tab['search'] = ' '.join(labels)
        tab['search_draft'] = tab['search']
        tab['search_domain'] = encode_value(domain)
        tab['search_filters'] = encode_value(search_filters)
        return domain

    def search_bookmarks(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        ViewSearch = self.pool.get('ir.ui.view_search')
        with without_check_access():
            return ViewSearch.get().get(tab['model'], [])

    def current_search_bookmark(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        current = decode_value(tab.get('search_domain', []))
        for bookmark in self.search_bookmarks(tab_id):
            if (PYSONEncoder().encode(bookmark[2])
                    == PYSONEncoder().encode(current)):
                return bookmark
        return None

    def add_search_bookmark(self, tab_id, name):
        tab = self._tab(tab_id, kind='window')
        domain = decode_value(tab.get('search_domain', []))
        if not name or not domain:
            raise ValueError(_('A bookmark name and search are required'))
        ViewSearch = self.pool.get('ir.ui.view_search')
        with without_check_access():
            bookmark_id = ViewSearch.set(
                name.strip(), tab['model'], PYSONEncoder().encode(domain))
        tab['search_bookmark'] = bookmark_id
        self.save()
        return tab

    def remove_search_bookmark(self, tab_id, bookmark_id):
        tab = self._tab(tab_id, kind='window')
        bookmarks = self.search_bookmarks(tab_id)
        if not any(
                int(bookmark[0]) == int(bookmark_id)
                and bookmark[3]
                for bookmark in bookmarks):
            raise ValueError(_('This search bookmark can not be removed'))
        ViewSearch = self.pool.get('ir.ui.view_search')
        with without_check_access():
            ViewSearch.unset(int(bookmark_id))
        if int(tab.get('search_bookmark') or 0) == int(bookmark_id):
            tab['search_bookmark'] = None
        self.save()
        return tab

    def apply_search_bookmark(self, tab_id, bookmark_id):
        tab = self._tab(tab_id, kind='window')
        bookmark = next((
                bookmark for bookmark in self.search_bookmarks(tab_id)
                if int(bookmark[0]) == int(bookmark_id)), None)
        if not bookmark:
            raise ValueError(_('Unknown search bookmark'))
        domain = bookmark[2]
        view = decode_value(tab.get('view', {}))
        tab['search'] = self.search_domain_text(tab, view, domain)
        tab['search_draft'] = tab['search']
        tab['search_domain'] = encode_value(domain)
        tab['search_filters'] = {}
        tab['search_bookmark'] = int(bookmark_id)
        tab['offset'] = 0
        self.load_tab(tab)
        self.save()
        return tab

    @staticmethod
    def search_domain_text(tab, view, domain):
        return search_domain_parser(tab, view).string(domain)

    def toggle_active(self, tab_id, query=None):
        tab = self._tab(tab_id, kind='window')
        if 'active' not in self.pool.get(tab['model'])._fields:
            return tab
        tab['active_only'] = not tab.get('active_only', True)
        if query is not None and query != tab.get('search', ''):
            return self.search(tab_id, query)
        tab['offset'] = 0
        self.load_tab(tab)
        self.save()
        return tab

    def select_neighbor(self, tab_id, direction):
        tab = self._tab(tab_id, kind='window')
        order = tab.get('record_order', [])
        if not order:
            return tab
        current = tab.get('current_record')
        index = order.index(current) if current in order else 0
        offset = int(tab.get('offset') or 0)
        search_offset = None
        insert = False
        if direction == 'previous':
            if index:
                index -= 1
            elif tab.get('view_type') == 'form' and offset:
                search_offset = offset - 1
                insert = True
        elif direction == 'next':
            if index < len(order) - 1:
                index += 1
            elif (tab.get('view_type') == 'form'
                    and offset + len(order) < tab.get('tree_end_offset', 0)):
                search_offset = offset + len(order)
                insert = False
        else:
            raise ValueError(_('Unknown record direction'))
        if search_offset is not None:
            Model = self.pool.get(tab['model'])
            context = self.context(decode_value(tab.get('context', {})))
            if not tab.get('active_only', True):
                context['active_test'] = False
            screen_width = self.interface.data.get('screen_width')
            if screen_width:
                context['screen_size'] = (int(screen_width), 0)
            with Transaction().set_context(context):
                view = decode_value(tab.get('view', {}))
                domain = self._update_window_counts(
                    tab, Model, view, refresh_count=False)
                ids = Model.search(
                    domain, offset=search_offset, limit=1,
                    order=decode_value(tab.get('order')))
            if ids:
                key = str(int(ids[0]))
                if insert:
                    order.insert(0, key)
                    tab['offset'] = search_offset
                    index = 0
                else:
                    order.append(key)
                    index = len(order) - 1
        return self.show_form_record(tab, order[index])

    def show_form_record(self, tab, key):
        if key not in tab.get('records', {}):
            if tab.get('relation_draft') and not key.isdigit():
                self.new_record(tab['id'], draft_key=key)
            else:
                self._load_form_record(tab, key)
        tab['current_record'] = key
        tab['selected'] = [key]
        if tab.get('relation_navigation'):
            Model = self.pool.get(tab['model'])
            record_id = tab['records'][key]['id']
            tab['res_id'] = record_id
            tab['title'] = (Model(record_id).rec_name if record_id
                else tab['action']['name'])
        self.save()
        return tab

    def page(self, tab_id, direction):
        tab = self._tab(tab_id, kind='window')
        limit = int(tab.get('limit') or 1000)
        offset = int(tab.get('offset') or 0)
        if direction == 'next':
            if tab.get('count_limited'):
                offset += limit
            else:
                offset = min(
                    offset + limit,
                    max(0, int(tab.get('count') or 0) - 1))
        elif direction == 'first':
            offset = 0
        elif direction == 'last':
            if not tab.get('count_exact'):
                self.count_records(tab_id)
            offset = max(0, tab['count'] - 1) // limit * limit
        elif direction == 'previous':
            offset = max(0, offset - limit)
        else:
            raise ValueError(_('Unknown page direction'))
        tab['offset'] = offset
        self.load_tab(
            tab, refresh_count=not tab.get('count_exact', False))
        self.save()
        return tab

    def sort(self, tab_id, field_name):
        tab = self._tab(tab_id, kind='window')
        Model = self.pool.get(tab['model'])
        view = decode_value(tab.get('view', {}))
        self.update_tree_order(Model, view, tab, field_name)
        tab['offset'] = 0
        self.load_tab(tab)
        self.save()
        return tab

    @staticmethod
    def update_tree_order(Model, view, state, field_name):
        root = ElementTree.fromstring(view.get('arch') or '<form/>')
        definition = view.get('fields', {}).get(field_name)
        if (field_name not in Model._fields
                or definition is None
                or definition.get('sortable') is False
                or not Model._fields[field_name].sortable(Model)
                or root.tag != 'tree'
                or root.attrib.get('sequence')
                or view.get('field_childs')):
            raise ValueError(_('Unknown sort field'))
        if 'default_order' not in state:
            state['default_order'] = state.get('order')
        default_order = decode_value(state.get('default_order'))
        order = decode_value(state.get('order')) or []
        current_direction = None
        if (len(order) == 1
                and isinstance(order[0], (list, tuple))
                and len(order[0]) >= 2
                and order[0][0] == field_name):
            current_direction = str(
                order[0][1]).strip().split(' ', 1)[0].upper()
        if current_direction == 'ASC':
            order = [(field_name, 'DESC')]
        elif current_direction == 'DESC':
            order = default_order
        else:
            order = [(field_name, 'ASC')]
        state['order'] = encode_value(order)
        return order

    def set_column_visibility(self, view, key, visible):
        root = ElementTree.fromstring(view['arch'])
        name = key.split(':', 1)[0]
        columns = [column for node, column, _ in tree_column_keys(root)
            if node.get('name') == name and node.get('optional')]
        if key not in columns:
            raise ValueError(_('Unknown optional column'))
        if view.get('view_id'):
            Optional = self.pool.get('ir.ui.view_tree_optional')
            # Only optional occurrences consume a flag. Keep earlier choices
            # when changing a later occurrence in a cached view.
            hidden = Optional.get_optional(view['view_id'])[name]
            index = columns.index(key)
            if len(hidden) <= index:
                hidden.extend([None] * (index + 1 - len(hidden)))
            hidden[index] = not visible
            Optional.set_optional(view['view_id'], {name: hidden})
        preferences = self.interface.component('column_visibility')
        preferences.setdefault(str(view.get('view_id') or view['model']), {})[
            key] = bool(visible)

    def toggle_column(self, tab_id, key, visible):
        tab = self._tab(tab_id, kind='window')
        view = decode_value(tab.get('view', {}))
        field_name = key.split(':', 1)[0]
        if field_name not in view.get('fields', {}):
            raise ValueError(_('Unknown optional column'))
        # Restore an optional relation for all loaded chunks without
        # discarding the selection, unsaved values or scroll position.
        if (visible and tab.get('view_type') == 'tree'
                and view['fields'][field_name].get('type') == 'one2many'
                and field_name in tab.get('read_fields', [])):
            missing = {record['id']: record
                for record in tab['records'].values()
                if record.get('id') and field_name not in record['values']}
            if missing:
                Model = self.pool.get(tab['model'])
                context = self.context(decode_value(tab.get('context', {})))
                if not tab.get('active_only', True):
                    context['active_test'] = False
                width = self.interface.data.get('screen_width')
                if width:
                    context['screen_size'] = (int(width), 0)
                with Transaction().set_context(context):
                    for row in Model.read(list(missing), [field_name]):
                        record = missing[row['id']]
                        value = encode_value(row[field_name])
                        record['values'][field_name] = value
                        record['baseline'][field_name] = value
        self.set_column_visibility(view, key, visible)
        self.save()
        return tab

    def save_tree_state(self, tab):
        if not tab.get('tree_state'):
            return
        child = tab['view'].get('field_childs')
        parents = {}
        if child:
            for key, row in tab['records'].items():
                for item in decode_value(row['values'].get(child)) or []:
                    parents[str(item)] = key

        def paths(keys):
            result = []
            for key in keys:
                path = []
                while key and key.isdigit() and int(key) not in path:
                    path.append(int(key))
                    key = parents.get(key)
                if path:
                    result.append(path[::-1])
            return json.dumps(result)

        # Both Tryton RPCs handle the user restriction themselves.
        with without_check_access():
            self.pool.get('ir.ui.view_tree_state').set(
                tab['model'], tab['tree_state'], child,
                paths(tab.get('expanded', [])), paths(tab.get('selected', [])))

    @staticmethod
    def collapse_tree_branch(expanded, record_key, records, child_field):
        collapsed = set()
        pending = [record_key]
        while pending:
            key = pending.pop()
            if key in collapsed:
                continue
            collapsed.add(key)
            if key in records:
                children = records[key]['values'].get(child_field)
                pending.extend(str(child) for child in decode_value(children) or [])
        expanded[:] = [key for key in expanded if key not in collapsed]

    def toggle_tree_node(self, tab_id, record_key):
        tab = self._tab(tab_id, kind='window')
        if record_key not in tab.get('records', {}):
            raise ValueError(_('Unknown tree node'))
        expanded = tab.setdefault('expanded', [])
        child_field = tab['view'].get('field_childs')
        if record_key in expanded:
            self.collapse_tree_branch(expanded, record_key, tab['records'], child_field)
        else:
            expanded.append(record_key)
            values = decode_value(tab['records'][record_key]['values'])
            missing = [child for child in values.get(child_field, [])
                if str(child) not in tab['records']]
            if missing:
                self.load_tab(tab, ids=missing, append=True, refresh_count=False)
        self.save()
        return tab

    @staticmethod
    def insert_at_top(order, *, embedded=False):
        # Sao Screen.new_position uses the order of the secondary id key.
        for name, direction in decode_value(order) or []:
            if name == 'id' and direction:
                if direction.startswith('DESC'):
                    return True
                if direction.startswith('ASC'):
                    return False
        return not embedded

    @staticmethod
    def sequence_changes(rows, top=False):
        """Sao Group.set_sequence preserves ordered values, including ties
        already sorted by the secondary id order. Draft ids sort after old ids.
        """
        next_id = max((id_ or 0 for id_, _ in rows), default=0) + 1
        previous = previous_id = None
        for index, (id_, value) in enumerate(rows):
            if value is None or value == previous:
                update = (value is None and bool(previous))
                if index and not update:
                    update = (top if id_ is None else
                        id_ > previous_id if top else id_ < previous_id)
            else:
                update = value <= (previous or 0)
            if update:
                value = (previous or 0) + 1
                yield index, value
            previous = value
            previous_id = id_ if id_ is not None else next_id
            if id_ is None:
                next_id += 1

    def set_relation_sequence(self, Relation, items, sequence, top):
        # Read only the ordering column and overlay unsaved values, even
        # when the relation contains more rows than the displayed chunk.
        ids = [item.get('id') if isinstance(item, dict) else item for item in items]
        saved = {row['id']: row[sequence] for row in Relation.read(
                [id_ for id_ in ids if id_], [sequence])}
        positions = []
        for item, id_ in zip(items, ids):
            draft = item.get('values', item) if isinstance(item, dict) else {}
            positions.append((id_, draft.get(sequence, saved.get(id_))))
        for index, value in self.sequence_changes(positions, top):
            item = items[index]
            if not isinstance(item, dict):
                item = items[index] = {'id': item}
            draft = item.setdefault('values', {}) if item.get('id') else item
            draft[sequence] = value

    def move_tree_record(
            self, tab_id, record_key, target_key, position):
        tab = self._tab(tab_id, kind='window')
        order = tab.get('record_order', [])
        if record_key not in order or target_key not in order:
            raise ValueError(_('Unknown tree record'))
        if position not in {'before', 'after', 'inside'}:
            raise ValueError(_('Unknown tree drop position'))
        if record_key == target_key:
            return tab
        view = decode_value(tab.get('view', {}))
        root = ElementTree.fromstring(view.get('arch') or '<tree/>')
        sequence = root.attrib.get('sequence')
        Model = self.pool.get(tab['model'])
        if not sequence or sequence not in Model._fields:
            raise ValueError(_('This tree can not be reordered'))
        if (
                not self.interface.window_access(tab).get('write', True)
                or decode_value(tab.get('context', {})).get('_datetime')):
            raise ValueError(_('This tree is read-only'))

        child_field = view.get('field_childs')
        children = {}
        parent_by_child = {}
        roots = list(order)
        if child_field:
            for key in order:
                child_keys = [
                    str(record_id)
                    for record_id in decode_value(
                        tab['records'][key].get('values', {})).get(
                            child_field, [])
                    if str(record_id) in tab['records']
                    ]
                children[key] = child_keys
                parent_by_child.update({
                        child_key: key for child_key in child_keys})
            roots = [
                key for key in order if key not in parent_by_child]

        source_parent = parent_by_child.get(record_key)
        source_siblings = (
            children[source_parent] if source_parent else roots)
        target_parent = parent_by_child.get(target_key)
        if position == 'inside':
            if not child_field:
                raise ValueError(
                    _('A flat tree can not contain child records'))
            destination_parent = target_key
            destination_siblings = children[target_key]
            destination_index = len(destination_siblings)
        else:
            destination_parent = target_parent
            destination_siblings = (
                children[target_parent] if target_parent else roots)
            destination_index = destination_siblings.index(target_key)
            if position == 'after':
                destination_index += 1

        ancestor = destination_parent
        while ancestor:
            if ancestor == record_key:
                raise ValueError(
                    _('A tree record can not contain itself'))
            ancestor = parent_by_child.get(ancestor)

        source_index = source_siblings.index(record_key)
        source_siblings.pop(source_index)
        if (
                source_siblings is destination_siblings
                and source_index < destination_index):
            destination_index -= 1
        destination_siblings.insert(destination_index, record_key)

        if child_field:
            for parent_key in {source_parent, destination_parent} - {None}:
                values = decode_value(
                    tab['records'][parent_key].get('values', {}))
                values[child_field] = [
                    tab['records'][key].get('id') or key
                    for key in children[parent_key]]
                tab['records'][parent_key]['values'] = encode_value(values)
            if source_parent != destination_parent:
                relation_field = getattr(
                    Model._fields.get(child_field), 'field', None)
                if relation_field and relation_field in Model._fields:
                    record = tab['records'][record_key]
                    values = decode_value(record.get('values', {}))
                    values[relation_field] = (
                        tab['records'][destination_parent].get('id')
                        if destination_parent else None)
                    record['values'] = encode_value(values)
                    record['dirty'] = sorted(
                        set(record.get('dirty', [])) | {relation_field})

            reordered = []
            visited = set()

            def append_record(key):
                if key in visited:
                    return
                visited.add(key)
                reordered.append(key)
                for child_key in children.get(key, []):
                    append_record(child_key)

            for key in roots:
                append_record(key)
            for key in order:
                append_record(key)
            order[:] = reordered
        else:
            order[:] = roots

        sequence_groups = [source_siblings]
        if destination_siblings is not source_siblings:
            sequence_groups.append(destination_siblings)
        top = self.insert_at_top(tab.get('order'))
        for siblings in sequence_groups:
            rows = [tab['records'][key] for key in siblings]
            positions = [(row.get('id'), row['values'].get(sequence)) for row in rows]
            for index, value in self.sequence_changes(positions, top):
                record = rows[index]
                record['values'] = dict(record['values'], **{sequence: value})
                record['dirty'] = sorted(set(record.get('dirty', [])) | {sequence})
        tab['dirty'] = True
        tab['current_record'] = record_key
        tab['selected'] = [record_key]
        self.save()
        return tab

    def navigate_calendar(self, tab_id, direction):
        tab = self._tab(tab_id, kind='window')
        root = ElementTree.fromstring(decode_value(tab['view'])['arch'])
        if root.tag != 'calendar':
            raise ValueError(_('Unknown calendar direction'))
        calendar_navigate(tab, root, direction)
        tab['offset'] = 0
        self.load_tab(tab)
        self.save()
        return tab

    def set_calendar_mode(self, tab_id, mode):
        tab = self._tab(tab_id, kind='window')
        if tab['view_type'] != 'calendar' or mode not in {'day', 'week', 'month'}:
            raise ValueError(_('Unknown calendar mode'))
        tab['calendar_mode'] = mode
        tab['offset'] = 0
        self.load_tab(tab)
        self.save()
        return tab

    def calendar_changes(self, tab, record, view, direction, days, minutes):
        root = ElementTree.fromstring(view['arch'])
        if (not record or root.tag != 'calendar' or root.get('editable') == '0'
                or decode_value(tab.get('context', {})).get('_datetime')):
            raise ValueError(_('This relation field is read-only'))
        start, end = root.get('dtstart'), root.get('dtend')
        renderer = WidgetRenderer(tab, record, view, root=root)
        values = renderer.values
        resize = direction == 'resize'
        if direction in ('previous', 'next'):
            days, minutes = (1 if direction == 'next' else -1), 0
        elif direction not in ('drop', 'resize'):
            raise ValueError(_('Unknown calendar direction'))
        if (not values.get(start) or (resize and (not end or start == end))
                or abs(days) > 42 or abs(minutes) > 1440
                or (minutes and not isinstance(values[start], datetime))):
            raise ValueError(_('Invalid date or time'))
        delta = timedelta(days=days, minutes=minutes)
        if not delta:
            return {}
        names = [end] if resize else [start]
        if not resize and end and end != start and values.get(end):
            # Avoid transient negative durations in on_change methods.
            names.insert(0 if delta > timedelta(0) else 1, end)
        context = self.context(decode_value(tab.get('context', {})))
        changes = {}
        for name in set(names) | {start}:
            definition = view['fields'].get(name)
            if not definition or renderer.states(definition, {})[0]:
                raise ValueError(_('This relation field is read-only'))
        try:
            for name in names:
                value = values.get(name) or values[start]
                if isinstance(value, datetime):
                    local = to_local_datetime(value, context) + delta
                    value = to_server_datetime(local, context)
                    if to_local_datetime(value, context) != local:
                        # A spring-forward gap has no corresponding instant.
                        raise ValueError(_('Invalid date or time'))
                else:
                    value += delta
                changes[name] = value
        except OverflowError as error:
            raise ValueError(_('Invalid date or time')) from error
        if end in changes and changes[end] < changes.get(start, values[start]):
            raise ValueError(_('Invalid date or time'))
        return changes

    def move_calendar_record(self, tab_id, record_key, direction, days=0, minutes=0):
        tab = self._tab(tab_id, kind='window')
        if not self.interface.window_access(tab).get('write'):
            raise ValueError(_('This relation field is read-only'))
        changes = self.calendar_changes(tab, tab['records'].get(record_key),
            decode_value(tab['view']), direction, days, minutes)
        if not changes:
            return
        context = self.context(decode_value(tab.get('context', {})))
        with Transaction().set_context(context), check_access():
            for name, value in changes.items():
                self.update_field(tab_id, record_key, name, value, persist=False,
                    server_value=True)
            self.save_record(tab_id, record_key)

    def select_record(
            self, tab_id, record_key, selected=None,
            selection=None, current=None, persist=True, keep_unloaded=False):
        tab = self._tab(tab_id, kind='window')
        if record_key not in tab['records']:
            raise KeyError(_('Unknown record %s') % record_key)
        if selection is not None:
            if any(key not in tab['records'] for key in selection):
                raise KeyError(_('Unknown record %s') % record_key)
            selection = list(dict.fromkeys(selection))
            tab['current_record'] = (
                current if current in tab['records'] else
                selection[0] if selection else None)
            if keep_unloaded:
                # Keep the original order when toggling a row on a later page.
                visible = set(selection)
                kept = [key for key in tab.get('selected', [])
                    if key not in tab['records'] or key in visible]
                previous = set(kept)
                selection = kept + [key for key in selection if key not in previous]
            else:
                tab.pop('selection_scope', None)
            tab['selected'] = selection
        else:
            tab['current_record'] = record_key
            selected_keys = tab.setdefault('selected', [])
            if selected is None:
                tab.pop('selection_scope', None)
                tab['selected'] = [record_key]
            elif selected is True and record_key not in selected_keys:
                selected_keys.append(record_key)
            elif selected is False and record_key in selected_keys:
                selected_keys.remove(record_key)
        if persist:
            self.save()
        return tab['records'][record_key]

    def select_all(self, tab_id, selected, *, all_pages=False):
        tab = self._tab(tab_id, kind='window')
        tab.pop('selection_scope', None)
        keys = list(tab.get('record_order', [])) if selected else []
        offset = tab.get('tree_next_offset', 0)
        remaining = tab.get('tree_end_offset', 0) - offset
        if (selected and tab.get('view_type') == 'tree'
                and (remaining > 0 or all_pages or tab.get('count_limited'))):
            Model = self.pool.get(tab['model'])
            context = self.context(decode_value(tab.get('context', {})))
            if not tab.get('active_only', True):
                context['active_test'] = False
            width = self.interface.data.get('screen_width')
            if width:
                context['screen_size'] = (int(width), 0)
            with Transaction().set_context(context):
                domain = self._update_window_counts(
                    tab, Model, decode_value(tab['view']), exact=True,
                    refresh_count=not all_pages and bool(tab.get('count_limited')))
                # Snapshot only the IDs. Never apply a later action to rows
                # that arrived after the user made the selection.
                order = decode_value(tab.get('order'))
                if all_pages:
                    keys = [str(int(r)) for r in Model.search(domain, order=order)]
                    start = int(tab.get('offset') or 0)
                    end = start + int(tab.get('limit') or RECORD_COUNT_LIMIT)
                    tab.update(count=len(keys), count_limited=False, count_exact=True,
                        selection_scope={'domain': domain,
                            'page': keys[start:end]})
                elif remaining > 0:
                    tail = Model.search(domain, offset=offset, limit=remaining, order=order)
                    keys.extend(str(int(record)) for record in tail)
                    keys = list(dict.fromkeys(keys))
        tab['selected'] = keys
        tab['current_record'] = next((k for k in keys if k in tab['records']), None)
        self.save()
        return tab

    def selected_ids(self, tab, *, save_dirty=False, fallback=True):
        """Resolve the server's selection, including unloaded tree rows."""
        keys = tab.get('selected', [])
        if not keys and fallback:
            keys = [tab.get('current_record')]
        ids = []
        for key in keys:
            record = tab.get('records', {}).get(key)
            if record:
                if save_dirty and (record.get('dirty') or record.get('new')):
                    record = self.save_record(tab['id'], key)
                if record.get('id'):
                    ids.append(record['id'])
            elif (key and tab.get('selected')
                    and tab.get('view_type') == 'tree' and key.isdigit()):
                ids.append(int(key))
        return ids

    def _search_domain(self, tab, view):
        text = (tab.get('search') or '').strip()
        if not text:
            return []
        parser = search_domain_parser(tab, view)
        domain = parser.parse(text, expand_selection=True)
        if parser.selection_expanded:
            tab['search'] = tab['search_draft'] = parser.string(domain)
        return domain

    @staticmethod
    def _search_leaf(name, definition, raw_value, operator='='):
        type_ = definition.get('type')
        value = raw_value
        if type_ in {'char', 'text'} and operator == '=':
            operator = 'ilike'
            value = '%%%s%%' % raw_value
        elif type_ == 'full_text' and operator == '=':
            operator = 'ilike'
        elif type_ in {'many2one', 'one2one'}:
            name += '.rec_name'
            if operator == '=':
                operator = 'ilike'
                value = '%%%s%%' % raw_value
        elif type_ == 'boolean':
            value = raw_value.casefold() in {
                '1', 'true', 'yes', 'y', 'sí', 'si'}
        elif type_ in {'integer', 'bigint'}:
            try:
                value = int(raw_value)
            except ValueError:
                return [('id', '=', None)]
        elif type_ in {'float', 'numeric'}:
            try:
                value = Decimal(raw_value)
            except InvalidOperation:
                return [('id', '=', None)]
        return [(name, operator, value)]

    @staticmethod
    def editable_tree(tab, root=None):
        if tab.get('view_type') != 'tree':
            return False
        if root is None:
            view = decode_value(tab.get('view', {}))
            root = ElementTree.fromstring(view.get('arch') or '<tree/>')
        return root.get('editable') in {'1', 'top', 'bottom'}

    def new_record(self, tab_id, *, draft_key=None):
        tab = self._tab(tab_id, kind='window')
        Model = self.pool.get(tab['model'])
        context = self.context(decode_value(tab.get('context', {})))
        if not tab.get('active_only', True):
            context['active_test'] = False
        if ('form' in tab['view_types']
                and tab['view_type'] != 'form'
                and not self.editable_tree(tab)):
            index = tab['view_types'].index('form')
            tab['view_type'] = 'form'
            tab['view_id'] = tab['view_ids'][index]
            with Transaction().set_context(context):
                tab['view'] = encode_value(
                    self._form_view(Model, tab.get('view_id')))
        view = decode_value(tab['view'])
        field_names = [
            name for name in view.get('fields', {})
            if name in Model._fields
            ]
        with Transaction().set_context(context):
            values = Model.default_get(field_names)
            for name in field_names:
                default_name = 'default_' + name
                if default_name in context:
                    values[name] = context[default_name]
            # Apply the action domain before on_change. Search filters
            # and the selected list tab only constrain existing records.
            domain = decode_value(tab.get('domain', []))
            for name, value in domain_defaults(
                    Model, domain, field_names, values).items():
                if values.get(name) != value:
                    # Discard the display name of a previous relation.
                    values.pop(name + '.', None)
                values[name] = value
            # A parent can request an empty child (e.g. the first party
            # address). Initialize it like a row added with the New button.
            for name in field_names:
                field = Model._fields[name]
                rows = values.get(name)
                if field._type != 'one2many' or not rows or {} not in rows:
                    continue
                stored = {'new': True, 'values': values}
                renderer = WidgetRenderer(tab, stored, view)
                node = renderer.root.find(f".//field[@name='{name}']")
                if node is None:
                    continue
                definition = view['fields'][name]
                mode = node.get('mode', 'tree,form').split(',')[0].strip()
                relation_view = renderer.x2many_view(definition, node.attrib, mode)
                values[name] = [
                    self.new_relation_values(
                        tab, stored, renderer, definition, field, relation_view)
                    if row == {} else row for row in rows]
            record_values = self._record_values(Model, values)
            parent_field, parent_record = self._relation_draft_parent(tab)
            if parent_field and parent_record:
                record_values[parent_field] = parent_record
                values[parent_field] = parent_record
            record = Model(**record_values)
            changed = set(values)
            if changed:
                record.on_change(changed)
            self.apply_on_change_with(record, view, changed)
            values.update(record._default_values)
            if parent_field:
                values[parent_field] = None

        if draft_key:
            _, _, _, items = self._relation_draft_source(tab)
            for index, item in enumerate(items):
                if WidgetRenderer.x2many_item_key(item, index) == draft_key:
                    if not isinstance(item, dict) or item.get('id'):
                        raise ValueError(_('Unknown related record'))
                    values.update(decode_value(item.get('values', item)))
                    values.pop('__key__', None)
                    break
            else:
                raise ValueError(_('Unknown related record'))
        key = draft_key or 'new-%s' % uuid.uuid4().hex
        tab['records'][key] = {
            'key': key,
            'id': None,
            'values': encode_value(values),
            'baseline': encode_value(values) if tab.get('relation_draft') else {},
            'dirty': [] if draft_key else sorted(values),
            'new': True,
            'deleted': False,
            }
        if not draft_key:
            if tab.get('relation_navigation'):
                tab['record_order'].append(key)
                tab['relation_origin']['fresh_key'] = key
            else:
                if tab['view_type'] == 'form':
                    tab['records'][key]['previous_record'] = tab.get('current_record')
                root = ElementTree.fromstring(view['arch'])
                top = self.insert_at_top(tab.get('order'))
                if root.tag == 'tree' and root.get('sequence'):
                    order = tab['record_order']
                    order.insert(0 if top else len(order), key)
                    sequence = root.get('sequence')
                    rows = [tab['records'][k] for k in order]
                    if child_field := view.get('field_childs'):
                        children = {id_ for row in rows
                            for id_ in decode_value(row['values'].get(child_field)) or []}
                        rows = [row for row in rows if row['id'] not in children]
                    positions = [(row.get('id'), row['values'].get(sequence)) for row in rows]
                    for index, value in self.sequence_changes(positions, top):
                        row = rows[index]
                        row['values'] = dict(row['values'], **{sequence: value})
                        row['dirty'] = sorted(set(row.get('dirty', [])) | {sequence})
                else:
                    tab['record_order'].insert(0, key)
        if tab.get('relation_navigation'):
            tab['count'] = len(tab['record_order'])
        tab['current_record'] = key
        tab['selected'] = [key]
        tab['dirty'] = not draft_key
        if self.interface.auto_lock and not tab.get('relation_modal'):
            tab['unlocked'] = True
        self.save()
        return tab['records'][key]

    def _relation_draft_parent(self, tab):
        if not tab.get('relation_draft'):
            return None, None
        origin = tab.get('relation_origin') or {}
        parent = self.interface.get_tab(origin.get('tab'))
        if not parent or parent.get('kind') not in {'window', 'wizard'}:
            return None, None
        if origin.get('record', '').startswith('nested~'):
            parent, stored, _, _ = self._relation_draft_source(tab)
        elif parent['kind'] == 'wizard':
            stored = parent
        else:
            stored = parent.get('records', {}).get(origin.get('record'))
        if not stored:
            return None, None
        return tab.get('relation_parent_field'), self.relation_parent(parent, stored)

    def _pre_validate_children(self, tab, stored):
        # Accepting a dialog only merges drafts. Ordinary database writes
        # already call pre_validate in ModelStorage._validate.
        if not stored.get('x2many'):
            return
        view = decode_value(tab.get('view', {}))
        if 'pre_validate' not in (view.get('arch') or ''):
            return
        renderer = WidgetRenderer(tab, stored, view)
        validated = set()
        for node in renderer.root.iter('field'):
            name = node.get('name')
            if (node.get('pre_validate') != '1' or name in validated
                    or name not in stored.get('dirty', ())):
                continue
            definition = view['fields'][name]
            if (definition['type'] not in renderer.x2many_widgets
                    or renderer.states(definition, node.attrib)[0]):
                continue
            current = stored['x2many'].get(name, {}).get('current')
            for index, item in enumerate(renderer.values.get(name) or []):
                if (isinstance(item, dict)
                        and renderer.x2many_item_key(item, index) == current):
                    self.pre_validate_child(tab, stored, renderer.Model._fields[name],
                        item.get('id'), item.get('values', item),
                        renderer.relation_context(definition))
                    validated.add(name)
                    break

    def pre_validate_child(self, tab, stored, field, record_id, values, context):
        Relation = field.get_target()
        with Transaction().set_context(context):
            data = self._record_values(Relation, values)
            if field._type == 'one2many':
                data[field.field] = self.relation_parent(tab, stored)
            Relation(record_id, **data).pre_validate()

    def new_relation_values(self, tab, stored, renderer, definition, field,
            relation_view, selected=None):
        Relation = self.pool.get(definition['relation'])
        field_names = [
            name for name in relation_view.get('fields', {})
            if name in Relation._fields]
        context = self.context(renderer.relation_context(definition))
        with Transaction().set_context(context):
            defaults = Relation.default_get(field_names)
            defaults.update(renderer.relation_defaults(definition))
            if selected:
                defaults.update(selected)
            relation_field = (
                definition.get('relation_field')
                or getattr(field, 'field', None))
            record_values = self._record_values(
                Relation, defaults)
            changed_defaults = set(defaults)
            if relation_field:
                record_values[relation_field] = self.relation_parent(
                    tab, stored)
                changed_defaults.add(relation_field)
            relation_record = Relation(**record_values)
            if changed_defaults:
                relation_record.on_change(changed_defaults)
            self.apply_on_change_with(relation_record, relation_view, changed_defaults)
            defaults.update(relation_record._default_values)
            if (tab.get('kind') == 'wizard' and field._type == 'one2many'
                    and not relation_field):
                # The parent's on_change may read a new line before the
                # user has filled any of its fields.
                for name in field_names:
                    defaults.setdefault(name, None)
            if relation_field:
                defaults.pop(relation_field, None)
        return defaults

    def relation_parent(self, parent, stored):
        # Both inline and dialog on_change must see the unsaved parent.
        if parent.get('resource_relation'):
            return parent['resource_relation']['reference']
        Parent = self.pool.get(parent['model'])
        values = decode_value(stored.get('values', {}))
        record_id = None if parent.get('kind') == 'wizard' else stored.get('id')
        data = self._record_values(Parent, values)
        # A One2Many default can be just [{}]. Sibling on_change methods
        # must see empty relations on new rows, e.g. an address without a
        # country. Leave saved rows sparse so Tryton loads values by ID.
        for name, rows in data.items():
            field = Parent._fields[name]
            if field._type != 'one2many' or not rows:
                continue
            Target = field.get_target()
            for row in rows:
                if not isinstance(row, dict) or row.get('id') is not None:
                    continue
                for key, target in Target._fields.items():
                    if key != field.field and isinstance(target, fields.Many2One):
                        row.setdefault(key, None)
        return Parent(record_id, **data)

    def _record_values(self, Model, values):
        result = {}
        for name, value in values.items():
            if (name == 'id' or name not in Model._fields
                    or name.endswith('.')):
                continue
            value = decode_value(value)
            field = Model._fields[name]
            if (field._type in {'many2one', 'one2one'}
                    and isinstance(value, (list, tuple))):
                value = value[0] if value else None
            elif field._type in {'one2many', 'many2many'}:
                value = self._relation_record_values(field, value)
            result[name] = value
        return result

    def _relation_record_values(self, field, items):
        """Keep row IDs but exclude UI keys and display metadata such as "company."."""
        rows = []
        for item in items or ():
            if not isinstance(item, dict):
                rows.append(item)
                continue
            # Existing drafts wrap changes in values. New rows store them inline.
            values = item.get('values', item) if item.get('id') else item
            row = self._record_values(field.get_target(), values)
            if item.get('id') is not None:
                row['id'] = item['id']
            rows.append(row)
        return rows

    def _record_changes(self, record, before):
        changes = {}
        for name, value in self._on_change_values(record).items():
            if name not in before or encode_value(value) != before[name]:
                changes[name] = value
        return changes

    @staticmethod
    def apply_on_change_with(record, view, changed):
        # Like Sao, defer only direct dependents of fields already in
        # the first group. Start the second group from the updated draft.
        changed = set(changed)
        immediate, later = {}, {}
        for name, definition in view.get('fields', {}).items():
            dependencies = set(definition.get('on_change_with') or [])
            if dependencies & changed:
                group = later if dependencies.intersection(immediate) else immediate
                group[name] = dependencies
        for group in (immediate, later):
            if not group:
                continue
            if len(group) > 1 and any('id' in deps for deps in group.values()):
                record.on_change_with(list(group))
            else:
                # The individual RPCs all receive the same input. Publishing
                # intermediate results here would change later calculations.
                results = {name: getattr(copy(record), 'on_change_with_' + name)()
                    for name in group}
                for name, value in results.items():
                    setattr(record, name, value)

    def parse_value(self, field, value, definition=None, *, tab=None, values=None,
            view=None, renderer=None):
        definition = definition or {}
        if field is None and tab and tab.get('kind') == 'wizard':
            return self._parse_field_value(definition['type'], value, definition, tab)
        # Wizard, context and preference forms submit field definitions
        # without the XML attributes available on ordinary record edits.
        if (view and field._type in {'numeric', 'float', 'integer'}
                and 'factor' not in definition and 'factor' in (view.get('arch') or '')):
            root = ElementTree.fromstring(view['arch'])
            for node in root.iter('field'):
                if node.get('name') == field.name:
                    definition = dict(definition, factor=node.get('factor'))
                    break
        part = definition.get('widget')
        if field._type in {'datetime', 'timestamp'} and part in {'date', 'time'}:
            if not value:
                return None
            # Combine in local time before converting the resulting instant
            # to UTC: the new date can have a different daylight saving offset.
            context = self.context(decode_value(tab.get('context', {})) if tab else {})
            if isinstance(value, str) and value[10:11] == 'T':
                return to_server_datetime(
                    datetime.strptime(value, '%Y-%m-%dT%H:%M:%S'), context)
            current = (values or {}).get(field.name)
            if current is not None:
                current = to_local_datetime(current, context)
            if part == 'date':
                day = parse_date(value, date_format(context)).date()
                clock = current.time() if current else time.min
            elif current is not None:
                day = current.date()
                clock = parse_date(value, time_format(definition)).time()
            else:
                return None
            return to_server_datetime(datetime.combine(day, clock), context)
        if field._type != 'dict':
            parsed = self._parse_field_value(field._type, value, definition, tab)
            if field._type in {'one2many', 'many2many'} and parsed:
                return self._relation_record_values(field, parsed)
            return parsed
        if not field.schema_model:
            return json.loads(value or '{}')

        # Only the changed entry crosses the wire. Keep the other values in
        # their native types, including dates and arbitrary precision numbers.
        current = dict((values or {}).get(field.name) or {})
        if not value:
            return current
        change = json.loads(value)
        action = change['action']
        names = change['keys']
        if (action not in {'add', 'remove', 'set'} or not names
                or (action != 'add' and len(names) != 1)
                or (action == 'add' and str(definition.get('create')) == '0')
                or (action == 'remove' and str(definition.get('delete')) == '0')):
            raise ValueError(_('Unknown field %s') % field.name)
        if renderer:
            context = renderer.state_context
            screen_domain = renderer.screen_domain(field.name)
        else:
            defaults = dict(Transaction().context)
            defaults.update(decode_value((tab or {}).get('context', {})))
            context = dict(defaults, **(values or {}))
            context['context'] = defaults
            screen_domain = []
        keys = {key['name']: key for key in dict_keys(
                definition, context, names, screen_domain=screen_domain)}
        for name in names:
            if name not in keys or (action != 'add' and name not in current):
                raise ValueError(_('Unknown field %s') % name)
            if action == 'add':
                current.setdefault(name, None)
            elif action == 'remove':
                current.pop(name)
            else:
                key = keys[name]
                kind = key['type']
                raw = change['value']
                if kind in {'selection', 'multiselection'}:
                    options = dict(key['selection'])
                    selected = raw if kind == 'multiselection' else [raw]
                    if any(item and item not in options for item in selected):
                        raise ValueError(_('Invalid value for %s') % key['string'])
                current[name] = self._parse_field_value(kind, raw, key, tab)
        return current

    def _parse_field_value(self, kind, value, definition, tab):
        if kind in {'char', 'text'} and isinstance(value, str) and definition.get('strip'):
            if definition['strip'] == 'leading':
                return value.lstrip()
            if definition['strip'] == 'trailing':
                return value.rstrip()
            return value.strip()
        if kind == 'boolean':
            return str(value).lower() in {'1', 'true', 'on', 'yes'}
        if value == '':
            if kind in {'char', 'text'}:
                return ''
            return None
        if kind in {'integer', 'float', 'numeric'}:
            try:
                result = Decimal(str(value))
                if definition.get('factor'):
                    factor = Decimal(str(definition['factor']))
                    if factor and factor != 1:
                        result /= factor
            except InvalidOperation as exception:
                raise ValueError(_('Invalid decimal value')) from exception
            if kind == 'integer':
                return int(result)
            if kind == 'float':
                return float(result)
            return result
        if kind in {'date', 'datetime', 'timestamp', 'time'}:
            context = self.context()
            if kind == 'date':
                if isinstance(value, datetime):
                    return value.date()
                if isinstance(value, date):
                    return value
                return parse_date(value, date_format(context)).date()
            if kind == 'time':
                if isinstance(value, time):
                    return value
                return parse_date(value, time_format(definition)).time()
            if isinstance(value, datetime):
                return to_server_datetime(value, context)
            value = parse_date(
                value,
                '%s %s' % (
                    date_format(context), time_format(definition)))
            return to_server_datetime(value, context)
        if kind == 'timedelta':
            extra = decode_value(tab.get('context', {})) if tab else {}
            return parse_timedelta(value, definition, self.context(extra))
        if kind in {'many2one', 'one2one'}:
            return int(value) if value else None
        if kind in {'one2many', 'many2many', 'multiselection'}:
            if not isinstance(value, (list, tuple)):
                value = value.split(',') if value else []
            result = []
            for item in value:
                if isinstance(item, dict):
                    result.append(item)
                    continue
                item = str(item).strip()
                if item:
                    result.append(
                        int(item) if item.lstrip('-').isdigit() else item)
            if kind == 'multiselection':
                selection = definition.get('selection') or []
                if not isinstance(selection, str):
                    choices = {
                        str(key): key for key, label in selection}
                    result = [choices.get(str(item), item) for item in result]
            return result
        if kind == 'selection':
            selection = definition.get('selection') or []
            if not isinstance(selection, str):
                for key, label in selection:
                    if str(key) == str(value):
                        return key
        if kind == 'binary' and (
                value is None or value == ''):
            return None
        return value

    def update_field(
            self, tab_id, record_key, field_name, raw_value,
            attributes=None, *, persist=True, server_value=False):
        tab = self._tab(tab_id, kind='window')
        stored = tab['records'].get(record_key)
        if not stored:
            raise KeyError(_('Unknown record %s') % record_key)
        Model = self.pool.get(tab['model'])
        if field_name not in Model._fields:
            raise KeyError(_('Unknown field %s') % field_name)
        field = Model._fields[field_name]
        view = decode_value(tab['view'])
        definition = dict(
            view.get('fields', {}).get(field_name, {}))
        definition.update(attributes or {})
        values = decode_value(stored['values'])
        value = raw_value if server_value else self.parse_value(
            field, raw_value, definition, tab=tab, values=values,
            renderer=WidgetRenderer(tab, stored, view) if field._type == 'dict' else None)
        record_values = self._record_values(Model, values)
        parent_field, parent_record = self._relation_draft_parent(tab)
        if parent_field and parent_record:
            record_values[parent_field] = parent_record
        record = Model(stored.get('id'), **record_values)
        if stored.get('new'):
            # @fields.depends initializes only direct dependencies. Include
            # those inherited from other methods before tracking changes.
            for dependency in field.on_change - {field_name}:
                _set_value(record, dependency)
        before = encode_value(self._on_change_values(record))
        setattr(record, field_name, value)
        record.on_change({field_name})
        self.apply_on_change_with(record, view, {field_name})
        changed_values = self._record_changes(record, before)
        if parent_field:
            changed_values.pop(parent_field, None)
        values.update(changed_values)
        for name in set(changed_values) | {field_name}:
            changed_field = Model._fields.get(name)
            if changed_field and changed_field._type in {
                    'many2one', 'one2one'}:
                values.pop(name + '.', None)
        stored['values'] = encode_value(values)
        dirty = set(stored.get('dirty', []))
        dirty.update(changed_values)
        dirty.add(field_name)
        stored['dirty'] = sorted(dirty)
        tab['dirty'] = True
        tab['current_record'] = record_key
        tab['notice'] = encode_value(record.on_change_notify())
        if persist:
            self.save()
        return stored, set(changed_values) | {field_name}

    def update_binary(
            self, tab_id, record_key, field_name, data,
            filename_field=None, filename=None):
        tab = self._tab(tab_id, kind='window')
        stored = tab['records'][record_key]
        values = decode_value(stored['values'])
        values[field_name] = data
        changed = {field_name}
        if filename_field:
            values[filename_field] = filename if data is not None else None
            changed.add(filename_field)
        stored['values'] = encode_value(values)
        stored['dirty'] = sorted(
            set(stored.get('dirty', [])) | changed)
        tab['dirty'] = True
        tab['current_record'] = record_key
        self.save()
        return stored, changed

    def scan_code(self, tab_id, record_key, code):
        tab = self._tab(tab_id, kind='window')
        stored = tab.get('records', {}).get(record_key)
        if not stored:
            raise ValueError(_('Select a record before scanning'))
        values = decode_value(stored.get('values', {}))
        view = decode_value(tab['view'])
        root = ElementTree.fromstring(view['arch'])
        renderer = WidgetRenderer(tab, stored, view, root=root)
        readonly, _required, invisible = renderer.states({}, {'states': root.get('scan_code_states')})
        right = 'create' if stored.get('new') else 'write'
        if (not root.get('scan_code') or readonly or invisible
                or not self.interface.window_access(tab).get(right)
                or decode_value(tab.get('context', {})).get('_datetime')):
            raise ValueError(_('This relation field is read-only'))
        depends = renderer.evaluate(root.get('scan_code_depends'), [])
        with Transaction().set_context(decode_value(tab.get('context', {}))):
            record = renderer.dependency_record(depends)
            before = encode_value(self._on_change_values(record))
            record.on_scan_code(code)
        changes = self._record_changes(record, before)
        values.update(changes)
        stored['values'] = encode_value(values)
        stored['dirty'] = sorted(
            set(stored.get('dirty', [])) | set(changes))
        tab['dirty'] = bool(stored['dirty']) or tab.get('dirty', False)
        tab['notice'] = encode_value(record.on_change_notify())
        self.save()
        return tab

    def _savable_values(
            self, Model, values, baseline, names, creating=False, x2many=None):
        result = {}
        for name in names:
            if name not in Model._fields:
                continue
            field = Model._fields[name]
            if getattr(field, 'readonly', False):
                continue
            value = values.get(name)
            if field._type == 'dict' and field.schema_model and value:
                definition = Model.fields_get([name])[name]
                defaults = dict(Transaction().context)
                context = dict(defaults, **values)
                context['context'] = defaults
                for key in dict_keys(definition, context, value):
                    if invalid_dict_key(key, value):
                        raise ValueError(_('Invalid value for %s') % key['string'])
            if field._type in {'many2many', 'one2many'}:
                current = list(value or [])
                previous = [] if creating else list(baseline.get(name) or [])
                current_ids = {
                    item.get('id') if isinstance(item, dict) else item
                    for item in current
                    if isinstance(item, int)
                    or (isinstance(item, dict) and item.get('id'))}
                previous_ids = {
                    item.get('id') if isinstance(item, dict) else item
                    for item in previous
                    if isinstance(item, int)
                    or (isinstance(item, dict) and item.get('id'))}
                operations = []
                removed = sorted(previous_ids - current_ids)
                added = sorted(current_ids - previous_ids)
                if removed and field._type == 'one2many':
                    detached = (x2many or {}).get(name, {}).get('detached', [])
                    deleted = [i for i in removed if str(i) not in detached]
                    if deleted:
                        operations.append(('delete', deleted))
                    removed = [i for i in removed if str(i) in detached]
                if removed:
                    operations.append(('remove', removed))
                if added:
                    operations.append(('add', added))
                Target = field.get_target()
                create_values = []
                for item in current:
                    if not isinstance(item, dict) or item.get('id'):
                        continue
                    create_values.append(self._savable_values(
                            Target, item, {}, item.keys(), creating=True))
                if create_values:
                    operations.append(('create', create_values))
                for item in current:
                    if (isinstance(item, dict) and item.get('id')
                            and item.get('values')):
                        item_values = item['values']
                        operations.append((
                                'write', [item['id']], self._savable_values(
                                    Target, item_values, item.get('baseline', {}),
                                    item_values.keys(), x2many=item.get('x2many'))))
                value = operations
            result[name] = value
        return result

    def _relation_draft_values(self, Model, values, names):
        """Return plain values suitable for an unsaved x2many row."""
        result = {}
        for name in names:
            if name not in Model._fields:
                continue
            field = Model._fields[name]
            if getattr(field, 'readonly', False):
                continue
            result[name] = values.get(name)
        return result

    @staticmethod
    def _check_revision(Model, stored):
        """Pass the versions the user actually edited to Tryton's write/delete checks."""
        baseline = stored.get('baseline', {})
        timestamps = Transaction().timestamp
        if stored.get('id') and baseline.get('_timestamp') is not None:
            timestamps[str(Model(stored['id']))] = baseline['_timestamp']
        for name in stored.get('dirty', ()):
            field = Model._fields.get(name)
            if not field or field._type != 'one2many':
                continue
            Target = field.get_target()
            items = decode_value(stored['values'].get(name)) or []
            versions = {row['id']: row.get('_timestamp')
                for row in decode_value(baseline.get(name + '.', []))}
            for item in items:
                if isinstance(item, dict) and item.get('id') and item.get('baseline'):
                    versions.setdefault(item['id'], item['baseline'].get('_timestamp'))
            for id_, stamp in versions.items():
                if stamp is not None:
                    timestamps[str(Target(id_))] = stamp

    def _on_write_ids(self, tab, ids):
        Model = self.pool.get(tab['model'])
        affected = set()
        with Transaction().set_context(self.context(decode_value(tab.get('context', {})))):
            for name in tab.get('on_write', []):
                rpc = Model.__rpc__.get(name)
                if rpc is None:
                    continue
                args, _, _, _ = rpc.convert(Model, ids, {})
                affected.update(getattr(Model, name)(*args) or [])
        return affected.difference(ids)

    def _refresh_written(self, tab, ids):
        # Restrict propagation to clean records already in the window's
        # domain. Each tab must re-read under its own company and context.
        if not ids:
            return
        for other in self.interface.tabs:
            if (other.get('kind') != 'window' or other.get('model') != tab['model']
                    or other.get('relation_draft')
                    or decode_value(other.get('context', {})).get('_datetime')):
                continue
            keys = [str(id_) for id_ in ids if str(id_) in other['records']
                and not other['records'][str(id_)].get('dirty')]
            if not keys:
                continue
            fresh = dict(other, records={})
            self.load_tab(fresh, ids=list(map(int, keys)), refresh_count=False)
            for key in keys:
                if key in fresh['records']:
                    other['records'][key] = fresh['records'][key]

    def save_record(self, tab_id, record_key):
        tab = self._tab(tab_id, kind='window')
        stored = tab['records'][record_key]
        if decode_value(tab.get('context', {})).get('_datetime'):
            raise ValueError(_('This relation field is read-only'))
        if tab.get('relation_draft'):
            self._apply_relation_draft(tab, stored)
            self.save()
            return stored
        Model = self.pool.get(tab['model'])
        values = decode_value(stored['values'])
        baseline = decode_value(stored.get('baseline', {}))
        context = self.context(decode_value(tab.get('context', {})))
        with Transaction().set_context(context):
            if stored.get('new'):
                names = set(stored.get('dirty', []))
                create_values = self._savable_values(
                    Model, values, baseline, names, creating=True)
                record, = Model.create([create_values])
                record_id = record.id
            else:
                record_id = stored['id']
                self._check_revision(Model, stored)
                by_company = stored.get('company_values', {})
                names = [name for name in stored.get('dirty', []) if name not in by_company]
                write_values = self._savable_values(
                    Model, values, baseline, names, x2many=stored.get('x2many'))
                translations = stored.get('relation_translations', {})
                for name in translations:
                    if not write_values.get(name):
                        write_values.pop(name, None)
                if write_values:
                    Model.write([Model(record_id)], write_values)
                for name, rows in translations.items():
                    Target = Model._fields[name].get_target()
                    # Ignore children removed after editing their translations.
                    linked = {str(item.get('id') if isinstance(item, dict) else item)
                        for item in values.get(name) or []}
                    for key in linked.intersection(rows):
                        with check_access():
                            self._write_translations(Target(int(key)), rows[key])
                if by_company:
                    # Use the model's setters, not the backing SQL table:
                    # some fields share rows or have extra matching keys.
                    user = self.pool.get('res.user')(Transaction().user)
                    allowed = {company.id for company in user.companies}
                    changes = {}
                    for name, entries in by_company.items():
                        if not WidgetRenderer.company_field(Model, name):
                            raise ValueError(_('Unknown field %s') % name)
                        for key, value in entries.items():
                            if int(key) not in allowed:
                                raise ValueError(_('Company not available'))
                            changes.setdefault(int(key), {})[name] = decode_value(value)
                    for company, updates in changes.items():
                        with Transaction().set_context(company=company,
                                company_filter='one', employee=None), check_access():
                            Model.write([Model(record_id)], updates)
        relation_origin = tab.get('relation_origin')
        if stored.get('new') and relation_origin:
            parent = self.interface.get_tab(relation_origin.get('tab'))
            field_name = relation_origin.get('field')
            Parent = self.pool.get(parent['model']) if parent else None
            if parent and relation_origin.get('endpoint') == 'context':
                form = parent['context_form']
                relation_field = self.pool.get(form['model'])._fields[field_name]
                relation_value = record_id
                if relation_field._type == 'reference':
                    relation_value = '%s,%s' % (tab['model'], record_id)
                elif relation_field._type == 'many2many':
                    values = decode_value(form['record']['values'])
                    relation_value = [*(values.get(field_name) or []), record_id]
                self.update_context_field(parent['id'], field_name, relation_value)
            elif (parent and Parent and field_name in Parent._fields
                    and parent.get('kind') == 'wizard'):
                relation_field = Parent._fields[field_name]
                if relation_field._type == 'reference':
                    relation_value = '%s,%s' % (tab['model'], record_id)
                elif relation_field._type in {'many2one', 'one2one'}:
                    relation_value = record_id
                else:
                    relation_value = list(
                        decode_value(parent.get('values', {})).get(
                            field_name) or [])
                    if record_id not in relation_value:
                        relation_value.append(record_id)
                self.update_wizard_field(
                    parent['id'], field_name, relation_value)
                parent_values = decode_value(parent.get('values', {}))
                parent_values[field_name] = relation_value
                parent['values'] = encode_value(parent_values)
            elif parent and Parent and parent.get('kind') == 'window':
                parent_record = parent.get('records', {}).get(
                    relation_origin.get('record'))
                if parent_record and field_name in Parent._fields:
                    relation_field = Parent._fields[field_name]
                    if relation_field._type == 'reference':
                        relation_value = '%s,%s' % (tab['model'], record_id)
                    elif relation_field._type in {'many2one', 'one2one'}:
                        relation_value = record_id
                    else:
                        relation_value = list(decode_value(
                                parent_record.get('values', {})).get(
                                    field_name) or [])
                        if record_id not in relation_value:
                            relation_value.append(record_id)
                    self.update_field(
                        parent['id'], parent_record['key'],
                        field_name, relation_value)
                    parent_values = decode_value(
                        parent_record.get('values', {}))
                    parent_values[field_name] = relation_value
                    parent_record['values'] = encode_value(parent_values)
        old_key = record_key
        if stored.get('new'):
            tab['records'].pop(old_key)
            new_key = str(record_id)
            tab['record_order'] = [
                new_key if key == old_key else key
                for key in tab['record_order']
                ]
            tab['current_record'] = new_key
            tab['selected'] = [
                new_key if key == old_key else key
                for key in tab.get('selected', [])
                ]
        else:
            stored['dirty'] = []
        loaded_ids = [
            record['id']
            for record in tab['records'].values()
            if record.get('id')
            ]
        if tab.get('on_write'):
            self._refresh_written(tab, self._on_write_ids(tab, [record_id]))
        if record_id not in loaded_ids:
            loaded_ids.append(record_id)
        if tab['view_type'] == 'form':
            known = set(tab['record_order'])
            tab['record_order'].extend(
                str(i) for i in loaded_ids if str(i) not in known)
            self._load_form_record(tab, str(record_id), refresh_count=True)
        elif tab['view_type'] == 'calendar' and not tab.get('res_id'):
            # A move across a period boundary can free a slot on this page.
            self.load_tab(tab)
        else:
            self.load_tab(tab, ids=loaded_ids)
        if str(record_id) in tab['records']:
            tab['current_record'] = str(record_id)
            tab['selected'] = [str(record_id)]
        tab.pop('unlocked', None)
        self.save()
        return tab['records'].get(str(record_id), stored)

    def save_records(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        keys = [
            key for key, record in tab['records'].items()
            if record.get('dirty')
            ]
        for key in list(keys):
            if key in tab['records']:
                self.save_record(tab_id, key)
        return self._tab(tab_id)

    def _relation_draft_source(self, tab):
        origin = tab['relation_origin']
        parent = self._tab(origin['tab'])
        if origin['record'].startswith('nested~'):
            from .app import field_attributes, x2many_source
            parent, source, view, renderer, _, field, _ = x2many_source(
                self, parent['id'], origin['record'], origin['field'], popup=True)
            if (not renderer.editable or field._type != 'one2many'
                    or renderer.states(view['fields'][origin['field']],
                        field_attributes(view, origin['field']))[0]):
                raise ValueError(_('This relation field is read-only'))
        elif parent['kind'] == 'wizard':
            source = parent
        else:
            source = parent['records'].get(origin['record'])
            if not source:
                raise ValueError(_('Unknown relation parent'))
        name = origin['field']
        items = decode_value(source['values'].get(name)) or []
        return parent, source, name, list(items)

    def _restore_relation_draft(self, tab, key):
        """Overlay inline edits when opening or revisiting a saved child."""
        _, source, relation, items = self._relation_draft_source(tab)
        stored = tab['records'][key]
        pending = source.get('relation_translations', {}).get(relation, {}).get(key, {})
        for name, rows in pending.items():
            if self.pool.get(tab['model'])._fields[name]._type == 'one2many':
                stored.setdefault('relation_translations', {})[name] = deepcopy(rows)
        for item in items:
            if isinstance(item, dict) and item.get('id') == stored['id']:
                for name, relation_state in item.get('x2many', {}).items():
                    stored.setdefault('x2many', {}).setdefault(name, {}).update(
                        deepcopy(relation_state))
                for name, value in item.get('values', {}).items():
                    stored['values'][name] = encode_value(value)
                    stored['values'].pop(name + '.', None)
                break

    def _write_translations(self, record, fields):
        """Only follow rows still linked after applying the parent's edits."""
        changes = {}
        for name, updates in fields.items():
            if record._fields[name]._type == 'one2many':
                for child in getattr(record, name):
                    if str(child.id) in updates:
                        self._write_translations(child, updates[str(child.id)])
            else:
                for language, value in updates.items():
                    changes.setdefault(language, {})[name] = value
        for language, updates in changes.items():
            with Transaction().set_context(language=language, fuzzy_translation=False):
                type(record).write([record], updates)

    @staticmethod
    def stage_relation_translations(tab, source, name, key, updates):
        # Keep translations out of the child values passed to on_change.
        drafts = source.setdefault('relation_translations', {})
        row = drafts.setdefault(name, {}).setdefault(key, {})
        for field, languages in updates.items():
            row.setdefault(field, {}).update(languages)
        source['dirty'] = sorted(set(source.get('dirty', ())) | {name})
        tab['dirty'] = True

    def _apply_relation_draft(self, tab, stored):
        """Merge the child into its parent's draft without writing to Tryton."""
        if not stored.get('dirty') and (
                not stored.get('new') or (tab.get('relation_navigation')
                    and stored['key'] != tab['relation_origin'].get('fresh_key'))):
            return
        if tab['relation_origin'].get('readonly'):
            raise ValueError(_('This relation field is read-only'))
        self._pre_validate_children(tab, stored)
        parent, source, name, items = self._relation_draft_source(tab)
        Model = self.pool.get(tab['model'])
        values = decode_value(stored['values'])
        if tab['relation_origin'].get('pre_validate'):
            field = self.pool.get(parent['model'])._fields[name]
            self.pre_validate_child(parent, source, field, stored.get('id'),
                values, decode_value(tab.get('context', {})))
        changes = self._relation_draft_values(Model, values,
            values if stored.get('new') else stored['dirty'])
        changes.pop(tab.get('relation_parent_field'), None)
        key = tab['relation_origin'].get('item') or stored['key']
        if stored.get('new'):
            changes['__key__'] = key
            replacement = changes
        else:
            baseline = decode_value(stored['baseline'])
            for field in stored['dirty']:
                if field in baseline and baseline[field] == values.get(field):
                    changes.pop(field, None)
        for index, item in enumerate(items):
            if WidgetRenderer.x2many_item_key(item, index) != key:
                continue
            if not stored.get('new'):
                existing = item if isinstance(item, dict) else {}
                draft = existing.get('values', {})
                for field in stored['dirty']:
                    draft.pop(field, None)
                draft.update(changes)
                replacement = (
                    dict(existing, id=stored['id'], values=draft)
                    if draft else stored['id'])
                if draft and baseline.get('_timestamp') is not None:
                    replacement.setdefault('baseline', {}).setdefault(
                        '_timestamp', baseline['_timestamp'])
                # Recursive writes need the original links to distinguish
                # additions, deletions and edits when the parent is saved.
                for field in changes:
                    if Model._fields[field]._type not in {'one2many', 'many2many'}:
                        continue
                    previous = [row['id'] if isinstance(row, dict) else row
                        for row in baseline.get(field) or []
                        if not isinstance(row, dict) or row.get('id')]
                    replacement.setdefault('baseline', {}).setdefault(field, previous)
                    detached = stored.get('x2many', {}).get(field, {}).get('detached')
                    if detached:
                        replacement.setdefault('x2many', {})[field] = {
                            'detached': list(detached)}
                    else:
                        replacement.get('x2many', {}).pop(field, None)
            items[index] = replacement
            break
        else:
            if not stored.get('new') or tab['relation_origin'].get('item'):
                raise ValueError(_('Unknown related record'))
            origin = tab['relation_origin']
            top = origin.get('top', False)
            items.insert(0 if top else len(items), replacement)
            if origin.get('sequence') in Model._fields:
                with Transaction().set_context(self.context(decode_value(tab['context']))):
                    self.set_relation_sequence(Model, items, origin['sequence'], top)
                source.setdefault('x2many', {}).setdefault(name, {}).pop('sorted_ids', None)
            origin.pop('fresh_key', None)

        translations = stored.pop('translations', {})
        translations.update(stored.pop('relation_translations', {}))
        if translations:
            self.stage_relation_translations(parent, source, name, key, translations)
            if not changes:
                stored['dirty'] = []
                tab['dirty'] = False
                return
        if tab['relation_origin']['record'].startswith('nested~'):
            self._apply_embedded_draft(parent, source, name, items)
        elif not parent.get('resource_relation'):
            Parent = self.pool.get(parent['model'])
            # Tryton expects plain child values for on_change. Keep the
            # IDs, draft keys and sparse writes in the workspace afterwards.
            raw = self._record_values(Parent, {name: items})[name]
            if parent['kind'] == 'wizard':
                self.update_wizard_field(parent['id'], name, raw)
            else:
                self.update_field(parent['id'], source['key'], name, raw)
        source['values'][name] = encode_value(items)
        state = source.setdefault('x2many', {}).setdefault(name, {})
        state.update(current=key, selected=[key])
        if stored.get('new') and tab.get('relation_navigation'):
            stored['baseline'] = stored['values'].copy()
        stored['dirty'] = []
        tab['dirty'] = False

    def _apply_embedded_draft(self, parent, source, name, items):
        # Recompute the embedded form before merging it into the outer
        # draft. Keep the sparse line edits separate from on_change data.
        Model = self.pool.get(parent['model'])
        values = decode_value(source['values'])
        record = Model(source['id'], **self._record_values(Model, values))
        before = encode_value(self._on_change_values(record))
        setattr(record, name, self._record_values(Model, {name: items})[name])
        record.on_change({name})
        self.apply_on_change_with(record, parent['view'], {name})
        changes = self._record_changes(record, before)
        changes[name] = items
        baseline = decode_value(source.get('baseline') or values)
        origin = dict(parent['relation_origin'], tab=parent['id'], item=source['key'])
        self._apply_relation_draft(dict(parent, relation_origin=origin),
            dict(source, values=encode_value(dict(values, **changes)),
                dirty=list(changes), baseline=encode_value(baseline)))

    def save_relation_draft(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        if not tab.get('relation_draft'):
            raise ValueError(_('This tab is not a relation draft'))
        parent = self._tab(tab['relation_origin']['tab'])
        stored = tab['records'][tab['current_record']]
        if (stored['key'] != tab['relation_origin'].get('fresh_key')
                or stored['values'] != stored.get('baseline') or stored.get('translations')):
            self._apply_relation_draft(tab, stored)
        self.interface.close(tab_id)
        self.interface.activate(parent['id'])
        self.save()
        return parent

    def delete_record(self, tab_id, record_key):
        tab = self._tab(tab_id, kind='window')
        self._remove_records(tab, [record_key])
        return tab

    def delete_records(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        keys = tab.get('selected') or [tab.get('current_record')]
        self._remove_records(tab, [key for key in keys if key])
        return tab

    def _remove_deleted_relations(self, model, ids):
        # Inactive tabs keep the parent's values but read the child rows
        # on display. Drop stale IDs without reloading unrelated edits.
        for tab in self.interface.tabs:
            if (tab.get('kind') != 'window'
                    or decode_value(tab.get('context', {})).get('_datetime')):
                continue
            for name, field in tab.get('view', {}).get('fields', {}).items():
                if (field.get('type') not in {'one2many', 'many2many'}
                        or field.get('relation') != model
                        or field.get('datetime_field')):
                    continue
                for record in tab['records'].values():
                    state = record.get('x2many', {}).get(name, {})
                    for source, key in ((record['values'], name),
                            (record['baseline'], name), (state, 'deleted')):
                        items = decode_value(source.get(key))
                        if not items:
                            continue
                        remaining = [item for item in items
                            if (item.get('id') if isinstance(item, dict)
                                else item) not in ids]
                        if len(remaining) != len(items):
                            source[key] = encode_value(remaining)

    def _remove_records(self, tab, keys):
        Model = self.pool.get(tab['model'])
        selected = set(tab.get('selected', []))
        records = []
        for key in keys:
            if key in tab['records']:
                record_id = tab['records'][key].get('id')
            elif key in selected and tab['view_type'] == 'tree' and key.isdigit():
                record_id = int(key)
            else:
                raise KeyError(_('Unknown record %s') % key)
            if record_id:
                if key in tab['records']:
                    self._check_revision(Model, tab['records'][key])
                records.append(Model(record_id))
        if records:
            affected = self._on_write_ids(tab, [record.id for record in records])
            with Transaction().set_context(self.context(decode_value(tab.get('context', {})))):
                Model.delete(records)
            self._remove_deleted_relations(
                tab['model'], {record.id for record in records})
            self._refresh_written(tab, affected)
        removed = set(keys)
        order = tab['record_order']
        current = tab.get('current_record')
        index = order.index(current) if current in order else 0
        if current in removed:
            current = tab['records'].get(current, {}).get('previous_record')
        for key in removed:
            tab['records'].pop(key, None)
        order = [key for key in order if key not in removed]
        tab['record_order'] = order
        tab['selected'] = [key for key in tab['selected'] if key not in removed]
        if current not in order:
            current = order[min(index, len(order) - 1)] if order else None
        tab['current_record'] = current
        if (tab['view_type'] == 'form' and current
                and not tab['records'].get(current, {}).get('new')):
            # The next ID may never have been opened in form view.
            self._load_form_record(tab, current, refresh_count=bool(records))
        else:
            tab['dirty'] = any(record.get('dirty')
                for record in tab['records'].values())
            if records:
                context = self.context(decode_value(tab.get('context', {})))
                if not tab.get('active_only', True):
                    context['active_test'] = False
                with Transaction().set_context(context):
                    self._update_window_counts(
                        tab, Model, decode_value(tab.get('view', {})))
                if tab['view_type'] == 'tree':
                    offset = tab.get('offset', 0)
                    loaded = sum(bool(tab['records'][key].get('id'))
                        for key in order)
                    tab['tree_next_offset'] = offset + loaded
                    tab['tree_end_offset'] = min(
                        offset + int(tab.get('limit') or 1000), tab['count'])
                    if not order and offset < tab['tree_end_offset']:
                        self.load_tab(tab, refresh_count=False)
        self.save()

    def revert_record(self, tab_id, record_key):
        tab = self._tab(tab_id, kind='window')
        stored = tab['records'][record_key]
        if stored.get('new') and tab.get('relation_navigation'):
            stored['values'] = stored['baseline'].copy()
            stored['dirty'] = []
            tab['dirty'] = False
            self.save()
            return tab
        if stored.get('new'):
            tab.pop('unlocked', None)
            return self.delete_record(tab_id, record_key)
        stored['values'] = stored.get('baseline', {}).copy()
        stored.pop('company_values', None)
        stored.pop('relation_translations', None)
        stored.pop('translations', None)
        stored['dirty'] = []
        if tab['view_type'] == 'form':
            self._load_form_record(tab, record_key)
        tab['dirty'] = any(
            record.get('dirty') for record in tab['records'].values())
        tab.pop('unlocked', None)
        self.save()
        return tab

    def revert_records(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        dirty_keys = [
            key for key, record in tab['records'].items()
            if record.get('dirty')]
        for key in dirty_keys:
            if key in tab['records']:
                self.revert_record(tab_id, key)
        return self._tab(tab_id)

    def duplicate(self, tab_id):
        tab = self._tab(tab_id, kind='window')
        ids = self.selected_ids(tab)
        if not ids:
            return tab
        Model = self.pool.get(tab['model'])
        copies = Model.copy(Model.browse(ids))
        loaded_ids = [
            record['id']
            for record in tab['records'].values()
            if record.get('id')
            ]
        if tab['view_type'] == 'form' and len(copies) == 1:
            key = str(copies[0].id)
            tab['record_order'].append(key)
            self._load_form_record(tab, key, refresh_count=True)
        else:
            loaded_ids.extend(record.id for record in copies)
            self.load_tab(tab, ids=loaded_ids)
        tab['selected'] = [str(record.id) for record in copies]
        tab['current_record'] = tab['selected'][0]
        self.save()
        return tab

    def instance_changes(self, Model, stored, name, parent=None):
        data = self._record_values(Model, decode_value(stored['values']))
        if parent:
            data[parent[0]] = parent[1]
        record = Model(stored.get('id'), **data)
        before = encode_value(self._on_change_values(record))
        getattr(record, name)()
        changes = self._record_changes(record, before)
        if parent:
            changes.pop(parent[0], None)
        return changes

    def run_button(
            self, tab_id, button_name, button_type='class',
            record_key=None):
        tab = self._tab(tab_id, kind='window')
        open_conversation = (tab['model'] == 'nantic.chat.conversation'
            and button_name == 'open' and record_key and not tab.get('dirty'))
        if record_key and record_key not in tab['records']:
            raise ValueError(_('Unknown record %s') % record_key)
        if record_key and not open_conversation:
            tab['current_record'] = record_key
            if record_key not in tab.get('selected', []):
                tab['selected'] = [record_key]
        Model = self.pool.get(tab['model'])
        if (button_name not in Model._buttons or
                is_instance_method(Model, button_name) != (button_type == 'instance')):
            raise ValueError(_('Unknown button %s') % button_name)
        context = decode_value(tab.get('context', {}))
        if button_type == 'instance':
            key = tab.get('current_record')
            if not key or key not in tab['records']:
                raise ValueError(_('Select a record first'))
            stored = tab['records'][key]
            values = decode_value(stored['values'])
            view = decode_value(tab['view'])
            renderer = WidgetRenderer(tab, stored, view)
            if (context.get('_datetime') or self.interface.is_locked(tab)
                    or not any(node.get('name') == button_name and
                        not any(renderer.states({}, node.attrib)[::2])
                        for node in renderer.root.iter('button'))):
                raise ValueError(_('Unknown button %s') % button_name)
            with Transaction().set_context(self.context(context)):
                parent = self._relation_draft_parent(tab)
                changes = self.instance_changes(Model, stored, button_name,
                    parent if parent[0] else None)
            for name in changes:
                values.pop(name + '.', None)
            values.update(changes)
            stored['values'] = encode_value(values)
            stored['dirty'] = sorted(
                set(stored.get('dirty', [])) | set(changes))
            tab['dirty'] = any(
                record.get('dirty') for record in tab['records'].values())
            self.save()
            return tab
        # A row's Open button targets that conversation even when other
        # rows are selected. Keep the clean source list and its scroll intact.
        record_ids = ([tab['records'][record_key]['id']] if open_conversation
            else self.selected_ids(tab, save_dirty=True))
        tab = self._tab(tab_id, kind='window')
        records = [Model(record_id) for record_id in record_ids]
        if not records:
            raise ValueError(_('Select a saved record first'))
        with Transaction().set_context(self.context(context)):
            for record_id in record_ids:
                self._check_revision(Model, tab['records'].get(str(record_id), {}))
            result = getattr(Model, button_name)(records)
        if tab.get('on_write'):
            self._refresh_written(tab, self._on_write_ids(tab, record_ids))
        if isinstance(result, str):
            self.client_action(tab, result)
        elif result:
            active = tab['records'].get(tab.get('current_record'), {}).get('id')
            self.follow_action(result, {'model': tab['model'], 'ids': record_ids,
                    'id': active if active in record_ids else record_ids[0]}, context)
            if open_conversation and self.opened_conversation:
                return None
        if tab.get('view_type') == 'tree':
            self.load_tab(tab)
        elif tab.get('view_type') == 'form' and len(record_ids) == 1:
            current = tab.get('current_record')
            if current in tab['record_order'] and not current.startswith('new-'):
                self._load_form_record(tab, current, refresh_count=True)
            self.save()
            return tab
        else:
            self.load_tab(tab, ids=record_ids)
        available = set(tab['records'])
        if tab['view_type'] == 'tree':
            available.update(tab['selected'])
        selected = [str(id_) for id_ in record_ids if str(id_) in available]
        tab['selected'] = selected
        tab['current_record'] = next(
            (key for key in selected if key in tab['records']), None)
        self.save()
        return tab

    def client_action(self, tab, action):
        if action == 'nantic.action.chat':
            record = tab['records'].get(tab.get('current_record'))
            if (record and record.get('id')
                    and issubclass(self.pool.get(tab['model']), ChatMixin)):
                tab['record_chat'] = record['id']
        elif action == 'new':
            self.new_record(tab['id'])
        elif action in {'delete', 'remove'}:
            self.delete_records(tab['id'])
        elif action == 'copy':
            self.duplicate(tab['id'])
        elif action in {'next', 'previous'}:
            self.select_neighbor(tab['id'], action)
        elif action == 'close':
            self.close_tab(tab['id'])
        elif action.startswith('switch '):
            view_type = action.split(' ', 2)[1]
            self.switch_view(tab['id'], view_type)
        elif action == 'reload':
            self.reload_tab(tab['id'])
        elif action in {'reload menu', 'reload context'}:
            # The next rendered shell/menu reads fresh preferences and menus.
            pass

    def toolbar_action(self, tab_id, action_id):
        tab = self._tab(tab_id, kind='window')
        toolbar = decode_value(tab.get('toolbar', {}))
        action = None
        action_category = None
        for category in ('print', 'action', 'relate'):
            for candidate in toolbar.get(category, []):
                if int(candidate['id']) == int(action_id):
                    action = dict(candidate)
                    action_category = category
                    break
        if not action:
            raise KeyError(_('Toolbar action %s not found') % action_id)
        ids = self.selected_ids(tab, save_dirty=True,
            fallback=tab['view_type'] == 'form')
        if not ids:
            raise ValueError(_('Select a record first'))
        active = tab['records'].get(tab.get('current_record'), {}).get('id')
        data = {
                'model': tab['model'],
                'ids': ids,
                'id': active if active in ids else ids[0],
                }
        if action_category == 'relate':
            names = []
            Model = self.pool.get(tab['model'])
            for id_ in ids[:5]:
                names.append(str(Model(id_).rec_name))
            if len(ids) > 5:
                names.append('...')
            if names:
                action['name'] = '%s (%s)' % (
                    action.get('name') or '', ', '.join(names))
        if action.get('type') == 'ir.action.report':
            key = self.queue_report(action, data, decode_value(tab.get('context', {})))
            self.save()
            return {'report_key': key}
        return self.open_action(action, data, decode_value(tab.get('context', {})))

    def execute_report(self, action, data, extra_context=None):
        Report = self.pool.get(action['report_name'], type='report')
        context = self.context(extra_context, data)
        context['direct_print'] = action.get('direct_print', False)
        report_data = dict(data)
        report_data['action_id'] = action.get('id')
        with Transaction().set_context(context):
            extension, content, direct_print, filename = Report.execute(
                data.get('ids', []), report_data)
        mimetype = {
            'pdf': 'application/pdf',
            'csv': 'text/csv',
            'html': 'text/html',
            'txt': 'text/plain',
            'zip': 'application/zip',
            }.get(extension, 'application/octet-stream')
        response = Response(content, content_type=mimetype)
        response.headers['Content-Disposition'] = (
            '%s; filename="%s.%s"' % (
                'inline' if direct_print else 'attachment',
                filename, extension))
        response.headers['X-Cassini-Direct-Print'] = (
            'true' if direct_print else 'false')
        response.headers['X-Cassini-Report-Type'] = extension
        response.headers['X-Cassini-Printer'] = (
            base64.urlsafe_b64encode(
                str(filename or '').encode('utf-8')).decode('ascii'))
        return response

    @staticmethod
    def _csv_parameters(delimiter, quotechar):
        delimiter = delimiter or ','
        quotechar = quotechar or '"'
        if len(delimiter) != 1:
            raise ValueError(_(
                    'The CSV delimiter must be one character'))
        if len(quotechar) != 1:
            raise ValueError(_(
                    'The CSV quote character must be one character'))
        return delimiter, quotechar

    @staticmethod
    def _csv_value(value, locale_format, language):
        if value is None:
            return ''
        if isinstance(value, bytes):
            return base64.b64encode(value).decode('ascii')
        if not locale_format:
            if isinstance(value, datetime):
                return value.isoformat(sep=' ')
            if isinstance(value, (date, time)):
                return value.isoformat()
            if isinstance(value, timedelta):
                return value.total_seconds()
            if isinstance(value, bool):
                return int(value)
            return value
        if isinstance(value, datetime):
            zone = timezone.get_tzinfo(
                Transaction().context.get('timezone', 'UTC'))
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.UTC)
            return language.strftime(value.astimezone(zone).replace(
                    tzinfo=None))
        if isinstance(value, (date, time)):
            return language.strftime(value)
        if isinstance(value, timedelta):
            return format_timedelta(value, {}, {}, time_only=True)
        if isinstance(value, bool):
            return language.format('%d', int(value), grouping=True)
        if isinstance(value, (Decimal, float, int)):
            if isinstance(value, float):
                if not math.isfinite(value):
                    return str(value)
                raw = format(Decimal(str(value)), 'f')
            else:
                raw = format(value, 'f')
            if '.' in raw:
                integer, fraction = raw.split('.', 1)
                fraction = fraction.rstrip('0')
            else:
                integer, fraction = raw, ''
            formatted = language.format(
                '%d', int(integer or '0'), grouping=True)
            if fraction:
                formatted += language.decimal_point + fraction
            return formatted
        return value

    def export(
            self, tab_id, export_id=None, fields_names=None, header=True,
            records='listed', ignore_search_limit=False,
            delimiter=',', quotechar='"', locale_format=True):
        tab = self._tab(tab_id, kind='window')
        Model = self.pool.get(tab['model'])
        delimiter, quotechar = self._csv_parameters(
            delimiter, quotechar)
        export_definition = None
        if export_id:
            toolbar = decode_value(tab.get('toolbar', {}))
            export_definition = next((
                    definition
                    for definition in toolbar.get('exports', [])
                    if int(definition['id']) == int(export_id)
                    ), None)
            if not export_definition:
                raise ValueError(_('Unknown predefined export'))
        if export_definition:
            fields_names = [
                field['name']
                for field in export_definition.get('export_fields.', [])]
            header = bool(export_definition.get('header'))
            records = export_definition.get('records') or 'selected'
            ignore_search_limit = bool(
                export_definition.get('ignore_search_limit'))
            filename = export_definition['name']
        else:
            fields_names = list(fields_names or [])
            filename = tab['model'].replace('.', '_')
        if not fields_names:
            raise ValueError(_('Select at least one field'))
        if records not in {'selected', 'listed'}:
            raise ValueError(_('Unknown CSV record selection'))
        view = decode_value(tab['view'])
        context = self.context(decode_value(tab.get('context', {})))
        if not tab.get('active_only', True):
            context['active_test'] = False
        with Transaction().set_context(context):
            if records == 'selected':
                ids = self.selected_ids(tab, fallback=tab['view_type'] == 'form')
                if not ids:
                    raise ValueError(_('Select a record first'))
                rows = Model.export_data(
                    [Model(id_) for id_ in ids],
                    fields_names, header=header)
            elif view.get('field_childs'):
                ids = [
                    tab['records'][key]['id']
                    for key in tab.get('record_order', [])
                    if key in tab['records']
                    and tab['records'][key].get('id')]
                rows = Model.export_data(
                    [Model(id_) for id_ in ids],
                    fields_names, header=header)
            else:
                domain = self._update_window_counts(tab, Model, view)
                rows = Model.export_data_domain(
                    domain, fields_names,
                    offset=(
                        0 if ignore_search_limit
                        else tab.get('offset', 0)),
                    limit=(
                        None if ignore_search_limit
                        else tab.get('limit', 1000)),
                    order=decode_value(tab.get('order')),
                    header=header)
            Lang = self.pool.get('ir.lang')
            language = Lang.get(Transaction().language)
            rows = [[
                    self._csv_value(value, locale_format, language)
                    for value in row]
                for row in rows]
        output = io.StringIO()
        writer = csv.writer(
            output, delimiter=delimiter, quotechar=quotechar)
        writer.writerows(rows)
        response = Response(
            output.getvalue(), content_type='text/csv; charset=utf-8')
        response.headers['Content-Disposition'] = (
            'attachment; filename="%s.csv"' % secure_filename(filename))
        return response

    def import_csv(
            self, tab_id, content, fields_names=None, encoding='utf-8',
            skip=0, delimiter=',', quotechar='"'):
        tab = self._tab(tab_id, kind='window')
        Model = self.pool.get(tab['model'])
        delimiter, quotechar = self._csv_parameters(
            delimiter, quotechar)
        try:
            codecs.lookup(encoding)
            text = content.decode(encoding)
        except (LookupError, UnicodeDecodeError) as exception:
            raise ValueError(
                _('The CSV file could not be decoded with %(encoding)s') % {
                    'encoding': encoding,
                    }) from exception
        if text.startswith('\ufeff'):
            text = text[1:]
        rows = list(csv.reader(
                io.StringIO(text), delimiter=delimiter,
                quotechar=quotechar))
        if not rows:
            raise ValueError(_('The CSV file is empty'))
        skip = max(0, int(skip or 0))
        if fields_names:
            rows = rows[skip:]
        else:
            fields_names = rows.pop(0)
        if not fields_names or any(not name for name in fields_names):
            raise ValueError(
                _('Select at least one field to import'))
        count = Model.import_data(fields_names, rows)
        self.load_tab(tab)
        self.save()
        return tab, count

    @staticmethod
    def binary_download_response(content, filename, inline=False):
        """Build a download response for a binary field value."""
        if not isinstance(content, bytes):
            content = bytes(content) if isinstance(
                content, (bytearray, memoryview)) else b''
        filename = secure_filename(str(filename)) or 'binary'
        mimetype = mimetypes.guess_type(filename)[0]
        if inline and mimetype == 'text/html':
            # Let the browser use the iframe's inherited color scheme.
            theme_style = b'<style>:root { color-scheme: light dark; }</style>'
            head = re.search(br'</head\s*>', content, re.IGNORECASE)
            if head:
                content = (content[:head.start()] + theme_style
                    + content[head.start():])
            else:
                # HTML fragments need no full document wrapper.
                content += theme_style
        response = Response(
            content, content_type=mimetype or 'application/octet-stream')
        response.headers['Content-Disposition'] = (
            '%s; filename="%s"' % (
                'inline' if inline else 'attachment', filename))
        if inline:
            response.headers['Cache-Control'] = 'no-store'
            if mimetype == 'text/html':
                # Let Cassini read scroll offsets while keeping scripts disabled.
                response.headers['Content-Security-Policy'] = (
                    "sandbox allow-same-origin; default-src 'none'; "
                    "style-src 'unsafe-inline'; "
                    "img-src data:; base-uri 'none'; form-action 'none'")
        return response

    def binary_response(
            self, tab_id, record_key, field_name, inline=False):
        tab = self._tab(tab_id, kind='window')
        record = tab['records'][record_key]
        values = decode_value(record['values'])
        content = values.get(field_name) or b''
        Model = self.pool.get(tab['model'])
        if not isinstance(content, bytes) and record.get('id'):
            content = getattr(Model(record['id']), field_name) or b''
        view = decode_value(tab.get('view', {}))
        definition = view.get('fields', {}).get(field_name, {})
        filename_field = (
            definition.get('filename')
            or getattr(Model._fields.get(field_name), 'filename', None))
        if not filename_field:
            root = ElementTree.fromstring(view.get('arch') or '<form/>')
            for node in root.iter('field'):
                if node.attrib.get('name') == field_name:
                    filename_field = node.attrib.get('filename')
                    if filename_field:
                        break
        return self.binary_download_response(
            content, binary_filename(
                definition, values.get(filename_field),
                values.get('rec_name') or field_name),
            inline=inline)

    def state_token(self):
        raw = json.dumps(
            encode_value(self.interface.data),
            sort_keys=True, separators=(',', ':')).encode()
        return base64.urlsafe_b64encode(raw[:48]).decode()
