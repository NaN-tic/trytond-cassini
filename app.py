import codecs
import csv
import encodings.aliases
import io
import json
import mimetypes
import re
import uuid
from datetime import date, datetime, time, timedelta
from functools import wraps
from itertools import islice, product
from time import time_ns
from types import SimpleNamespace
from urllib.parse import quote, unquote, urljoin, urlsplit
from xml.etree import ElementTree

import dominate
import trytond.config as config
from dominate.tags import (
    a, article, aside, br, button, code, details, div, form, h1, h2, h3, h4,
    header, img, input_, kbd, label, li, link, main, meta, nav, option, p, pre,
    script, section, select, span, strong, summary, td, textarea, tr, ul)
from dominate.util import raw
from lxml import etree, html
from sql.conditionals import Coalesce, NullIf
from trytond.bus import Bus
from trytond.exceptions import (
    LoginException, RateLimitException, TrytonException, UserError, UserWarning)
from trytond.model import ModelStorage, fields
from trytond.model.exceptions import ValidationError
from trytond.modules.xgettext import _
from trytond.modules.voyager.voyager import Component, Endpoint
from trytond.pool import Pool, PoolMeta
from trytond.protocols.jsonrpc import JSONDecoder
from trytond.protocols.wrappers import (
    TRYTON_SESSION_COOKIE, add_auth_cookies, remove_auth_cookies)
from trytond.tools import is_instance_method
from trytond.transaction import (
    Transaction, check_access, inactive_records, without_check_access)
from trytond.url import HOSTNAME
from werkzeug.exceptions import RequestedRangeNotSatisfiable
from werkzeug.utils import redirect, send_file
from werkzeug.wrappers import Response

from . import push
from .engine import (
    RECORD_COUNT_LIMIT, CassiniEngine, calendar_navigate, decode_shared_tab, encode_shared_tab,
    menu_action_url)
from .icons import fullscreen_icon, icon, manage_accounts_icon, theme_icon, toolbox_icon
from .i18n import javascript_translations
from .search import date_format, to_local_datetime, to_server_datetime
from .state import (
    ASSET_VERSIONS, CLIENT_VERSION, Fragment, FragmentResponse, current_request,
    decode_value, encode_value,
    normalize_htmx_markup, render_state_component)
from .views import (
    ViewRenderer, WorkspaceRenderer, help_updates,
    parse_architecture, search_placeholder)
from .website import (
    WORKSPACE_COOKIE, bind_workspace, cassini_session_id, remember_workspace)
from .markdown_view import markdown_div, widget_key
from .widgets import (
    HierarchyWidget, WidgetRenderer, binary_filename, dict_keys, dom_id,
    list_layout_picker, tree_column_keys)

APP_TYPE = 'cassini'
STATIC = '/cassini-static'
ASSET_URLS = {
    name: f'{STATIC}/{name}?v={version}'
    for name, version in ASSET_VERSIONS.items()}
DASHBOARD_SHARE = re.compile(r'dashboard-([1-9][0-9]{0,17})')
HELP_ICONS = '/cassini-help-icons/'
CSV_ENCODINGS = tuple(sorted({
        name.replace('_', '-')
        for name in (
            list(encodings.aliases.aliases)
            + list(encodings.aliases.aliases.values())
            + ['utf-8', 'utf-8-sig', 'cp1252'])
        if name
        }))


def optional_model(name):
    try:
        return Pool().get(name)
    except KeyError:
        return None


def is_htmx_request():
    request = current_request()
    return bool(request and request.headers.get('HX-Request'))


def login_redirect_target(target):
    """Allow login to return only to an internal shared-tab URL."""
    Shell = Pool().get('cassini.shell')
    if not target or not isinstance(target, str):
        return Shell.url()
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        return Shell.url()
    payload = parsed.path.rsplit('/', 1)[-1]
    if (not payload
            or re.fullmatch(r'[A-Za-z0-9_-]+', payload) is None):
        return Shell.url()
    ShareTab = Pool().get('cassini.share.tab')
    expected = ShareTab.url(payload=payload)
    return expected if parsed.path == expected else Shell.url()


def field_attributes(view, name, *, root=None, temporal_part=None, editor=None):
    if root is None:
        root = parse_architecture(view)

    if editor and root.tag == 'tree':
        request = current_request()
        target = request.headers.get('HX-Target') if request else None
        for node, _key, occurrence in tree_column_keys(root):
            if (node.get('name') == name
                    and target == editor.field_id(name, node.attrib, occurrence)
                    and (not temporal_part or node.get('widget') == temporal_part)):
                return dict(node.attrib)

    def find(node, columns):
        try:
            columns = max(1, int(node.attrib.get('col', columns)))
        except (TypeError, ValueError):
            pass
        for child in node:
            if child.tag == 'field' and child.attrib.get('name') == name:
                if temporal_part in {'date', 'time'} and child.get('widget') != temporal_part:
                    continue
                attributes = dict(child.attrib)
                attributes['_columns'] = columns
                return attributes
            attributes = find(child, columns)
            if attributes is not None:
                return attributes
        return None

    attributes = find(root, root.attrib.get('col', 4))
    if attributes is not None:
        return attributes
    if temporal_part:
        raise ValueError(_('Unknown field %s') % name)
    return {}


def field_layout_attributes(view, root, names):
    """Compute each affected container's grid once, as in form_children."""
    pending = set(names)
    result = {}
    if root.tag != 'form' or not pending:
        return result
    for node in root.iter():
        if not any(child.tag == 'field' and child.get('name') in pending
                for child in node):
            continue
        columns = ViewRenderer.form_columns(node, node.get('col', 4))
        row_start = 2 if node is root and root.get('scan_code') else 1
        for _index, child, attributes in ViewRenderer.form_grid(
                node, view, columns, row_start):
            name = child.get('name')
            if child.tag != 'field' or name not in pending:
                continue
            attributes['_columns'] = columns
            attributes['_layout_style'] = ViewRenderer.form_layout_style(
                attributes, columns)
            result.setdefault(name, []).append(attributes)
            if (attributes.get('widget') in {'date', 'time'}
                    and view['fields'][name].get('type') in {'datetime', 'timestamp'}):
                # A second part may be in a different form group.
                continue
            pending.remove(name)
            if not pending:
                return result
    return result


def form_field_changes(previous, current, changed):
    """Compare PYSON states even for fields whose values did not change."""
    view = current.view
    root = current.root
    attributes_by_name = {}
    for node in root.iter('field'):
        name = node.attrib.get('name')
        if name in view.get('fields', {}):
            attributes_by_name.setdefault(name, node.attrib)
    changed_states = set()
    changed = list(changed)
    changed_names = set(changed)
    for name, attributes in attributes_by_name.items():
        definition = view['fields'][name]
        if (changed_names - {name} and definition.get('type') == 'one2many'
                and definition.get('views') and definition.get('relation_field')
                and '_parent_' + definition.get('relation_field', '') in str(
                    definition['views'])):
            changed_states.add(name)
        elif (changed_names.intersection(definition.get('autocomplete', []))
                or changed_names.intersection(definition.get('selection_change_with', []))
                or attributes.get('help_field') in changed_names
                or definition.get('datetime_field') in changed_names
                or (definition.get('size') is not None
                    and previous.evaluate(definition['size'])
                    != current.evaluate(definition['size']))
                or (attributes.get('spell') and previous.evaluate(attributes['spell'])
                    != current.evaluate(attributes['spell']))
                or (definition.get('type') in {
                        'dict', 'selection', 'multiselection', 'reference',
                        'many2one', 'one2one'}
                    and (previous.evaluate(definition.get('context'))
                        != current.evaluate(definition.get('context'))
                        or previous.evaluate(definition.get('domain'))
                        != current.evaluate(definition.get('domain'))
                        or previous.screen_domain(name) != current.screen_domain(name)))):
            changed_states.add(name)
        elif ((definition.get('states') or attributes.get('states'))
                and previous.states(definition, attributes)
                != current.states(definition, attributes)):
            changed_states.add(name)
    if root.tag == 'tree':
        for node in root.findall('field'):
            name = node.get('name')
            if name not in attributes_by_name:
                continue
            definition = view['fields'][name]
            if (node.get('states') and previous.states(definition, node.attrib)
                    != current.states(definition, node.attrib)):
                changed_states.add(name)
            if node.get('icon') in changed_names:
                changed_states.add(name)
            for affix in node:
                source = affix.get('name', name)
                field = view['fields'].get(source, {})
                if (source in changed_names or affix.get('icon') in changed_names
                        or previous.states(field, affix.attrib)[2]
                        != current.states(field, affix.attrib)[2]):
                    changed_states.add(name)
    visible = [name for name in changed if name in attributes_by_name]
    visible.extend(name for name in attributes_by_name
        if name in changed_states and name not in visible)
    return visible, changed_states


def form_field_fragments(renderer, names, *, preserve=None):
    fragments = []
    if renderer.root.tag == 'tree':
        if not names:
            return fragments
        target = current_request().headers.get('HX-Target') if preserve else None
        columns = ViewRenderer(None).tree_columns(
            renderer.tab, renderer.root, renderer.view)[1]
        expanded = renderer.pool.get('cassini.expanded.tree').is_expanded(renderer.view)
        for node, _key, occurrence in tree_column_keys(renderer.root):
            name = node.get('name')
            if name not in names or node not in columns:
                continue
            if (name == preserve
                    and target == renderer.field_id(name, node.attrib, occurrence)):
                continue
            cell = renderer.tree_content(node, occurrence, editable=True, expanded=expanded)
            fragments.append(Fragment(cell['id'], cell))
        return fragments
    layout = field_layout_attributes(renderer.view, renderer.root, names)
    for name in names:
        if name == preserve:
            continue
        for attributes in layout.get(name) or [field_attributes(
                renderer.view, name, root=renderer.root)]:
            field = renderer.render(name, attributes)
            fragments.append(Fragment(field['id'], field))
    return fragments


def relation_source(
        engine, tab_id, record_key, field_name, *, field_type=None,
        allow_reference=False):
    if tab_id == 'preferences':
        if not engine.interface.data.get('preferences_open'):
            raise ValueError(_('Preferences are not open'))
        if record_key != str(Transaction().user):
            raise ValueError(_('Unknown preference record'))
        User = Pool().get('res.user')
        view = User.get_preferences_fields_view()
        state = engine.interface.component('preferences')
        tab = {
            'id': 'preferences',
            'kind': 'preferences',
            'model': 'res.user',
            'pages': state.setdefault('pages', {}),
            'screen_width': engine.interface.data.get('screen_width'),
            }
        record = {
            'key': record_key,
            'id': Transaction().user,
            'values': decode_value(state.get('values', {})),
            'x2many': state.setdefault('x2many', {}),
            }
        endpoint = 'preferences'
        editable = True
    else:
        tab = engine.interface.get_tab(tab_id)
        if not tab:
            raise ValueError(_('Unknown record'))
        view = decode_value(tab.get('view', {}))
        if tab.get('resource_relation'):
            if record_key != 'resource':
                raise ValueError(_('Unknown record'))
            record = tab.get('records', {}).get(record_key)
            definition = view.get('fields', {}).get(field_name)
            if not record or not definition:
                raise ValueError(_('Unknown relation field'))
            field = fields.One2Many(
                definition['relation'], definition.get('relation_field'),
                definition.get('string'))
            renderer = WidgetRenderer(
                tab, record, view,
                editable=engine.interface.window_access(tab).get('write', True),
                endpoint='record')
            return (
                tab, record, view, renderer, Pool().get(tab['model']), field,
                'record')
        if record_key == 'context' and tab.get('context_form'):
            tab = tab['context_form']
            view = decode_value(tab['view'])
            record = tab['record']
            endpoint = 'context'
            editable = True
        elif tab.get('kind') == 'wizard':
            if record_key != 'wizard':
                raise ValueError(_('Unknown record'))
            tab['model'] = view.get('model')
            record = {
                'key': 'wizard',
                'id': None,
                'values': decode_value(tab.get('values', {})),
                'x2many': tab.setdefault('x2many', {}),
                }
            endpoint = 'wizard'
            editable = True
        elif (
                tab.get('kind') == 'window'
                and record_key in tab.get('records', {})):
            record = tab['records'][record_key]
            endpoint = 'record'
            access = engine.interface.window_access(tab)
            editable = (
                access.get('create', True)
                if record.get('new') else access.get('write', True))
        else:
            raise ValueError(_('Unknown record'))
    definition = view.get('fields', {}).get(field_name)
    Parent = Pool().get(tab['model'])
    field = Parent._fields.get(field_name)
    dynamic = (endpoint == 'wizard' and field is None and definition
        and definition.get('type') == 'many2one' and definition.get('relation'))
    if dynamic:
        field = fields.Many2One(definition['relation'], definition['string'])
    if allow_reference and field and field._type == 'reference':
        field_type = 'reference'
    if field_type:
        if not definition or not field or field._type != field_type:
            raise ValueError(_('Unknown field %s') % field_name)
    elif (
            not definition
            or not definition.get('relation')
            or not field
            or field._type not in {
                'many2one', 'one2one', 'one2many', 'many2many'}):
        raise ValueError(_('Unknown relation field'))
    Access = Pool().get('ir.model.access')
    readable = (Access.check(field.model_name, mode='read', raise_exception=False)
        if dynamic else Access.check_relation(Parent.__name__, field_name))
    if not readable:
        raise ValueError(_('This relation is not readable'))
    renderer = WidgetRenderer(
        tab, record, view, editable=editable, endpoint=endpoint)
    return tab, record, view, renderer, Parent, field, endpoint


def embedded_form_renderer(
        engine, tab_id, record_key, name, item, *, current=False):
    tab, record, view, parent, _Parent, field, _endpoint = x2many_source(
        engine, tab_id, record_key, name)
    if (not item or field._type not in parent.x2many_widgets
            or not current and field._type != 'one2many'):
        raise ValueError(_('Unknown relation field'))
    definition = view['fields'][name]
    attributes = field_attributes(view, name)
    access = parent.model_access(definition['relation'])
    if not access['read'] or not attributes:
        raise ValueError(_('Unknown relation field'))
    modes, state = parent.x2many_state(record, name, field._type, attributes)
    child_view, rows = parent.x2many_rows(
        definition, attributes, parent.values.get(name), state,
        state.get('view', modes[0]) if current or state.get('view') == 'list-form'
        else 'form', item_key=item)
    row = next((r for r in rows if r['key'] == item), None)
    if row is None and (rows or item != 'empty'):
        raise ValueError(_('Unknown related record'))
    readonly = (
        not parent.editable or parent.states(definition, attributes)[0]
        or decode_value(tab.get('context', {})).get('_datetime'))
    return parent.x2many_form_renderer(
        name, definition, child_view, row, readonly, access)


def relation_input_source(
        engine, tab_id, record_key, field_name, *, field_type=None,
        search=False):
    if not record_key.startswith('child~'):
        return relation_source(engine, tab_id, record_key, field_name,
            field_type=field_type, allow_reference=not field_type)
    if record_key.count('~') != 3:
        raise ValueError(_('Unknown related record'))
    _prefix, parent_key, name, item = record_key.split('~')
    renderer = embedded_form_renderer(
        engine, tab_id, parent_key, name, item, current=True)
    field = renderer.Model._fields.get(field_name)
    kinds = ({field_type} if field_type else renderer.relation_widgets | {'reference'})
    if search and field and field._type == 'many2many':
        if not Pool().get('ir.model.access').check_relation(
                renderer.Model.__name__, field_name):
            raise ValueError(_('This relation is not readable'))
        kinds = kinds | {'many2many'}
    if (not field or field._type not in kinds
            or field_name not in renderer.view['fields']):
        raise ValueError(_('Unknown relation field'))
    return (renderer.tab, renderer.record, renderer.view, renderer,
        renderer.Model, field, 'x2many')


def x2many_source(engine, tab_id, record_key, field_name, *, popup=False):
    if not record_key.startswith('nested~'):
        return relation_source(engine, tab_id, record_key, field_name)

    # Resolve the row through the parent relation, never by an arbitrary ID.
    _prefix, parent_key, name, item = record_key.split('~')
    renderer = embedded_form_renderer(
        engine, tab_id, parent_key, name, item, current=True)
    field = renderer.Model._fields.get(field_name)
    definition = renderer.view['fields'].get(field_name, {})
    if (not field or field._type not in {'one2many', 'many2many'}
            or not definition.get('relation')
            or not renderer.model_access(definition['relation'])['read']):
        raise ValueError(_('Unknown relation field'))
    if not popup or field._type != 'one2many':
        renderer.editable = False
    return (renderer.tab, renderer.record, renderer.view, renderer,
        renderer.Model, field, 'nested')


def checked_relation_dialog(engine, dialog, tab, record, field):
    """Only act on the child currently shown for this parent field."""
    child = engine.interface.active_tab
    origin = (child or {}).get('relation_origin', {})
    if (not child or child['id'] != dialog or not child.get('relation_draft')
            or origin.get('readonly')
            or not child.get('relation_navigation')
            or origin.get('tab') != tab or origin.get('record') != record
            or origin.get('field') != field):
        raise ValueError(_('Unknown related record'))
    return child


def store_relation_values(engine, endpoint, tab, record, field, values):
    """Restore row keys and draft values after on_change."""
    if endpoint == 'record':
        target = record
    elif endpoint == 'wizard':
        target = tab
    else:
        target = engine.interface.component('preferences')
    stored = decode_value(target.get('values', {}))
    stored[field] = values
    target['values'] = encode_value(stored)


def update_relation_source(
        engine, tab_id, record_key, field_name, view, endpoint, value,
        *, changed=None):
    tab = engine.interface.get_tab(tab_id)
    if tab and tab.get('resource_relation'):
        record = tab.get('records', {}).get(record_key)
        if not record:
            raise ValueError(_('Unknown record'))
        values = decode_value(record.get('values', {}))
        values[field_name] = value
        record['values'] = encode_value(values)
        engine.save()
        return relation_source(engine, tab_id, record_key, field_name,
            allow_reference=True)
    if endpoint == 'preferences':
        engine.update_preference(view, field_name, value)
    elif endpoint == 'context':
        engine.update_context_field(tab_id, field_name, value)
    elif endpoint == 'wizard':
        engine.update_wizard_field(tab_id, field_name, value)
    else:
        _stored, fields_changed = engine.update_field(
            tab_id, record_key, field_name, value,
            field_attributes(view, field_name))
        if changed is not None:
            changed.update(fields_changed)
    return relation_source(engine, tab_id, record_key, field_name,
        allow_reference=True)


def html_response(tag, headers=None):
    markup = normalize_htmx_markup(tag.render(pretty=False))
    return Response(markup, content_type='text/html', headers=headers)


def screen_response(engine, tab, all_out_of_band=False):
    renderer = ViewRenderer(engine.interface)
    fragments = [Fragment('screen-' + tab['id'], renderer.screen(tab))]
    if engine.initial_tab_strip != engine.tab_strip_state():
        fragments.append(Fragment('workspace-tabs',
                WorkspaceRenderer(engine.interface).tabs()))
    return FragmentResponse.response(fragments, stream=True,
        all_out_of_band=all_out_of_band)


def toolbar_state_fragments(interface, tab, *, view=None, root=None):
    if tab.get('relation_modal'):
        return []
    if tab.get('document_tree'):
        return [Fragment('toolbar-heading-state-' + tab['id'],
                ViewRenderer(interface).document_selection(tab))]
    heading, actions = ViewRenderer(interface).toolbar(
        tab, state_only=True, view=view, root=root)
    return [
        Fragment('toolbar-heading-state-' + tab['id'], heading),
        Fragment('toolbar-actions-state-' + tab['id'], actions),
        ]


def tree_selection_fragments(interface, tab):
    # Row clicks and checkboxes update the selection locally. Preserve the
    # table, its scroll position and any active editable cells.
    renderer = ViewRenderer(interface)
    view = decode_value(tab.get('view', {}))
    root = parse_architecture(view)
    _all_columns, columns, multiple_buttons = renderer.tree_columns(tab, root, view)
    fragments = toolbar_state_fragments(interface, tab, view=view, root=root)
    if multiple_buttons:
        fragments.append(Fragment(
                'tree-multiple-actions-' + tab['id'],
                renderer.tree_multiple_actions(
                    tab, view, multiple_buttons, root)))
    fragments.extend(tree_total_fragments(renderer, tab, view, root, columns))
    return fragments


def tree_total_fragments(renderer, tab, view, root, columns=None, changed=None):
    if changed is not None and not any(
            node.get('name') in changed and node.get('sum')
            for node in root.iter('field')):
        return []
    if columns is None:
        _, columns, _ = renderer.tree_columns(tab, root, view)
    fragments = []
    if any(
            node.tag == 'field'
            and (changed is None or node.get('name') in changed)
            and str(node.attrib.get('sum', '0')).lower()
            in {'1', 'true', 'yes'}
            for node in columns):
        total_row = renderer.tree_total_row(
            tab, view, columns, root=root, out_of_band=True)
        fragments.append(Fragment(
                '', '<template>%s</template>'
                % normalize_htmx_markup(total_row.render())))
    return fragments


def screen_and_close_modal_response(engine, tab):
    renderer = ViewRenderer(engine.interface)
    return FragmentResponse.response([
            Fragment('screen-' + tab['id'], renderer.screen(tab)),
            Fragment(
                'workspace-tabs',
                WorkspaceRenderer(engine.interface).tabs()),
            Fragment(
                'modal',
                div(id='modal', cls='vs-modal-host')),
            ], stream=True)


def workspace_response(
        engine, headers=None, extra_fragments=None, all_out_of_band=False):
    headers = dict(headers or {})
    if engine.pending_downloads:
        triggers = json.loads(headers.get('HX-Trigger', '{}'))
        Download = Pool().get('cassini.report.download')
        triggers['voyager-download'] = {'urls': [
                Download.url(key=key) for key in engine.pending_downloads]}
        headers['HX-Trigger'] = json.dumps(triggers)
        engine.pending_downloads.clear()
    if engine.open_urls:
        triggers = json.loads(headers.get('HX-Trigger', '{}'))
        triggers['cassini-open-url'] = {
            'urls': list(engine.open_urls),
            }
        engine.open_urls.clear()
        headers['HX-Trigger'] = json.dumps(triggers)
    fragments = [
        Fragment(
            'workspace',
            WorkspaceRenderer(engine.interface).render(
                include_tabs=False)),
        Fragment(
            'workspace-tabs',
            WorkspaceRenderer(engine.interface).tabs()),
        ]
    if engine.opened_conversation:
        shell = Pool().get('cassini.shell')(render=False)
        fragments.append(Fragment('sidebar-host',
                shell.sidebar(engine.interface.component('shell'))))
    fragments.extend(extra_fragments or [])
    return FragmentResponse.response(
        fragments, stream=True, headers=headers,
        all_out_of_band=all_out_of_band)


def active_workspace_url(engine):
    active = engine.interface.active_tab
    if active and active['kind'] == 'dashboard' and not active.get('context'):
        return Pool().get('cassini.share.tab').url(
            payload='dashboard-%d' % active['dashboard'])
    if active:
        return Pool().get('cassini.activate.tab').url(
            tab=active['id'])
    return Pool().get('cassini.shell').url()


def revision_dialog(tab):
    CloseRevisions = Pool().get('cassini.close.revisions')
    SetRevision = Pool().get('cassini.set.revision')
    revisions = decode_value(tab.get('revisions', []))
    with div(
            cls='vs-modal-backdrop',
            data_close_url=CloseRevisions.url(tab=tab['id'])) as backdrop:
        with section(
                role='dialog', aria_modal='true',
                aria_labelledby='revisions-title',
                cls='vs-modal vs-resizable-dialog'):
            h2(_('Revisions'), id='revisions-title')
            with ul(cls='vs-revision-list'):
                with li():
                    button(
                        _('Current values'), type='button',
                        cls='vs-link-button',
                        hx_post=SetRevision.url(
                            tab=tab['id'], revision='current'),
                        hx_target='#workspace',
                        hx_swap='outerHTML')
                for index, revision in enumerate(revisions):
                    timestamp, _record_id, user = revision
                    with li():
                        button(
                            '%s — %s' % (timestamp, user or ''),
                            type='button', cls='vs-link-button',
                            hx_post=SetRevision.url(
                                tab=tab['id'], revision=str(index)),
                            hx_target='#workspace',
                            hx_swap='outerHTML')
            with div(cls='vs-dialog-actions'):
                button(
                    _('Close'), type='button', cls='vs-button',
                    hx_post=CloseRevisions.url(tab=tab['id']),
                    hx_target='#modal',
                    hx_swap='innerHTML')
    return backdrop


def csv_tab(engine, tab_id):
    tab = engine.interface.get_tab(tab_id)
    if not tab or tab.get('kind') != 'window':
        raise ValueError(_('Unknown tab'))
    return tab


def csv_field_label(Model, field_name):
    try:
        return Model._convert_field_names([field_name.split('/')])[0]
    except (AttributeError, KeyError, TypeError, ValueError):
        return field_name


def csv_resolve_model(Model, path, import_=False):
    if not path:
        return Model
    for item in path.split('/'):
        name = item.split(':lang=', 1)[0]
        if name.endswith('.translated'):
            name = name[:-len('.translated')]
        field = Model._fields.get(name)
        if not field or not hasattr(field, 'get_target'):
            raise ValueError(
                _('Unknown CSV field "%(field)s"') % {'field': path})
        if import_ and field._type != 'one2many':
            raise ValueError(_(
                    'Only one-to-many fields can be expanded for import'))
        Model = field.get_target()
    return Model


def csv_field_definitions(engine, tab, Model):
    context = engine.context(decode_value(tab.get('context', {})))
    with Transaction().set_context(context):
        return Model.fields_get()


def csv_languages():
    Lang = Pool().get('ir.lang')
    return Lang.search([('translatable', '=', True)], order=[('name', 'ASC')])


def csv_relation_host(tab_id, kind, path):
    return 'csv-fields-%s-%s-%s' % (
        kind, tab_id, dom_id(path))


def csv_field_nodes(engine, tab, kind, Model=None, prefix=''):
    Root = Pool().get(tab['model'])
    if Model is None:
        Model = csv_resolve_model(
            Root, prefix.rstrip('/'), import_=kind == 'import')
    definitions = csv_field_definitions(engine, tab, Model)
    languages = csv_languages()
    CSVRelationFields = Pool().get('cassini.csv.relation.fields')
    result = []
    ordered = sorted(
        definitions.items(),
        key=lambda item: (item[1].get('string') or item[0]).casefold())
    for name, definition in ordered:
        if kind == 'import' and definition.get('readonly') and name != 'id':
            continue
        path = prefix + name
        field_type = definition.get('type')
        relation = definition.get('relation')
        expandable = bool(
            relation and (
                kind == 'export' or field_type == 'one2many'))
        translated = bool(definition.get('translate'))
        with li(cls='vs-csv-field') as item:
            with div(cls='vs-csv-field-row'):
                if expandable or translated:
                    expand = button(
                        '›', type='button',
                        cls='vs-csv-field-expander',
                        aria_label=_('Expand field'),
                        data_csv_expand='true')
                    if expandable:
                        expand['hx-get'] = CSVRelationFields.url(
                            tab=tab['id'], kind=kind, path=path)
                        expand['hx-target'] = '#' + csv_relation_host(
                            tab['id'], kind, path)
                        expand['hx-swap'] = 'outerHTML'
                        expand['hx-trigger'] = 'click once'
                else:
                    span('', cls='vs-csv-field-expander-spacer')
                button(
                    definition.get('string') or name,
                    type='button', cls='vs-csv-field-choice',
                    title=csv_field_label(Root, path),
                    data_csv_field_choice='true',
                    data_csv_field=path,
                    data_csv_label=csv_field_label(Root, path))
            if expandable:
                ul(
                    id=csv_relation_host(tab['id'], kind, path),
                    cls='vs-csv-field-children', hidden=True)
            elif translated:
                with ul(
                        id=csv_relation_host(tab['id'], kind, path),
                        cls='vs-csv-field-children', hidden=True):
                    for language in languages:
                        language_path = '%s:lang=%s' % (
                            path, language.code)
                        with li(cls='vs-csv-field'):
                            with div(cls='vs-csv-field-row'):
                                span(
                                    '',
                                    cls='vs-csv-field-expander-spacer')
                                button(
                                    language.name, type='button',
                                    cls='vs-csv-field-choice',
                                    title=csv_field_label(
                                        Root, language_path),
                                    data_csv_field_choice='true',
                                    data_csv_field=language_path,
                                    data_csv_label=csv_field_label(
                                        Root, language_path))
        result.append(item)
        if kind == 'export' and field_type == 'selection':
            translated_path = path + '.translated'
            with li(cls='vs-csv-field') as translated_item:
                with div(cls='vs-csv-field-row'):
                    span('', cls='vs-csv-field-expander-spacer')
                    button(
                        _('%(field)s (string)') % {
                            'field': definition.get('string') or name},
                        type='button', cls='vs-csv-field-choice',
                        data_csv_field_choice='true',
                        data_csv_field=translated_path,
                        data_csv_label=csv_field_label(
                            Root, translated_path))
            result.append(translated_item)
        elif kind == 'export' and field_type == 'reference':
            for suffix, label_ in (
                    ('.translated', _('%(field)s (model name)') % {
                            'field': definition.get('string') or name}),
                    ('/rec_name', _('%(field)s/Record Name') % {
                            'field': definition.get('string') or name})):
                reference_path = path + suffix
                with li(cls='vs-csv-field') as reference_item:
                    with div(cls='vs-csv-field-row'):
                        span('', cls='vs-csv-field-expander-spacer')
                        button(
                            label_, type='button',
                            cls='vs-csv-field-choice',
                            data_csv_field_choice='true',
                            data_csv_field=reference_path,
                            data_csv_label=csv_field_label(
                                Root, reference_path))
                result.append(reference_item)
    return result


def csv_selected_fields(tab, fields_names, labels=None):
    labels = labels or {}
    with ul(
            id='csv-selected-fields-' + tab['id'],
            cls='vs-csv-selected-fields',
            data_csv_selected_list='true') as selected:
        for field_name in fields_names:
            with li(
                    cls='vs-csv-selected-field', draggable='true',
                    data_csv_selected_field=field_name):
                icon('drag')
                span(
                    labels.get(field_name) or csv_field_label(
                        Pool().get(tab['model']), field_name))
                input_(
                    type='hidden', name='fields', value=field_name)
    return selected


def csv_export_definitions(tab):
    Export = Pool().get('ir.export')
    return Export.get(tab['model'], [
            'name', 'header', 'records', 'ignore_search_limit',
            'export_fields.name'])


def csv_export_initial_fields(tab):
    Model = Pool().get(tab['model'])
    view = decode_value(tab.get('view', {}))
    result = []
    for name, definition in view.get('fields', {}).items():
        if name not in Model._fields:
            continue
        if definition.get('type') == 'selection':
            name += '.translated'
        elif definition.get('type') == 'reference':
            result.extend([name + '.translated', name + '/rec_name'])
            continue
        if name not in result:
            result.append(name)
    return result


def csv_export_profile_data(tab, definition):
    fields_names = [
        line['name']
        for line in definition.get('export_fields.', [])]
    return {
        'id': definition['id'],
        'name': definition['name'],
        'header': bool(definition.get('header')),
        'records': definition.get('records') or 'selected',
        'ignore_search_limit': bool(
            definition.get('ignore_search_limit')),
        'fields': [{
                'name': name,
                'label': csv_field_label(
                    Pool().get(tab['model']), name),
                } for name in fields_names],
        }


def csv_dialog(engine, tab, kind):
    ExportRecords = Pool().get('cassini.export.records')
    ImportRecords = Pool().get('cassini.import.records')
    Autodetect = Pool().get('cassini.csv.import.autodetect')
    SaveExport = Pool().get('cassini.csv.export.save')
    DeleteExport = Pool().get('cassini.csv.export.delete')
    CloseDialog = Pool().get('cassini.csv.dialog.close')
    form_id = 'csv-%s-form-%s' % (kind, tab['id'])
    if kind == 'export':
        title = _('CSV Export: %(name)s') % {'name': tab['title']}
        fields_names = csv_export_initial_fields(tab)
        action = ExportRecords.url(tab=tab['id'])
    else:
        title = _('CSV Import: %(name)s') % {'name': tab['title']}
        fields_names = []
        action = ImportRecords.url(tab=tab['id'])
    with div(
            cls='vs-modal-backdrop',
            data_close_url=CloseDialog.url(tab=tab['id'])) as backdrop:
        with section(
                role='dialog', aria_modal='true',
                aria_labelledby='csv-dialog-title-' + tab['id'],
                cls='vs-modal vs-resizable-dialog vs-csv-dialog'):
            with form(
                    id=form_id, action=action,
                    method='get' if kind == 'export' else 'post',
                    enctype=(
                        'multipart/form-data'
                        if kind == 'import' else None),
                    data_csv_dialog=kind) as csv_form:
                if kind == 'import':
                    csv_form['hx-post'] = action
                    csv_form['hx-target'] = '#screen-' + tab['id']
                    csv_form['hx-swap'] = 'outerHTML'
                    csv_form['hx-encoding'] = 'multipart/form-data'
                h2(title, id='csv-dialog-title-' + tab['id'])
                with div(cls='vs-csv-fields-layout'):
                    with section(cls='vs-csv-fields-panel'):
                        h3(_('All Fields'))
                        with ul(cls='vs-csv-all-fields'):
                            csv_field_nodes(engine, tab, kind)
                    with div(cls='vs-csv-field-actions'):
                        with button(
                                type='button', cls='vs-button',
                                data_csv_add='true'):
                            icon('add')
                            span(_('Add'))
                        with button(
                                type='button', cls='vs-button',
                                data_csv_remove='true'):
                            icon('remove')
                            span(_('Remove'))
                        with button(
                                type='button', cls='vs-button',
                                data_csv_clear='true'):
                            icon('clear')
                            span(_('Clear'))
                        if kind == 'import':
                            with button(
                                    type='button', cls='vs-button',
                                    hx_post=Autodetect.url(tab=tab['id']),
                                    hx_include='closest form',
                                    hx_encoding='multipart/form-data',
                                    hx_target=(
                                        '#csv-selected-fields-'
                                        + tab['id']),
                                    hx_swap='outerHTML'):
                                icon('search')
                                span(_('Auto-Detect'))
                        else:
                            with button(
                                    type='button', cls='vs-button',
                                    hx_post=SaveExport.url(tab=tab['id']),
                                    hx_include='closest form',
                                    hx_target='#modal',
                                    hx_swap='innerHTML'):
                                icon('save')
                                span(_('Save Export'))
                            with button(
                                    type='submit', cls='vs-button',
                                    formtarget='_blank'):
                                icon('public')
                                span(_('URL Export'))
                            with button(
                                    type='button', cls='vs-button',
                                    hx_post=DeleteExport.url(tab=tab['id']),
                                    hx_include='closest form',
                                    hx_target='#modal',
                                    hx_swap='innerHTML'):
                                icon('delete')
                                span(_('Delete Export'))
                    with section(cls='vs-csv-fields-panel'):
                        h3(_('Fields Selected'))
                        csv_selected_fields(tab, fields_names)
                if kind == 'export':
                    profiles = csv_export_definitions(tab)
                    with div(cls='vs-csv-chooser'):
                        with label(cls='vs-field'):
                            span(_('Export Name'), cls='vs-label')
                            input_(
                                type='text', name='export_name',
                                cls='vs-input', autocomplete='off')
                        input_(type='hidden', name='profile_id', value='')
                        with label(cls='vs-field'):
                            span(_('Export'), cls='vs-label')
                            with select(name='records', cls='vs-input'):
                                option(
                                    _('Selected Records'),
                                    value='selected', selected=(
                                        bool(tab.get('selected')) or None))
                                option(
                                    _('Listed Records'),
                                    value='listed', selected=(
                                        not tab.get('selected') or None))
                        with label(cls='vs-check-label'):
                            input_(
                                type='checkbox', name='ignore_search_limit')
                            span(_('Ignore search limit'))
                    with section(cls='vs-csv-profiles'):
                        h3(_('Predefined Exports'))
                        with ul(cls='vs-csv-profile-list'):
                            for definition in profiles:
                                profile = csv_export_profile_data(
                                    tab, definition)
                                with li():
                                    button(
                                        definition['name'], type='button',
                                        cls='vs-csv-profile',
                                        data_csv_profile=json.dumps(profile))
                else:
                    with div(cls='vs-csv-chooser'):
                        with label(cls='vs-field'):
                            span(_('File to Import'), cls='vs-label')
                            input_(
                                type='file', name='file', required=True,
                                accept='.csv,text/csv', cls='vs-input')
                with details(cls='vs-csv-parameters'):
                    summary(_('CSV Parameters'))
                    with div(cls='vs-csv-parameter-fields'):
                        if kind == 'import':
                            with label(cls='vs-field'):
                                span(_('Encoding'), cls='vs-label')
                                with select(name='encoding', cls='vs-input'):
                                    for encoding in CSV_ENCODINGS:
                                        option(
                                            encoding, value=encoding,
                                            selected=(
                                                encoding == 'utf-8'
                                                or None))
                            with label(cls='vs-field'):
                                span(
                                    _('Lines to Skip'),
                                    cls='vs-label')
                                input_(
                                    type='number', min='0', value='0',
                                    name='skip', cls='vs-input')
                        else:
                            with label(cls='vs-check-label'):
                                input_(
                                    type='checkbox', name='locale',
                                    checked=True)
                                span(_('Use locale format'))
                            with label(cls='vs-check-label'):
                                input_(
                                    type='checkbox', name='header',
                                    checked=True)
                                span(_('Add Field Names'))
                        with label(cls='vs-field vs-csv-character'):
                            span(_('Delimiter'), cls='vs-label')
                            input_(
                                type='text', maxlength='1', required=True,
                                value=',', name='delimiter', cls='vs-input')
                        with label(cls='vs-field vs-csv-character'):
                            span(_('Quote Char'), cls='vs-label')
                            input_(
                                type='text', maxlength='1', required=True,
                                value='"', name='quotechar', cls='vs-input')
                with div(cls='vs-dialog-actions'):
                    button(
                        (_('Close')
                            if kind == 'export' else _('Cancel')),
                        type='button', cls='vs-button',
                        hx_post=CloseDialog.url(tab=tab['id']),
                        hx_target='#modal', hx_swap='innerHTML')
                    button(
                        (_('Save As...')
                            if kind == 'export' else _('Import')),
                        type='submit', cls='vs-button vs-button-primary')
    return backdrop


def csv_import_path(engine, tab, header):
    Root = Pool().get(tab['model'])
    Model = Root
    path = []
    parts = header.split('/')
    languages = csv_languages()
    for index, part in enumerate(parts):
        definitions = csv_field_definitions(engine, tab, Model)
        name = part.split(':lang=', 1)[0]
        language = (
            part.split(':lang=', 1)[1]
            if ':lang=' in part else None)
        definition = definitions.get(name)
        if definition is None:
            match = None
            for candidate, candidate_definition in definitions.items():
                label_ = candidate_definition.get('string') or candidate
                if part in {candidate, label_}:
                    match = (candidate, None)
                    break
                if candidate_definition.get('translate'):
                    for lang in languages:
                        if part == '%s (%s)' % (label_, lang.name):
                            match = (candidate, lang.code)
                            break
                    if match:
                        break
            if not match:
                raise ValueError(
                    _('Unknown column header "%(header)s"') % {
                        'header': header})
            name, language = match
            definition = definitions[name]
        if definition.get('readonly') and name != 'id':
            raise ValueError(
                _('The field "%(field)s" is read-only') % {
                    'field': definition.get('string') or name})
        value = name
        if language:
            if not definition.get('translate'):
                raise ValueError(
                    _('Unknown column header "%(header)s"') % {
                        'header': header})
            value += ':lang=' + language
        path.append(value)
        if index < len(parts) - 1:
            if definition.get('type') != 'one2many':
                raise ValueError(_(
                        'Only one-to-many fields can be expanded for import'))
            Model = Model._fields[name].get_target()
    return '/'.join(path)


def message_response(message, description='', level='error'):
    with div(
            id='notifications', cls='vs-notifications',
            hx_swap_oob='outerHTML:#notifications',
            aria_live='polite') as host:
        with div(
                cls='vs-notice vs-notice-' + level,
                role='alert'):
            p(message)
            if description:
                p(description, cls='vs-muted')
    return html_response(host, {'HX-Reswap': 'none'})


def has_unsaved_changes(tab, form_only=False):
    if not tab or tab.get('kind') != 'window' or not tab.get('dirty'):
        return False
    if form_only and tab.get('view_type') != 'form':
        return False
    return any(
        record.get('dirty')
        for record in tab.get('records', {}).values())


def unsaved_changes_response(engine, tab, action, parameters=None):
    ResolveUnsavedChanges = Pool().get(
        'cassini.resolve.unsaved.changes')
    dirty_records = [
        record for record in tab.get('records', {}).values()
        if record.get('dirty')]
    field_count = sum(
        len(record.get('dirty', []))
        for record in dirty_records)
    record_count = len(dirty_records)
    if field_count == 1:
        if record_count == 1:
            count_label = _(
                '%(fields)d modified field in %(records)d record') % {
                    'fields': field_count, 'records': record_count}
        else:
            count_label = _(
                '%(fields)d modified field in %(records)d records') % {
                    'fields': field_count, 'records': record_count}
    elif record_count == 1:
        count_label = _(
            '%(fields)d modified fields in %(records)d record') % {
                'fields': field_count, 'records': record_count}
    else:
        count_label = _(
            '%(fields)d modified fields in %(records)d records') % {
                'fields': field_count, 'records': record_count}
    current = tab.get('records', {}).get(tab.get('current_record'))
    if not current or not current.get('dirty'):
        current = dirty_records[0]
    Model = Pool().get(tab['model'])
    definitions = tab.get('view', {}).get('fields', {})
    labels = {
        name: definitions.get(name, {}).get('string')
        for record in dirty_records for name in record['dirty']}
    missing = [name for name, label_ in labels.items()
        if not label_ and name in Model._fields]
    if missing:
        for name, definition in Model.fields_get(missing).items():
            labels[name] = definition.get('string')

    def record_name(record):
        values = record.get('values', {})
        name = values.get(getattr(Model, '_rec_name', None))
        return str(
            (name if isinstance(name, str) else None)
            or values.get('rec_name')
            or (_('New record') if record.get('new') else tab['title']))

    action_labels = {
        'close-tab': (
            _('close this tab'),
            _('Close without saving'),
            _('Save and close')),
        'new-record': (
            _('create another record'),
            _('Continue without saving'),
            _('Save and continue')),
        'duplicate': (
            _('duplicate this record'),
            _('Duplicate without saving'),
            _('Save and duplicate')),
        'select-neighbor': (
            _('open another record'),
            _('Continue without saving'),
            _('Save and continue')),
        'switch-view': (
            _('switch view'),
            _('Switch without saving'),
            _('Save and switch')),
        'switch-company': (
            _('switch company'),
            _('Close without saving'),
            _('Save and continue')),
        'open-preferences': (
            _('open preferences'),
            _('Close without saving'),
            _('Save and continue')),
        }
    description, discard_label, save_label = action_labels[action]
    values = dict(parameters or {})
    endpoint = ResolveUnsavedChanges.url(
        tab=tab['id'], action=action)
    with div(id='modal', cls='vs-modal-host') as host:
        with div(cls='vs-modal-backdrop'):
            with section(
                    role='alertdialog', aria_modal='true',
                    aria_labelledby='unsaved-title',
                    aria_describedby='unsaved-description',
                    cls='vs-modal vs-unsaved-dialog'):
                with header(cls='vs-unsaved-header'):
                    with div(cls='vs-unsaved-icon'):
                        icon('warning')
                    with div():
                        h2(_('Unsaved changes'), id='unsaved-title')
                        p(
                            _(
                                'Choose what to do before you %(action)s.') % {
                                    'action': description},
                            id='unsaved-description',
                            cls='vs-muted')
                with div(cls='vs-unsaved-record'):
                    span(_('Current record'), cls='vs-unsaved-label')
                    strong(record_name(current))
                    with details(cls='vs-unsaved-changes'):
                        summary(count_label, cls='vs-unsaved-count')
                        with div(cls='vs-unsaved-fields'):
                            for record in dirty_records:
                                if record_count > 1:
                                    strong(record_name(record))
                                with ul():
                                    for name in record['dirty']:
                                        li(labels[name] or name)
                with div(cls='vs-unsaved-explanation'):
                    p(
                        _('Save validates the record and writes the changes '
                        'to Tryton.'))
                    p(
                        _('Continuing without saving permanently discards '
                        'the current draft.'))
                with div(cls='vs-dialog-actions vs-unsaved-actions'):
                    button(
                        _('Cancel'), type='button',
                        cls='vs-button',
                        data_close_modal='true',
                        autofocus=True)
                    discard_values = dict(values, decision='discard')
                    with button(
                            type='button',
                            cls='vs-button vs-button-danger',
                            hx_post=endpoint,
                            hx_vals=json.dumps(discard_values),
                            hx_target='#workspace',
                            hx_swap='outerHTML'):
                        icon('undo')
                        span(discard_label)
                    save_values = dict(values, decision='save')
                    with button(
                            type='button',
                            cls='vs-button vs-button-primary',
                            hx_post=endpoint,
                            hx_vals=json.dumps(save_values),
                            hx_target='#workspace',
                            hx_swap='outerHTML'):
                        icon('save')
                        span(save_label)
    if action in {'close-tab', 'open-preferences', 'switch-company'}:
        target = 'workspace'
        content = WorkspaceRenderer(engine.interface).render(
            include_tabs=False)
    else:
        target = 'screen-' + tab['id']
        content = ViewRenderer(engine.interface).screen(tab)
    fragments = [
            Fragment(target, content),
            Fragment('modal', host),
            ]
    if target == 'workspace':
        fragments.append(Fragment(
                'workspace-tabs',
                WorkspaceRenderer(engine.interface).tabs()))
    return FragmentResponse.response(fragments)


def handle_endpoint_errors(method):
    """Turn expected Tryton errors into HTMX notices and confirmations."""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        request = current_request()
        try:
            accepted = request and request.headers.get('X-Cassini-Warnings')
            if accepted and self.session.system_user:
                Warning = Pool().get('res.user.warning')
                # Match the skip RPC, which only acts for the current user.
                # Restore access checks before retrying the operation.
                with without_check_access():
                    for entry in accepted.split(','):
                        name = unquote(entry.removeprefix('always:'))
                        Warning.skip(name, always=entry.startswith('always:'))
            response = method(self, *args, **kwargs)
            context = Transaction().context.get('voyager_context')
            engine = getattr(context, 'cassini_engine', None)
            if getattr(engine, 'expired_undo', None) and isinstance(response, Response):
                response.headers['X-Cassini-Expired-Undo'] = engine.expired_undo
            return response
        except UserWarning as exception:
            # Retry from the original state, including any earlier warnings.
            Transaction().rollback()
            return Response(json.dumps({
                        'name': exception.name,
                        'message': exception.message,
                        'description': exception.description,
                        }), content_type='application/json',
                headers={'X-Cassini-Warning': '1', 'HX-Reswap': 'none'})
        except (TrytonException, KeyError, ValueError) as exception:
            wizard = isinstance(self, (WizardStep, UpdateWizardField))
            saving = request and (isinstance(self, (NewRecord, MoveCalendarRecord))
                or request.path.endswith('/save')
                or request.form.get('decision') == 'save')
            # Buttons and other endpoints may save a draft before failing.
            Transaction().rollback()
            message = getattr(exception, 'message', str(exception))
            description = getattr(exception, 'description', '')
            if wizard or saving:
                return Response(json.dumps({
                            'tab': getattr(self, 'tab', None),
                            'validation': not wizard and isinstance(exception, ValidationError),
                            'message': message,
                            'description': description,
                            }), content_type='application/json',
                    headers={'X-Cassini-Save-Error': '1', 'HX-Reswap': 'none'})
            return message_response(message, description)
    return guarded


class CassiniComponent(Component):
    @property
    def engine(self):
        if not self.session.system_user:
            return None
        context = Transaction().context.get('voyager_context')
        if context is not None and hasattr(context, 'cassini_engine'):
            return context.cassini_engine
        Workspace = Pool().get('cassini.workspace')
        workspace = Workspace.get(
            self.session, self.session.system_user)
        engine = CassiniEngine(workspace)
        request = current_request()
        if request:
            width = request.cookies.get('cassini_screen_width', type=int)
            if width and 0 < width <= 10000:
                engine.interface.data['screen_width'] = width
        if context is not None:
            context.cassini_engine = engine
        return engine

    def require_user(self):
        if self.session.system_user:
            return None
        LoginPage = Pool().get('cassini.login.page')
        if is_htmx_request():
            return Response('', headers={'HX-Redirect': LoginPage.url()})
        return redirect(LoginPage.url())

    def workspace_fragment(self):
        return WorkspaceRenderer(self.engine.interface).render(
            include_tabs=False)


class CassiniEndpoint(CassiniComponent, Endpoint):
    _type = APP_TYPE
    _cached = False
    _method = ['GET', 'POST']

    @classmethod
    def url(cls, **kwargs):
        url = super().url(**kwargs)
        window = Transaction().context.get('_cassini_window', 'main')
        prefix = cls.web_prefix()
        if (window != 'main' and prefix and url.startswith(prefix + '/')
                and not cls._url.startswith(('/asset/', '/login', '/logout'))):
            return f'{prefix}/w/{window}' + url[len(prefix):]
        return url

    def __init__(self, *args, **kwargs):
        request = current_request()
        if request:
            for name, raw_value in request.args.items():
                if (name not in self._fields
                        or kwargs.get(name) is not None):
                    continue
                field = self._fields[name]
                if field._type == 'boolean':
                    value = str(raw_value).lower() in {
                        '1', 'true', 'on', 'yes'}
                elif field._py_type:
                    try:
                        value = field._py_type(raw_value)
                    except (TypeError, ValueError):
                        value = None
                else:
                    value = raw_value
                kwargs[name] = value
        # A tab UUID in Voyager's path would invalidate Tryton's context
        # caches on every navigation. The request keeps the original URL.
        with Transaction().set_context(path='/cassini'):
            super().__init__(*args, **kwargs)


class Asset(CassiniEndpoint):
    'Cassini Asset'
    __name__ = 'cassini.asset'
    _url = '/asset/<string:name>'

    name = fields.Char('Name')

    def render(self):
        if self.name == 'manifest.json':
            root = (self.web_prefix() or '').rstrip('/') + '/'
            name = f'Cassini {Transaction().database.name}'
            return Response(json.dumps({
                        'name': name,
                        'short_name': name,
                        'id': root,
                        'start_url': root,
                        'scope': root,
                        'display': 'standalone',
                        'theme_color': '#245580',
                        'background_color': '#ffffff',
                        'icons': [{
                                'src': f'{STATIC}/cassini-orbit-{size}.png',
                                'purpose': 'any maskable',
                                'sizes': f'{size}x{size}',
                                'type': 'image/png',
                                } for size in (192, 512)],
                        }), content_type='application/manifest+json')
        return Response('', status=404)


def bus_url():
    if config.getboolean('bus', 'allow_subscribe'):
        host = config.get('bus', 'url_host', default='') or ''
        return '%s/%s/bus' % (
            host.rstrip('/'), quote(Transaction().database.name, safe=''))


class PageLayout(CassiniComponent):
    'Cassini Page Layout'
    __name__ = 'cassini.page.layout'

    def render_page(
            self, content, page_title='Tryton', theme='light', login=False):
        language = Transaction().language or 'en'
        document = dominate.document(title=page_title, lang=language)
        document['data-cassini-path'] = self.web_prefix() or '/'
        document['data-theme'] = (
            theme if theme in {'light', 'dark'} else 'system')
        document['class'] = 'dark' if theme == 'dark' else ''
        with document.head:
            meta(charset='utf-8')
            meta(name='cassini-version', content=CLIENT_VERSION,
                data_assets=json.dumps(ASSET_URLS))
            meta(name='cassini-loaded', content=str(time_ns() // 1_000_000))
            meta(
                name='viewport',
                content='width=device-width, initial-scale=1, interactive-widget=resizes-content')
            meta(name='color-scheme', content='light dark')
            if not login:
                transaction = Transaction()
                document['data-theme-key'] = (
                    f'cassini.theme:{transaction.database.name}:{transaction.user}')
            script(raw('''(function () {
                const root = document.documentElement;
                try {
                    const width = Math.round(window.screen.width || window.innerWidth);
                    document.cookie = 'cassini_screen_width=' + width +
                        '; Path=' + root.dataset.cassiniPath + '; SameSite=Lax; Max-Age=31536000';
                    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
                    const cookie = 'cassini_timezone=' + zone;
                    if (zone && !document.cookie.split('; ').includes(cookie)) {
                        document.cookie = cookie + '; Path=' + root.dataset.cassiniPath +
                            '; SameSite=Lax; Max-Age=31536000';
                        if (root.dataset.themeKey) root.dataset.timezoneChanged = 'true';
                    }
                } catch {}
                let theme;
                try {
                    if (root.dataset.themeKey) theme = localStorage.getItem(root.dataset.themeKey);
                } catch {}
                if (theme !== 'light' && theme !== 'dark') {
                    theme = root.dataset.theme;
                    if (theme === 'system' || !root.dataset.themeKey) {
                        theme = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
                    }
                }
                root.dataset.theme = theme;
                root.classList.toggle('dark', theme === 'dark');
            }());'''))
            meta(name='theme-color', content='#245580')
            icon_url = STATIC + '/cassini-orbit-192.png'
            link(rel='icon', type='image/png', href=icon_url)
            link(rel='apple-touch-icon', href=icon_url)
            if not login:
                meta(
                    name='cassini-translations',
                    content=json.dumps(
                        javascript_translations(), ensure_ascii=False))
                script(raw(
                    """(function () {
                        const url = new URL(window.location.href);
                        if (url.searchParams.has('_cassini_reload')) {
                            url.searchParams.delete('_cassini_reload');
                            window.history.replaceState(
                                window.history.state, '',
                                url.pathname + url.search + url.hash);
                        }
                    }());"""))
            link(rel='stylesheet',
                href=ASSET_URLS['tailwind-output.css'])
            link(rel='stylesheet',
                href=ASSET_URLS['app.css'])
            link(
                rel='manifest',
                href=Pool().get('cassini.asset').url(
                    name='manifest.json'))
            htmx = ASSET_URLS['htmx.min.js']
            if login:
                script(src=ASSET_URLS['login.js'], defer=True)
                link(rel='prefetch', href=htmx, **{'as': 'script'})
            else:
                script(src=htmx, defer=True)
                script(src=ASSET_URLS['app.js'], defer=True)
        document.body['class'] = 'vs-body'
        # Every Cassini mutation updates the same persistent workspace
        # document.  Keep browser requests in order as well as taking the
        # database row lock so a delayed field change can never overwrite a
        # tab opened immediately afterwards.
        document.body['hx-sync'] = 'this:queue all'
        document.body.add(content)
        return document

    def render(self):
        return self.render_page(div())


class Index(CassiniEndpoint):
    'Cassini Index'
    __name__ = 'cassini.index'
    _url = '/'

    def render(self):
        if self.session.system_user:
            Shell = Pool().get('cassini.shell')
            return redirect(Shell.url())
        return Pool().get('cassini.login.page')(render=False).render()


class LoginForm(CassiniComponent):
    'Cassini Login Form'
    __name__ = 'cassini.login.form'
    _cached = False

    error = fields.Char('Error')
    challenge = fields.Char('Challenge')
    challenge_message = fields.Char('Challenge Message')
    challenge_type = fields.Char('Challenge Type')
    username = fields.Char('User')
    next = fields.Char('Next')

    @classmethod
    def render_login(cls, **values):
        layout = Pool().get('cassini.page.layout')(render=False)
        return layout.render_page(
            cls(**values).tag(), _('Sign in') + ' — Tryton', login=True)

    def render(self):
        Login = Pool().get('cassini.login')
        with main(cls='vs-login-page') as page:
            with section(cls='vs-login-card'):
                img(src='/cassini-private-images/logo.png',
                    alt='NaN-tic', cls='vs-login-logo')
                if self.error:
                    p(self.error, role='alert', data_login_failed='true',
                        cls='vs-notice vs-notice-error')
                with form(
                        method='post', action=Login.url(),
                        cls='vs-login-form'):
                    p(_('The server could not complete this action.'),
                        hidden=True, data_login_error='true',
                        cls='vs-notice vs-notice-error')
                    if self.next:
                        input_(type='hidden', name='next', value=self.next)
                    if self.challenge:
                        restart = Pool().get('cassini.login.page').url()
                        if self.next:
                            restart = Pool().get('cassini.share.login').url(
                                payload=self.next.rsplit('/', 1)[-1])
                        input_(
                            type='hidden', name='username',
                            value=self.username or '')
                        if self.challenge_type in {
                                'webauthn', 'webauthn_registration'}:
                            challenge = json.loads(self.challenge_message)
                            p(challenge.get('prompt') or 'WebAuthn',
                                cls='vs-webauthn-prompt')
                            img(src=challenge['qr_url'],
                                alt=_('WebAuthn QR code'),
                                width=260)
                            input_(type='hidden', name=self.challenge,
                                id='webauthn',
                                data_token=challenge['desktop_token'],
                                data_base='/%s/authentication/webauthn/desktop/'
                                % quote(Transaction().database.name, safe=''))
                            p(_('WebAuthn could not complete. Try again.'),
                                role='alert', hidden=True)
                            button(_('Use this browser'), type='button',
                                cls='vs-button', data_authenticator='browser')
                            button(_('Use USB security key'), type='button',
                                cls='vs-button', data_authenticator='usb')
                            a(_('Cancel'), href=restart, id='cancel-login',
                                cls='vs-button')
                            script(src=ASSET_URLS['webauthn.js'],
                                defer=True)
                            return page
                        else:
                            password = self.challenge == 'password'
                            field_id = 'password' if password else 'login-challenge'
                            label(
                                self.challenge_message or self.challenge,
                                html_for=field_id, cls='vs-label')
                            input_(
                                id=field_id,
                                name=self.challenge,
                                type=(
                                    'password'
                                    if self.challenge_type == 'password'
                                    else 'text'),
                                autocomplete=('current-password' if password
                                    else 'one-time-code'),
                                required=True, autofocus=True,
                                cls='vs-input')
                    else:
                        label(
                            _('Username'), html_for='username',
                            cls='vs-label')
                        input_(
                            id='username', name='username', type='text',
                            value=self.username or '',
                            autocomplete='username', required=True,
                            autofocus=True, cls='vs-input')
                    button(
                        _('Sign in'), type='submit',
                        cls='vs-button vs-button-primary vs-button-wide')
                    if self.challenge:
                        with a(href=restart, cls='vs-button'):
                            span(cls='vs-icon vs-login-back', aria_hidden='true')
                            span(_('Change username'))
        return page


class LoginPage(CassiniEndpoint):
    'Cassini Login Page'
    __name__ = 'cassini.login.page'
    _url = '/login'

    def render(self):
        if self.session.system_user:
            return redirect(Pool().get('cassini.shell').url())
        return Pool().get('cassini.login.form').render_login()


class ShareLogin(CassiniEndpoint):
    'Cassini Shared Tab Login Page'
    __name__ = 'cassini.share.login'
    _url = '/login/share/<string:payload>'

    payload = fields.Char('Payload')

    @handle_endpoint_errors
    def render(self):
        if not DASHBOARD_SHARE.fullmatch(self.payload):
            decode_shared_tab(self.payload)
        ShareTab = Pool().get('cassini.share.tab')
        target = ShareTab.url(payload=self.payload)
        if self.session.system_user:
            return redirect(target)
        return Pool().get('cassini.login.form').render_login(next=target)


class Login(CassiniEndpoint):
    'Cassini Login'
    __name__ = 'cassini.login'
    _url = '/login-request'

    username = fields.Char('User')
    next = fields.Char('Next')

    def render(self):
        target = login_redirect_target(self.next)
        if self.session.system_user:
            return redirect(target)
        User = Pool().get('res.user')
        Session = Pool().get('ir.session')
        request = current_request()
        parameters = {
            name: value
            for name, value in request.form.items()
            if name not in {'username', 'next'}
            }
        LoginForm = Pool().get('cassini.login.form')
        next_url = target if self.next else None
        error = None
        try:
            user_id = User.get_login(self.username or '', parameters)
            if not user_id and parameters:
                # Restart the configured authentication sequence for this login.
                error = _('The user or password is incorrect.')
                user_id = User.get_login(self.username or '', {})
        except LoginException as exception:
            return LoginForm.render_login(
                error=error,
                challenge=exception.name,
                challenge_message=exception.message,
                challenge_type=exception.type,
                username=self.username, next=next_url)
        except RateLimitException:
            return LoginForm.render_login(
                error=_('Too many sign-in attempts. Try again later.'),
                username=self.username, next=next_url)
        if not user_id:
            return LoginForm.render_login(
                error=_('The user or password is incorrect.'), next=next_url)
        with Transaction().set_user(user_id):
            token = Session.new()
        session = bind_workspace(request, self.session, user_id,
            cassini_session_id(Transaction().database.name, token))
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            response = Response(status=204, headers={
                'X-Cassini-Location': target, 'X-Cassini-User': str(user_id)})
        else:
            response = redirect(target, code=303)
        remember_workspace(response, session)
        add_auth_cookies(
            response, Transaction().database.name,
            self.username or '', str(user_id), token)
        return response


class Logout(CassiniEndpoint):
    'Cassini Logout'
    __name__ = 'cassini.logout'
    _url = '/logout'

    def render(self):
        request = current_request()
        authentication = request.session if request else None
        if self.session.system_user:
            Subscription = optional_model('notification.web.subscription')
            if Subscription:
                Subscription.disconnect(self.session.session_id)
            Workspace = Pool().get('cassini.workspace')
            workspaces = Workspace.search([
                    ('session', '=', self.session.id),
                    ])
            Workspace.delete(workspaces)
        self.session.set_system_user(None)
        if authentication:
            Pool().get('ir.session').remove(authentication.token)
        response = redirect(Pool().get('cassini.login.page').url())
        remove_auth_cookies(response, Transaction().database.name)
        response.delete_cookie(WORKSPACE_COOKIE,
            path=f'/{Transaction().database.name}/cassini', secure=True,
            httponly=True, samesite='Strict')
        if request and request.cookies.get(TRYTON_SESSION_COOKIE):
            response.delete_cookie('session_id', path='/')
        return response


def icon_filters():
    # External SVG images cannot inherit currentColor. Use their alpha
    # channel to paint the same theme colours as the inline icons.
    return raw(
        '<svg class="vs-icon-filters" width="0" height="0" '
        'aria-hidden="true" focusable="false"><defs>'
        '<filter id="vs-icon-blue" color-interpolation-filters="sRGB">'
        '<feFlood flood-color="var(--vs-icon-color)"/>'
        '<feComposite in2="SourceAlpha" operator="in"/></filter>'
        '<filter id="vs-icon-on-blue" color-interpolation-filters="sRGB">'
        '<feFlood flood-color="var(--vs-primary-soft)"/>'
        '<feComposite in2="SourceAlpha" operator="in"/></filter>'
        '</defs></svg>')


class Shell(CassiniEndpoint):
    'Cassini Shell'
    __name__ = 'cassini.shell'
    _url = '/app'

    def version_changes_dialog(self):
        Notification = optional_model('nantic_connection.notification')
        state = self.engine.interface.component(
            'version_changes', {'dismissed': []})
        dismissed = {
            int(notification_id)
            for notification_id in state.get('dismissed', [])
            }
        updates = (
            Notification.get_notifications([], [], 'version')
            if Notification else [])
        update = next((
                item for item in updates
                if int(item['id']) not in dismissed), None)
        with div(
                id='version-changes-host',
                cls='vs-version-changes-host') as host:
            if not update:
                return host
            content = update.get('notification_html')
            if isinstance(content, (bytes, bytearray)):
                content = bytes(content).decode('utf-8')
            elif isinstance(content, list):
                content = bytes(content).decode('utf-8')
            VersionChanges = Pool().get('cassini.version.changes')
            with div(
                    id='modal-version-changes',
                    cls='vs-modal-backdrop'):
                with section(
                        role='dialog',
                        aria_modal='true',
                        aria_labelledby='version-changes-title',
                        cls='vs-modal vs-version-changes-dialog'):
                    h2(
                        update.get('subject') or _('Version changes'),
                        id='version-changes-title')
                    div(
                        raw(content or ''),
                        cls='vs-version-changes-content')
                    with div(cls='vs-dialog-actions'):
                        button(
                            _('Accept'),
                            type='button',
                            cls='vs-button vs-button-primary',
                            hx_post=VersionChanges.url(
                                update=update['id'], action='accept'),
                            hx_target='#version-changes-host',
                            hx_swap='outerHTML')
                        button(
                            _("Don't show again"),
                            type='button',
                            cls='vs-button',
                            hx_post=VersionChanges.url(
                                update=update['id'], action='never'),
                            hx_target='#version-changes-host',
                            hx_swap='outerHTML')
        return host

    def sidebar(self, shell_state):
        Menu = Pool().get('cassini.menu')
        HelpPanel = Pool().get('cassini.help.panel')
        panel_state = shell_state['panel']
        with div(id='sidebar-host', data_panel=panel_state,
                style='display:contents') as host:
            if panel_state == 'menu':
                aside(
                    Menu().tag(), id='main-menu',
                    cls='vs-sidebar', data_panel_kind='menu',
                    style='width: %dpx' % (
                        shell_state['menu_width']))
            elif panel_state == 'help':
                aside(
                    HelpPanel().tag(),
                    id='help-sidebar',
                    cls='vs-sidebar vs-help-sidebar',
                    data_panel_kind='help',
                    style='width: %dpx' % (
                        shell_state['help_width']))
        return host

    def sidebar_response(self, state):
        fragments = [Fragment('sidebar-host', self.sidebar(state))]
        if not self.engine.interface.active_tab:
            renderer = WorkspaceRenderer(self.engine.interface)
            fragments.append(Fragment('welcome-hints', renderer.welcome_hints(
                        bool(optional_model('nantic.chat.conversation')))))
        return FragmentResponse.response(fragments)

    def company_menu(self):
        User = Pool().get('res.user')
        if 'companies' not in User._fields:
            return
        transaction = Transaction()
        user = User(transaction.user)
        companies = user.companies
        selection = self.engine.workspace.company_context or {}
        show_all = selection.get('company_filter', user.company_filter) == 'all'
        active = transaction.context.get('company') or 0
        if not companies or (len(companies) < 2 and active and not show_all):
            return
        pool = Pool()
        SwitchCompany = pool.get('cassini.switch.company')
        entries = pool.get('company.company')._menu_entries(companies)
        entries = ((0, _('All companies'), None),) + entries
        title, url = next(((name, src) for id_, name, src in entries
                if id_ == active), (None, None))

        def avatar(name, src, *, lazy=False):
            with span(cls='vs-user-avatar', aria_hidden='true'):
                if src:
                    img(src=src, width=32, height=32, alt='',
                        loading='lazy' if lazy else None)
                else:
                    span((name or '?')[:1].upper())

        with button(
                type='button', cls='vs-user-menu-trigger',
                title=title or _('Switch company'),
                aria_label=_('Switch company'), aria_haspopup='menu',
                popovertarget='company-menu'):
            avatar(title, url)
        with ul(id='company-menu', cls='vs-user-menu vs-company-menu',
                popover='auto', role='menu', aria_label=_('Switch company')):
            for id_, name, src in entries:
                current = id_ == active
                with li(role='none'):
                    with button(
                            type='button', role='menuitemradio',
                            aria_checked=str(current).lower(),
                            popovertarget='company-menu',
                            popovertargetaction='hide',
                            hx_post=(SwitchCompany.url(company=id_)
                                if not current else None),
                            hx_target='#workspace', hx_swap='outerHTML'):
                        avatar(name, src, lazy=True)
                        span(name)
                        if current:
                            icon('ok')

            li(role='separator')
            with li(role='none'):
                with button(
                        type='button', role='switch',
                        disabled=not active or None,
                        aria_checked=str(show_all).lower(),
                        popovertarget='company-menu', popovertargetaction='hide',
                        hx_post=SwitchCompany.url(company=active,
                            company_filter='one' if show_all else 'all'),
                        hx_target='#workspace', hx_swap='outerHTML'):
                    span(_('Always show information from all companies'))
                    span(cls='vs-switch-track', aria_hidden='true')

    def user_menu(self, shell_state, user_preferences=None, *, opening=False):
        Preferences = Pool().get('cassini.preferences')
        Logout = Pool().get('cassini.logout')
        ShellControl = Pool().get('cassini.shell.control')
        expanded = bool(shell_state.get('user_menu'))
        user = Pool().get('res.user')(Transaction().user)
        avatar_url = (user_preferences.get('avatar_url')
            if user_preferences is not None else user.avatar_url)
        if expanded:
            user_status = (user_preferences.get('status_bar')
                if user_preferences is not None else user.status_bar)
            user_status = user_status or self.session.system_user.rec_name
        with div(
                id='user-menu-host',
                cls='vs-user-menu-host',
                hx_trigger='cassini-notifications' if expanded else None,
                hx_post=ShellControl.url(action='notifications') if expanded else None,
                hx_swap='outerHTML' if expanded else None,
                hx_sync='this:queue all' if expanded else None,
                data_opening='true' if expanded and opening else None,
                data_theme=shell_state.get('theme', 'system'),
                data_dismissible_popup_container='true') as host:
            with button(
                    type='button',
                    cls='vs-user-menu-trigger',
                    aria_label=_('User menu'),
                    aria_expanded=str(expanded).lower(),
                    aria_haspopup='menu',
                    hx_post=ShellControl.url(action='user'),
                    hx_target='#user-menu-host',
                    hx_swap='outerHTML',
                    hx_sync='#user-menu-host:queue all'):
                if expanded:
                    span(user_status, cls='vs-user-name', title=user_status)
                with span(cls='vs-user-avatar', aria_hidden='true'):
                    if avatar_url:
                        img(src=urljoin('/', avatar_url) + '?s=64',
                            width=32, height=32, alt='')
                    else:
                        span((user.name or user.login or '?')[:1].upper())
                    notification_count = Pool().get(
                        'res.notification').get_count()
                    if notification_count:
                        span(
                            str(notification_count),
                            cls='vs-notification-badge')
            if expanded:
                with ul(
                        cls='vs-user-menu',
                        role='menu',
                        aria_label=_('User and notifications'),
                        data_dismissible_popup='remove'):
                    notifications = Pool().get('res.notification').search_read([
                            ('user', '=', Transaction().user),
                            ['OR', ('unread', '=', True),
                                ('write_date', '>=', datetime.now() - timedelta(days=1))],
                            ], limit=10, order=[('create_date', 'DESC'), ('id', 'DESC')],
                        fields_names=['label', 'description', 'icon', 'unread'])
                    if notifications:
                        OpenNotification = Pool().get(
                            'cassini.open.notification')
                        for notification in notifications:
                            with li(
                                    cls=(
                                        'vs-notification-item'
                                        + (
                                            ' vs-notification-'
                                            'unread'
                                            if notification.get(
                                                'unread')
                                            else '')),
                                    role='none'):
                                with button(
                                        type='button',
                                        role='menuitem',
                                        hx_post=(
                                            OpenNotification.url(
                                                notification=(
                                                    notification[
                                                        'id']))),
                                        hx_target='#cassini',
                                        hx_swap='outerHTML'):
                                    icon(
                                        (notification.get('icon')
                                         or
                                         'tryton-notification')
                                        .removeprefix(
                                            'tryton-'))
                                    with div():
                                        span(
                                            notification.get(
                                                'label') or
                                            _(
                                                'Notification'),
                                            cls=(
                                                'vs-notification-'
                                                'label'))
                                        span(
                                            notification.get(
                                                'description')
                                            or '',
                                            cls=(
                                                'vs-notification-'
                                                'description'))
                    else:
                        li(
                            _('No notifications at this time'),
                            cls='vs-user-menu-empty',
                            role='none')
                    Subscription = optional_model('notification.web.subscription')
                    if Subscription:
                        push.render_control(self.session, self.web_prefix())
                    with li(
                            cls='vs-user-menu-actions',
                            role='none'):
                        with button(
                                type='button', role='switch',
                                cls='vs-auto-lock',
                                title=_(
                                    'Open records in read-only mode. Click the lock to edit. '
                                    'Saving or discarding changes locks the record again.'),
                                aria_checked=str(self.engine.interface.auto_lock).lower(),
                                hx_post=ShellControl.url(action='auto-lock'),
                                hx_sync='body:queue all',
                                hx_target='#workspace', hx_swap='outerHTML'):
                            span(_('Auto-Lock'))
                            span(cls='vs-switch-track', aria_hidden='true')
                        with button(
                                type='button',
                                title=_('All notifications'),
                                aria_label=_('All notifications'),
                                role='menuitem',
                                hx_post=Pool().get(
                                    'cassini.open.'
                                    'notifications').url(),
                                hx_target='#workspace',
                                hx_swap='outerHTML'):
                            icon('notification')
                        with button(
                                type='button', role='menuitem',
                                title=_('Sessions'), aria_label=_('Sessions'),
                                data_dismiss_popup_client='true',
                                hx_get=Pool().get('cassini.sessions').url(),
                                hx_target='#modal', hx_swap='innerHTML'):
                            icon('history')
                        with button(
                                type='button',
                                title=_('Preferences'),
                                aria_label=_('Preferences'),
                                role='menuitem',
                                data_dismiss_popup_client='true',
                                hx_get=Preferences.url(),
                                hx_target='#modal',
                                hx_swap='innerHTML'):
                            manage_accounts_icon()
                        with button(
                                type='button',
                                title=_('Switch light/dark mode'),
                                aria_label=(
                                    _('Switch light/dark mode')),
                                role='menuitem',
                                data_toggle_theme='true',
                                hx_post=ShellControl.url(
                                    action='theme'),
                                hx_target='#user-menu-host',
                                hx_swap='outerHTML'):
                            theme_icon(True, cls='vs-icon vs-switch-dark')
                            theme_icon(False, cls='vs-icon vs-switch-light')
                        with a(
                                href=Logout.url(),
                                title=_('Logout'),
                                aria_label=_('Logout'),
                                role='menuitem',
                                cls='vs-logout-action'):
                            icon('exit')
                button(
                    type='button', hidden=True,
                    data_dismissible_popup_sync='true',
                    hx_post=ShellControl.url(
                        action='user-close'),
                    hx_swap='none',
                    hx_sync='#user-menu-host:queue all')
        return host

    def render_app(self):
        GlobalSearch = Pool().get('cassini.global.search')
        Preferences = Pool().get('cassini.preferences')
        ShellControl = Pool().get('cassini.shell.control')
        assistant_available = bool(optional_model(
                'nantic.chat.conversation'))
        new_shell_state = (
            'shell' not in self.engine.interface.data['components'])
        shell_state = self.engine.interface.component('shell', {
                'panel': 'none',
                'theme': 'system',
                'user_menu': False,
                'menu_width': 272,
                'help_width': 272,
                })
        user_preferences = None
        if 'startup_actions' not in self.engine.interface.data:
            user_preferences = Pool().get('res.user').get_preferences(False)
            self.engine.start_user_actions(
                user_preferences.get('actions', []))
        active = self.engine.interface.active_tab
        if active and self.engine.revalidate_tab(active):
            self.engine.save()
        migrated_shell_state = False
        if shell_state.get('panel') not in {'none', 'menu', 'help'}:
            shell_state['panel'] = (
                'help' if shell_state.get('help_open')
                else 'menu' if shell_state.get('menu_open')
                else 'none')
            migrated_shell_state = True
        if (not assistant_available
                and shell_state.get('panel') == 'help'):
            shell_state['panel'] = 'none'
            migrated_shell_state = True
        for name in ('menu_width', 'help_width'):
            width = shell_state.get(name)
            if (
                    isinstance(width, bool)
                    or not isinstance(width, (int, float))
                    or not 192 <= width <= 4000):
                shell_state[name] = 272
                migrated_shell_state = True
            else:
                shell_state[name] = round(width)
        # Keep a recognisable label, never the full user agent.
        agent = current_request().headers.get('User-Agent', '')
        browser = next((name for token, name in (
                    ('Edg', 'Edge'), ('Firefox/', 'Firefox'),
                    ('FxiOS/', 'Firefox'), ('Chrome/', 'Chrome'),
                    ('CriOS/', 'Chrome'), ('Safari/', 'Safari'))
                if token in agent), '')
        platform = next((name for name in (
                    'Android', 'iPhone', 'iPad', 'Windows', 'Macintosh', 'Linux')
                if name in agent), '')
        device = ' · '.join(filter(None, (browser, platform)))
        if shell_state.get('device', '') != device:
            shell_state['device'] = device
            migrated_shell_state = True
        panel_state = shell_state['panel']
        if new_shell_state or migrated_shell_state:
            self.engine.save()
        preferences_content = None
        if self.engine.interface.data.get('preferences_open'):
            preferences_content = Preferences().tag()
        elif (self.engine.interface.active_tab
                and self.engine.interface.active_tab.get('revision_open')):
            preferences_content = revision_dialog(
                self.engine.interface.active_tab)

        with div(
                id='cassini',
                cls=(
                    'vs-app min-h-screen bg-slate-50 text-slate-900 '
                    'dark:bg-slate-950 dark:text-slate-100 '
                    'vs-panel-%s') % panel_state,
                data_theme=shell_state.get('theme', 'system'),
                data_panel=panel_state,
                data_shell_url=type(self).url(),
                data_compact_url=ShellControl.url(action='compact'),
                data_desktop_url=ShellControl.url(action='desktop'),
                data_push_url=(self.web_prefix() + '/push/device'
                    if optional_model('notification.web.subscription') else None),
                data_bus_url=bus_url(),
                data_bus_user=Transaction().user,
                data_bus_client=Transaction().context.get('client'),
                data_menu_width=shell_state['menu_width'],
                data_help_width=shell_state['help_width'],
                data_panel_width_url=ShellControl.url(
                    action='width')) as app:
            app.add(icon_filters())
            with header(cls='vs-header'):
                with div(cls='vs-header-primary') as header_primary:
                    with nav(
                            cls='vs-shell-controls',
                            aria_label=_('Side panel')):
                        panel_options = (
                            (
                                ('none', _('No side panel')),
                                ('menu', _('Menu')),
                                ('help', _('Help')))
                            if assistant_available
                            else (('menu', _('Menu')),))
                        for state, title in panel_options:
                            with button(
                                    type='button',
                                    cls='vs-icon-button vs-panel-option%s' % (
                                        ' vs-button-active'
                                        if panel_state == state else ''),
                                    title=title,
                                    aria_label=title,
                                    aria_pressed=str(
                                        panel_state == state).lower(),
                                    data_panel_option=state,
                                    hx_include='[data-shell-panel-width]',
                                    hx_post=ShellControl.url(action=(
                                        state
                                        if assistant_available
                                        else 'panel')),
                                    hx_target='#sidebar-host',
                                    hx_swap='outerHTML'):
                                if state == 'none':
                                    fullscreen_icon()
                                elif state == 'menu':
                                    icon('menu')
                                else:
                                    icon('question')
                        input_(
                            type='hidden', name='menu_width',
                            value=shell_state['menu_width'],
                            data_shell_panel_width='menu')
                        input_(
                            type='hidden', name='help_width',
                            value=shell_state['help_width'],
                            data_shell_panel_width='help')
                    with button(type='button', cls='vs-logo-button', disabled=True):
                        img(
                            src='/cassini-private-images/logo.png',
                            alt='NaN-tic', cls='vs-header-logo',
                            data_seasonal_logo='true')
                    header_primary.add(GlobalSearch().tag())
                WorkspaceRenderer(self.engine.interface).tabs()
                with nav(cls='vs-user-nav', aria_label=_('User')):
                    self.company_menu()
                    self.user_menu(shell_state, user_preferences)
            with div(cls='vs-shell-layout'):
                with div(cls='vs-layout'):
                    self.sidebar(shell_state)
                    main(
                        WorkspaceRenderer(
                            self.engine.interface).render(
                                include_tabs=False),
                        cls='vs-main')
            with div(id='modal', cls='vs-modal-host') as modal:
                if preferences_content:
                    modal.add(preferences_content)
            div(id='notifications', cls='vs-notifications',
                aria_live='polite')
            self.version_changes_dialog()
        return app

    def render(self):
        login = self.require_user()
        if login:
            return login
        app = self.render_app()
        if is_htmx_request() and current_request().args.get('company_changed'):
            return html_response(app, {
                    'HX-Retarget': '#cassini',
                    'HX-Reswap': 'outerHTML',
                    'HX-Replace-Url': type(self).url(),
                    })
        shell_state = self.engine.interface.component('shell')
        PageLayout = Pool().get('cassini.page.layout')
        layout = PageLayout(render=False)
        return html_response(layout.render_page(
                app, theme=shell_state.get('theme', 'system')))


class VersionChanges(CassiniEndpoint):
    'Dismiss Cassini Version Changes'
    __name__ = 'cassini.version.changes'
    _url = '/version-changes/<int:update>/<string:action>'

    update = fields.Integer('Update')
    action = fields.Char('Action')

    @handle_endpoint_errors
    def render(self):
        Notification = optional_model('nantic_connection.notification')
        if not Notification:
            raise ValueError(_(
                'Version changes require nantic_connection.'))
        if self.action not in {'accept', 'never'}:
            raise ValueError(_('Unknown version change action'))
        updates = Notification.get_notifications([], [], 'version')
        update_ids = {int(update['id']) for update in updates}
        if int(self.update) not in update_ids:
            raise ValueError(_('Unknown version change'))
        if self.action == 'never':
            Notification.set_has_read(
                Notification.browse([int(self.update)]), None, True)
        state = self.engine.interface.component(
            'version_changes', {'dismissed': []})
        dismissed = {
            int(notification_id)
            for notification_id in state.get('dismissed', [])
            }
        dismissed.add(int(self.update))
        state['dismissed'] = sorted(dismissed)
        self.engine.save()
        return html_response(div(
                id='version-changes-host',
                cls='vs-version-changes-host'))


class ShellControl(CassiniEndpoint):
    'Update Cassini Shell State'
    __name__ = 'cassini.shell.control'
    _url = '/shell/<string:action>'

    action = fields.Char('Action')
    theme = fields.Char('Theme')
    menu_width = fields.Integer('Menu Width')
    help_width = fields.Integer('Help Width')

    @handle_endpoint_errors
    def render(self):
        if self.action == 'move-column':
            request = current_request()
            if request.method != 'POST':
                return Response(status=405)
            key = request.form.get('tree', '')
            if not re.fullmatch('[0-9a-f]{32}', key):
                return Response(status=400)
            try:
                order = json.loads(request.form.get('order', ''))
            except ValueError:
                return Response(status=400)
            if (not isinstance(order, list) or not 1 <= len(order) <= 1024
                    or any(type(i) is not int for i in order)
                    or sorted(order) != list(range(len(order)))):
                return Response(status=400)
            orders = self.engine.interface.component('column_orders')
            if order == sorted(order):
                orders.pop(key, None)
            else:
                orders[key] = order
            self.engine.save()
            return Response(status=204)
        if self.action == 'transfer-tab':
            request = current_request()
            if request.method != 'POST':
                return Response(status=405)
            Workspace = Pool().get('cassini.workspace')
            user = Transaction().user
            destination = Workspace.get(self.session, self.session.system_user)
            source_id = request.form.get('workspace', type=int)
            if (not source_id or source_id == destination.id
                    or request.form.get('destination', type=int) != destination.id):
                return Response(status=400)
            sources = Workspace.search([
                    ('id', '=', source_id),
                    ('user', '=', user),
                    ('session.system_user', '=', user),
                    ('session.site', '=', self.session.site.id),
                    ])
            if not sources:
                return Response(status=403)
            source, = sources
            # Lock both workspaces before reading either state. Two windows
            # can receive a drop at the same time.
            Workspace.lock(sorted([source, destination], key=int))
            engine = self.engine
            if source.company_context != destination.company_context:
                return Response(status=409)
            original = source.interface()
            tab_id = request.form.get('tab')
            tab = next((t for t in original.tabs if t['id'] == tab_id), None)
            if (not tab or not engine.can_copy_tab(tab)
                    or any(t.get('return_tab') == tab_id for t in original.tabs)):
                return Response(status=409)
            original.close(tab_id)
            tab.pop('unlocked', None)
            tab.pop('chat_window', None)
            # A duplicated browser window starts with the same tab IDs,
            # but its drafts may have diverged since then.
            if engine.interface.get_tab(tab_id):
                tab['id'] = uuid.uuid4().hex
            tabs = engine.interface.tabs
            before = request.form.get('before')
            index = next((i for i, t in enumerate(tabs) if t['id'] == before),
                len(tabs))
            tabs.insert(index, tab)
            engine.activate_tab(tab['id'])
            source.store(original)
            moved = {'workspace': source.id, 'tab': tab_id}
            Bus.publish(f'user:{user}', dict(moved, type='cassini-tab-moved'))
            return workspace_response(engine, {
                    'HX-Push-Url': active_workspace_url(engine),
                    'HX-Trigger': json.dumps({'cassini-tab-moved': moved}),
                    })
        if self.action == 'move-tab':
            request = current_request()
            if request.method != 'POST':
                return Response(status=405)
            interface = self.engine.interface
            source = interface.get_tab(request.form.get('source'))
            target = interface.get_tab(request.form.get('target'))
            if source and target and source is not target:
                index = interface.tabs.index(target)
                interface.tabs.remove(source)
                interface.tabs.insert(index, source)
                self.engine.save()
            return WorkspaceRenderer(interface).tabs()
        if self.action in {'fork', 'blank'}:
            if current_request().method != 'POST':
                return Response(status=405)
            workspace = self.engine.new_window(copy_tabs=self.action == 'fork',
                active=current_request().args.get('active'))
            return Response(f'{self.web_prefix()}/w/{workspace.window}/app',
                mimetype='text/plain')
        state = self.engine.interface.component('shell', {
                'panel': 'none',
                'theme': 'system',
                'user_menu': False,
                'menu_width': 272,
                'help_width': 272,
                })
        if self.action in {'auto-lock', 'compact', 'desktop'}:
            if self.action == 'auto-lock':
                key = 'mobile_auto_lock' if state.get('compact') else 'auto_lock'
                state[key] = not self.engine.interface.auto_lock
            else:
                state['compact'] = self.action == 'compact'
            for tab in self.engine.interface.tabs:
                tab.pop('unlocked', None)
            self.engine.save()
            shell = Pool().get('cassini.shell')(render=False)
            return workspace_response(self.engine, extra_fragments=[
                Fragment('user-menu-host', shell.user_menu(state))])
        if self.action == 'notifications':
            if not state.get('user_menu'):
                return Response('', status=204)
            return Pool().get('cassini.shell')(render=False).user_menu(state)
        for name in ('menu_width', 'help_width'):
            width = getattr(self, name)
            if width is not None:
                state[name] = max(192, min(int(width), 4000))
        panel = state.get('panel', 'none')
        if self.action == 'panel':
            states = (
                ['none', 'menu', 'help']
                if optional_model('nantic.chat.conversation')
                else ['none', 'menu'])
            state['panel'] = states[
                (states.index(panel) + 1) % len(states)
                if panel in states else 0]
        elif self.action == 'menu':
            state['panel'] = 'menu'
        elif self.action == 'help':
            state['panel'] = 'help'
        elif self.action == 'none':
            state['panel'] = 'none'
        elif self.action == 'theme':
            state['theme'] = (self.theme if self.theme in {'dark', 'light'}
                else 'light' if state.get('theme') == 'dark' else 'dark')
            state['user_menu'] = False
        elif self.action == 'user':
            state['user_menu'] = not state.get('user_menu', False)
        elif self.action == 'user-close':
            state['user_menu'] = False
        elif self.action == 'fullscreen':
            state['panel'] = 'none'
        elif self.action == 'width':
            pass
        else:
            raise ValueError(_('Unknown shell action'))
        self.engine.save()
        if self.action in {'user-close', 'width'}:
            return Response('', status=204)
        Shell = Pool().get('cassini.shell')
        if self.action in {'panel', 'menu', 'help', 'none', 'fullscreen'}:
            return Shell(render=False).sidebar_response(state)
        return Shell(render=False).user_menu(state, opening=self.action == 'user')


class Sessions(CassiniEndpoint):
    'Cassini Sessions'
    __name__ = 'cassini.sessions'
    _url = '/sessions'

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        interface = engine.interface
        shell = interface.component('shell')
        if shell.get('user_menu'):
            shell['user_menu'] = False
            engine.save()
        Workspace = Pool().get('cassini.workspace')
        user = self.session.system_user.id
        domain = [
            ('user', '=', user),
            ('session.system_user', '=', user),
            ('session.site', '=', self.session.site.id),
            ('id', '!=', engine.workspace.id),
            ]
        request = current_request()
        if request.method == 'POST':
            source = request.form.get('source', type=int)
            domain.append(('id', '=', source))
        others = Workspace.search(domain,
            order=[('write_date', 'DESC'), ('id', 'DESC')])
        opened = {tab['id'] for tab in interface.tabs}
        sessions = []
        for workspace in others:
            if workspace.company_context != engine.workspace.company_context:
                continue
            # Wizard sessions and modal editors belong to the source browser.
            tabs = [tab for tab in workspace.state.get('tabs', ())
                if tab['id'] not in opened and engine.can_copy_tab(tab)]
            if tabs:
                sessions.append((workspace, tabs))

        if request.method == 'POST':
            if not sessions:
                raise ValueError(_('This session is no longer available.'))
            (workspace, tabs), = sessions
            original = workspace.interface()
            missing = {tab['id'] for tab in tabs}
            if not interface.tabs:
                components = original.data.get('components', {})
                for key in ('menu', 'assistant'):
                    if key in components:
                        interface.data['components'][key] = components[key]
                source_shell = components.get('shell', {})
                for key in ('theme', 'menu_width', 'help_width'):
                    if key in source_shell:
                        shell[key] = source_shell[key]
            shell['panel'] = 'none'
            active = original.data.get('active_tab')
            if active not in missing:
                active = tabs[-1]['id']
            for tab in original.tabs:
                if tab['id'] in missing:
                    tab.pop('client_version', None)
                    tab.pop('unlocked', None)
                    interface.tabs.append(tab)
            engine.activate_tab(active)
            return html_response(
                Pool().get('cassini.shell')(render=False).render_app(),
                {'HX-Push-Url': active_workspace_url(engine)})

        context = Transaction().context
        with div(cls='vs-modal-backdrop') as backdrop:
            with section(role='dialog', aria_modal='true',
                    aria_labelledby='sessions-title',
                    cls='vs-modal vs-resizable-dialog vs-sessions-dialog'):
                h2(_('Sessions'), id='sessions-title')
                if sessions:
                    p(_('Copy tabs from another session. Both sessions '
                            'will keep their own changes.'), cls='vs-muted')
                else:
                    p(_('No other sessions have tabs to restore.'))
                for workspace, tabs in sessions:
                    date_ = to_local_datetime(
                        workspace.write_date or workspace.create_date, context)
                    device = workspace.state.get('components', {}).get(
                        'shell', {}).get('device')
                    with form(hx_post=type(self).url(),
                            hx_target='#cassini', hx_swap='outerHTML',
                            hx_disabled_elt='find button'):
                        input_(type='hidden', name='source', value=workspace.id)
                        with div():
                            stamp = date_.strftime(date_format(context) + ' %H:%M')
                            strong(f'{device} · {stamp}' if device else stamp)
                            p(', '.join(tab['title'] for tab in tabs))
                        button(_('Restore tabs'), type='submit',
                            cls='vs-button vs-button-primary')
                with div(cls='vs-dialog-actions'):
                    button(_('Close'), type='button', cls='vs-button',
                        data_close_modal='true')
        return backdrop


class OpenNotification(CassiniEndpoint):
    'Open a Tryton Notification'
    __name__ = 'cassini.open.notification'
    _url = '/notification/<int:notification>/open'

    notification = fields.Integer('Notification')

    @handle_endpoint_errors
    def render(self):
        Notification = Pool().get('res.notification')
        records = Notification.search([
                ('id', '=', self.notification),
                ('user', '=', Transaction().user),
                ], limit=1)
        if not records:
            raise ValueError(_('Unknown notification'))
        notification, = records
        if notification.unread:
            Notification.mark_read([notification])

        opened = None
        action = notification._action_value
        if action:
            opened = self.engine.open_action(action)
        elif notification.model and notification.records:
            record_ids = json.loads(notification.records)
            action = {
                'id': None,
                'name': notification.label or notification.model,
                'type': 'ir.action.act_window',
                'res_model': notification.model,
                'res_id': record_ids[0] if len(record_ids) == 1 else None,
                'views': [],
                'domains': [],
                'pyson_domain': json.dumps([
                        ['id', 'in', record_ids]]),
                'pyson_context': '{}',
                'pyson_order': 'null',
                'pyson_search_value': '[]',
                'limit': 100,
                }
            opened = self.engine.open_action(action, {
                    'model': notification.model,
                    'id': record_ids[0] if len(record_ids) == 1 else None,
                    'ids': record_ids,
                    })
        self.engine.interface.component('shell', {})['user_menu'] = False
        self.engine.save()
        headers = {}
        if isinstance(opened, dict) and opened.get('id'):
            headers['HX-Push-Url'] = Pool().get(
                'cassini.activate.tab').url(tab=opened['id'])
        return html_response(
            Pool().get('cassini.shell')(render=False).render_app(),
            headers)


class OpenNotifications(CassiniEndpoint):
    'Open All Tryton Notifications'
    __name__ = 'cassini.open.notifications'
    _url = '/notifications/open'

    @handle_endpoint_errors
    def render(self):
        action = {
            'id': None,
            'name': 'Notifications',
            'type': 'ir.action.act_window',
            'res_model': 'res.notification',
            'views': [],
            'domains': [],
            'pyson_domain': json.dumps([
                    ['user', '=', Transaction().user]]),
            'pyson_context': '{}',
            'pyson_order': json.dumps([['id', 'DESC']]),
            'pyson_search_value': '[]',
            'limit': 100,
            }
        tab = self.engine.open_action(action)
        state = self.engine.interface.component('shell', {})
        state['user_menu'] = False
        self.engine.save()
        shell = Pool().get('cassini.shell')(render=False)
        return workspace_response(self.engine,
            {'HX-Push-Url': Pool().get(
                    'cassini.activate.tab').url(tab=tab['id'])},
            extra_fragments=[Fragment('user-menu-host', shell.user_menu(state))])


def nan_popup_menu():
    ChatNew = Pool().get('cassini.chat.new')
    Agent = optional_model('nantic.agent')
    agents = []
    if Agent:
        agents = Agent.search([
                ('available_as_nan', '=', True),
                ('visible', '=', True),
                ], order=[('name', 'ASC')])
    with div(
            cls='vs-popup-menu vs-nan-popup-menu',
            role='menu', aria_label=_('NaNs')) as menu:
        with button(
                _('Default'), type='button', role='menuitem',
                cls='vs-popup-item', hx_post=ChatNew.url(),
                hx_target='#help-panel', hx_swap='outerHTML'):
            pass
        for agent in agents:
            with button(
                    agent.name, type='button', role='menuitem',
                    cls='vs-popup-item', hx_post=ChatNew.url(),
                    hx_vals=json.dumps({'nan': agent.id}),
                    hx_target='#help-panel', hx_swap='outerHTML'):
                pass
    return menu


def extract_chat_references(text):
    """Separate the record references appended by nantic_connection."""
    start = text.rfind('<details class="chat-details">')
    if start < 0 or not text.rstrip().endswith('</details>'):
        return
    block = html.fragment_fromstring(text[start:], create_parent=True)
    records = set()
    for element in block.iter('a'):
        href = element.get('href', '')
        if not href.startswith(('https://', 'http://', '/', '#')):
            continue
        route = href.partition('#')[2] or href
        match = re.search(r'(?:^|/)model/([^/;?]+)', route)
        title = element.text_content().strip()
        if match and title:
            records.add((unquote(match[1]), href, title))
    if not records:
        return
    prefix = text[:start].rstrip()
    if prefix.endswith('***'):
        prefix = prefix[:-3].rstrip()
    if prefix.endswith('</style>'):
        prefix = prefix.split('<style>.chat-details > summary')[0].rstrip()
    return prefix, block.findtext('details/summary') or '', records


class HelpPanel(CassiniEndpoint):
    'Cassini Help and Assistant Panel'
    __name__ = 'cassini.help.panel'
    _url = '/help'

    def render(self):
        new_state = (
            'assistant' not in self.engine.interface.data['components'])
        state = self.engine.interface.component('assistant', {
                'section': 'assistant',
                'conversation': None,
                'nan': None,
                'documentation_mode': 'target',
                'documentation_query': '',
                'documentation': None,
                'updates_filter': 'unread',
                'update': None,
                })
        migrated_state = False
        if state.get('section') not in {
                'assistant', 'documentation', 'updates', 'tickets'}:
            state['section'] = 'assistant'
            migrated_state = True
        for key, value in (
                ('nan', None),
                ('documentation_mode', 'target'),
                ('documentation_query', ''),
                ('documentation', None),
                ('updates_filter', 'unread'),
                ('update', None)):
            if key not in state:
                state[key] = value
                migrated_state = True
        if state.get('documentation_mode') not in {'target', 'search'}:
            state['documentation_mode'] = 'target'
            migrated_state = True
        if state.get('updates_filter') not in {'unread', 'latest'}:
            state['updates_filter'] = 'unread'
            migrated_state = True
        if new_state or migrated_state:
            self.engine.save()
        request = current_request()
        standalone = (request and request.path.endswith('/help')
            and request.args.get('assistant_window') == '1'
            and not is_htmx_request())
        if standalone or (request and request.headers.get('X-Cassini-Assistant')):
            state = dict(state, section='assistant', detached=True)
        conversation = None
        if state.get('section') == 'assistant':
            conversation = self.engine.opened_conversation or self.conversation(
                state.get('conversation'))
        with section(
                id='help-panel', cls='vs-help-panel', data_panel_url=self.url(),
                data_speech_url=Pool().get(
                    'cassini.chat.speech').url(),
                data_transcribe_url=Pool().get(
                    'cassini.chat.transcribe').url()) as panel:
            with div(
                    id='help-accordion',
                    cls='vs-help-accordion',
                    role='tablist',
                    aria_multiselectable='false'):
                for identifier, title, image in (
                        ('assistant', _('Assistant'), 'ai.svg'),
                        (
                            'documentation', _('Documentation'),
                            'documentation-24px.svg'),
                        ('updates', _('Updates'), 'update.svg'),
                        (
                            'tickets', _('Tickets and assistance'),
                            'form.svg')):
                    self.accordion_section(
                        identifier, title, image, state, conversation)
        if standalone:
            shell = self.engine.interface.component('shell')
            with div(id='assistant-window',
                    cls='vs-help-sidebar text-slate-900 dark:text-slate-100') as content:
                content.add(icon_filters())
                content.add(panel)
                div(id='notifications', cls='vs-notifications', aria_live='polite')
            layout = Pool().get('cassini.page.layout')(render=False)
            return html_response(layout.render_page(
                    content, page_title=_('Assistant'),
                    theme=shell.get('theme', 'system')))
        return panel

    def accordion_section(
            self, identifier, title, image, state, conversation):
        HelpSection = Pool().get('cassini.help.section')
        opened = state.get('section') == identifier
        with article(
                cls='vs-help-accordion-panel%s' % (
                    ' vs-help-accordion-open' if opened else ''),
                data_help_section=identifier):
            with header(
                    cls='vs-help-accordion-heading',
                    role='tab'):
                with button(
                        type='button',
                        cls='vs-help-accordion-toggle',
                        aria_label=title, title=title,
                        aria_expanded=str(opened).lower(),
                        aria_controls='help-section-' + identifier,
                        hx_post=HelpSection.url(section=identifier),
                        hx_target='#help-panel',
                        hx_swap='outerHTML'):
                    img(
                        src=HELP_ICONS + image, alt='',
                        aria_hidden='true', cls='vs-icon vs-help-section-icon')
                    span(title)
                if opened:
                    with div(
                            id='help-section-actions',
                            cls='vs-help-heading-actions',
                            role='group', aria_label=title):
                        self.section_actions(identifier, state, conversation)
            if opened:
                with div(
                        id='help-section-' + identifier,
                        cls='vs-help-accordion-body',
                        role='tabpanel'):
                    if identifier == 'assistant':
                        with div(cls='vs-assistant-away'):
                            p(_('The assistant is open in another window.'))
                            button(_('Show window'), type='button',
                                cls='vs-button vs-button-primary', data_show_assistant='1')
                            button(_('Dock assistant'), type='button',
                                cls='vs-button', data_dock_assistant='1')
                        self.assistant_section(conversation, state)
                    elif identifier == 'documentation':
                        active = self.engine.interface.active_tab
                        self.documentation_section(state, active and active.get('model'))
                    elif identifier == 'updates':
                        self.updates_section(state)
                    else:
                        self.tickets_section()
        if opened:
            # Keep the active section's place in the mobile navigation row.
            with button(
                    type='button', cls='vs-help-current',
                    title=title, aria_label=title, aria_current='true',
                    popovertarget='help-section-actions'):
                img(src=HELP_ICONS + image, alt='',
                    cls='vs-icon vs-help-section-icon')

    def section_actions(self, identifier, state, conversation):
        if identifier == 'assistant':
            ChatNew = Pool().get('cassini.chat.new')
            HelpNanOptions = Pool().get('cassini.help.nan.options')
            HelpResource = Pool().get('cassini.help.resource')
            Conversation = optional_model('nantic.chat.conversation')
            Agent = optional_model('nantic.agent')
            with form(
                    cls=(
                        'vs-help-heading-form '
                        'vs-new-conversation-group'),
                    hx_post=ChatNew.url(),
                    hx_target='#help-panel',
                    hx_swap='outerHTML'):
                with button(
                        type='submit',
                        cls=(
                            'vs-help-heading-button '
                            'vs-new-conversation-button'),
                        title=_('New conversation'),
                        aria_label=_('New conversation'),
                        disabled=not Conversation or None):
                    icon('create')
                if Agent:
                    with details(
                            cls='vs-popup vs-nan-popup'):
                        with summary(
                                cls=(
                                    'vs-help-heading-button '
                                    'vs-nan-toggle'),
                                role='button',
                                title=_('Start with a NaN'),
                                aria_label=_('Choose a NaN'),
                                hx_post=HelpNanOptions.url(),
                                hx_trigger='click, cassini-refresh-nans',
                                hx_target='next .vs-nan-popup-menu',
                                hx_select='.vs-nan-popup-menu > *',
                                hx_swap='innerHTML'):
                            icon('arrow-down')
                        nan_popup_menu()
            with button(
                    type='button',
                    cls=(
                        'vs-help-heading-button '
                        'vs-help-heading-separated'),
                    title=_('Conversations'),
                    aria_label=_('Conversations'),
                    hx_post=HelpResource.url(resource='conversations'),
                    hx_target='#workspace',
                    hx_swap='outerHTML'):
                icon('history')
            agents_title = _('NaNs and elves')
            goblin = HELP_ICONS + 'goblin.svg'
            if HelpResource.get_workspace_action_id():
                tools_title = _('Assistant tools')
                with details(cls='vs-popup vs-help-heading-separated '
                        'vs-assistant-resources'):
                    with summary(cls='vs-help-heading-button', role='button',
                            title=tools_title, aria_label=tools_title,
                            aria_haspopup='menu'):
                        toolbox_icon()
                    with div(cls='vs-popup-menu', role='menu',
                            aria_label=tools_title):
                        for resource, caption, image in (
                                ('agents', agents_title, 'goblin'),
                                ('workspaces', _('Workspaces'), 'workspace')):
                            with button(type='button', role='menuitem',
                                    cls='vs-popup-item vs-popup-item-icon',
                                    hx_post=HelpResource.url(resource=resource),
                                    hx_target='#workspace', hx_swap='outerHTML'):
                                icon(image)
                                span(caption)
            else:
                with button(type='button',
                        cls='vs-help-heading-button vs-help-heading-separated',
                        title=agents_title, aria_label=agents_title,
                        hx_post=HelpResource.url(resource='agents'),
                        hx_target='#workspace', hx_swap='outerHTML'):
                    img(src=goblin, alt='', aria_hidden='true', cls='vs-icon')
            detached = state.get('detached')
            title = (_('Dock assistant') if detached
                else _('Open assistant in a new window'))
            with button(type='button',
                    cls='vs-help-heading-button vs-help-heading-separated',
                    title=title, aria_label=title,
                    data_dock_assistant='1' if detached else None,
                    data_detach_assistant=(
                        None if detached else self.url() + '?assistant_window=1')):
                if detached:
                    # Same frame as tryton-open, with the arrow pointing in.
                    raw('<svg class="vs-icon" viewBox="0 0 24 24" '
                        'aria-hidden="true" fill="none" stroke="currentColor" '
                        'stroke-width="2"><path d="M12 4H5a1 1 0 0 0-1 1v14'
                        'a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7"/>'
                        '<path d="M20 4 9 15m0-7v7h7"/></svg>')
                else:
                    icon('open')
        elif identifier == 'documentation':
            HelpDocumentation = Pool().get(
                'cassini.help.documentation')
            with div(cls='vs-help-heading-group'):
                for action, image, title in (
                        (
                            'target', 'target-documentation.svg',
                            _('Contextual documentation')),
                        ('search-mode', None, _('Search words'))):
                    mode = (
                        'search' if action == 'search-mode' else action)
                    with button(
                            type='button',
                            cls='vs-help-heading-button%s' % (
                                ' vs-button-active'
                                if state.get('documentation_mode') == mode
                                else ''),
                            aria_pressed=str(
                                state.get('documentation_mode')
                                == mode).lower(),
                            title=title, aria_label=title,
                            hx_post=HelpDocumentation.url(action=action),
                            hx_target='#help-panel',
                            hx_swap='outerHTML'):
                        if image:
                            img(
                                src=HELP_ICONS + image,
                                alt='', aria_hidden='true', cls='vs-icon')
                        else:
                            icon('search')
        elif identifier == 'updates':
            HelpUpdates = Pool().get('cassini.help.updates')
            HelpResource = Pool().get('cassini.help.resource')
            with div(cls='vs-help-heading-group'):
                for filter_, image, title in (
                        ('unread', 'email-24px.svg', _('Pending')),
                        (
                            'latest', 'hourglass_arrow_down-24px.svg',
                            _('Latest'))):
                    with button(
                            type='button',
                            cls='vs-help-heading-button%s' % (
                                ' vs-button-active'
                                if state.get('updates_filter') == filter_
                                else ''),
                            aria_pressed=str(
                                state.get('updates_filter')
                                == filter_).lower(),
                            title=title, aria_label=title,
                            hx_post=HelpUpdates.url(filter=filter_),
                            hx_target='#help-panel',
                            hx_swap='outerHTML'):
                        img(
                            src=HELP_ICONS + image,
                            alt='', aria_hidden='true', cls='vs-icon')
            with div(
                    cls=(
                        'vs-help-heading-group '
                        'vs-help-heading-separated')):
                with button(
                        type='button',
                        cls='vs-help-heading-button',
                        title=_('All updates'),
                        aria_label=_('All updates'),
                        hx_post=HelpResource.url(resource='updates'),
                        hx_target='#workspace',
                        hx_swap='outerHTML'):
                    icon('history')
        else:
            with div(cls='vs-help-heading-group'):
                with button(
                        type='button',
                        cls='vs-help-heading-button',
                        title=_('Remote assistance'),
                        aria_label=_('Remote assistance'),
                        data_help_cobrowse='true'):
                    img(
                        src=HELP_ICONS + 'support_agent-24px.svg',
                        alt='', aria_hidden='true', cls='vs-icon')

    def conversation(self, identifier):
        Conversation = optional_model('nantic.chat.conversation')
        if not Conversation or not identifier:
            return None
        records = Conversation.search([
                ('identifier', '=', identifier),
                ('create_uid', '=', Transaction().user),
                ], limit=1)
        return records[0] if records else None

    def assistant_section(self, conversation, state):
        Conversation = optional_model('nantic.chat.conversation')
        if not Conversation:
            p(
                _('Install nantic_connection to enable the integrated '
                'assistant.'),
                cls='vs-notice')
        self.chat(conversation, state, bool(Conversation))

    @staticmethod
    def chat_revision(conversation):
        # Appending a message or changing execution_state does not always
        # update the conversation's write_date.
        revision = (
            conversation.get_client_revision(),
            conversation.get_last_message_id(),
            conversation.execution_state,
            conversation.stop_requested,
            conversation.error,
            max((a.id for a in conversation.artifacts), default=0),
            )
        return ':'.join(map(str, revision))

    def chat_heading(self, conversation, state):
        Conversation = Pool().get('nantic.chat.conversation')
        OpenResource = Pool().get('cassini.open.resource')
        ChatRequest = Pool().get('cassini.chat.request')
        agent = conversation.get_agent_info() if conversation else None
        if not agent and state.get('nan'):
            Agent = optional_model('nantic.agent')
            agents = Agent and Agent.search([
                    ('id', '=', int(state['nan'])),
                    ('visible', '=', True),
                    ], limit=1)
            if agents:
                agent = {'id': agents[0].id, 'name': agents[0].name}
        title = (conversation and conversation.title) or _('New conversation')
        notify = (conversation.notify if conversation
            else Conversation.default_notify()) or 'never'
        choices = Conversation.fields_get(['notify'])['notify']['selection']
        with div(cls='vs-nan-conversation-pill'):
            if agent:
                with button(
                        type='button', cls='vs-conversation-link',
                        hx_post=OpenResource.url(
                            model='nantic.agent', record=agent['id']),
                        hx_target='#workspace', hx_swap='outerHTML'):
                    strong(agent['name'])
                raw(': ')
            if conversation:
                a(title, href=conversation.__href__, target='_self',
                    cls='vs-conversation-link vs-conversation-title',
                    hx_post=OpenResource.url(
                        model='nantic.chat.conversation',
                        record=conversation.id),
                    hx_target='#workspace', hx_swap='outerHTML')
            else:
                span(title, cls='vs-conversation-title')
            with span(cls='vs-assistant-notify', data_notify=notify):
                raw('<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" '
                    'stroke="currentColor" stroke-width="1.7" '
                    'stroke-linecap="round" stroke-linejoin="round">'
                    '<path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18'
                    'c0-2-3-2-3-9M10 21h4"/>'
                    '<path class="vs-notify-muted" d="m3 3 18 18"/></svg>')
                # Before the first message the preference travels with the
                # form. Existing conversations save it independently.
                with select(
                        name='notify', cls='vs-chat-notify',
                        aria_label=_('Notifications'), title=dict(choices)[notify],
                        form=None if conversation else 'chat-form',
                        hx_post=ChatRequest.url(response='notify',
                            conversation=conversation.identifier)
                        if conversation else None,
                        hx_swap='none'):
                    for value, label_ in choices:
                        option(label_, value=value, selected=notify == value or None)
        source = conversation and conversation.get_source_record_info()
        if source and source['rec_name']:
            with div(cls='vs-nan-conversation-pill'):
                a(': '.join(filter(None, [
                            source['model_name'], source['rec_name']])),
                    cls='vs-conversation-link', href=source['link'],
                    target='_self', hx_post=OpenResource.url(
                        model=source['model'], record=source['id']),
                    hx_target='#workspace', hx_swap='outerHTML')

    @staticmethod
    def chat_thoughts(group, pending):
        first = group[0][0]
        with article(data_chat_item=first, cls='vs-chat-message vs-chat-thinking',
                aria_label=_('Assistant')):
            with details(id='thoughts-' + first, cls='chat-details'):
                if pending:
                    # Only the last progress message belongs in the live label.
                    text = re.sub(r'<details\b.*?</details>', '', group[-1][1],
                        flags=re.I | re.S)
                    text = re.sub(r'(^|\n)\s*(?:-{3,}|\*{3,}|_{3,})\s*$', '', text)
                    markdown_div(text.strip(), container=summary, data_chat_markdown='true')
                else:
                    seconds = int(sum(duration for _, _, duration in group) + .5)
                    hours, remainder = divmod(seconds, 3600)
                    minutes, seconds = divmod(remainder, 60)
                    duration = (f'{hours}:{minutes:02}:{seconds:02}' if hours
                        else f'{minutes}:{seconds:02}')
                    summary('🤔 ' + _('Thought for') + ' ' + duration)
                with div(cls='chat-details-body'):
                    for key, text, _duration in group:
                        markdown_div(text, id='thought-' + key, cls='vs-chat-content',
                            data_chat_markdown='true')

    def chat_messages(self, conversation, working, files):
        # Use the same complete, filtered message stream as Sao, including
        # the ordering of tool confirmations and hidden internal messages.
        thoughts = []
        references = set()
        reference_label = ''
        windows = Pool().get('cassini.chat.window').for_conversation(conversation)
        with Transaction().set_context(_cassini_chat=True):
            messages = conversation.get_open_action()['messages']
        request_message = None
        for index, item in enumerate(messages):
            kind = item['type']
            key = f'{conversation.id}-{index}'
            text = item.get('content') or ''
            if kind == 'user' and not text and not item.get('attachments'):
                continue
            if kind == 'assistant':
                thinking = re.match(r'^\s*🤔\s*[*_]', text)
                if thinking or references:
                    links = extract_chat_references(text)
                    if links:
                        text, label_, records = links
                        references.update(records)
                        if not thinking or not reference_label:
                            reference_label = label_ or reference_label
                if thinking:
                    # The last progress update and answer may share a message.
                    match = re.match(
                        r'^(\s*🤔\s*([*_]).*?\2)(?=\s|$|<)(.*)$', text, re.S)
                    rest = match[3].strip() if match else ''
                    if re.fullmatch(r'(?:-{3,}|\*{3,}|_{3,})', rest):
                        rest = ''
                    thought = match[1].strip() if rest else text
                    thoughts.append((key, thought, max(0, item.get(
                                    'execution_time') or 0)))
                    if not rest:
                        continue
                    text = rest
                    key += '-answer'
            if thoughts:
                self.chat_thoughts(thoughts, False)
                thoughts.clear()
            # Keep the action below the whole reply, including tool output.
            if kind == 'user':
                if request_message:
                    chat_window_buttons(request_message, windows.get(request_message, []))
                request_message = item.get('cassini_message')
            with article(data_chat_item=key, cls='vs-chat-message vs-chat-' + kind,
                    aria_label=_('You') if kind == 'user' else _('Assistant')):
                attributes = {'id': 'chat-content-' + key, 'cls': 'vs-chat-content'}
                if kind == 'assistant':
                    markdown_div(text, files=files, source={'conversation': conversation.identifier,
                            'message': index}, data_chat_markdown='true', **attributes)
                else:
                    div(text, data_chat_plain='true', **attributes)
                if item.get('attachments'):
                    with ul(cls='vs-chat-attachments'):
                        for file in item['attachments']:
                            with li():
                                a(file['name'], href=file['url'],
                                    download=file['name'])
                if kind == 'assistant' and references:
                    Model = Pool().get('ir.model')
                    groups = {}
                    for model, href, title in references:
                        groups.setdefault(model, []).append((title, href))
                    with details(cls='chat-details'):
                        summary(reference_label)
                        with div(cls='chat-details-body'):
                            for model in sorted(groups, key=Model.get_name):
                                with div(cls='chat-details-link-group'):
                                    strong(Model.get_name(model))
                                    with ul():
                                        for title, href in sorted(groups[model]):
                                            with li():
                                                a(title, href=href, target='_self')
                    references.clear()
                    reference_label = ''
        if thoughts:
            self.chat_thoughts(thoughts, working)
        if request_message:
            chat_window_buttons(request_message, windows.get(request_message, []))

    def chat(self, conversation, state, enabled):
        ChatRequest = Pool().get('cassini.chat.request')
        ChatRefresh = Pool().get('cassini.chat.refresh')
        HelpResource = Pool().get('cassini.help.resource')
        working = (conversation and conversation.execution_state
            and conversation.execution_state != 'wait_confirmation'
            and not conversation.stop_requested and not conversation.error)
        url = bus_url() if conversation else None
        tokens = {}
        if conversation and conversation.artifacts:
            from trytond.modules.nantic_connection.chat_tools import RECORD_DELIMITER
            Reference = Pool().get('nantic.chat.reference')
            tokens = {
                ref.reference_id: ref.llm_id[len(RECORD_DELIMITER):-len(RECORD_DELIMITER)]
                for ref in Reference.search([
                        ('conversation', '=', conversation.id),
                        ('database', '=', Reference.get_database_id()),
                        ('reference_model', '=', 'nantic.chat.artifact'),
                        ])}
        files = [
            (file.id, file.name, file.mimetype or mimetypes.guess_type(file.name)[0],
                ChatArtifact.url(conversation=conversation.id, artifact=file.id),
                tokens.get(file.id))
            for file in conversation.artifacts
            ] if conversation else []
        with section(
                id='assistant-chat',
                data_tryton_host=HOSTNAME,
                data_database=Transaction().database.name,
                cls='vs-chat',
                data_conversation=(
                    conversation.identifier if conversation else None),
                data_latest_artifact=(
                    max((file.id for file in conversation.artifacts), default=0)
                    if conversation else 0),
                data_chat_revision=(
                    self.chat_revision(conversation) if conversation else None),
                data_chat_bus_url=url,
                data_chat_channel=conversation.bus_channel if url else None,
                data_chat_working='true' if working else None,
                data_chat_poll_url=ChatRefresh.url() if conversation else None
                ) as chat:
            with div(
                    id='chat-output',
                    cls='vs-chat-messages',
                    aria_live='polite'):
                if enabled:
                    self.chat_heading(conversation, state)
                if conversation:
                    self.chat_messages(conversation, working, files)
                else:
                    p(
                        _('Start a conversation. The active model, record, '
                        'selection, domain and language are sent as context.'),
                        cls='vs-muted')
                if working:
                    div(
                        cls='vs-chat-working',
                        role='status',
                        aria_label=_('Assistant is working'))
            if (conversation
                    and conversation.execution_state == 'wait_confirmation'):
                with div(cls='vs-chat-confirmation'):
                    p(_('The assistant needs confirmation to continue.'))
                    for response, title in (
                            ('denied', _('Deny')),
                            ('accepted', _('Allow'))):
                        button(
                            title, type='button',
                            cls='vs-button%s' % (
                                ' vs-button-primary'
                                if response == 'accepted' else ''),
                            hx_post=ChatRequest.url(response=response),
                            hx_target='#help-panel',
                            hx_swap='outerHTML')
            # The workspace owns the current undo target, even when hidden on mobile.
            button(_('Undo assistant changes'), type='submit', form='assistant-undo',
                cls='vs-button vs-chat-undo')
            with form(
                    id='chat-form', cls='vs-chat-form',
                    enctype='multipart/form-data',
                    hx_post=ChatRequest.url(),
                    hx_encoding='multipart/form-data',
                    hx_target='#help-panel',
                    hx_swap='outerHTML',
                    data_chat_form='true'):
                input_(
                    type='file', name='attachments', multiple=True,
                    cls='vs-chat-file-input',
                    data_chat_files='true')
                div(
                    cls='vs-uploaded-files',
                    data_uploaded_files='true',
                    aria_live='polite')
                textarea(
                    id='message', name='content', rows=1,
                    placeholder=_('Ask the assistant…'),
                    aria_label=_('Message'),
                    disabled=not enabled or None,
                    cls='vs-chat-message-input')
                with div(cls='vs-chat-composer-actions'):
                    with button(
                            type='button',
                            cls='vs-chat-action',
                            title=_('Documents and attachments'),
                            aria_label=_('Documents and attachments'),
                            disabled=(
                                not enabled or not conversation or None),
                            data_chat_artifacts='true',
                            hx_post=HelpResource.url(
                                resource='artifacts',
                                conversation=(
                                    conversation.identifier
                                    if conversation else '')),
                            hx_target='#workspace',
                            hx_swap='outerHTML'):
                        img(
                            src=HELP_ICONS + 'artifacts.svg',
                            alt='', aria_hidden='true', cls='vs-icon')
                    with details(cls='vs-popup vs-chat-tools'):
                        summary('+', cls='vs-chat-action',
                            aria_label=_('Tools'), title=_('Tools'))
                        with div(cls='vs-chat-actions-left'):
                            for action, image, title in (
                                    (
                                        'upload', 'upload-file.svg',
                                        _('Attach files')),
                                    (
                                        'capture', 'upload-screenshot.svg',
                                        _('Attach screenshot')),
                                    (
                                        'record', 'upload-record.svg',
                                        _('Attach recording'))):
                                with button(
                                        type='button',
                                        cls='vs-chat-action',
                                        title=title, aria_label=title,
                                        disabled=not enabled or None,
                                        **{'data_help_' + action: 'true'}):
                                    img(
                                        src=HELP_ICONS + image, alt='',
                                        aria_hidden='true', cls='vs-icon')
                            with button(
                                    type='button',
                                    cls='vs-chat-action',
                                    title=_('Toggle assistant voice'),
                                    aria_label=_('Toggle assistant voice'),
                                    disabled=not enabled or None,
                                    data_help_speech='true'):
                                img(
                                    src=(
                                        HELP_ICONS
                                        + 'text_speech_shutdown.svg'),
                                    alt='', aria_hidden='true',
                                    cls='vs-icon')
                    with div(cls='vs-chat-actions-right'):
                        with button(
                                type='button',
                                cls='vs-chat-action',
                                title=_('Speech to text'),
                                aria_label=_('Speech to text'),
                                disabled=not enabled or None,
                                data_help_voice='true',
                                data_recording_title=_('Stop recording')):
                            img(
                                src=HELP_ICONS + 'mic.svg',
                                alt='', aria_hidden='true', cls='vs-icon')
                            raw('<svg class="vs-icon vs-voice-icon" '
                                'viewBox="0 0 24 24" aria-hidden="true">'
                                '<rect x="5" y="5" width="14" height="14" '
                                'rx="2" fill="currentColor"/></svg>')
                        with button(
                                type='submit',
                                cls='vs-chat-action vs-chat-send',
                                title=_('Send'), aria_label=_('Send'),
                                data_chat_send='true',
                                data_recording_title=_('Send transcription'),
                                disabled=not enabled or None):
                            img(
                                src=HELP_ICONS + 'send.svg',
                                alt='', aria_hidden='true', cls='vs-icon')
                            raw('<svg class="vs-icon vs-voice-icon" '
                                'viewBox="0 0 24 24" aria-hidden="true">'
                                '<path d="M12 20V4m-7 7 7-7 7 7" fill="none" '
                                'stroke="currentColor" stroke-width="2.5" '
                                'stroke-linecap="round" stroke-linejoin="round"/>'
                                '</svg>')
                        with button(
                                type='button',
                                cls='vs-chat-action vs-chat-stop',
                                title=_('Stop'), aria_label=_('Stop'),
                                hx_post=ChatRequest.url(response='stop'),
                                hx_params='none', hx_disabled_elt='this',
                                hx_target='#help-panel', hx_swap='outerHTML'):
                            img(
                                src=HELP_ICONS + 'stop.svg',
                                alt='', aria_hidden='true', cls='vs-icon')
        return chat

    @staticmethod
    def documentation_groups(manual, model):
        # Read translated paragraphs in bulk. Traversing the One2Many and
        # its parent headings repeatedly loads large sets of ORM records.
        Paragraph = Pool().get('nantic_connection.documentation.paragraph')
        names = ['id', 'nantic_id', 'placeholders', 'parent_heading',
            'heading_path', 'nearest_heading']
        # Keep field permissions and record rules on the bulk query.
        Paragraph._before_read([], names + ['document', 'sequence', 'content'])
        visible = Paragraph.search(
            [('document', '=', manual.id)], order=[], query=True)
        table, join, translated = Paragraph.content._get_translation_column(
            Paragraph, 'content')
        content = Coalesce(NullIf(translated, ''), table.content)
        cursor = Transaction().connection.cursor()
        cursor.execute(*join.select(
                *(getattr(table, name) for name in names), content,
                where=table.id.in_(visible),
                order_by=[table.sequence, table.id]))
        columns = names + ['content']
        by_id = {row[0]: SimpleNamespace(**dict(zip(columns, row)))
            for row in cursor}
        paragraphs = list(by_id.values())
        for paragraph in paragraphs:
            paragraph.parent_heading = by_id.get(paragraph.parent_heading)

        Documentation = type(manual)
        matched = {}
        if model:
            selected = [paragraph for paragraph in paragraphs
                if model in Documentation._get_placeholder_models(
                    paragraph.placeholders)]
            if not selected:
                return []
            matched = Documentation._matched_paragraph_ids_by_key(selected)
        # Populate the outline with the full manual before filtering so
        # contextual titles retain their original section numbers.
        Documentation._document_outline(manual, paragraphs)
        if model:
            paragraphs = Documentation._include_selected_heading_groups(
                paragraphs, selected)
        return Documentation._group_paragraphs_by_heading(
            manual, paragraphs, matched)

    @classmethod
    def documentation_section(cls, state, model, *, wizard=None):
        Documentation = optional_model('nantic_connection.documentation')
        HelpDocumentation = Pool().get(
            'cassini.help.documentation')
        search_mode = state.get('documentation_mode') == 'search'
        if search_mode:
            with form(
                    cls='vs-help-documentation-search',
                    hx_post=HelpDocumentation.url(action='search'),
                    hx_target='#help-panel',
                    hx_swap='outerHTML'):
                input_(
                    type='search', name='query',
                    id='help-documentation-search-input',
                    value=state.get('documentation_query') or '',
                    placeholder=_('Search documentation…'),
                    aria_label=_('Search documentation'),
                    cls='vs-input',
                    hx_trigger='input changed delay:350ms',
                    hx_post=HelpDocumentation.url(action='search'),
                    hx_target='#help-panel',
                    hx_swap='outerHTML',
                    hx_sync='this:replace',
                    hx_preserve='true',
                    hx_include='this')
        if not Documentation:
            p(
                _('Documentation is available when nantic_connection is '
                'installed.'),
                cls='vs-notice')
            return
        manual_url = '/%s/documentation/' % quote(
            Transaction().database.name, safe='')
        target = '#wizard-help-' + wizard if wizard else '#help-panel'
        if wizard:
            HelpDocumentation = Pool().get('cassini.wizard.help')
        query = state.get('documentation_query') or ''
        selected = state.get('documentation')
        documents = []
        if search_mode:
            if query:
                documents = Documentation.search_help_documents(
                    query, model=model, limit=20)
        else:
            # The document index contains the union of paragraph placeholders.
            # Let Tryton narrow the candidates before checking exact matches
            # and grouping paragraphs in the user's language.
            Documentation._before_read([], ['paragraphs', 'placeholders'])
            domain = [('active', '=', True)]
            if model:
                domain.append(('placeholders', 'like', f'%{model}%'))
            for manual in Documentation.search(domain, order=[
                        ('request_nantic_id', 'ASC'), ('type.name', 'ASC')]):
                groups = cls.documentation_groups(manual, model)
                for index, group in enumerate(groups, 1):
                    card = Documentation._build_group_data(
                        manual, group, index, model=model)
                    documents.append(card)
                    if selected == card['id']:
                        card['content_html'] = Documentation._render_voyager_html(
                            group['paragraphs'])
                        break
                    if len(documents) == 20:
                        break
                if len(documents) == 20 or (
                        documents and documents[-1]['id'] == selected):
                    break
        document = next((
                item for item in documents
                if str(item.get('id')) == str(selected)), None)
        if document:
            if kind := document.get('document_kind'):
                manual_url += '?kind=' + quote(kind, safe='')
            if anchor := document.get('target_id'):
                manual_url += '#' + quote(anchor, safe='')
            with div(cls='vs-help-document-nav'):
                with button(
                        type='button', cls='vs-link',
                        hx_post=(HelpDocumentation.url(
                                tab=wizard, action='documentation')
                            if wizard else HelpDocumentation.url(action='back')),
                        hx_target=target, hx_swap='outerHTML'):
                    icon('back')
                    span(_('Back'))
                with a(href=manual_url, target='_blank', rel='noopener',
                        cls='vs-link', title=_('Full manual'),
                        aria_label=_('Full manual')):
                    icon('open')
            with article(cls='vs-help-document'):
                h4(document.get('title') or _('Documentation'))
                content = document.get('content_html')
                if isinstance(content, (bytes, bytearray)):
                    content = bytes(content).decode('utf-8')
                elif isinstance(content, list):
                    content = bytes(content).decode('utf-8')
                if content:
                    div(
                        raw(content),
                        cls='vs-help-document-content')
                else:
                    p(document.get('content') or document.get('excerpt') or '')
            return
        if not documents and (not search_mode or query):
            p(_('No documentation found.'), cls='vs-muted')
        with div(cls='vs-help-document-list'):
            for document in documents:
                with button(
                        type='button',
                        cls='vs-help-document-result',
                        hx_post=HelpDocumentation.url(
                            action='open', document=str(document.get('id')),
                            **({'tab': wizard} if wizard else {})),
                        hx_target=target,
                        hx_swap='outerHTML'):
                    strong(
                        document.get('title')
                        or _('Documentation'))
                    span(
                        document.get('excerpt') or '',
                        cls='vs-muted')
        with div(cls='vs-help-document-links'):
            a(_('Full manual'), href=manual_url, target='_blank',
                rel='noopener')
            a(_('Shortcuts'), href='#', data_shortcut_help='true',
                aria_haspopup='dialog')

    def updates_section(self, state):
        Notification = optional_model('nantic_connection.notification')
        HelpUpdates = Pool().get('cassini.help.updates')
        if not Notification:
            p(
                _('Application updates are available when '
                'nantic_connection is installed.'),
                cls='vs-notice')
            return
        tab = self.engine.interface.active_tab
        filter_ = state.get('updates_filter') or 'unread'
        notifications = help_updates(tab, filter_, update=state.get('update'))
        if state.get('update') and notifications:
            with button(
                    _('Back'), type='button',
                    cls='vs-help-document-back',
                    hx_post=HelpUpdates.url(update=''),
                    hx_target='#help-panel',
                    hx_swap='outerHTML'):
                pass
            content = notifications[0].get_notification_html()
            div(raw(content.decode('utf-8')), cls='vs-help-update-content')
            return
        if state.get('update'):
            notifications = help_updates(tab, filter_)
        if not notifications:
            p(_('No updates available.'), cls='vs-muted')
            return
        with div(cls='vs-help-update-list'):
            for update in notifications:
                with button(
                        type='button',
                        cls='vs-help-update%s' % (
                            '' if update.has_read
                            else ' vs-help-update-unread'),
                        hx_post=HelpUpdates.url(
                            update=update.id),
                        hx_target='#help-panel',
                        hx_swap='outerHTML'):
                    with div(cls='vs-update-header'):
                        if update.datetime:
                            stamp = to_local_datetime(update.datetime, Transaction().context)
                            span(stamp.strftime(date_format(Transaction().context)))
                        span(cls='vs-update-dot vs-update-' + (update.severity or ''),
                            title=update.severity)
                        numbers = [str(t.number) for t in update.tickets if t.number]
                        if numbers:
                            span(', '.join(numbers))
                    span(update.subject or _('Update'), cls='vs-update-subject')

    def tickets_section(self):
        Ticket = optional_model('nantic.ticket')
        HelpResource = Pool().get('cassini.help.resource')
        if not Ticket:
            p(
                _('Support tickets are available when nantic_connection is '
                'installed.'),
                cls='vs-notice')
            return
        p(
            _('Track the tickets you have created via the chat, monitor '
                'their status, and add new comments as needed.'))
        with div(cls='vs-help-ticket-schedule'):
            span(_(
                'Monday to Thursday from 9 to 17:30 and Friday from 9 to 15'))
            br()
            span(_('(CET/CEST time zone)'))
        with div(cls='vs-help-ticket-schedule'):
            span(_(
                'You must have an active hour pack, where the time spent '
                'answering will be charged with a'))
            span(' ')
            strong(_('minimum of 15 minutes'))
            span('.')
        with button(
                _('See tickets'), type='button',
                cls='vs-button vs-button-primary',
                hx_post=HelpResource.url(resource='tickets'),
                hx_target='#workspace',
                hx_swap='outerHTML'):
            pass


class HelpNanOptions(CassiniEndpoint):
    'Refresh the NaN Options'
    __name__ = 'cassini.help.nan.options'
    _url = '/help/nans'

    def render(self):
        return nan_popup_menu()


class HelpSection(CassiniEndpoint):
    'Switch the Open Help Accordion Section'
    __name__ = 'cassini.help.section'
    _url = '/help/section/<string:section>'

    section = fields.Char('Section')

    @handle_endpoint_errors
    def render(self):
        if self.section not in {
                'assistant', 'documentation', 'updates', 'tickets'}:
            raise ValueError(_('Unknown help section'))
        state = self.engine.interface.component('assistant', {})
        state['section'] = self.section
        self.engine.save()
        return Pool().get('cassini.help.panel')().tag()


class ChatRequest(CassiniEndpoint):
    'Send a Request to Nantic Connection'
    __name__ = 'cassini.chat.request'
    _url = '/help/chat'

    content = fields.Text('Content')
    response = fields.Char('Response')
    notify = fields.Char('Notify')
    conversation = fields.Char('Conversation')

    @handle_endpoint_errors
    def render(self):
        Conversation = optional_model('nantic.chat.conversation')
        if not Conversation:
            raise ValueError(_('nantic_connection is not installed'))
        state = self.engine.interface.component('assistant', {})
        from_search = self.response == 'global-search'
        if from_search:
            if len((self.content or '').split()) < 2:
                return Response('', status=204)
            state.update(section='assistant', conversation=None, nan=None)
        identifier = state.get('conversation') or str(uuid.uuid4())
        conversations = Conversation.search([
                ('identifier', '=', identifier),
                ('create_uid', '=', Transaction().user),
                ], limit=1)
        if self.response == 'notify':
            if not conversations or identifier != self.conversation:
                raise ValueError(_('Unknown conversation'))
            if self.notify not in dict(Conversation.notify.selection):
                return Response('', status=400)
            Conversation.write(conversations, {'notify': self.notify})
            return Response('', status=204)
        if self.response == 'stop':
            if not conversations:
                raise ValueError(_('Unknown conversation'))
            Conversation.stop(conversations)
            return Pool().get('cassini.help.panel')().tag()
        uploads = [file for file in current_request().files.getlist(
                'attachments') if file.filename]
        if len(uploads) > 30:
            raise ValueError(_('A maximum of 30 attachments is allowed.'))
        if not (self.content or '').strip() and not uploads and not self.response:
            return Response('', status=204)
        agent = None
        if conversations:
            conversation, = conversations
        else:
            conversation = Conversation(identifier=identifier)
            if self.notify in dict(Conversation.notify.selection):
                conversation.notify = self.notify
            if state.get('nan'):
                from trytond.modules.nantic_connection.routes import (
                    get_requested_nan)
                agent = get_requested_nan({
                        'metadata': {'nan_agent': state['nan']}}, Pool())
                if agent:
                    conversation.origin = agent
                    conversation.title = agent.name
                    if agent.llm:
                        conversation.llm = agent.llm
            conversation.save()
            if agent:
                conversation.add_nan_context(agent)
        tab = self.engine.interface.active_tab or {}
        selected = self.engine.selected_ids(tab, fallback=False)
        current = tab.get('records', {}).get(
            tab.get('current_record'), {}).get('id')
        metadata = {
            'company': Transaction().context.get('company'),
            'language': Transaction().language,
            'current_model': tab.get('model'),
            'current_record': current,
            'selected_records': selected,
            'domain': json.dumps(decode_value(
                    tab.get('domain', [])), default=str),
            'context': decode_value(tab.get('context', {})),
            }
        if state.get('nan'):
            metadata['nan_agent'] = int(state['nan'])
        if agent:
            metadata['nantic_agent'] = {'id': agent.id, 'name': agent.name}
        artifacts = []
        if uploads:
            from trytond.modules.nantic_connection.chat_tools import (
                Artifact as ArtifactTool)
            Artifact = Pool().get('nantic.chat.artifact')
            remaining = ArtifactTool.max_size
            for uploaded in uploads:
                data = uploaded.stream.read(remaining + 1)
                remaining -= len(data)
                if remaining < 0:
                    Transaction().rollback()
                    raise ValueError(_('Attachments are too large.'))
                name = uploaded.filename.replace('\\', '/').split('/')[-1]
                artifacts.append(Artifact(
                        conversation=conversation,
                        name=name.strip()[:255] or 'attachment',
                        mimetype=(uploaded.mimetype
                            or mimetypes.guess_type(name)[0]
                            or 'application/octet-stream'),
                        data=data))
            Artifact.save(artifacts)
        body = {
            'conversation': identifier,
            'content': self.content if (self.content or '').strip() else
                '\n'.join(artifact.name for artifact in artifacts),
            'type': 'text',
            'artifacts': [artifact.id for artifact in artifacts],
            'metadata': metadata,
            }
        if self.response in {'accepted', 'denied'}:
            body['response'] = self.response
            original = conversation.get_last_message_of('user')
            if original:
                # queue_request expects the wire format even when replaying
                # a domain already decoded and stored by the original request.
                metadata = dict(original.metadata or {})
                if isinstance(metadata.get('domain'), (list, tuple)):
                    metadata['domain'] = json.dumps(metadata['domain'])
                body['metadata'] = metadata
        conversation.mark_assistant_messages_as_read()
        if conversation.queue_request(body) and 'response' not in body:
            Pool().get('cassini.draft.snapshot').capture(
                self.engine, tab, conversation.get_last_message_id())
        state['conversation'] = identifier
        if from_search:
            shell = self.engine.interface.component('shell')
            shell['panel'] = 'help'
            self.engine.save()
            return Pool().get('cassini.shell')(
                render=False).sidebar_response(shell)
        self.engine.save()
        return Pool().get('cassini.help.panel')().tag()


def static_svg_preview(data):
    # Only serve a newly serialized, inert SVG as an image. The original
    # remains available as a download, never inserted into the chat DOM.
    if len(data) > 2 * 1024 * 1024:
        return
    try:
        root = etree.fromstring(data, etree.XMLParser(
            resolve_entities=False, load_dtd=False, no_network=True,
            remove_comments=True, remove_pis=True))
    except (etree.XMLSyntaxError, ValueError):
        return
    namespace = '{http://www.w3.org/2000/svg}'
    if root.tag != namespace + 'svg' or root.getroottree().docinfo.doctype:
        return
    elements = {namespace + tag for tag in (
        'svg', 'g', 'title', 'desc', 'path', 'circle', 'ellipse', 'rect',
        'line', 'polygon', 'polyline', 'text', 'tspan', 'defs', 'clipPath',
        'linearGradient', 'radialGradient', 'stop', 'mask')}
    for node in root.iter():
        if node.tag not in elements:
            return
        for key, value in node.attrib.items():
            name = etree.QName(key).localname.lower()
            if (name.startswith('on') or name in {'href', 'style', 'base', 'src'}
                    or ('url(' in value.lower()
                        and not re.fullmatch(r'url\(#[\w.-]+\)', value))):
                return
    return etree.tostring(root, encoding='utf-8')


class ChatAttachment(metaclass=PoolMeta):
    __name__ = 'ir.attachment'

    def get_image(self, name):
        if not (self.name or '').lower().endswith('.svg'):
            return super().get_image(name)
        # Keep the vector image for the browser to scale to the tree cell.
        with Transaction().set_context({'ir.attachment.data': None}):
            data = self.__class__(self.id).data
        preview = static_svg_preview(data or b'')
        if preview and Transaction().context.get(f'{self.__name__}.{name}') == 'size':
            return len(preview)
        return preview


SVG_PREVIEW_CSP = "sandbox; default-src 'none'; frame-ancestors 'none'"


class ChatArtifact(CassiniEndpoint):
    'Private Conversation Artifact'
    __name__ = 'cassini.chat.artifact'
    _url = '/help/chat/<int:conversation>/artifact/<int:artifact>'
    _method = ['GET']

    conversation = fields.Integer('Conversation')
    artifact = fields.Integer('Artifact')

    download = fields.Boolean('Download')

    def render(self):
        Artifact = optional_model('nantic.chat.artifact')
        if not Artifact:
            return Response(status=404)
        with check_access():
            artifacts = Artifact.search([
                    ('id', '=', self.artifact),
                    ('conversation', '=', self.conversation),
                    *Artifact.get_download_domain(),
                    ], limit=1)
            if not artifacts:
                return Response(status=404)
            filename = re.sub(r'[\r\n/\\]', '_', artifacts[0].name) or 'file'
            data = bytes(artifacts[0].data or b'')
        # Determine the format from the bytes, never the supplied MIME type.
        if data.startswith(b'\x89PNG\r\n\x1a\n'):
            mime = 'image/png'
        elif data.startswith(b'\xff\xd8\xff'):
            mime = 'image/jpeg'
        elif data.startswith((b'GIF87a', b'GIF89a')):
            mime = 'image/gif'
        elif data.startswith(b'RIFF') and data[8:12] == b'WEBP':
            mime = 'image/webp'
        elif data.startswith(b'%PDF-'):
            mime = 'application/pdf'
        elif data.startswith(b'RIFF') and data[8:12] == b'WAVE':
            mime = 'audio/wav'
        elif data.startswith(b'OggS'):
            mime = 'audio/ogg'
        elif data.startswith(b'ID3') or (len(data) >= 2
                and data[0] == 255 and data[1] & 0xe6 == 0xe2):
            mime = 'audio/mpeg'
        elif data[4:8] == b'ftyp':
            mime = 'video/mp4'
        elif data.startswith(b'\x1a\x45\xdf\xa3') and b'webm' in data[:64]:
            mime = 'video/webm'
        else:
            mime = 'application/octet-stream'
        if (mime == 'application/octet-stream' and not self.download
                and filename.lower().endswith('.svg')):
            preview = static_svg_preview(data)
            if preview:
                data, mime = preview, 'image/svg+xml'
        request = current_request()
        try:
            response = send_file(io.BytesIO(data), request.environ,
                mimetype=mime, download_name=filename,
                as_attachment=self.download or mime == 'application/octet-stream')
        except RequestedRangeNotSatisfiable as error:
            return error.get_response(request.environ)
        response.headers.update({
                'Cache-Control': 'private, no-store',
                'X-Content-Type-Options': 'nosniff',
                'Cross-Origin-Resource-Policy': 'same-origin',
                'Content-Security-Policy': "default-src 'none'; frame-ancestors 'self'",
                })
        if mime == 'image/svg+xml':
            response.headers['Content-Security-Policy'] = SVG_PREVIEW_CSP
        return response


class MarkdownWidget(CassiniEndpoint):
    'Live Markdown chart or table'
    __name__ = 'cassini.markdown.widget'
    _url = '/document/widget/<string:digest>'
    _method = ['GET']

    digest = fields.Char('Digest')
    tab = fields.Char('Tab')
    record = fields.Char('Record')
    conversation = fields.Char('Conversation')
    message = fields.Integer('Message')

    def source_content(self):
        if self.conversation:
            conversation = Pool().get('cassini.help.panel')(render=False).conversation(
                self.conversation)
            if conversation and self.message is not None:
                with Transaction().set_context(_cassini_chat=True):
                    messages = conversation.get_open_action()['messages']
                if 0 <= self.message < len(messages):
                    item = messages[self.message]
                    if item['type'] == 'assistant':
                        return item.get('content')
        elif self.tab:
            tab = self.engine.interface.get_tab(self.tab)
            if tab and tab.get('kind') == 'document':
                return ViewRenderer.document_content(tab)[1]
            if tab and tab.get('view_type') == 'document' and tab.get('kind') == 'window':
                from .library import library_rows
                with Transaction().set_context(decode_value(tab['context'])):
                    library_rows(tab)
                if not tab.get('library_document'):
                    return
                value, = Pool().get('ir.attachment').read(
                    [tab['library_document']], ['content'])
                return value['content']
            if tab and tab.get('model') == 'ir.attachment':
                record = tab.get('records', {}).get(self.record)
                if record:
                    return decode_value(record['values']).get('content')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        Conversation = optional_model('nantic.chat.conversation')
        headers = {'Cache-Control': 'private, no-store'}
        # Re-read the user's source, including unsaved edits. A stale
        # placeholder must never execute a different query after an edit.
        try:
            with check_access():
                content = self.source_content() if Conversation else None
                if content:
                    for start, end, kind, payload in Conversation.markdown_widgets(content):
                        if widget_key(kind, payload) != self.digest:
                            continue
                        data = Conversation.markdown_widget(kind, payload)
                        body = json.dumps(data, allow_nan=False)
                        return html_response(pre(code(body, cls='language-' + kind)), headers)
        except (UserError, ValueError, TypeError):
            pass
        return html_response(div(_('Could not load chart or table data.')), headers)


class DocumentScreen(CassiniEndpoint):
    'Preview a Tryton view in a Markdown document'
    __name__ = 'cassini.document.screen'
    _url = '/document/screen'
    _method = ['POST']

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        params = current_request().form
        source = params.get('definition', '')
        if not source or len(source) > 65536 or not optional_model('ir.action.document'):
            raise ValueError(_('Invalid shared tab'))
        with check_access():
            spec = json.loads(source)
            action = Pool().get('ir.action.document')._screen_action(spec)
            # The engine validates the XML on initial load and subsequent reloads.
            arches = {action['views'][0][1]: spec['arch']} if 'arch' in spec else None
            kind = action['views'][0][1]
            if kind not in {'tree', 'form', 'list-form', 'calendar'}:
                raise ValueError(_('Unsupported view: %s') % kind)
            if params.get('open_screen'):
                if kind != 'form':
                    action['views'].append((None, 'form'))
                engine._open_window(action, {}, {}, reuse=False, chat_arches=arches)
                engine.save()
                return workspace_response(engine, {
                        'HX-Push-Url': active_workspace_url(engine)})
            # Keep previews out of the tab strip. Each tree needs its own
            # window state for subsequent search and selection requests.
            owner = engine.interface.get_tab(params.get('owner'))
            slot = params.get('slot', '')
            if kind == 'tree' and (not owner or owner.get('document_tree')
                    or (owner.get('kind') != 'document'
                        and owner.get('model') != 'ir.attachment')
                    or not slot.isdecimal()):
                raise ValueError(_('Invalid shared tab'))
            active = engine.interface.data['active_tab']
            count = len(engine.interface.tabs)
            try:
                tab = engine._open_window(action, {}, {}, reuse=False, chat_arches=arches)
                tab['access'] = dict(tab['access'], write=False, create=False, delete=False)
                renderer = ViewRenderer(engine.interface)
                if kind == 'tree':
                    tab['document_tree'] = True
                    content = renderer.screen(tab)
                else:
                    render = {'form': renderer.form, 'list-form': renderer.list_form,
                        'calendar': renderer.calendar}
                    content = render[kind](tab, decode_value(tab['view']))
            finally:
                engine.interface.data['active_tab'] = active
                del engine.interface.tabs[count:]
            if kind == 'tree':
                owner.setdefault('document_trees', {})[slot] = tab
                engine.save()
        with section(cls='vs-document-screen') as block:
            with header():
                strong(action['name'])
                with button(type='button', cls='vs-button', title=_('Open tab'),
                        aria_label=_('Open tab'), hx_post=type(self).url(),
                        hx_vals=json.dumps({'definition': source, 'open_screen': '1'}),
                        hx_target='#workspace', hx_swap='outerHTML'):
                    icon('arrow-right')
            with div(cls='vs-document-preview') as preview:
                if kind == 'tree':
                    preview.add(content)
                else:
                    div(content, inert=True, hx_disable='true')
        return html_response(block)


class ChatRefresh(CassiniEndpoint):
    'Refresh the Nantic Connection Conversation'
    __name__ = 'cassini.chat.refresh'
    _url = '/help/chat/refresh'

    def render(self):
        panel = Pool().get('cassini.help.panel')(render=False)
        state = self.engine.interface.component('assistant')
        conversation = panel.conversation(state.get('conversation'))
        headers = current_request().headers
        if (not conversation or (state.get('section') != 'assistant'
                    and not headers.get('X-Cassini-Assistant'))
                or headers.get('X-Cassini-Conversation') != conversation.identifier):
            return Response('', status=204)
        # Reconcile a missed bus event using the existing chat poll.
        change = self.engine.interface.data.get('assistant_change')
        extra = {}
        if change:
            extra['X-Cassini-Draft'] = f'{self.engine.workspace.id}:' + change['revision']
        if headers.get('X-Cassini-Chat-Revision') == panel.chat_revision(conversation):
            return Response('', status=204, headers=extra)
        return html_response(panel.chat(conversation, state, True), headers=extra)


class ChatNew(CassiniEndpoint):
    'Start a New Nantic Connection Conversation'
    __name__ = 'cassini.chat.new'
    _url = '/help/chat/new'

    nan = fields.Integer('NaN')

    def render(self):
        state = self.engine.interface.component('assistant', {})
        state.pop('conversation', None)
        state['nan'] = self.nan
        self.engine.save()
        return Pool().get('cassini.help.panel')().tag()


class ChatSelect(CassiniEndpoint):
    'Select an Existing Assistant Conversation'
    __name__ = 'cassini.chat.select'
    _url = '/help/chat/select'

    conversation = fields.Char('Conversation')

    @handle_endpoint_errors
    def render(self):
        Conversation = optional_model('nantic.chat.conversation')
        if not Conversation:
            raise ValueError(_('nantic_connection is not installed'))
        records = Conversation.search([
                ('identifier', '=', self.conversation),
                ('create_uid', '=', Transaction().user),
                ], limit=1)
        if self.conversation and not records:
            raise ValueError(_('Unknown conversation'))
        state = self.engine.interface.component('assistant', {})
        if records:
            state['conversation'] = records[0].identifier
            agent = records[0].get_agent_info()
            state['nan'] = agent.get('id') if agent else None
        else:
            state.pop('conversation', None)
            state['nan'] = None
        self.engine.save()
        return Pool().get('cassini.help.panel')().tag()


class ChatTranscribe(CassiniEndpoint):
    'Transcribe Assistant Audio Input'
    __name__ = 'cassini.chat.transcribe'
    _url = '/help/chat/transcribe'

    @handle_endpoint_errors
    def render(self):
        Token = optional_model('nantic_connection.token')
        request = current_request()
        uploaded = request.files.get('audio') if request else None
        if not Token or not uploaded:
            raise ValueError(_('Speech recognition is not available'))
        text = Token.speech_to_text(uploaded.read()) or ''
        return Response(
            json.dumps({'text': text}),
            content_type='application/json')


class ChatSpeech(CassiniEndpoint):
    'Read Assistant Text Aloud'
    __name__ = 'cassini.chat.speech'
    _url = '/help/chat/speech'

    text = fields.Text('Text')

    @handle_endpoint_errors
    def render(self):
        Token = optional_model('nantic_connection.token')
        if not Token:
            raise ValueError(_('Text to speech is not available'))
        audio = Token.text_to_speech(self.text or '')
        if not audio:
            raise ValueError(_('Text to speech did not return audio'))
        return Response(audio, content_type='audio/wav')


class HelpDocumentation(CassiniEndpoint):
    'Search and Open Contextual Help Documentation'
    __name__ = 'cassini.help.documentation'
    _url = '/help/documentation/<string:action>'

    action = fields.Char('Action')
    query = fields.Char('Query')
    document = fields.Char('Document')

    @handle_endpoint_errors
    def render(self):
        state = self.engine.interface.component('assistant', {})
        state['section'] = 'documentation'
        if self.action == 'target':
            state['documentation_mode'] = 'target'
            state['documentation_query'] = ''
            state['documentation'] = None
        elif self.action == 'search-mode':
            state['documentation_mode'] = 'search'
            state['documentation'] = None
        elif self.action == 'search':
            state['documentation_mode'] = 'search'
            state['documentation_query'] = self.query or ''
            state['documentation'] = None
        elif self.action == 'open':
            state['documentation'] = self.document
        elif self.action == 'back':
            state['documentation'] = None
        else:
            raise ValueError(_('Unknown documentation action'))
        self.engine.save()
        return Pool().get('cassini.help.panel')().tag()


class HelpUpdates(CassiniEndpoint):
    'Filter and Open Help Updates'
    __name__ = 'cassini.help.updates'
    _url = '/help/updates'

    filter = fields.Char('Filter')
    update = fields.Char('Update')

    @handle_endpoint_errors
    def render(self):
        state = self.engine.interface.component('assistant', {})
        state['section'] = 'updates'
        if self.filter in {'latest', 'unread'}:
            state['updates_filter'] = self.filter
            state['update'] = None
        if self.update is not None:
            state['update'] = self.update or None
            Notification = optional_model('nantic_connection.notification')
            if Notification and self.update:
                records = help_updates(self.engine.interface.active_tab,
                    state.get('updates_filter'), update=self.update)
                if not records:
                    raise ValueError(_('Unknown notification'))
                Notification.set_has_read(records, None, True)
        self.engine.save()
        return Pool().get('cassini.help.panel')().tag()


class WizardHelp(CassiniEndpoint):
    'Toggle and Navigate Contextual Wizard Help'
    __name__ = 'cassini.wizard.help'
    _url = '/tab/<string:tab>/wizard/help/<string:action>'

    tab = fields.Char('Tab')
    action = fields.Char('Action')
    filter = fields.Char('Filter')
    update = fields.Char('Update')
    document = fields.Char('Document')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        tab = engine.interface.get_tab(self.tab)
        if not tab or tab.get('kind') != 'wizard':
            raise ValueError(_('Unknown tab'))
        if self.action == 'toggle':
            tab['wizard_help_open'] = not tab.get('wizard_help_open', False)
        elif self.action in {'documentation', 'updates', 'open'}:
            tab['wizard_documentation'] = self.action != 'updates'
            tab['wizard_document'] = self.document if self.action == 'open' else None
        elif self.action == 'filter':
            if self.filter not in {'all', 'unread'}:
                raise ValueError(_('Unknown help section'))
            tab['wizard_help_filter'] = self.filter
            tab['wizard_help_update'] = None
        elif self.action == 'update':
            Notification = optional_model('nantic_connection.notification')
            if not Notification or not self.update:
                raise ValueError(_('Unknown notification'))
            records = help_updates(tab, 'all',
                wizard=tab['wizard_name'], update=self.update)
            if not records:
                raise ValueError(_('Unknown notification'))
            Notification.set_has_read(records, None, True)
            tab['wizard_help_update'] = self.update
        elif self.action == 'back':
            tab['wizard_help_update'] = None
        else:
            raise ValueError(_('Unknown help section'))
        engine.save()
        if self.action != 'toggle':
            return html_response(ViewRenderer(engine.interface).wizard_help(tab))
        return workspace_response(engine)


class HelpResource(CassiniEndpoint):
    'Open a Help Resource in the Workspace'
    __name__ = 'cassini.help.resource'
    _url = '/help/resource/<string:resource>'

    resource = fields.Char('Resource')
    conversation = fields.Char('Conversation')

    @staticmethod
    def get_workspace_action_id():
        try:
            return Pool().get('ir.model.data').get_id(
                'nantic_connection', 'act_chat_workspace')
        except KeyError:
            return None

    @handle_endpoint_errors
    def render(self):
        resources = {
            'conversations': 'nantic.chat.conversation',
            'agents': 'nantic.agent',
            'workspaces': 'nantic.chat.workspace',
            'tickets': 'nantic.ticket',
            'artifacts': 'ir.attachment',
            'updates': 'nantic_connection.notification',
            }
        if self.resource not in resources:
            raise ValueError(_('Unknown help resource'))
        model = resources[self.resource]
        if not optional_model(model):
            raise ValueError(_('This help resource is not installed'))
        domain = None
        if self.resource in {'conversations', 'workspaces'}:
            domain = [['create_uid.id', '=', Transaction().user]]
        elif self.resource == 'artifacts':
            state = self.engine.interface.component('assistant', {})
            conversation = Pool().get(
                'cassini.help.panel')(render=False).conversation(
                    state.get('conversation'))
            if not conversation:
                raise ValueError(_('Start or select a conversation first'))
            if (self.conversation
                    and self.conversation != conversation.identifier):
                return Response('', status=204)
            domain = [['chat_origins.conversation', '=', conversation.id]]
        ActionWindow = Pool().get('ir.action.act_window')
        action_windows = ActionWindow.search([
                ('id', '=', self.get_workspace_action_id())
                if self.resource == 'workspaces'
                else ('usage', '=', 'chat_documents') if self.resource == 'artifacts'
                else ('usage', '=', 'sao') if self.resource == 'updates'
                else ('res_model', '=', model),
                ], order=[('id', 'ASC')], limit=1)
        if not action_windows:
            raise ValueError(
                _('This help resource is not installed'))
        action = action_windows[0].action.get_action_value()
        if domain is not None:
            action['pyson_domain'] = json.dumps(domain)
        if self.resource == 'artifacts':
            action['pyson_context'] = json.dumps({
                'resource': str(conversation), 'chat_documents': True})
        previous = {tab['id'] for tab in self.engine.interface.tabs}
        tab = self.engine.open_action(action)
        if (self.resource == 'artifacts' and tab['id'] in previous
                and not has_unsaved_changes(tab)):
            self.engine.reload_tab(tab['id'])
        return workspace_response(self.engine, {
                    'HX-Push-Url': Pool().get(
                        'cassini.activate.tab').url(tab=tab['id'])})


class MenuIcon(CassiniEndpoint):
    'Cassini Menu Icon'
    __name__ = 'cassini.menu.icon'
    _url = '/menu/icon/<int:icon_id>'
    _method = ['GET']

    icon_id = fields.Integer('Icon')

    def render(self):
        Icon = Pool().get('ir.ui.icon')
        if self.icon_id not in {id_ for id_, _name in Icon.list_icons()}:
            return Response('', status=404)
        return Response(Icon(self.icon_id).icon, content_type='image/svg+xml',
            headers={
                'Cache-Control': 'private, max-age=86400',
                'Content-Security-Policy': "default-src 'none'; sandbox",
                'X-Content-Type-Options': 'nosniff',
                })


class Menu(CassiniEndpoint):
    'Cassini Menu'
    __name__ = 'cassini.menu'
    _url = '/menu'

    def render(self):
        login = self.require_user()
        if login:
            return login
        return self.menu_tree()

    def menu_tree(self, parent=None, depth=0):
        MenuModel = Pool().get('ir.ui.menu')
        state = self.engine.interface.component('menu', {'expanded': []})
        expanded = {int(menu_id) for menu_id in state.get('expanded', [])}
        # Only read the requested subtree. A previously expanded child
        # can still be open when its parent is restored after a reload.
        roots = MenuModel.search([('parent', '=', parent)],
            order=[('sequence', 'ASC')] if parent is None else None)
        ids = [root.id for root in roots]
        by_id = {}
        while ids:
            entries = MenuModel.read(ids, [
                    'childs', 'name', 'icon', 'action_keywords', 'action'])
            by_id.update((entry['id'], entry) for entry in entries)
            ids = [child for entry in entries if entry['id'] in expanded
                for child in entry['childs'] if child not in by_id]
        icon_ids = {name: id_ for id_, name in
            Pool().get('ir.ui.icon').list_icons()}
        Favorite = Pool().get('ir.ui.menu.favorite')
        favorite_ids = {
            favorite[0] for favorite in Favorite.get()
            }
        if parent is None:
            menu = nav(id='menu-tree', cls='vs-menu vs-hierarchy',
                aria_label=_('Tryton menu'))
            items = menu.add(ul(cls='vs-menu-list'))
        else:
            menu = items = HierarchyWidget.children([])
            items['id'] = 'menu-children-%s' % parent
        with items:
            for root in roots:
                self.menu_item(by_id[root.id], expanded, favorite_ids,
                    depth, by_id, icon_ids)
        return menu

    def menu_item(self, menu, expanded_ids, favorite_ids, depth,
            by_id, icon_ids):
        OpenMenu = Pool().get('cassini.open.menu')
        ToggleMenuItem = Pool().get('cassini.toggle.menu.item')
        ToggleMenuFavorite = Pool().get(
            'cassini.toggle.menu.favorite')
        menu_id = menu['id']
        label = menu['name']
        children = menu['childs']
        expanded = menu_id in expanded_ids
        children_id = 'menu-children-%s' % menu_id
        with li(
                cls='vs-menu-item%s' % (
                    ' vs-menu-item-expanded' if expanded else ''),
                data_menu=menu_id) as item:
            toggle = None
            if children:
                toggle_attrs = {
                    'aria_expanded': str(expanded).lower(),
                    'aria_controls': children_id,
                    'hx_post': ToggleMenuItem.url(menu=menu_id),
                    'hx_target': '#' + children_id,
                    'hx_swap': 'outerHTML',
                    'hx_sync': '#menu-tree:queue all',
                    }
                title = ('Collapse ' if expanded else 'Expand ') + label
                toggle = button(
                    type='button',
                    cls='vs-hierarchy-toggle vs-menu-toggle',
                    title=title, aria_label=title, data_menu_label=label,
                    **toggle_attrs)
                toggle.add(icon('arrow-right'))
            with div(cls='vs-tree-content') as content:
                if menu['action_keywords']:
                    with div(cls='vs-menu-entry'):
                        action_url = None
                        action = menu['action'] or ''
                        if action.startswith('ir.action.url,'):
                            action_url = Pool().get('ir.action.url')(
                                int(action.split(',')[1])).url
                        action_tag = (
                            a(
                                href=action_url,
                                target='_blank',
                                rel='noreferrer noopener')
                            if action_url else
                            button(
                                type='button',
                                hx_post=OpenMenu.url(menu=menu_id),
                                hx_target='#workspace',
                                hx_swap='outerHTML'))
                        if action.startswith('ir.action.act_window,'):
                            action_tag['data-reuse-window'] = 'true'
                        action_tag['class'] = 'vs-menu-action vs-value'
                        action_tag['title'] = label
                        with action_tag:
                            with span(cls='vs-menu-item-label'):
                                if menu['icon']:
                                    icon(
                                        menu['icon'].removeprefix('tryton-'),
                                        cls='vs-icon vs-menu-item-icon',
                                        icon_ids=icon_ids)
                                span(label)
                        favorite = menu_id in favorite_ids
                        with button(
                                type='button',
                                cls='vs-menu-favorite',
                                title=(
                                    _('Remove from favorites')
                                    if favorite
                                    else _('Add to favorites')),
                                aria_label=(
                                    _('Remove %(menu)s from favorites') % {
                                        'menu': label}
                                    if favorite
                                    else _('Add %(menu)s to favorites') % {
                                        'menu': label}),
                                hx_post=ToggleMenuFavorite.url(
                                    menu=menu_id,
                                    action='unset' if favorite else 'set'),
                                hx_target='#menu-tree',
                                hx_swap='outerHTML'):
                            icon(
                                'star' if favorite else 'star-border')
                elif children:
                    with button(
                            type='button',
                            cls='vs-menu-group vs-value',
                            title=label,
                            **toggle_attrs):
                        with span(cls='vs-menu-item-label'):
                            if menu['icon']:
                                icon(
                                    menu['icon'].removeprefix('tryton-'),
                                    cls='vs-icon vs-menu-item-icon',
                                    icon_ids=icon_ids)
                            span(label)
                else:
                    with span(
                            cls='vs-menu-group vs-value',
                            title=label):
                        with span(cls='vs-menu-item-label'):
                            if menu['icon']:
                                icon(
                                    menu['icon'].removeprefix('tryton-'),
                                    cls='vs-icon vs-menu-item-icon',
                                    icon_ids=icon_ids)
                            span(label)
            item.add(HierarchyWidget.row(
                    content, toggle, depth, expanded,
                    extra_class='vs-menu-row'))
            if children:
                child_list = HierarchyWidget.children([])
                child_list['id'] = children_id
                item.add(child_list)
                if not expanded:
                    child_list['hidden'] = 'hidden'
                    return item
                with child_list:
                    for child in children:
                        if child in by_id:
                            self.menu_item(
                                by_id[child], expanded_ids, favorite_ids,
                                depth + 1, by_id, icon_ids)
        return item


class ToggleMenuItem(CassiniEndpoint):
    'Toggle a Cassini Menu Branch'
    __name__ = 'cassini.toggle.menu.item'
    _url = '/menu/<int:menu>/toggle'

    menu = fields.Integer('Menu')

    @handle_endpoint_errors
    def render(self):
        MenuModel = Pool().get('ir.ui.menu')
        if not MenuModel.search([('id', '=', self.menu)], limit=1):
            raise ValueError(_('Unknown menu item'))
        state = self.engine.interface.component('menu', {
                'expanded': [],
                })
        expanded = state.setdefault('expanded', [])
        request = current_request()
        mode = request.headers.get('X-Cassini-Branch') if request else None
        opening = mode != 'close' if mode else self.menu not in expanded
        if opening and self.menu not in expanded:
            expanded.append(self.menu)
        elif not opening and self.menu in expanded:
            branch = {menu.id for menu in MenuModel.search([
                        ('id', 'in', expanded),
                        ('parent', 'child_of', [self.menu]),
                        ])}
            expanded[:] = [key for key in expanded if key not in branch]
        self.engine.save()
        Menu = Pool().get('cassini.menu')
        if not mode:
            return Menu().tag()
        if mode in {'close', 'restore'}:
            return Response('', status=204)
        depth = min(100, max(1, request.headers.get(
                    'X-Cassini-Depth', 1, type=int)))
        return html_response(Menu(render=False).menu_tree(self.menu, depth))


class ToggleMenuFavorite(CassiniEndpoint):
    'Toggle a Cassini Menu Favorite'
    __name__ = 'cassini.toggle.menu.favorite'
    _url = '/menu/<int:menu>/favorite/<string:action>'

    menu = fields.Integer('Menu')
    action = fields.Char('Action')

    @handle_endpoint_errors
    def render(self):
        Menu = Pool().get('ir.ui.menu')
        Favorite = Pool().get('ir.ui.menu.favorite')
        records = Menu.search([
                ('id', '=', self.menu),
                ], limit=1)
        if not records or not records[0].action_keywords:
            raise ValueError(_('Unknown menu action'))
        favorite_ids = {
            favorite[0] for favorite in Favorite.get()
            }
        if self.action == 'set' and self.menu not in favorite_ids:
            Favorite.set(self.menu)
        elif self.action == 'unset' and self.menu in favorite_ids:
            Favorite.unset(self.menu)
        elif self.action not in {'set', 'unset'}:
            raise ValueError(_('Unknown favorite action'))
        return FragmentResponse.response([
                Fragment(
                    'menu-tree',
                    Pool().get('cassini.menu')().tag()),
                Fragment(
                    'global-search',
                    Pool().get(
                        'cassini.global.search')().tag()),
                Fragment(
                    'workspace',
                    WorkspaceRenderer(self.engine.interface).render(
                        include_tabs=False)),
                Fragment(
                    'workspace-tabs',
                    WorkspaceRenderer(self.engine.interface).tabs()),
                ])


class Demo(CassiniEndpoint):
    'Cassini Stateful Component Demo'
    __name__ = 'cassini.demo'
    _url = '/demo'

    def render_demo(self):
        DemoUpdate = Pool().get('cassini.demo.update')
        Shell = Pool().get('cassini.shell')
        state = self.engine.interface.component('demo', {
                'title': 'A web made with server-owned components',
                'counter': 0,
                'tasks': [],
                'task_draft': '',
                })
        with main(
                id='demo-app',
                cls=(
                    'vs-demo-app min-h-screen bg-slate-50 text-slate-900 '
                    'dark:bg-slate-950 dark:text-slate-100')) as demo:
            with header(cls='vs-demo-header'):
                with div():
                    p(_('Cassini state infrastructure'), cls='vs-eyebrow')
                    h1(state.get('title'))
                    p(
                        _('This page uses no Tryton XML view. Dominate renders '
                        'its custom components, HTMX updates fragments and '
                        'the same workspace stores every draft.'),
                        cls='vs-muted')
                a(_('Back to Cassini'), href=Shell.url(), cls='vs-button')
            with section(cls='vs-demo-grid'):
                with article(cls='vs-demo-card'):
                    h2(_('Persistent draft'))
                    label(
                        _('Page title'), html_for='demo-title',
                        cls='vs-label')
                    input_(
                        id='demo-title', type='text', name='text',
                        value=state.get('title', ''),
                        cls='vs-input',
                        hx_post=DemoUpdate.url(action='title'),
                        hx_trigger='input changed delay:400ms',
                        hx_sync='this:replace',
                        hx_preserve='true',
                        hx_include='this',
                        hx_target='#demo-app',
                        hx_swap='none')
                    p(
                        _('Reload now: the unfinished value stays here.'),
                        cls='vs-muted')
                with article(cls='vs-demo-card'):
                    h2(_('Counter component'))
                    p(str(state.get('counter', 0)), cls='vs-demo-counter')
                    with div(cls='vs-dialog-actions'):
                        for action, title in (
                                ('decrement', '−'),
                                ('increment', '+')):
                            button(
                                title, type='button',
                                cls='vs-button',
                                aria_label=(
                                    _('Decrement')
                                    if action == 'decrement'
                                    else _('Increment')),
                                hx_post=DemoUpdate.url(action=action),
                                hx_target='#demo-app',
                                hx_swap='outerHTML')
                with article(cls='vs-demo-card vs-demo-tasks'):
                    h2(_('Task component'))
                    with form(
                            cls='vs-demo-task-form',
                            hx_post=DemoUpdate.url(action='add'),
                            hx_target='#demo-app',
                            hx_swap='outerHTML'):
                        input_(
                            id='demo-task-input',
                            type='text', name='text',
                            value=state.get('task_draft', ''),
                            placeholder=_('A new task'),
                            required=True, cls='vs-input',
                            hx_post=DemoUpdate.url(action='task-draft'),
                            hx_trigger='input changed delay:400ms',
                            hx_sync='this:replace',
                            hx_preserve='true',
                            hx_include='this',
                            hx_target='#demo-app',
                            hx_swap='none')
                        button(
                            _('Add'), type='button',
                            cls='vs-button vs-button-primary',
                            hx_post=DemoUpdate.url(action='add'),
                            hx_target='#demo-app',
                            hx_swap='outerHTML')
                    with ul(cls='vs-demo-task-list'):
                        for task in state.get('tasks', []):
                            with li(
                                    cls='vs-demo-task%s' % (
                                        ' vs-demo-task-done'
                                        if task.get('done') else '')):
                                button(
                                    '✓' if task.get('done') else '○',
                                    type='button',
                                    cls='vs-link-button',
                                    aria_label=_('Toggle task'),
                                    hx_post=DemoUpdate.url(
                                        action='toggle',
                                        task=task['id']),
                                    hx_target='#demo-app',
                                    hx_swap='outerHTML')
                                span(task.get('title', ''))
                                button(
                                    _('Remove'), type='button',
                                    cls='vs-link-button',
                                    hx_post=DemoUpdate.url(
                                        action='remove',
                                        task=task['id']),
                                    hx_target='#demo-app',
                                    hx_swap='outerHTML')
                        if not state.get('tasks'):
                            li(_('No tasks yet'), cls='vs-empty')
        return demo

    def render(self):
        login = self.require_user()
        if login:
            return login
        state = self.engine.interface.component('shell', {'theme': 'light'})
        if state.get('user_menu'):
            state['user_menu'] = False
            self.engine.save()
        PageLayout = Pool().get('cassini.page.layout')
        return PageLayout(render=False).render_page(
            self.render_demo(),
            'Component demo — Tryton',
            state.get('theme', 'light'))


class DemoUpdate(CassiniEndpoint):
    'Update Cassini Component Demo'
    __name__ = 'cassini.demo.update'
    _url = '/demo/<string:action>'

    action = fields.Char('Action')
    text = fields.Char('Text')
    task = fields.Char('Task')

    @handle_endpoint_errors
    def render(self):
        state = self.engine.interface.component('demo', {
                'title': 'A web made with server-owned components',
                'counter': 0,
                'tasks': [],
                'task_draft': '',
                })
        if self.action == 'title':
            state['title'] = self.text or ''
        elif self.action == 'task-draft':
            state['task_draft'] = self.text or ''
        elif self.action == 'increment':
            state['counter'] = int(state.get('counter', 0)) + 1
        elif self.action == 'decrement':
            state['counter'] = int(state.get('counter', 0)) - 1
        elif self.action == 'add':
            title = (
                self.text or state.get('task_draft') or '').strip()
            if title:
                state.setdefault('tasks', []).append({
                        'id': uuid.uuid4().hex,
                        'title': title,
                        'done': False,
                        })
                state['task_draft'] = ''
        elif self.action in {'toggle', 'remove'}:
            tasks = state.setdefault('tasks', [])
            matching = next((
                    item for item in tasks
                    if item.get('id') == self.task), None)
            if not matching:
                raise ValueError(_('Unknown demo task'))
            if self.action == 'toggle':
                matching['done'] = not matching.get('done', False)
            else:
                tasks.remove(matching)
        else:
            raise ValueError(_('Unknown demo action'))
        self.engine.save()
        if self.action in {'title', 'task-draft'}:
            return Response('', status=204)
        return Pool().get('cassini.demo')(
            render=False).render_demo()


class GlobalSearch(CassiniEndpoint):
    'Cassini Global Search'
    __name__ = 'cassini.global.search'
    _url = '/global-search'

    query = fields.Char('Query')

    def render_results(self):
        OpenMenu = Pool().get('cassini.open.menu')
        OpenResource = Pool().get('cassini.open.resource')
        Menu = Pool().get('ir.ui.menu')
        results = []
        if self.query and self.session.system_user:
            Model = Pool().get('ir.model')
            results = Model.global_search(self.query, 20)
        with div(
                id='global-search-results',
                data_dismissible_popup='empty') as host:
            if self.query:
                with ul(cls='vs-search-results'):
                    for (
                            ratio, model, _model_name,
                            id_, name, icon_name) in results:
                        with li():
                            if model == 'ir.ui.menu':
                                endpoint = OpenMenu.url(menu=id_)
                                action_url = menu_action_url(Menu(id_))
                            else:
                                endpoint = OpenResource.url(
                                    model=model, record=id_)
                                action_url = None
                            result = (
                                a(
                                    href=action_url,
                                    target='_blank',
                                    rel='noreferrer noopener')
                                if action_url else
                                button(
                                    type='button',
                                    hx_post=endpoint,
                                    hx_target='#workspace',
                                    hx_swap='outerHTML'))
                            result['class'] = 'vs-search-result'
                            result['data-global-search-result'] = 'true'
                            with result:
                                if icon_name:
                                    icon(
                                        icon_name.removeprefix('tryton-'),
                                        cls='vs-search-result-icon')
                                span(name, cls='vs-search-result-name')
                    if not results:
                        li(_('No results'), cls='vs-empty')
        return host

    def render(self):
        Favorite = Pool().get('ir.ui.menu.favorite')
        assistant = optional_model('nantic.chat.conversation')
        GlobalSearchResults = Pool().get(
            'cassini.global.search.results')
        with div(
                id='global-search', cls='vs-global-search',
                data_dismissible_popup_container='true') as search:
            with details(
                    cls='vs-popup vs-global-favorites-popup'):
                with summary(
                        cls='vs-global-favorites-toggle',
                        title=_('Favorites'),
                        aria_label=_('Favorites')):
                    icon('bookmarks')
                with div(
                        cls='vs-popup-menu',
                        role='menu',
                        aria_label=_('Favorites')):
                    favorites = Favorite.get()
                    if favorites:
                        WorkspaceRenderer.render_favorites(
                            favorites, popup=True)
                    else:
                        span(
                            _('No favorites yet'),
                            cls='vs-popup-empty')
            with div(cls='vs-global-search-entry') as entry:
                placeholder = search_placeholder(assistant)
                input_(
                    type='search', name='query',
                    id='global-search-input',
                    value=self.query or '',
                    placeholder=placeholder,
                    aria_label=_('Global search'),
                    autocomplete='off',
                    cls='vs-global-search-input',
                    hx_post=GlobalSearchResults.url(),
                    hx_trigger='input changed delay:300ms, search',
                    hx_target='#global-search-results',
                    hx_swap='outerHTML',
                    hx_sync='this:replace',
                    hx_preserve='true',
                    data_global_search_input='true',
                    data_global_search_assistant=(
                        Pool().get('cassini.chat.request').url()
                        if assistant
                        else None),
                    hx_include='this')
                if assistant:
                    with button(
                            type='button',
                            cls='vs-global-search-assistant-tip',
                            aria_label=_('Assistant'),
                            data_global_search_assistant_tip='true'):
                        img(
                            src=HELP_ICONS + 'ai.svg', alt='',
                            aria_hidden='true',
                            cls='vs-global-search-assistant-tip-icon')
                        span(_('Assistant'))
                        kbd('↵', cls='vs-global-search-assistant-tip-key')
                entry.add(self.render_results())
        return search


class GlobalSearchResults(CassiniEndpoint):
    'Update Cassini Global Search Results'
    __name__ = 'cassini.global.search.results'
    _url = '/global-search/results'

    query = fields.Char('Query')

    def render(self):
        return GlobalSearch.render_results(self)


class OpenMenu(CassiniEndpoint):
    'Open Cassini Menu'
    __name__ = 'cassini.open.menu'
    _url = '/open/menu/<int:menu>'

    menu = fields.Integer('Menu')
    new_tab = fields.Boolean('New Tab')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        tab = engine.open_menu(self.menu, reuse=not self.new_tab)
        if isinstance(tab, Response):
            return tab
        if tab is None:
            return workspace_response(engine, {
                    'HX-Push-Url': active_workspace_url(engine),
                    })
        ActivateTab = Pool().get('cassini.activate.tab')
        return workspace_response(engine, {
                'HX-Push-Url': ActivateTab.url(tab=tab['id'])})


class OpenModel(CassiniEndpoint):
    'Open a Cassini list from an assistant link'
    __name__ = 'cassini.open.model'
    _url = '/open/<string:model>'
    _method = ['POST']

    model = fields.Char('Model')
    domain = fields.Text('Domain')
    search_value = fields.Text('Search Value')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        engine.readable_model(self.model)
        # Keep the user's session context. Only accept literal search filters
        # from a message, never executable actions or context overrides.
        domain = json.loads(self.domain or '[]', object_hook=JSONDecoder())
        search = json.loads(self.search_value or '[]', object_hook=JSONDecoder())
        if not isinstance(domain, list) or not isinstance(search, list):
            raise ValueError(_('Invalid shared tab'))
        engine.open_action({
            'type': 'ir.action.act_window',
            'name': Pool().get('ir.model').get_name(self.model),
            'res_model': self.model,
            'pyson_domain': domain,
            'pyson_search_value': search,
            })
        return workspace_response(engine, {'HX-Push-Url': active_workspace_url(engine)})


class OpenResource(CassiniEndpoint):
    'Open Cassini Resource'
    __name__ = 'cassini.open.resource'
    _url = '/open/<string:model>/<int:record>'

    model = fields.Char('Model')
    record = fields.Integer('Record')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        tab = engine.open_resource(self.model, self.record)
        ActivateTab = Pool().get('cassini.activate.tab')
        return workspace_response(engine, {
                'HX-Push-Url': ActivateTab.url(tab=tab['id'])})


class TreeRelationNames(CassiniEndpoint):
    'Names of records in a Cassini tree relation'
    __name__ = 'cassini.tree.relation.names'
    _url = '/tab/<string:tab>/tree/<string:model>/<int:record>/<string:field>/names'

    tab = fields.Char('Tab')
    model = fields.Char('Model')
    record = fields.Integer('Record')
    field = fields.Char('Field')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        Model = self.engine.readable_model(self.model)
        field = Model._fields.get(self.field)
        if (not issubclass(Model, ModelStorage) or not field
                or field._type not in WidgetRenderer.x2many_widgets
                or not Pool().get('ir.model.access').check_relation(self.model, self.field)):
            raise ValueError(_('Unknown relation field'))
        tab = self.engine.interface.get_tab(self.tab) or {}
        context = decode_value(tab.get('context', {}))
        with Transaction().set_context(context), check_access():
            timestamp = field.datetime_field
            row, = Model.read([self.record],
                [self.field, timestamp] if timestamp else [self.field])
            ids = row[self.field] or []
            Relation = field.get_target()
            with Transaction().set_context(
                    {'_datetime': row[timestamp]} if timestamp else {}):
                names = WidgetRenderer.related_names(Relation, ids)
        if not names:
            return html_response(p(_('No records')))
        OpenResource = Pool().get('cassini.open.resource')
        with ul() as result:
            for id_ in ids:
                if id_ in names:
                    li(names[id_], cls='vs-tree-relation-link',
                        data_relation_open='true', data_open_tab_url=OpenResource.url(
                            model=Relation.__name__, record=id_))
        return html_response(result)


def relation_order(source, field, items):
    """Use the same keys and sort order as the embedded tree."""
    keys = [WidgetRenderer.x2many_item_key(item, index)
        for index, item in enumerate(items)]
    state = source.get('x2many', {}).get(field, {})
    if state.get('sorted_ids'):
        positions = {str(id_): index
            for index, id_ in enumerate(state['sorted_ids'])}
        keys.sort(key=lambda key: positions.get(key, len(positions)))
    return keys


class OpenRelationRecord(CassiniEndpoint):
    'Open a Cassini Relation Record in a Dialog'
    __name__ = 'cassini.open.relation.record'
    _url = (
        '/tab/<string:tab>/relation/'
        '<string:model>/<int:record>')

    tab = fields.Char('Tab')
    model = fields.Char('Model')
    record = fields.Integer('Record')
    source_record = fields.Char('Source Record')
    field = fields.Char('Field')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        record_ids = None
        origin = None
        if self.source_record and self.field:
            origin = {
                'tab': self.tab,
                'record': self.source_record,
                'field': self.field,
                }
            source_key = self.source_record
            if source_key.startswith('company~'):
                _, source_key, company = source_key.split('~')
                user = Pool().get('res.user')(Transaction().user)
                if int(company) not in {c.id for c in user.companies}:
                    raise ValueError(_('Company not available'))
                renderer, definition, _attrs = saved_field_source(
                    engine, self.tab, source_key, self.field)
                if (not renderer.company_field(renderer.Model, self.field)
                        or definition.get('relation') != self.model):
                    raise ValueError(_('Unknown relation field'))
                origin['endpoint'] = 'company'
            args = engine, self.tab, source_key, self.field
            source = (relation_input_source(*args)
                if not self.source_record.startswith('nested~')
                else x2many_source(*args, popup=True))
            (_tab, stored, view, renderer, _Parent, field, _endpoint) = source
            definition = view['fields'][self.field]
            if definition.get('relation') == self.model or field._type == 'reference':
                origin['context'] = encode_value(renderer.relation_context(definition))
            if field._type == 'one2many':
                if definition['relation'] != self.model:
                    raise ValueError(_('Unknown relation field'))
                origin['parent_eval'] = renderer.parent_eval(self.field, definition)
                origin['parent_field'] = (
                    definition.get('relation_field') or field.field)
                origin['exclude_fields'] = renderer.relation_excluded_fields(
                    definition, field)
                attrs = field_attributes(view, self.field)
                modes, _state = renderer.x2many_state(stored, self.field, field._type, attrs)
                if 'form' in modes and attrs.get('view_ids'):
                    form_view = renderer.x2many_view(definition, attrs, 'form')
                    origin['form_view_id'] = form_view.get('view_id')
                origin['pre_validate'] = attrs.get('pre_validate') == '1'
                origin['readonly'] = (
                    not renderer.editable or renderer.states(definition, attrs)[0]
                    or bool(decode_value(_tab.get('context', {})).get('_datetime')))
                if _endpoint in {'record', 'wizard'} and not origin['readonly']:
                    access = renderer.model_access(self.model)
                    for action in ('create', 'delete'):
                        origin[action] = (access[action]
                            and str(attrs.get(action, '1')).lower()
                            not in {'0', 'false', 'no'})
            if field._type in {'one2many', 'many2many'}:
                values = stored.get('values', {}).get(self.field)
                record_ids = relation_order(stored, self.field, decode_value(values) or [])
                if field._type == 'many2many':
                    record_ids = [key for key in record_ids if key.isdigit()]
                elif str(self.record) not in record_ids:
                    # A pending deletion can still be inspected.
                    origin['readonly'] = True
        parent = engine.interface.active_tab
        related = engine.open_relation_modal(
            self.tab, self.model, self.record,
            record_ids=record_ids, origin=origin)
        if (parent and parent['id'] == self.tab
                and parent['kind'] == 'window'
                and not parent.get('relation_modal')
                and is_htmx_request()
                and current_request().headers.get('HX-Target') == 'workspace'):
            return html_response(
                WorkspaceRenderer(engine.interface).relation_dialog(related),
                {'HX-Reswap': 'beforeend'})
        return workspace_response(engine)


class OpenAction(CassiniEndpoint):
    'Open Cassini Action'
    __name__ = 'cassini.open.action'
    _url = '/open/action/<int:action>'

    action = fields.Integer('Action')
    model = fields.Char('Model')
    record = fields.Integer('Record')
    origin = fields.Boolean('Include Origin')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        data = {
            'model': self.model,
            'id': self.record,
            'ids': [self.record] if self.record else [],
            }
        engine = self.engine
        action = self.action
        if self.origin and self.model and self.record:
            action = engine.action_value(self.action)
            Model = engine.readable_model(self.model)
            origin, = Model.read([self.record], ['rec_name'])
            action['name'] = '%s (%s)' % (
                action.get('name') or '', origin['rec_name'])
        tab = engine.open_action(action, data)
        if isinstance(tab, Response):
            return tab
        if tab is None:
            return workspace_response(engine, {
                    'HX-Push-Url': active_workspace_url(engine),
                    })
        ActivateTab = Pool().get('cassini.activate.tab')
        return workspace_response(engine, {
                'HX-Push-Url': ActivateTab.url(tab=tab['id'])})


class ShareTabLink(CassiniEndpoint):
    'Generate a link to the current state of a window tab'
    __name__ = 'cassini.share.tab.link'
    _url = '/tab/<string:tab>/share'
    _method = ['GET']

    tab = fields.Char('Tab')

    def render(self):
        if not self.session.system_user:
            return self.require_user()
        tab = self.engine.interface.get_tab(self.tab)
        if not tab:
            return Response(_('Unknown tab %s') % self.tab,
                status=404, content_type='text/plain')
        try:
            payload = encode_shared_tab(tab)
        except ValueError as error:
            return Response(str(error), status=400, content_type='text/plain')
        with Transaction().set_context(_cassini_window='main'):
            link = Pool().get('cassini.share.tab').url(payload=payload)
        return Response(link, content_type='text/plain', headers={'Cache-Control': 'no-store'})


class ShareTab(CassiniEndpoint):
    'Open a Portable Cassini Tab'
    __name__ = 'cassini.share.tab'
    _url = '/share/<string:payload>'

    payload = fields.Char('Payload')

    @handle_endpoint_errors
    def render(self):
        if not self.session.system_user:
            ShareLogin = Pool().get('cassini.share.login')
            return redirect(ShareLogin.url(payload=self.payload))
        engine = self.engine
        # A shared link may be opened in a new browser tab. Isolate it
        # before open_shared_window replaces the current list of tabs.
        if not is_htmx_request() and engine.interface.tabs:
            workspace = engine.new_window()
            with Transaction().set_context(_cassini_window=workspace.window):
                return redirect(type(self).url(payload=self.payload))
        dashboard = DASHBOARD_SHARE.fullmatch(self.payload)
        if dashboard:
            if not optional_model('babi.dashboard'):
                raise ValueError(_('Unknown dashboard'))
            with check_access():
                engine.open_action({
                        'type': 'babi.action.dashboard',
                        'dashboard': int(dashboard[1]),
                        })
        else:
            engine.open_shared_window(decode_shared_tab(self.payload))
        if not is_htmx_request():
            if engine.workspace.window != 'main' and engine.interface.active_tab:
                return redirect(Pool().get('cassini.activate.tab').url(
                    tab=engine.interface.active_tab['id']))
            return Pool().get('cassini.shell')().tag()
        return workspace_response(engine, {
                'HX-Push-Url': Pool().get(
                    'cassini.share.tab').url(payload=self.payload),
                })


class OpenRelated(CassiniEndpoint):
    'Open Cassini Related Resource'
    __name__ = 'cassini.open.related'
    _url = '/tab/<string:tab>/related/<string:resource>'

    tab = fields.Char('Tab')
    resource = fields.Char('Resource')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        engine.open_related(self.tab, self.resource)
        return workspace_response(engine)


class AttachmentUpload(CassiniEndpoint):
    'Upload Cassini Attachments'
    __name__ = 'cassini.attachment.upload'
    _url = '/tab/<string:tab>/attachments/upload'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        if not tab or tab.get('kind') != 'window':
            raise ValueError(_('Unknown tab'))
        key = tab.get('current_record')
        record = tab.get('records', {}).get(key)
        if not record or not record.get('id'):
            raise ValueError(_('Select a saved record first'))
        if (not self.engine.interface.window_access(tab).get('write', True)
                or decode_value(tab.get('context', {})).get('_datetime')):
            raise ValueError(_('This record is read-only'))
        request = current_request()
        uploads = (
            request.files.getlist('attachments') if request else [])
        values = []
        reference = '%s,%s' % (tab['model'], record['id'])
        for upload in uploads:
            if not upload or not upload.filename:
                continue
            values.append({
                    'name': upload.filename,
                    'type': 'data',
                    'data': upload.read(),
                    'resource': reference,
                    })
        if values:
            Attachment = Pool().get('ir.attachment')
            Attachment.create(values)
        return screen_response(self.engine, tab)


class AttachmentData(CassiniEndpoint):
    'Read a Cassini Attachment'
    __name__ = 'cassini.attachment.data'
    _url = '/tab/<string:tab>/attachment/<int:attachment>/data'

    tab = fields.Char('Tab')
    attachment = fields.Integer('Attachment')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        if not tab:
            return Response('', status=404)
        domain = [('id', '=', self.attachment)]
        document = tab.get('kind') == 'document'
        if tab.get('view_type') == 'document' and tab.get('kind') == 'window':
            from .library import library_rows
            with check_access(), Transaction().set_context(decode_value(tab['context'])):
                library_rows(tab)
            if tab.get('library_document') != self.attachment:
                return Response('', status=404)
            document = True
        elif document:
            if tab.get('attachment') != self.attachment:
                return Response('', status=404)
        elif tab.get('kind') == 'window':
            record = tab.get('records', {}).get(tab.get('current_record'))
            if not record or not record.get('id'):
                return Response('', status=404)
            domain.append(('resource', '=', '%s,%s' % (tab['model'], record['id'])))
        else:
            return Response('', status=404)
        Attachment = Pool().get('ir.attachment')
        with check_access():
            attachments = Attachment.search(domain, limit=1)
            if not attachments or attachments[0].type != 'data':
                return Response('', status=404)
            attachment, = attachments
            if document:
                content_type = attachment.document_mimetype
                if not content_type:
                    return Response('', status=404)
            else:
                content_type = (mimetypes.guess_type(attachment.name or '')[0]
                    or 'application/octet-stream')
            values, = Attachment.read([attachment.id], ['data'])
            content = values['data'] or b''
        filename = re.sub(r'[\r\n"]', '_', attachment.name or 'attachment')
        fallback_filename = (
            filename.encode('ascii', 'ignore').decode('ascii')
            or 'attachment')
        response = Response(content, content_type=content_type)
        response.headers['Content-Disposition'] = (
            "inline; filename=\"%s\"; filename*=UTF-8''%s" % (
                fallback_filename, quote(filename, safe='')))
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Cache-Control'] = 'private, no-store'
        return response


class AttachmentPreview(CassiniEndpoint):
    'Preview Cassini Attachments'
    __name__ = 'cassini.attachment.preview'
    _url = '/tab/<string:tab>/attachments/preview'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine._tab(self.tab, kind='window')
        if not tab or tab.get('kind') != 'window':
            raise ValueError(_('Unknown tab'))
        key = tab.get('current_record')
        record = tab.get('records', {}).get(key)
        if not record or not record.get('id'):
            raise ValueError(_('Select a saved record first'))
        Attachment = Pool().get('ir.attachment')
        attachments = Attachment.search([
                ('resource', '=', '%s,%s' % (
                    tab['model'], record['id'])),
                ('type', '=', 'data'),
                ])
        if tab.get('attachment_preview'):
            tab.pop('attachment_preview')
        else:
            tab['attachment_preview'] = (
                attachments[0].id if attachments else True)
        self.engine.save()
        return screen_response(self.engine, tab)


class AttachmentPreviewNavigate(CassiniEndpoint):
    'Navigate Cassini Attachment Preview'
    __name__ = 'cassini.attachment.preview.navigate'
    _url = '/tab/<string:tab>/attachments/preview/<string:direction>'

    tab = fields.Char('Tab')
    direction = fields.Selection([
            ('previous', 'Previous'),
            ('next', 'Next'),
            ], 'Direction')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine._tab(self.tab, kind='window')
        key = tab.get('current_record')
        record = tab.get('records', {}).get(key)
        if not record or not record.get('id'):
            raise ValueError(_('Select a saved record first'))
        Attachment = Pool().get('ir.attachment')
        attachments = Attachment.search([
                ('resource', '=', '%s,%s' % (
                    tab['model'], record['id'])),
                ('type', '=', 'data'),
                ])
        attachment_ids = [attachment.id for attachment in attachments]
        current = tab.get('attachment_preview')
        position = (
            attachment_ids.index(current)
            if current in attachment_ids else 0)
        if self.direction == 'previous' and position:
            position -= 1
        elif self.direction == 'next' and position < len(attachments) - 1:
            position += 1
        if attachments:
            tab['attachment_preview'] = attachments[position].id
        self.engine.save()
        return screen_response(self.engine, tab)


class ActivateTab(CassiniEndpoint):
    'Activate Cassini Tab'
    __name__ = 'cassini.activate.tab'
    _url = '/tab/<string:tab>'

    tab = fields.Char('Tab')
    new_tab = fields.Boolean('New Tab')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        # A history entry or bookmark can outlive its tab. Never return
        # an HTMX notice in place of a full page or recreate a closed tab.
        if not engine.interface.get_tab(self.tab):
            if is_htmx_request():
                return workspace_response(engine, {
                        'HX-Replace-Url': active_workspace_url(engine)})
            return redirect(active_workspace_url(engine))
        if not is_htmx_request():
            # A bookmark may be opening in another browser tab. Let the
            # client claim or copy the workspace before changing its focus.
            Shell = Pool().get('cassini.shell')
            return Shell().tag()
        source = engine.interface.get_tab(self.tab)
        if self.new_tab and source['kind'] == 'window' and not source.get('relation_modal'):
            engine.reopen_window(source)
        else:
            engine.activate_tab(self.tab)
        return workspace_response(engine, {
                'HX-Push-Url': active_workspace_url(engine)})


class CloseTab(CassiniEndpoint):
    'Close Cassini Tab'
    __name__ = 'cassini.close.tab'
    _url = '/tab/<string:tab>/close'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        tab = engine.interface.get_tab(self.tab)
        if has_unsaved_changes(tab) and not (
                tab.get('relation_modal') and tab.get('relation_draft')):
            return unsaved_changes_response(
                engine, tab, 'close-tab')
        active = engine.interface.active_tab
        engine.close_tab(self.tab)
        if (active and active is engine.interface.active_tab
                and is_htmx_request()
                and current_request().headers.get('X-Cassini-Owner')
                == 'screen-' + active['id']):
            return Response('', status=204, headers={
                    'X-Cassini-Closed': self.tab})
        return workspace_response(engine, {
                'HX-Replace-Url': active_workspace_url(engine)})


class ResolveUnsavedChanges(CassiniEndpoint):
    'Resolve Unsaved Changes before Leaving a Record'
    __name__ = 'cassini.resolve.unsaved.changes'
    _url = '/tab/<string:tab>/leave/<string:action>'

    tab = fields.Char('Tab')
    action = fields.Char('Action')
    company = fields.Integer('Company')
    company_filter = fields.Char('Company Filter')
    decision = fields.Char('Decision')
    view = fields.Char('View')
    direction = fields.Char('Direction')

    @handle_endpoint_errors
    def render(self):
        if self.action not in {
                'close-tab', 'new-record', 'duplicate',
                'select-neighbor', 'switch-view', 'open-preferences',
                'switch-company'}:
            raise ValueError(_('Unknown leave action'))
        if self.decision not in {'discard', 'save'}:
            raise ValueError(_('Choose whether to save the changes'))
        engine = self.engine
        tab = engine.interface.get_tab(self.tab)
        if not tab:
            raise ValueError(_('Unknown tab'))
        company = None
        if self.action == 'switch-company':
            company = checked_company(self.company)
        if self.decision == 'save':
            engine.save_records(self.tab)
        elif self.action not in {
                'close-tab', 'open-preferences', 'switch-company'}:
            engine.revert_records(self.tab)

        headers = {}
        if self.action == 'close-tab':
            engine.close_tab(self.tab)
            headers['HX-Replace-Url'] = active_workspace_url(engine)
        elif self.action in {'open-preferences', 'switch-company'}:
            engine.close_tab(self.tab, closing_all=True)
            Preferences = Pool().get('cassini.preferences')
            return Preferences(
                render=False).continue_after_closing_tabs(
                    engine, company, self.company_filter)
        elif self.action == 'new-record':
            engine.new_record(self.tab)
        elif self.action == 'duplicate':
            engine.duplicate(self.tab)
        elif self.action == 'select-neighbor':
            engine.select_neighbor(self.tab, self.direction)
        else:
            engine.switch_view(self.tab, self.view)

        return workspace_response(
            engine, headers, [Fragment(
                    'modal', div(id='modal', cls='vs-modal-host'))])


def relation_tree_response(engine, child, *, entering=False):
    origin = child['relation_origin']
    name = origin['field']
    _, source, view, renderer, _, _, _ = x2many_source(
        engine, origin['tab'], origin['record'], name, popup=True)
    attrs = field_attributes(view, name)
    attrs.pop('height', None)
    _, state = renderer.x2many_state(source, name, 'one2many', attrs)
    if entering:
        state.update(current=child['current_record'], selected=[child['current_record']])
    items = decode_value(source['values'].get(name)) or []
    order = relation_order(source, name, items)
    child['record_order'] = order
    panel = renderer.x2many(name, 'one2many', items, view['fields'][name],
        attrs, 'picker-' + child['id'], True, False, dialog=child['id'])
    selected = set(state['selected'])
    engine.save()
    return screen_response(engine, dict(child, relation_picker=panel,
        view_type='tree', current_record=state.get('current') if state.get('current') in order else None,
        delete_enabled=bool(selected.intersection(order)),
        undelete_enabled=bool(selected.difference(order))))


class Library(CassiniEndpoint):
    'Browse and edit Office documents'
    __name__ = 'cassini.library'
    _url = '/tab/<string:tab>/library/<string:operation>/<int:item>'
    _method = ['POST']

    tab = fields.Char('Tab')
    operation = fields.Char('Operation')
    item = fields.Integer('Item')

    @handle_endpoint_errors
    def render(self):
        from .library import library_navigation, library_preview, library_rows
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        tab = engine._tab(self.tab, kind='window')
        if (tab.get('view_type') != 'document'
                or tab.get('model') != 'office.attachment.category'):
            return Response('', status=404)
        key = self.item
        with check_access(), Transaction().set_context(decode_value(tab['context'])):
            root, rows = library_rows(tab)
            if self.operation == 'search':
                return html_response(library_navigation(
                        tab, rows, current_request().form.get('query', '')))
            items = [row for group in rows.values() for row in group]
            if self.operation == 'folder':
                if not any(row == key and not doc for row, _, doc in items):
                    return Response('', status=404)
                tab['folders'] = sorted(set(tab.get('folders', [])) ^ {key})
            elif self.operation in {'select', 'follow', 'back'}:
                previous = tab.get('library_document')
                trail = tab.get('library_back', [])
                if self.operation == 'select':
                    if not any(row == key and doc for row, _, doc in items):
                        return Response('', status=404)
                    row_id = key
                else:
                    if self.operation == 'back':
                        if not trail:
                            return Response('', status=404)
                        key = trail[-1]
                    parent = next(iter(rows), None)
                    path = Pool().get(tab['model']).document_path(key, parent)
                    if not path:
                        resource = engine.open_resource('ir.attachment', key)
                        return workspace_response(engine, {
                                'HX-Retarget': '#workspace',
                                'HX-Push-Url': Pool().get('cassini.activate.tab').url(
                                    tab=resource['id'])})
                    tab['folders'] = sorted(set(tab.get('folders', []))
                        .union(path['folders']))
                    row_id = path['row']
                if self.operation == 'back':
                    tab['library_back'] = trail[:-1]
                elif previous and row_id != tab.get('library_row'):
                    tab['library_back'] = (trail + [previous])[-50:]
                tab['library_row'] = row_id
            elif tab.get('library_document') != key:
                return Response('', status=409)
            elif self.operation == 'history' and root.get('history') == '1':
                pool = Pool()
                action = pool.get('ir.action').get_action_id(
                    pool.get('ir.model.data').get_id('office', 'wizard_document_history'))
                engine.open_action(action, {
                        'model': 'ir.attachment', 'id': key, 'ids': [key]})
                return workspace_response(engine)
            else:
                Attachment = Pool().get('ir.attachment')
                doc, = Attachment.read([key], ['type', '_timestamp', '_write'])
                values = current_request().form
                if (root.get('editable') != '1' or not doc['_write']
                        or doc['type'] != 'text' or 'markdown' not in values):
                    return Response('', status=403)
                if self.operation == 'preview':
                    return html_response(library_preview(
                            tab, root, values['markdown']))
                if self.operation != 'save':
                    return Response('', status=404)
                if values.get('version') != str(doc['_timestamp']):
                    raise ValueError(_('The document has changed. Reload before saving.'))
                Transaction().timestamp['ir.attachment,%s' % key] = doc['_timestamp']
                Attachment.write([Attachment(key)], {'content': values['markdown']})
        response = screen_response(engine, tab)
        engine.save()
        return response


class SwitchView(CassiniEndpoint):
    'Switch Cassini View'
    __name__ = 'cassini.switch.view'
    _url = '/tab/<string:tab>/view/<string:view>'

    tab = fields.Char('Tab')
    view = fields.Char('View')

    item = fields.Char('Item')

    def switch_relation(self, tab):
        if self.view == 'form':
            key = self.item or tab['current_record']
            if key not in tab['record_order']:
                raise ValueError(_('Unknown related record'))
            if key != tab['current_record']:
                if tab.get('dirty'):
                    self.engine.save_record(self.tab, tab['current_record'])
                self.engine.show_form_record(tab, key)
            return screen_response(self.engine, tab)
        if self.view != 'tree':
            raise ValueError(_('View %s is not part of this action') % self.view)
        # The popup uses the same relation and selection as the parent.
        # Apply the form to the parent draft only, never to the database.
        self.engine.save_record(self.tab, tab['current_record'])
        return relation_tree_response(self.engine, tab, entering=True)

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        if tab.get('relation_navigation') and tab.get('relation_draft'):
            return self.switch_relation(tab)
        if (self.view != tab.get('view_type')
                and has_unsaved_changes(tab, form_only=True)):
            return unsaved_changes_response(
                self.engine, tab, 'switch-view', {'view': self.view})
        self.engine.switch_view(self.tab, self.view)
        tab = self.engine.interface.get_tab(self.tab)
        response = screen_response(self.engine, tab)
        return response


class SwitchDomain(CassiniEndpoint):
    'Switch Cassini Domain'
    __name__ = 'cassini.switch.domain'
    _url = '/tab/<string:tab>/domain/<int:domain>'

    tab = fields.Char('Tab')
    domain = fields.Integer('Domain')
    query = fields.Char('Query')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.switch_domain(self.tab, self.domain, self.query or '')
        return screen_response(self.engine, tab)


class SwitchPage(CassiniEndpoint):
    'Switch Cassini Notebook Page'
    __name__ = 'cassini.switch.page'
    _url = (
        '/tab/<string:tab>/notebook/<string:notebook>/page/<int:page>')

    tab = fields.Char('Tab')
    notebook = fields.Char('Notebook')
    page = fields.Integer('Page')

    @handle_endpoint_errors
    def render(self):
        self.engine.switch_page(self.tab, self.notebook, self.page)
        return Response('', status=204)


class NotebookPage(CassiniEndpoint):
    'Cassini Notebook Page'
    __name__ = 'cassini.notebook.page'
    _url = (
        '/tab/<string:tab>/record/<string:record>/'
        'notebook/<string:notebook>/page/<int:page>/content')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    item = fields.Char('Related Record')
    notebook = fields.Char('Notebook')
    page = fields.Integer('Page')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        renderer = ViewRenderer(engine.interface)
        if self.notebook.startswith('r-'):
            _prefix, name, path = self.notebook.split('-', 2)
            child = embedded_form_renderer(
                engine, self.tab, self.record, name, self.item)
            page = renderer.render_notebook_page(child, path, self.page)
            engine.switch_page(self.tab, self.notebook, self.page)
        else:
            tab = engine.switch_page(self.tab, self.notebook, self.page)
            page = renderer.notebook_page(tab, self.record, self.notebook, self.page)
        # Remove the intersection trigger on success. Scrolling back to the
        # page must not replace its live editors or interrupt a button click.
        return html_response(page, {'HX-Reswap': 'outerHTML'})


def search_filters(request):
    filter_values = {}
    for key, value in (request.form.items() if request else []):
        if not key.startswith('filter__'):
            continue
        parts = key.split('__', 2)
        if len(parts) == 3:
            _prefix, name, mode = parts
            filter_values.setdefault(name, {})[mode] = value
    return filter_values


class Search(CassiniEndpoint):
    'Search Cassini View'
    __name__ = 'cassini.search'
    _url = '/tab/<string:tab>/search'

    tab = fields.Char('Tab')
    query = fields.Char('Query')

    @handle_endpoint_errors
    def render(self):
        filter_values = search_filters(current_request())
        if filter_values:
            self.engine.advanced_search(
                self.tab, filter_values)
        else:
            self.engine.search(self.tab, self.query or '')
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class SearchDraft(CassiniEndpoint):
    'Update Cassini Search Draft'
    __name__ = 'cassini.search.draft'
    _url = '/tab/<string:tab>/search/draft'

    tab = fields.Char('Tab')
    query = fields.Char('Query')
    applied = fields.Char('Applied Search')

    @handle_endpoint_errors
    def render(self):
        # A debounced draft may arrive after a new search or filter has
        # already replaced the input that scheduled it.
        tab = self.engine.interface.get_tab(self.tab)
        if not tab or (self.applied or '') != (tab.get('search') or ''):
            return Response('', status=204)
        tab = self.engine.update_search_draft(
            self.tab, self.query or '')
        renderer = ViewRenderer(self.engine.interface)
        return FragmentResponse.response([
                Fragment(
                    'search-completion-' + tab['id'],
                    renderer.search_completion(tab)),
                Fragment(
                    'search-bookmark-control-' + tab['id'],
                    renderer.search_bookmark_control(tab)),
                ], stream=True)


class SearchBookmarkDialog(CassiniEndpoint):
    'Create Cassini Search Bookmark Dialog'
    __name__ = 'cassini.search.bookmark.dialog'
    _url = '/tab/<string:tab>/search/bookmark'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        if not tab or not decode_value(tab.get('search_domain', [])):
            raise ValueError(_('Search for records before adding a bookmark'))
        SaveSearchBookmark = Pool().get(
            'cassini.save.search.bookmark')
        with div(cls='vs-modal-backdrop') as backdrop:
            with section(
                    role='dialog', aria_modal='true',
                    aria_labelledby='search-bookmark-title',
                    cls='vs-modal vs-resizable-dialog vs-bookmark-dialog'):
                h2(_('Bookmark this filter'), id='search-bookmark-title')
                p(tab.get('search') or '', cls='vs-muted')
                with form(
                        hx_post=SaveSearchBookmark.url(tab=self.tab),
                        hx_target='#screen-' + self.tab,
                        hx_swap='outerHTML'):
                    with label(cls='vs-field'):
                        span(_('Bookmark Name'))
                        input_(
                            type='text', name='name',
                            required=True, autofocus=True,
                            autocomplete='off', cls='vs-input')
                    with div(cls='vs-dialog-actions'):
                        button(
                            _('Cancel'), type='button', cls='vs-button',
                            data_close_modal='true')
                        button(
                            _('Save'), type='submit',
                            cls='vs-button vs-button-primary')
        return backdrop


class SaveSearchBookmark(CassiniEndpoint):
    'Save Cassini Search Bookmark'
    __name__ = 'cassini.save.search.bookmark'
    _url = '/tab/<string:tab>/search/bookmark/save'

    tab = fields.Char('Tab')
    name = fields.Char('Name')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.add_search_bookmark(
            self.tab, self.name or '')
        return screen_and_close_modal_response(self.engine, tab)


class DeleteSearchBookmark(CassiniEndpoint):
    'Delete Cassini Search Bookmark'
    __name__ = 'cassini.delete.search.bookmark'
    _url = '/tab/<string:tab>/search/bookmark/<int:bookmark>/delete'

    tab = fields.Char('Tab')
    bookmark = fields.Integer('Bookmark')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.remove_search_bookmark(
            self.tab, self.bookmark)
        return screen_response(self.engine, tab)


class ApplySearchBookmark(CassiniEndpoint):
    'Apply Cassini Search Bookmark'
    __name__ = 'cassini.apply.search.bookmark'
    _url = '/tab/<string:tab>/search/bookmark/<int:bookmark>'

    tab = fields.Char('Tab')
    bookmark = fields.Integer('Bookmark')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.apply_search_bookmark(
            self.tab, self.bookmark)
        return screen_response(self.engine, tab)


class ToggleActive(CassiniEndpoint):
    'Toggle Active Cassini Records'
    __name__ = 'cassini.toggle.active'
    _url = '/tab/<string:tab>/search/active'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.toggle_active(
            self.tab, current_request().form.get('query'))
        return screen_response(self.engine, tab)


class PageRecords(CassiniEndpoint):
    'Page Cassini Records'
    __name__ = 'cassini.page.records'
    _url = '/tab/<string:tab>/page/<string:direction>'

    tab = fields.Char('Tab')
    direction = fields.Char('Direction')

    @handle_endpoint_errors
    def render(self):
        self.engine.page(self.tab, self.direction)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class CountRecords(CassiniEndpoint):
    'Count All Cassini Records'
    __name__ = 'cassini.count.records'
    _url = '/tab/<string:tab>/records/count'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.count_records(self.tab)
        return html_response(ViewRenderer(self.engine.interface).toolbar(tab))


class LoadTreeRecords(CassiniEndpoint):
    'Load More Cassini Tree Records'
    __name__ = 'cassini.load.tree.records'
    _url = '/tab/<string:tab>/tree/records'

    tab = fields.Char('Tab')
    clipboard = fields.Boolean('Clipboard')

    def copy_selection(self):
        tab = self.engine._tab(self.tab, kind='window')
        if tab['view_type'] != 'tree':
            raise ValueError(_('This tab is not a tree view'))
        keys = tab.get('selected', [])
        missing = [int(key) for key in keys if key not in tab['records']]
        # Read missing values only on copy. Keep the viewport, unsaved
        # changes and lazy-loading cursor of the actual tab intact.
        records = dict(tab['records'])
        if missing:
            extra = dict(tab, records={}, record_order=[], selected=[], order=None)
            self.engine.load_tab(extra, ids=missing, refresh_count=False)
            records.update(extra['records'])
        if current_request().args.get('layout') == 'name':
            names = (records[key]['values'].get('rec_name') or key
                for key in keys)
            return Response('\n'.join(names), content_type='text/plain')
        view = decode_value(tab['view'])
        root = parse_architecture(view)
        renderer = ViewRenderer(self.engine.interface)
        columns = renderer.tree_columns(tab, root, view)[1]
        context = dict(renderer.pool.get('res.user').get_preferences(
                context_only=True))
        context.update(Transaction().context)
        context.update(decode_value(tab.get('context', {})))
        language = renderer.pool.get('ir.lang').get()
        cache = WidgetRenderer.tree_cache(view, columns,
            (records[key] for key in keys), tab.get('context'))
        output = io.StringIO()
        writer = csv.writer(output, delimiter='\t', quoting=csv.QUOTE_ALL,
            lineterminator='\n')
        for key in keys:
            widget = WidgetRenderer(tab, records[key], view, editable=False,
                root=root, format_context=context, language=language,
                render_cache=cache)
            writer.writerow('' if widget.tree_hidden(node) else widget.display(
                    node.get('name'), node.attrib, text_only=True)
                for node in columns if node.tag == 'field')
        return Response(output.getvalue().rstrip('\n'), content_type='text/plain')

    def render_lazy(self, hx_trigger='load', colspan=1):
        with tr(
                id='tree-loader-' + self.tab,
                cls='vs-tree-loader',
                hx_get=type(self).url(tab=self.tab),
                hx_trigger=hx_trigger,
                hx_target='this',
                hx_swap='outerHTML',
                hx_sync='this:drop') as loader:
            with td(colspan=str(colspan)):
                self.lazy_content()
        return loader

    @handle_endpoint_errors
    def render(self):
        if self.clipboard:
            return self.copy_selection()
        tab, loaded_keys = self.engine.load_tree_records(self.tab)
        view = decode_value(tab.get('view', {}))
        renderer = ViewRenderer(self.engine.interface)
        if view.get('field_childs'):
            loaded = set(loaded_keys)
            rows = [row for row in renderer.tree_rows(tab, view)
                if row[0] in loaded]
        else:
            rows = [(key, 0, False) for key in loaded_keys]
        return html_response(renderer.tree(tab, view, rows=rows))


class NavigateCalendar(CassiniEndpoint):
    'Navigate Cassini Calendar'
    __name__ = 'cassini.navigate.calendar'
    _url = '/tab/<string:tab>/calendar/<string:direction>'

    tab = fields.Char('Tab')
    direction = fields.Char('Direction')

    @handle_endpoint_errors
    def render(self):
        self.engine.navigate_calendar(self.tab, self.direction)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class SetCalendarMode(CassiniEndpoint):
    'Set Cassini Calendar Mode'
    __name__ = 'cassini.set.calendar.mode'
    _url = '/tab/<string:tab>/calendar/mode/<string:mode>'

    tab = fields.Char('Tab')
    mode = fields.Char('Mode')

    @handle_endpoint_errors
    def render(self):
        self.engine.set_calendar_mode(self.tab, self.mode)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class NewCalendarRecord(CassiniEndpoint):
    'Create a Cassini Calendar Record'
    __name__ = 'cassini.new.calendar.record'
    _url = '/tab/<string:tab>/calendar/day/<string:day>/new'

    tab = fields.Char('Tab')
    day = fields.Char('Day')
    minute = fields.Integer('Minute')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        if tab['records'].get(tab.get('current_record'), {}).get('new'):
            return Response('', status=204)
        view = decode_value(tab.get('view', {}))
        root = ElementTree.fromstring(
            view.get('arch') or '<calendar/>')
        if (root.tag != 'calendar' or root.get('editable') == '0'
                or not tab.get('access', {}).get('create')
                or decode_value(tab.get('context', {})).get('_datetime')):
            raise ValueError(_('Creating related records is not allowed'))
        start = root.attrib.get('dtstart')
        definition = view.get('fields', {}).get(start, {})
        record = self.engine.new_record(self.tab)
        raw_value = date.fromisoformat(self.day)
        if definition.get('type') in {'datetime', 'timestamp'}:
            minute = self.minute or 0
            if not 0 <= minute < 1440:
                raise ValueError(_('Invalid date or time'))
            raw_value = datetime.combine(raw_value, time(*divmod(minute, 60)))
        if start:
            self.engine.update_field(
                self.tab, record['key'], start, raw_value)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class MoveCalendarRecord(CassiniEndpoint):
    'Move a Cassini Calendar Record'
    __name__ = 'cassini.move.calendar.record'
    _url = (
        '/tab/<string:tab>/calendar/record/<string:record>/'
        'move/<string:direction>')

    _method = ['POST']
    tab = fields.Char('Tab')
    record = fields.Char('Record')
    direction = fields.Char('Direction')

    @handle_endpoint_errors
    def render(self):
        request = current_request()
        self.engine.move_calendar_record(
            self.tab, self.record, self.direction,
            int(request.form.get('days', 0)), int(request.form.get('minutes', 0)))
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class SortRecords(CassiniEndpoint):
    'Sort Cassini Records'
    __name__ = 'cassini.sort.records'
    _url = '/tab/<string:tab>/sort/<string:field>'

    tab = fields.Char('Tab')
    field = fields.Char('Field')

    @handle_endpoint_errors
    def render(self):
        self.engine.sort(self.tab, self.field)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class ToggleTreeRows(CassiniEndpoint):
    'Toggle Cassini Tree Rows'
    __name__ = 'cassini.toggle.tree.rows'
    _url = '/tab/<string:tab>/tree/rows'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine._tab(self.tab, kind='window')
        if tab['view_type'] != 'tree':
            raise ValueError(_('This tab is not a tree view'))
        view = decode_value(tab['view'])
        Pool().get('cassini.expanded.tree').toggle(view)
        return html_response(ViewRenderer(self.engine.interface).tree(tab, view))


class ToggleColumn(CassiniEndpoint):
    'Toggle Cassini Optional Column'
    __name__ = 'cassini.toggle.column'
    _url = '/tab/<string:tab>/column/<string:field>'

    tab = fields.Char('Tab')
    field = fields.Char('Field')
    visible = fields.Boolean('Visible')

    @handle_endpoint_errors
    def render(self):
        self.engine.toggle_column(
            self.tab, self.field, bool(self.visible))
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class ResizeTreeColumns(CassiniEndpoint):
    'Resize Cassini Tree Columns'
    __name__ = 'cassini.resize.tree.columns'
    _url = '/tree/columns/width'

    model = fields.Char('Model')
    widths = fields.Text('Widths')
    screen_width = fields.Integer('Screen Width')
    reset = fields.Boolean('Reset')

    @handle_endpoint_errors
    def render(self):
        Model = Pool().get(self.model)
        screen_width = max(0, min(int(self.screen_width or 0), 10000))
        if self.reset:
            ViewTreeWidth = Pool().get('ir.ui.view_tree_width')
            ViewTreeWidth.reset_width(self.model, screen_width)
            self.engine.interface.data['screen_width'] = screen_width
            self.engine.save()
            return Response('', status=204)
        try:
            widths = json.loads(self.widths or '{}')
        except (TypeError, ValueError) as exception:
            raise ValueError(_('Invalid column widths')) from exception
        if not isinstance(widths, dict) or len(widths) > 100:
            raise ValueError(_('Invalid column widths'))
        normalized = {}
        for name, values in widths.items():
            if name not in Model._fields or not isinstance(values, list):
                raise ValueError(_('Invalid column field'))
            if len(values) > 20:
                raise ValueError(_('Invalid column occurrences'))
            normalized[name] = []
            for width in values:
                if width is None:
                    normalized[name].append(None)
                    continue
                if (
                        isinstance(width, bool)
                        or not isinstance(width, (int, float))
                        or not 24 <= width <= 4000):
                    raise ValueError(_('Invalid column width'))
                normalized[name].append(round(width))
        if normalized:
            ViewTreeWidth = Pool().get('ir.ui.view_tree_width')
            ViewTreeWidth.set_width(
                self.model, normalized, screen_width)
        self.engine.interface.data['screen_width'] = screen_width
        self.engine.save()
        return Response('', status=204)


class ToggleTreeNode(CassiniEndpoint):
    'Toggle Cassini Tree Node'
    __name__ = 'cassini.toggle.tree.node'
    _url = '/tab/<string:tab>/tree/<string:record>/toggle'

    tab = fields.Char('Tab')
    record = fields.Char('Record')

    @handle_endpoint_errors
    def render(self):
        self.engine.toggle_tree_node(self.tab, self.record)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class MoveTreeRecord(CassiniEndpoint):
    'Move a Cassini Tree Record'
    __name__ = 'cassini.move.tree.record'
    _url = '/tab/<string:tab>/tree/move'

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    target = fields.Char('Target')
    position = fields.Char('Position')

    @handle_endpoint_errors
    def render(self):
        self.engine.move_tree_record(
            self.tab, self.record, self.target, self.position)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class NewRecord(CassiniEndpoint):
    'New Cassini Record'
    __name__ = 'cassini.new.record'
    _url = '/tab/<string:tab>/record/new'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        key = tab.get('current_record')
        record = tab['records'].get(key, {})
        if self.engine.editable_tree(tab):
            if record.get('new') or record.get('dirty'):
                self.engine.save_record(self.tab, key)
        elif record.get('new'):
            return Response('', status=204)
        if has_unsaved_changes(tab, form_only=True):
            return unsaved_changes_response(
                self.engine, tab, 'new-record')
        self.engine.new_record(self.tab)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class SelectRecord(CassiniEndpoint):
    'Select Cassini Record'
    __name__ = 'cassini.select.record'
    _url = '/tab/<string:tab>/record/<string:record>/select'

    tab = fields.Char('Tab')
    panel = fields.Char('Panel')
    record = fields.Char('Record')
    selected = fields.Boolean('Selected')
    row = fields.Boolean('Row')
    silent = fields.Boolean('Silent')
    open = fields.Boolean('Open')
    keep_unloaded = fields.Boolean('Keep unloaded selection')
    selection = fields.Char('Selection')
    current = fields.Char('Current')

    @handle_endpoint_errors
    def render(self):
        selection = None
        if self.selection is not None:
            try:
                selection = json.loads(self.selection)
            except (TypeError, ValueError):
                raise ValueError(_('Unknown record'))
            if not isinstance(selection, list):
                raise ValueError(_('Unknown record'))
            selection = [str(key) for key in selection]
        if self.open:
            tab = self.engine.interface.get_tab(self.tab)
            if self.panel:
                tab = (tab or {}).get('panels', {}).get(self.panel)
                if not tab or tab.get('view_type') != 'graph':
                    raise ValueError(_('Unknown record'))
            if tab and tab.get('view_type') == 'graph':
                records = tab['records']
                keys = list(dict.fromkeys(selection or [self.record]))
                if self.record != keys[0] or any(k not in records for k in keys):
                    raise ValueError(_('Unknown record'))
                ids = [records[key]['id'] for key in keys]
                actions = Pool().get('ir.action.keyword').get_keyword(
                    'graph_open', (tab['model'], ids[0]))
                if not actions:
                    return Response('', status=204)
                context = decode_value(tab.get('context', {}))
                context.pop('active_id', None)
                context.pop('active_ids', None)
                result = self.engine.open_action(actions[0], {
                        'model': tab['model'], 'id': ids[0], 'ids': ids}, context)
                if isinstance(result, Response):
                    return result
                return workspace_response(self.engine, {
                    'HX-Push-Url': active_workspace_url(self.engine)})
        self.engine.select_record(
            self.tab, self.record,
            None if self.row else bool(self.selected),
            selection=selection, current=self.current, persist=not self.open,
            keep_unloaded=self.keep_unloaded and not self.open)
        if self.silent and not self.open:
            return Response('', status=204)
        if self.open:
            tab = self.engine.interface.get_tab(self.tab)
            if decode_value(tab.get('context', {})).get('open_chat_on_activate'):
                self.engine.client_action(tab, 'nantic.action.chat')
                if tab.get('record_chat'):
                    self.engine.save()
                    return screen_response(self.engine, tab)
            view = decode_value(tab.get('view', {}))
            root = ElementTree.fromstring(
                view.get('arch') or '<tree/>')
            if (root.attrib.get('keyword_open') in {'1', 'true'}
                    and tab['records'][self.record].get('id')):
                record_id = tab['records'][self.record]['id']
                ActionKeyword = Pool().get('ir.action.keyword')
                actions = ActionKeyword.get_keyword(
                    'tree_open', (tab['model'], record_id))
                if actions:
                    self.engine.save()
                    self.engine.open_action(actions[0], {
                            'model': tab['model'],
                            'id': record_id,
                            'ids': [record_id],
                            })
                    return workspace_response(self.engine, {
                            'HX-Push-Url': active_workspace_url(
                                self.engine)})
            if 'form' in tab.get('view_types', []):
                self.engine.switch_view(self.tab, 'form')
            else:
                self.engine.save()
        tab = self.engine.interface.get_tab(self.tab)
        if not self.open and (self.row or current_request().headers.get(
                    'HX-Target') == 'toolbar-heading-state-' + tab['id']):
            fragments = (toolbar_state_fragments if tab['view_type'] == 'calendar'
                else tree_selection_fragments)
            return FragmentResponse.response(
                fragments(self.engine.interface, tab), stream=True)
        return screen_response(self.engine, tab)


class RecordChat(CassiniEndpoint):
    'Internal messages for a saved record'
    __name__ = 'cassini.record.chat'
    _url = '/tab/<string:tab>/chat/<int:record>/<string:action>'

    tab = fields.Char('Tab')
    record = fields.Integer('Record')
    action = fields.Char('Action')
    content = fields.Text('Content')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        tab = engine._tab(self.tab, kind='window')
        if (tab is not engine.interface.active_tab
                or tab.get('record_chat') != self.record
                or current_request().method != 'POST'):
            return Response('', status=204)
        if self.action == 'close':
            tab.pop('record_chat')
            engine.save()
            return screen_response(engine, tab)
        Channel = Pool().get('ir.chat.channel')
        resource = '%s,%s' % (tab['model'], self.record)
        if self.action == 'post':
            if not (self.content or '').strip():
                return Response('', status=204)
            Channel.post(resource, self.content.strip(), audience='internal')
        elif self.action == 'seen' and tab['model'] == 'office.chat':
            Pool().get('office.chat').mark_read(
                [self.record], int(self.content))
            return Response('', status=204)
        elif self.action != 'read':
            return Response('', status=400)
        previous = current_request().headers.get('X-Cassini-Last-Message')
        if self.action == 'read' and previous:
            # Checking only new IDs avoids formatting the entire history
            # (including avatar URLs) every five seconds.
            if not Channel.get(resource, after=int(previous)):
                return Response('', status=204)
        messages = Channel.get(resource)
        last_id = max((item['id'] for item in messages), default=0)
        with div(data_last_message=last_id, data_seen_url=(
                type(self).url(tab=self.tab, record=self.record, action='seen')
                if tab['model'] == 'office.chat' and last_id else None)) as log:
            for item in sorted(messages, key=lambda message: message['id']):
                with article():
                    strong(item['author'] or '')
                    p(item['content'])
        return html_response(log, headers={'X-Cassini-Chat': self.action})


class SelectAllRecords(CassiniEndpoint):
    'Select All Cassini Records'
    __name__ = 'cassini.select.all.records'
    _url = '/tab/<string:tab>/records/select'

    tab = fields.Char('Tab')
    selected = fields.Boolean('Selected')
    all_pages = fields.Boolean('All Pages')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.select_all(self.tab, bool(self.selected),
            all_pages=bool(self.all_pages))
        if current_request().headers.get(
                'HX-Target') == 'toolbar-heading-state-' + tab['id']:
            return FragmentResponse.response(
                tree_selection_fragments(self.engine.interface, tab), stream=True)
        return screen_response(self.engine, tab)


class SelectNeighbor(CassiniEndpoint):
    'Select Previous or Next Cassini Record'
    __name__ = 'cassini.select.neighbor'
    _url = '/tab/<string:tab>/record/<string:direction>'

    tab = fields.Char('Tab')
    direction = fields.Char('Direction')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        if tab and tab.get('relation_draft'):
            self.engine.save_record(self.tab, tab['current_record'])
        elif has_unsaved_changes(tab, form_only=True):
            return unsaved_changes_response(
                self.engine, tab, 'select-neighbor',
                {'direction': self.direction})
        self.engine.select_neighbor(self.tab, self.direction)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


def saved_field_source(engine, tab_id, key, name):
    tab = engine.interface.get_tab(tab_id)
    if not tab or tab.get('kind') != 'window':
        raise ValueError(_('Unknown record'))
    stored = tab['records'].get(key)
    if not stored or not stored.get('id') or stored.get('deleted'):
        raise ValueError(_('Select a saved record first'))
    view = decode_value(tab['view'])
    definition = view['fields'].get(name)
    attributes = field_attributes(view, name)
    renderer = WidgetRenderer(tab, stored, view)
    if (not attributes or not definition or name not in renderer.Model._fields
            or renderer.states(definition, attributes)[2]):
        raise ValueError(_('Unknown field %s') % name)
    return renderer, definition, attributes


class Translations(CassiniEndpoint):
    "Read and edit translatable fields in the installed languages"
    __name__ = 'cassini.translations'
    _url = '/tab/<string:tab>/record/<string:record>/field/<string:field>/translations'

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        tab = engine.interface.get_tab(self.tab)
        embedded = self.record.startswith('child~')
        popup = tab and tab.get('relation_draft')
        pending = {}
        if embedded:
            if self.record.count('~') != 3:
                raise ValueError(_('Unknown related record'))
            _prefix, key, relation, item = self.record.split('~')
            parent, info, attrs = saved_field_source(engine, self.tab, key, relation)
            modes, state = parent.x2many_state(parent.record, relation, info['type'], attrs)
            if (state.get('current') not in {None, item}
                    or state.get('view', modes[0]) != 'form' or parent.root.tag != 'form'):
                raise ValueError(_('Unknown related record'))
            renderer = embedded_form_renderer(engine, self.tab, key, relation, item)
            definition = renderer.view['fields'].get(self.field)
            attributes = field_attributes(renderer.view, self.field)
            if (not renderer.record.get('id') or not definition or not attributes
                    or renderer.states(definition, attributes)[2]):
                raise ValueError(_('Unknown field %s') % self.field)
            source = parent.record
        else:
            key = self.record
            renderer, definition, attributes = saved_field_source(
                engine, self.tab, key, self.field)
        stored, Model = renderer.record, renderer.Model
        field = Model._fields.get(self.field)
        if (not renderer.can_translate() or tab.get('current_record') != key
                or not field or field._type not in {'char', 'text'}
                or not getattr(field, 'translate', False)):
            raise ValueError(_('Unknown field %s') % self.field)
        if popup and not embedded:
            _parent, source, relation, _items = engine._relation_draft_source(tab)
            item = key
        if embedded or popup:
            pending = dict(source.get('relation_translations', {}).get(
                relation, {}).get(item, {}).get(self.field, {}))
            pending.update(stored.get('translations', {}).get(self.field, {}))
        if set(stored.get('dirty', ())).difference(stored.get('translations', {})):
            raise ValueError(_('Save the record before adding translations.'))
        readonly = (not renderer.editable
            or not engine.interface.window_access(tab).get('write')
            or renderer.states(definition, attributes)[0]
            or decode_value(tab.get('context', {})).get('_datetime'))
        request = current_request()
        with check_access(), Transaction().set_context(decode_value(tab.get('context', {}))):
            languages = Pool().get('ir.lang').search([('translatable', '=', True)])
            if not languages:
                raise ValueError(_('No other language available.'))
            if request.method == 'POST':
                if readonly:
                    raise ValueError(_('This field is read-only'))
                updates = {}
                for lang in languages:
                    name = 'translation-' + str(lang.id)
                    if name in request.form:
                        updates[lang.code] = request.form[name]
                if embedded and updates:
                    engine.stage_relation_translations(
                        tab, source, relation, item, {self.field: updates})
                elif popup and updates:
                    drafts = stored.setdefault('translations', {})
                    drafts.setdefault(self.field, {}).update(updates)
                    stored['dirty'] = sorted(set(stored.get('dirty', ())) | {self.field})
                    tab['dirty'] = True
                else:
                    for language, value in updates.items():
                        with Transaction().set_context(
                                language=language, fuzzy_translation=False):
                            Model.write([Model(stored['id'])], {self.field: value})
            else:
                return self.dialog(Model, stored['id'], languages,
                    definition['string'], field._type, readonly, pending)
        if not embedded and not popup:
            engine._load_form_record(tab, self.record)
        engine.save()
        return screen_and_close_modal_response(engine, tab)

    def dialog(self, Model, record_id, languages, title, kind, readonly, pending):
        def read(language, fuzzy):
            if language in pending:
                return pending[language]
            with Transaction().set_context(language=language, fuzzy_translation=fuzzy):
                row, = Model.read([record_id], [self.field])
                return row[self.field] or ''

        with div(cls='vs-modal-backdrop') as backdrop:
            with form(cls='vs-modal vs-resizable-dialog vs-translation-dialog',
                    role='dialog', aria_modal='true',
                    aria_label=_('Translate'), hx_target='#screen-' + self.tab,
                    hx_swap='outerHTML', hx_post=type(self).url(
                        tab=self.tab, record=self.record, field=self.field)):
                h2(title)
                for lang in languages:
                    key = 'translation-' + str(lang.id)
                    value = read(lang.code, True)
                    with div(cls='vs-translation'):
                        label(lang.name, _for=key)
                        if kind == 'text':
                            textarea('\n' + value, id=key, name=key, cls='vs-input', disabled=True)
                        else:
                            input_(value=value, id=key, name=key, cls='vs-input', disabled=True)
                        with label():
                            input_(type='checkbox', data_edit_translation=key, disabled=readonly)
                            span(_('Edit'))
                        if value != read(lang.code, False):
                            span(_('Fuzzy'), cls='vs-badge')
                with div(cls='vs-dialog-actions'):
                    button(_('Cancel'), type='button', cls='vs-button', data_close_modal='true')
                    if not readonly:
                        button(_('OK'), type='submit', cls='vs-button vs-button-primary')
        return backdrop


class CompanyValues(CassiniEndpoint):
    "Edit effective MultiValues, including companies without a stored row"
    __name__ = 'cassini.company.values'
    _url = '/tab/<string:tab>/record/<string:record>/field/<string:field>/companies'

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    company = fields.Integer('Company')

    @handle_endpoint_errors
    def render(self):
        renderer, definition, attributes = saved_field_source(
            self.engine, self.tab, self.record, self.field)
        tab, stored, Model = renderer.tab, renderer.record, renderer.Model
        if not renderer.company_field(Model, self.field):
            raise ValueError(_('Unknown field %s') % self.field)
        transaction = Transaction()
        companies = {c.id: c for c in Pool().get('res.user')(transaction.user).companies}
        field = Model._fields[self.field]
        can_edit = (self.engine.interface.window_access(tab).get('write')
            and not tab.get('relation_draft')
            and not decode_value(tab.get('context', {})).get('_datetime')
            and field._type in {'char', 'text', 'integer', 'float', 'numeric',
                'boolean', 'date', 'datetime', 'time', 'timedelta', 'selection',
                'multiselection', 'many2one'})
        pending = dict(stored.get('company_values', {}).get(self.field, {}))
        request = current_request()
        posting = request.method == 'POST'
        changed = {int(key) for key in request.form.getlist('changed')}
        if (not changed.issubset(companies)
                or (self.company and self.company not in companies)):
            raise ValueError(_('Company not available'))
        rows = {}
        editable = False
        if self.company:
            selected = [companies[self.company]]
        elif posting:
            selected = [companies[key] for key in changed]
        else:
            selected = sorted(companies.values(), key=lambda c: c.rec_name.casefold())
        if field._type == 'many2one':
            # Use the relation editor even when the parent uses a select.
            attributes = dict(attributes, widget='many2one', create='0')
        for company in selected:
            key = str(company.id)
            field_id = dom_id('field', self.tab, 'company', key, self.field)
            with transaction.set_context(company=company.id, employee=None,
                    company_filter='one'), check_access():
                values, = Model.read([stored['id']], [self.field])
                original = values[self.field]
                value = decode_value(pending.get(key, original))
                record = dict(stored, company=company.id, dom_key='company-' + key)
                row = WidgetRenderer(tab, record, renderer.view,
                    endpoint='company', root=renderer.root)
                row.values.pop(self.field + '.', None)
                row.values[self.field] = value
                readonly, required, invisible = row.states(definition, attributes)
                row.editable = can_edit and not readonly and not invisible
                if self.company:
                    if not row.editable or field._type != 'many2one':
                        raise ValueError(_('This field is read-only'))
                    raw_value = (request.form.get('value') if posting
                        else request.args.get(field_id))
                    value = int(raw_value) if raw_value else None
                    row.values[self.field] = value
                elif posting:
                    if not row.editable:
                        raise ValueError(_('This field is read-only'))
                    raw_value = (request.form.getlist(field_id)
                        if field._type == 'multiselection'
                        else request.form.get(field_id, ''))
                    parsed = self.engine.parse_value(field, raw_value,
                        dict(definition, **attributes), tab=tab, values=row.values)
                    if required and (parsed is None or parsed == ''):
                        raise ValueError(_('Invalid value for %s') % definition['string'])
                    if parsed == original:
                        pending.pop(key, None)
                    else:
                        pending[key] = encode_value(parsed)
                    continue
                if invisible:
                    continue
                control = row.render(self.field, attributes, compact=True)
                if row.editable:
                    editable = True
                    control.add(input_(type='hidden', name='changed', value=key,
                            disabled=not self.company or None))
                if self.company:
                    if not posting:
                        return control
                    return FragmentResponse.response([
                            Fragment(field_id, control),
                            Fragment('relation-modal', div(id='relation-modal',
                                    cls='vs-nested-modal-host')),
                            ], all_out_of_band=True)
                rows[key] = {'company': span(company.rec_name, cls='vs-value'),
                    self.field: control}
        if posting:
            drafts = stored.setdefault('company_values', {})
            dirty = set(stored.get('dirty', []))
            if pending:
                drafts[self.field] = pending
                dirty.add(self.field)
            elif self.field in drafts:
                del drafts[self.field]
                dirty.discard(self.field)
            stored['dirty'] = sorted(dirty)
            tab['dirty'] = any(r.get('dirty') for r in tab['records'].values())
            self.engine.save()
            return screen_and_close_modal_response(self.engine, tab)

        # A missing backing row still has an effective value. Keep the row
        # set fixed and let the parent MultiValue setter create it on save.
        Value = Model.multivalue_model(self.field)
        tree = ElementTree.Element('tree', editable='1', creatable='0')
        ElementTree.SubElement(tree, 'field', name='company')
        ElementTree.SubElement(tree, 'field', name=self.field)
        view = {'arch': ElementTree.tostring(tree, encoding='unicode'),
            'fields': {'company': {'string': _('Company'), 'type': 'char'},
                self.field: definition}}
        relation = {'type': 'one2many', 'relation': Value.__name__,
            'views': {'tree': view}}
        renderer.record = dict(stored, x2many={})
        with div(cls='vs-modal-backdrop') as backdrop:
            with form(cls='vs-modal vs-resizable-dialog vs-company-dialog', role='dialog',
                    aria_modal='true', aria_label=_('Company values'),
                    hx_post=type(self).url(tab=self.tab, record=self.record, field=self.field),
                    hx_target='#screen-' + self.tab, hx_swap='outerHTML'):
                h2(definition['string'])
                renderer.x2many('company_values', 'one2many', [], relation,
                    {'mode': 'tree'}, 'company-values', not editable, False,
                    fixed_rows=rows)
                with div(cls='vs-dialog-actions'):
                    if editable:
                        button(_('Cancel'), type='button', cls='vs-button',
                            data_close_modal='true')
                        button(_('OK'), type='submit', cls='vs-button vs-button-primary')
                    else:
                        button(_('OK'), type='button', cls='vs-button vs-button-primary',
                            data_close_modal='true')
            div(id='relation-modal', cls='vs-nested-modal-host')
        return backdrop


class DictKeys(CassiniEndpoint):
    "Choose keys from the dictionary schema"
    __name__ = 'cassini.dict.keys'
    _url = (
        '/tab/<string:tab>/record/<string:record>/'
        'field/<string:field>/keys')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    query = fields.Char('Query')
    picker = fields.Boolean('Picker')

    @handle_endpoint_errors
    def render(self):
        (_tab, stored, view, renderer, _model, field,
            _endpoint) = relation_input_source(
                self.engine, self.tab, self.record, self.field, field_type='dict')
        definition = view['fields'][self.field]
        attributes = field_attributes(view, self.field)
        if (not field.schema_model or not renderer.editable
                or renderer.states(definition, attributes)[0]
                or str(attributes.get('create')) == '0'):
            raise ValueError(_('Unknown field %s') % self.field)
        field_id = dom_id('field', self.tab,
            stored.get('dom_key', stored['key']), self.field)
        query = (self.query or '').strip()
        keys = []
        if self.picker or query:
            keys = dict_keys(definition, renderer.state_context,
                renderer.values.get(self.field) or {}, query,
                limit=None if self.picker else 20,
                screen_domain=renderer.screen_domain(self.field))
        if not self.picker:
            with div(id=field_id + '-suggestions', role='listbox',
                    cls='vs-relation-completion',
                    data_open=str(bool(keys)).lower()) as result:
                for key in keys:
                    button(key['string'], type='button', role='option',
                        cls='vs-relation-option', title=key.get('help'),
                        data_dict_add=key['name'])
            return result
        title = _('Search %(model)s') % {'model': definition['string']}
        with div(cls='vs-modal-backdrop') as result:
            with section(cls='vs-modal vs-resizable-dialog vs-dict-picker', role='dialog',
                    aria_modal='true', aria_label=title, data_dict_target=field_id):
                h2(title)
                input_(type='search', cls='vs-input', aria_label=_('Search'),
                    data_dict_filter='true', autofocus=True)
                with div(cls='vs-dict-options'):
                    if not keys:
                        p(_('No matching records'))
                    for key in keys:
                        with label(title=key.get('help')):
                            input_(type='checkbox', value=key['name'])
                            span(key['string'])
                with div(cls='vs-dialog-actions'):
                    button(_('Cancel'), type='button', cls='vs-button',
                        data_close_modal='true')
                    button(_('OK'), type='button', cls='vs-button vs-primary',
                        data_dict_confirm='true')
        return result


def relation_picker(method):
    """Run the standard search and completion in the selected company's context."""
    @wraps(method)
    def render(self):
        if not self.record.startswith('company~'):
            return method(self)
        _, key, company = self.record.split('~')
        company = int(company)
        renderer, definition, _attributes = saved_field_source(
            self.engine, self.tab, key, self.field)
        Model = renderer.Model
        transaction = Transaction()
        user = Pool().get('res.user')(transaction.user)
        if company not in {c.id for c in user.companies}:
            raise ValueError(_('Company not available'))
        if (not renderer.company_field(Model, self.field)
                or definition['type'] != 'many2one'
                or not Pool().get('ir.model.access').check_relation(
                    Model.__name__, self.field)):
            raise ValueError(_('Unknown relation field'))
        with transaction.set_context(company=company, employee=None,
                company_filter='one'), check_access():
            values, = Model.read([renderer.record['id']], [self.field])
            renderer.values[self.field] = values[self.field]
            renderer.record = dict(renderer.record, dom_key='company-%d' % company,
                company=company)
            renderer.endpoint = 'company'
            return method(self, (renderer.tab, renderer.record, renderer.view,
                    renderer, Model, Model._fields[self.field], 'company'))
    return render


def picker_definition(renderer, name):
    definition = renderer.view['fields'][name]
    if definition['type'] != 'reference':
        return definition
    model = (renderer.values.get(name) or '').partition(',')[0]
    if not model or model not in dict(renderer.selection(definition)):
        raise ValueError(_('Unknown relation field'))
    if not renderer.model_access(model)['read']:
        raise ValueError(_('This relation is not readable'))
    return dict(definition, relation=model)


class RelationAutocomplete(CassiniEndpoint):
    'Autocomplete a Cassini Relation'
    __name__ = 'cassini.relation.autocomplete'
    _url = (
        '/tab/<string:tab>/record/<string:record>/'
        'field/<string:field>/autocomplete')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    query = fields.Char('Query')

    @handle_endpoint_errors
    @relation_picker
    def render(self, source=None):
        (
            _tab, stored, view, renderer,
            _Parent, field, endpoint,
            ) = source or relation_input_source(
                self.engine, self.tab, self.record, self.field)
        query = (self.query or '').strip()
        definition = picker_definition(renderer, self.field)
        attributes = field_attributes(view, self.field)
        readonly = renderer.states(definition, attributes)[0]
        readonly = readonly or not renderer.editable
        ModelAccess = Pool().get('ir.model.access')
        relation_access = ModelAccess.get_access(
            [definition['relation']])[definition['relation']]
        if not relation_access['read']:
            raise ValueError(_('This relation is not readable'))
        choices = (
            renderer.relation_choices(
                definition,
                text=query, limit=20)
            if query else [])
        create_allowed = (
            not readonly
            and relation_access['create']
            and str(attributes.get(
                    'create', '1')).lower()
            not in {'0', 'false', 'no'})
        field_id = dom_id(
            'field', self.tab, stored.get('dom_key', self.record), self.field)
        if field._type in {'one2many', 'many2many'}:
            values = decode_value(stored.get('values', {}))
            existing = {
                item.get('id') if isinstance(item, dict) else int(item)
                for item in (values.get(self.field) or [])
                if (isinstance(item, dict) and item.get('id'))
                or str(item).lstrip('-').isdigit()
                }
            choices = [
                choice for choice in choices
                if choice[0] not in existing]
            size = renderer.evaluate(attributes.get('size', definition.get('size')))
            if (
                    isinstance(size, (int, float))
                    and not isinstance(size, bool)
                    and size >= 0
                    and len(existing) >= size):
                choices = []
                create_allowed = False
            return renderer.x2many_suggestions(
                field_id + '-suggestions',
                choices, self.field, field_id,
                can_create=create_allowed,
                open_=bool(query),
                modal_target=(
                    '#relation-modal'
                    if endpoint in {'preferences', 'company'} else '#modal'),
                input_id=field_id + '-relation-input')
        return renderer.relation_suggestions(
            field_id + '-suggestions',
            choices,
            search_url=Pool().get('cassini.relation.search').url(
                tab=self.tab, record=self.record, field=self.field),
            new_url=(
                Pool().get('cassini.open.relation.new').url(
                    tab=self.tab, record=self.record, field=self.field)
                if create_allowed and endpoint not in {'preferences', 'company'} else None),
            open_=bool(query),
            modal_target=(
                '#relation-modal'
                if endpoint in {'preferences', 'company'} else '#modal'),
            input_id=field_id + '-input')


class RelationSearch(CassiniEndpoint):
    'Search and Select a Cassini Relation'
    __name__ = 'cassini.relation.search'
    _url = (
        '/tab/<string:tab>/record/<string:record>/'
        'field/<string:field>/search')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    query = fields.Char('Query')
    completion = fields.Boolean('Completion')
    value = fields.Char('Value')
    operation = fields.Char('Operation')
    column = fields.Char('Column')
    item = fields.Char('Item')
    visible = fields.Boolean('Visible')

    @handle_endpoint_errors
    @relation_picker
    def render(self, source=None):
        (
            tab, stored, view, renderer, _Parent, field, endpoint,
            ) = source or relation_input_source(
                self.engine, self.tab, self.record, self.field, search=True)
        definition = picker_definition(renderer, self.field)
        attributes = field_attributes(view, self.field)
        readonly = renderer.states(definition, attributes)[0]
        readonly = readonly or not renderer.editable
        Relation = Pool().get(definition['relation'])
        ModelAccess = Pool().get('ir.model.access')
        relation_access = ModelAccess.get_access(
            [definition['relation']])[definition['relation']]
        request = current_request()
        selected_values = (
            request.form.getlist('value')
            if request and request.method == 'POST' else [])
        if not selected_values and self.value:
            selected_values = [self.value]
        selected_ids = []
        for value in selected_values:
            if not str(value).lstrip('-').isdigit():
                raise ValueError(_('Choose a related record'))
            selected_ids.append(int(value))

        choosing = self.operation in {'remove', 'delete'}
        if choosing and (readonly or not relation_access['read']
                or field._type not in {'one2many', 'many2many'}):
            raise ValueError(_('Removing related records is not allowed'))
        if selected_ids and not choosing and endpoint not in {'x2many', 'company'}:
            if readonly or not relation_access['read']:
                raise ValueError(_('This relation field is read-only'))
            if field._type in {'many2one', 'one2one', 'reference'}:
                relation_value = selected_ids[-1]
                if field._type == 'reference':
                    relation_value = '%s,%s' % (definition['relation'], relation_value)
            else:
                values = decode_value(stored.get('values', {}))
                relation_values = list(values.get(self.field) or [])
                existing = {
                    item.get('id') if isinstance(item, dict) else int(item)
                    for item in relation_values
                    if (isinstance(item, dict) and item.get('id'))
                    or str(item).lstrip('-').isdigit()
                    }
                for relation_id in selected_ids:
                    if relation_id not in existing:
                        relation_values.append(relation_id)
                        existing.add(relation_id)
                renderer.check_relation_size(definition, len(relation_values))
                relation_value = relation_values
            if endpoint == 'preferences':
                state, _changed = self.engine.update_preference(
                    view, self.field, relation_value)
                if field._type in {'one2many', 'many2many'}:
                    relation_id = selected_ids[-1]
                    x2many = state.setdefault(
                        'x2many', {}).setdefault(self.field, {
                            'view': 'tree',
                            'current': None,
                            'deleted': [],
                            })
                    x2many['current'] = str(relation_id)
                    x2many['deleted'] = [
                        item for item in x2many.setdefault('deleted', [])
                        if (
                            item.get('id')
                            if isinstance(item, dict) else item)
                        != relation_id]
                    self.engine.save()
                (
                    _tab, _stored, updated_view, updated_renderer,
                    _Parent, _field, _endpoint,
                    ) = relation_input_source(
                        self.engine, self.tab, self.record, self.field)
                return FragmentResponse.response([
                        Fragment(
                            dom_id(
                                'field', 'preferences',
                                str(Transaction().user), self.field),
                            updated_renderer.render(
                                self.field,
                                field_attributes(
                                    updated_view, self.field))),
                        Fragment(
                            'relation-modal',
                            div(
                                id='relation-modal',
                                cls='vs-nested-modal-host')),
                        ], all_out_of_band=True)
            if endpoint == 'context':
                tab = self.engine.update_context_field(
                    self.tab, self.field, relation_value)
                return screen_and_close_modal_response(self.engine, tab)
            if endpoint == 'wizard':
                (
                    tab, stored, _updated_view, _updated_renderer,
                    _Parent, _field, _endpoint,
                    ) = update_relation_source(
                        self.engine, self.tab, self.record,
                        self.field, view, endpoint, relation_value)
                if field._type in {'one2many', 'many2many'}:
                    relation_id = selected_ids[-1]
                    state = stored.setdefault(
                        'x2many', {}).setdefault(self.field, {
                            'view': 'tree',
                            'current': None,
                            'deleted': [],
                            })
                    state['current'] = str(relation_id)
                    state['deleted'] = [
                        item for item in state.setdefault('deleted', [])
                        if (
                            item.get('id')
                            if isinstance(item, dict) else item)
                        != relation_id]
                    self.engine.save()
                return workspace_response(
                    self.engine, extra_fragments=[Fragment(
                            'modal', div(
                                id='modal', cls='vs-modal-host'))])
            if field._type in {'many2one', 'one2one', 'reference'}:
                self.engine.update_field(
                    self.tab, self.record, self.field,
                    str(relation_value), attributes)
            else:
                stored, _changed = self.engine.update_field(
                        self.tab, self.record, self.field,
                        relation_values, attributes)
                state = stored.setdefault(
                    'x2many', {}).setdefault(self.field, {
                        'view': 'tree',
                        'current': None,
                        'deleted': [],
                        })
                relation_id = selected_ids[-1]
                state['current'] = str(relation_id)
                state['deleted'] = [
                    item for item in state.setdefault('deleted', [])
                    if (
                        item.get('id') if isinstance(item, dict) else item)
                    != relation_id]
                self.engine.save()
            tab = self.engine.interface.get_tab(self.tab)
            return screen_and_close_modal_response(self.engine, tab)

        context = renderer.relation_context(definition, search=True)
        order = renderer.relation_order(definition)
        screen_width = tab.get('screen_width')
        if screen_width:
            context['screen_size'] = (int(screen_width), 0)
        view_ids = [
            view_id.strip()
            for view_id in attributes.get('view_ids', '').split(',')]
        tree_view_id = None
        if view_ids:
            reference = view_ids[0]
            if reference.isdigit():
                tree_view_id = int(reference)
            elif '.' in reference:
                module, fs_id = reference.split('.', 1)
                try:
                    tree_view_id = Pool().get(
                        'ir.model.data').get_id(module, fs_id)
                except KeyError:
                    pass
        with Transaction().set_context(context):
            tree_view = Relation.fields_view_get(
                view_id=tree_view_id, view_type='tree')
        query = (self.query or '').strip()
        search = {
            'id': 'relation-' + self.tab,
            'model': definition['relation'],
            'search': query,
            'search_context': tab.get('search_context', {}),
            'context': tab.get('context', {}),
            }
        picker = ViewRenderer(None)
        if self.completion:
            return html_response(picker.search_completion(search, tree_view))
        filters = search_filters(request)
        existing = set()
        if field._type in {'one2many', 'many2many'}:
            values = decode_value(stored.get('values', {}))
            existing = {
                item.get('id') if isinstance(item, dict) else int(item)
                for item in (values.get(self.field) or [])
                if (isinstance(item, dict) and item.get('id'))
                or str(item).lstrip('-').isdigit()}
        if choosing:
            domain = [('id', 'in', sorted(existing))]
        else:
            domain = renderer.relation_domain(definition)
            if existing:
                domain = [domain, ('id', 'not in', sorted(existing))]
        with Transaction().set_context(context):
            if filters:
                criteria = self.engine.apply_filters(search, tree_view, filters)
                query = search['search']
                records = Relation.search([domain, criteria], limit=100, order=order)
            elif ':' in query:
                criteria = self.engine._search_domain(search, tree_view)
                query = search['search']
                records = Relation.search([domain, criteria], limit=100, order=order)
            elif query:
                record_ids = [
                    value['id']
                    for value in Relation.autocomplete(query, domain, 100, order=order)
                    if value.get('id')]
                records = Relation.browse(record_ids)
                # Autocomplete may rank matches independently of the search order.
                order = []
            else:
                records = Relation.search(domain, limit=100, order=order)
            selected = []
            if choosing:
                selection = set(stored.get('x2many', {}).get(
                    self.field, {}).get('selected', []))
                if not query and len(records) == 100:
                    missing = existing.intersection(map(int, selection))
                    missing.difference_update(r.id for r in records)
                    if missing:
                        order = []
                        records = list(records) + list(Relation.search([
                                    ('id', 'in', sorted(missing))]))
                selected = [str(r.id) for r in records if str(r.id) in selection]
            read_fields = WidgetRenderer.tree_read_fields(tree_view, Relation)
            rows = Relation.read(
                [record.id for record in records], read_fields) if records else []
        tree_records = {
            str(values['id']): {
                'key': str(values['id']),
                'id': values['id'],
                'values': values,
                'new': False,
                }
            for values in rows}
        search_state = stored.setdefault(
            'relation_search', {}).setdefault(self.field, {
                'column_visibility': {},
                })
        if self.column:
            if self.column.split(':', 1)[0] not in Relation._fields:
                raise ValueError(_('Unknown relation column'))
            self.engine.set_column_visibility(tree_view, self.column, self.visible)
            self.engine.save()
        if self.item:
            if self.item not in tree_records:
                raise ValueError(_('Unknown related record'))
            expanded = search_state.setdefault('expanded', [])
            if self.item in expanded:
                self.engine.collapse_tree_branch(
                    expanded, self.item, tree_records, tree_view.get('field_childs'))
            else:
                expanded.append(self.item)
            self.engine.save()
        OpenRelationNew = Pool().get(
            'cassini.open.relation.new')
        RelationSearch = Pool().get(
            'cassini.relation.search')
        create_allowed = (
            not choosing and endpoint not in {'preferences', 'company'}
            and not (endpoint == 'x2many' and field._type == 'many2many')
            and not readonly
            and relation_access['create']
            and str(attributes.get(
                    'create', '1')).lower()
            not in {'0', 'false', 'no'})
        modal_target = (
            '#relation-modal'
            if endpoint in {'preferences', 'company'} else '#modal')
        selection_target = (
            '#relation-modal'
            if endpoint in {'preferences', 'company'}
            else '#workspace'
            if endpoint == 'wizard'
            else '#screen-' + tab['id'])
        multiple = field._type in {'one2many', 'many2many'}
        search_args = dict(tab=self.tab, record=self.record, field=self.field)
        confirm = _('OK')
        title = _('Search %(model)s')
        if choosing:
            title = (_('%(model)s to delete') if self.operation == 'delete'
                else _('%(model)s to remove'))
            search_args['operation'] = self.operation
            confirm = _('Delete') if self.operation == 'delete' else _('Remove')
        if endpoint == 'company':
            submit_url = Pool().get('cassini.company.values').url(
                tab=self.tab, record=stored['key'], field=self.field,
                company=stored['company'])
        elif endpoint == 'x2many':
            origin = tab['relation_origin']
            submit_url = Pool().get('cassini.update.x2many.field').url(
                tab=self.tab, record=origin['record'], field=origin['field'],
                item=stored['key'], child=self.field, close_search=True,
                remove=choosing)
            selection_target = origin['target']
        elif choosing:
            if tab.get('view_type') != 'tree':
                selection_target = '#' + dom_id(
                    'field', self.tab, self.record, self.field)
            submit_url = Pool().get('cassini.x2many.action').url(
                tab=self.tab, record=self.record, field=self.field,
                action=self.operation, mode='confirm')
        else:
            submit_url = RelationSearch.url(**search_args)
        with div(cls='vs-modal-backdrop') as backdrop:
            with section(
                    role='dialog', aria_modal='true',
                    aria_labelledby='relation-search-title',
                    cls='vs-modal vs-resizable-dialog vs-relation-search-dialog'):
                h2(
                    title % {'model': definition.get('string')
                        or definition['relation']},
                    id='relation-search-title')
                with div(cls='vs-search-toolbar'):
                    picker.search_controls(search, tree_view, {
                            'hx_post': RelationSearch.url(**search_args),
                            'hx_target': modal_target,
                            'hx_swap': 'innerHTML',
                            }, RelationSearch.url(completion=True, **search_args), popup=True)
                    list_layout_picker({'model': definition['relation']},
                        tree_view, 'search')
                with form(
                        cls='vs-relation-selection-form',
                        data_relation_operation=self.operation,
                        hx_post=submit_url,
                        hx_target=selection_target,
                        hx_swap='outerHTML') as selection_form:
                    tree_tab = {
                        'id': tab['id'],
                        'model': definition['relation'],
                        'exclude_fields': renderer.relation_excluded_fields(
                            definition, field),
                        'records': tree_records,
                        'record_order': [str(record.id) for record in records],
                        'order': order,
                        'current_record': None,
                        'selected': selected,
                        'expanded': search_state.setdefault('expanded', []),
                        'column_visibility': search_state.setdefault(
                            'column_visibility', {}),
                        'access': relation_access,
                        'context': tab.get('context', {}),
                        'screen_width': screen_width,
                        'empty_message': _('No matching records'),
                        'relation_search_origin': {
                            'multiple': multiple,
                            'target': modal_target,
                            'url': RelationSearch.url(
                                query=query, **search_args),
                            },
                        }
                    selection_form.add(
                        picker.tree(tree_tab, tree_view))
                    with div(cls='vs-dialog-actions'):
                        button(
                            _('Cancel'), type='button', cls='vs-button',
                            data_close_relation_modal=(
                                'true'
                                if endpoint in {'preferences', 'company'} else None),
                            data_close_modal=(
                                'true'
                                if endpoint not in {'preferences', 'company'} else None))
                        if create_allowed:
                            button(
                                _('Create'), type='button',
                                cls='vs-button',
                                hx_post=OpenRelationNew.url(
                                    tab=self.tab,
                                    record=self.record,
                                    field=self.field),
                                hx_target='#workspace',
                                hx_swap='outerHTML')
                        button(
                            confirm, type='submit',
                            cls='vs-button vs-button-primary',
                            disabled=not selected or None,
                            data_relation_search_confirm='true')
        return backdrop


class OpenRelationNew(CassiniEndpoint):
    'Create a Record for a Cassini Relation'
    __name__ = 'cassini.open.relation.new'
    _url = (
        '/tab/<string:tab>/record/<string:record>/'
        'field/<string:field>/new')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    dialog = fields.Char('Dialog')
    item = fields.Char('Item')
    day = fields.Char('Day')
    minute = fields.Integer('Minute')
    query = fields.Char('Query')

    @handle_endpoint_errors
    def render(self):
        args = self.engine, self.tab, self.record, self.field
        if self.record.startswith('nested~'):
            source = x2many_source(*args, popup=True)
        else:
            source = relation_input_source(*args)
        parent, stored, view, renderer, Parent, field, endpoint = source
        if (endpoint == 'nested' and (
                    parent.get('kind') != 'window'
                    or parent['relation_origin'].get('type') != 'one2many'
                    or field._type != 'one2many')
                or endpoint not in {'record', 'wizard', 'context', 'x2many', 'nested'}
                or endpoint == 'context' and field._type == 'one2many'):
            raise ValueError(
                _('Create the related record from its own window'))
        definition = picker_definition(renderer, self.field)
        attributes = field_attributes(view, self.field)
        relation = definition.get('relation')
        readonly = renderer.states(definition, attributes)[0]
        readonly = readonly or not renderer.editable
        ModelAccess = Pool().get('ir.model.access')
        access = ModelAccess.get_access([relation])[relation]
        if (
                readonly
                or not access['create']
                or str(attributes.get(
                        'create', '1')).lower()
                in {'0', 'false', 'no'}):
            raise ValueError(_('Creating related records is not allowed'))
        if self.dialog:
            checked_relation_dialog(
                self.engine, self.dialog, self.tab, self.record, self.field)
            # Keep the current edits in the parent draft before opening New.
            self.engine.save_relation_draft(self.dialog)
        relation_values = []
        if field._type == 'one2many' or self.item:
            source = parent if endpoint == 'wizard' else stored
            relation_values = decode_value(source['values'].get(self.field)) or []
        view_ids = []
        for reference in attributes.get('view_ids', '').split(','):
            reference = reference.strip()
            if not reference:
                view_ids.append(None)
            elif reference.isdigit():
                view_ids.append(int(reference))
            elif '.' in reference:
                module, fs_id = reference.split('.', 1)
                try:
                    view_ids.append(Pool().get(
                            'ir.model.data').get_id(module, fs_id))
                except KeyError:
                    view_ids.append(None)
            else:
                view_ids.append(None)
        if field._type in {'many2one', 'one2one', 'reference'}:
            # Sao uses the configured tree view for the search window and
            # opens creation with the following form view, when present.
            form_view_ids = view_ids[1:]
            views = [(form_view_ids[0] if form_view_ids else None, 'form')]
        else:
            modes = [
                mode.strip()
                for mode in attributes.get('mode', 'tree,form').split(',')
                if mode.strip()]
            views = [
                (view_ids[index] if index < len(view_ids) else None, mode)
                for index, mode in enumerate(modes)]
            if field._type == 'one2many':
                # The popup always starts on the new form, even when the
                # embedded tree itself supports inline editing.
                views = [v for v in views if v[1] == 'form'] or [(None, 'form')]
        action = {
            'id': None,
            'name': definition.get('string') or relation,
            'type': 'ir.action.act_window',
            'res_model': relation,
            'views': views,
            'domains': [],
            'pyson_domain': '[]',
            'pyson_context': '{}',
            'pyson_order': 'null',
            'pyson_search_value': '[]',
            'limit': 100,
            }
        related = self.engine._open_window(
            action, {
                'model': parent['model'],
                'id': stored.get('id'),
                'ids': [
                    stored.get('id')]
                    if stored.get('id') else [],
                }, renderer.relation_context(definition), reuse=False)
        related['records'] = {}
        related['record_order'] = []
        related['selected'] = []
        related['current_record'] = None
        related['dirty'] = False
        related['relation_modal'] = True
        related['return_tab'] = parent['id']
        parent_id = stored.get('id')
        relation_field = (
            definition.get('relation_field')
            or getattr(field, 'field', None))
        context = decode_value(related.get('context', {}))
        for name, value in renderer.relation_defaults(definition).items():
            context['default_' + name] = value
        if self.day:
            if field._type != 'one2many' or self.item:
                raise ValueError(_('Unknown relation field'))
            modes, state = renderer.x2many_state(stored, self.field, field._type, attributes)
            if state.get('view', modes[0]) != 'calendar':
                raise ValueError(_('Unknown relation field'))
            calendar = renderer.x2many_view(definition, attributes, 'calendar')
            root = parse_architecture(calendar)
            start = root.get('dtstart')
            if root.get('editable') == '0' or not start:
                raise ValueError(_('This relation field is read-only'))
            day = date.fromisoformat(self.day)
            if calendar['fields'][start]['type'] != 'date':
                minute = self.minute or 0
                if not 0 <= minute < 1440:
                    raise ValueError(_('Invalid date or time'))
                day = to_server_datetime(datetime.combine(day, time(*divmod(minute, 60))),
                    self.engine.context(context))
            context['default_' + start] = day
        if self.query:
            context.setdefault('default_rec_name', self.query)
        if parent.get('resource_relation'):
            context['default_resource'] = parent['resource_relation'][
                'reference']
        elif relation_field and parent_id:
            relation_parent_field = Pool().get(relation)._fields.get(
                relation_field)
            if (relation_parent_field
                    and relation_parent_field._type == 'reference'):
                context['default_' + relation_field] = '%s,%s' % (
                    parent['model'], parent_id)
            else:
                context['default_' + relation_field] = parent_id
        related['context'] = encode_value(context)
        related['exclude_fields'] = renderer.relation_excluded_fields(
            definition, field)
        related['relation_origin'] = {
            'parent_eval': renderer.parent_eval(self.field, definition),
            'tab': self.tab,
            'record': self.record,
            'field': self.field,
            'endpoint': endpoint,
            'item': self.item,
            }
        if field._type == 'one2many':
            origin = related['relation_origin']
            origin['pre_validate'] = attributes.get('pre_validate') == '1'
            if not self.item:
                renderer.check_relation_size(definition, len(relation_values) + 1)
                if 'tree' in modes:
                    tree = parse_architecture(renderer.x2many_view(definition, attributes, 'tree'))
                    if tree.get('sequence'):
                        origin['sequence'] = tree.get('sequence')
                        state = source.get('x2many', {}).get(self.field, {})
                        origin['top'] = self.engine.insert_at_top(
                            state.get('order', definition.get('order')), embedded=True)
            origin.pop('item')
            if endpoint in {'record', 'wizard'}:
                origin['create'] = True
                origin['delete'] = (access['delete']
                    and str(attributes.get('delete', '1')).lower()
                    not in {'0', 'false', 'no'})
            related['relation_draft'] = True
            related['relation_parent_field'] = relation_field
            related['relation_navigation'] = True
            related['record_order'] = relation_order(source, self.field, relation_values)
            self.engine.new_record(related['id'], draft_key=self.item)
        elif self.item:
            raise ValueError(_('Unknown related record'))
        else:
            self.engine.new_record(related['id'])
        return workspace_response(
            self.engine,
            extra_fragments=[Fragment(
                    'modal', div(id='modal', cls='vs-modal-host'))])


class X2ManyAction(CassiniEndpoint):
    'Operate a Cassini One2Many or Many2Many Widget'
    __name__ = 'cassini.x2many.action'
    _url = (
        '/tab/<string:tab>/record/<string:record>/'
        'field/<string:field>/x2many/<string:action>')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    visible = fields.Boolean('Visible')
    action = fields.Char('Action')
    button = fields.Char('Button')
    dialog = fields.Char('Dialog')
    item = fields.Char('Item')
    target = fields.Char('Target')
    position = fields.Char('Position')
    value = fields.Char('Value')
    selected = fields.Boolean('Selected')
    selection = fields.Char('Selection')
    current = fields.Char('Current')
    mode = fields.Char('Mode')

    days = fields.Integer('Days')
    minutes = fields.Integer('Minutes')

    def product_dialog(self, child, definition, targets, selections, start=0, total=0):
        """One multi-selection per relation, keeping choices across searches."""
        names = list(targets)
        name = self.item if self.item in targets else names[0]
        index = names.index(name)
        final = index == len(names) - 1
        query = current_request().form.get('product-query', '').strip() if self.mode == 'search' else ''
        offset = max(0, int(self.position or 0)) if self.mode == 'search' else 0
        target = targets[name]
        Relation = Pool().get(target['relation'])
        chosen = selections[name]
        if not total:
            domain = child.relation_domain(target)
            context = child.relation_context(target, search=True)
            with Transaction().set_context(context), check_access():
                if ':' in query:
                    search = {'model': Relation.__name__, 'search': query,
                        'search_context': encode_value(context)}
                    criteria = self.engine._search_domain(search, Relation.fields_view_get(view_type='tree'))
                    domain = [domain, criteria]
                elif query:
                    domain = [domain, ('rec_name', 'ilike', '%' + query + '%')]
                matches = Relation.search(domain, offset=offset, limit=51,
                    order=child.relation_order(target))
                # Keep paging over the whole search. Excluding selections in
                # SQL shifts subsequent offsets and skips unselected rows.
                selected = set(chosen)
                options = [(r.id, r.rec_name) for r in Relation.browse(chosen)]
                options.extend((r.id, r.rec_name) for r in matches[:50]
                    if r.id not in selected)

        def url(mode, item=name, position=0):
            return type(self).url(tab=self.tab, record=self.record, field=self.field,
                action='new', mode=mode, item=item, position=str(position))

        with div(cls='vs-modal-backdrop') as backdrop:
            with form(cls='vs-modal vs-resizable-dialog', role='dialog', aria_modal='true',
                    hx_post=url('confirm', position=start) if final or total else
                    url('choose', names[index + 1]),
                    hx_target=('#' + dom_id('field', self.tab, self.record, self.field)
                        if final or total else 'closest .vs-modal-backdrop'),
                    hx_swap='outerHTML'):
                h2(definition['string'])
                for field_name, ids in selections.items():
                    if total or field_name != name:
                        for id_ in ids:
                            input_(type='hidden', name='product-' + field_name, value=id_)
                if total:
                    p(f'{start} / {total}')
                else:
                    p(f"{target['string']} ({index + 1} / {len(names)})")
                    input_(type='search', cls='vs-input', name='product-query',
                        value=query, aria_label=_('Search'), placeholder=_('Search'))
                    for title, page, disabled in [
                            (_('Search'), 0, False),
                            (_('Previous'), offset - 50, not offset),
                            (_('Next'), offset + 50, len(matches) <= 50)]:
                        button(title, type='button', cls='vs-button', disabled=disabled or None,
                            hx_post=url('search', position=page), hx_include='closest form',
                            hx_target='closest .vs-modal-backdrop', hx_swap='outerHTML')
                    with select(name='product-' + name, multiple=True,
                            aria_label=target['string'], size=10, cls='vs-input'):
                        for id_, title in options:
                            option(title, value=id_, selected=id_ in chosen or None)
                with div(cls='vs-dialog-actions'):
                    button(_('Cancel'), type='button', cls='vs-button', data_close_modal='true')
                    button(_('OK'), type='submit', cls='vs-button vs-button-primary')
        return backdrop

    @handle_endpoint_errors
    def render(self):
        (
            tab, stored, view, renderer, _Parent, field, endpoint,
            ) = x2many_source(
                self.engine, self.tab, self.record, self.field)
        attributes = field_attributes(view, self.field)
        definition = view.get('fields', {}).get(self.field, {})
        readonly = renderer.states(definition, attributes)[0]
        readonly = readonly or not renderer.editable
        ModelAccess = Pool().get('ir.model.access')
        relation_access = ModelAccess.get_access(
            [definition.get('relation')])[definition.get('relation')]
        if self.action in {
                'delete', 'remove', 'undelete', 'add', 'new',
                'move'}:
            if readonly:
                raise ValueError(_('This relation field is read-only'))
            if (
                    self.action in {'delete', 'remove', 'undelete'}
                    and str(attributes.get(
                            'delete', '1')).lower()
                    in {'0', 'false', 'no'}):
                raise ValueError(_('Removing related records is not allowed'))
            if self.action == 'delete' and field._type == 'one2many':
                if not relation_access['delete']:
                    raise ValueError(
                        _('Deleting related records is not allowed'))
            if self.action == 'add' and not relation_access['read']:
                raise ValueError(_('This relation is not readable'))
            if self.action == 'move' and not relation_access['write']:
                raise ValueError(
                    _('Reordering related records is not allowed'))
            if (
                    self.action == 'new'
                    and (
                        not relation_access['create']
                        or str(attributes.get(
                                'create', '1')).lower()
                        in {'0', 'false', 'no'})):
                raise ValueError(
                    _('Creating related records is not allowed'))
        child = self.engine.interface.active_tab
        origin = (child or {}).get('relation_origin', {})
        deleting_from_dialog = self.action == 'delete' and self.dialog and self.item
        picker = (not deleting_from_dialog and child and child.get('relation_draft')
            and current_request().headers.get('HX-Target') == 'screen-' + child['id']
            and origin.get('tab') == self.tab and origin.get('record') == self.record
            and origin.get('field') == self.field)
        if deleting_from_dialog:
            child = checked_relation_dialog(
                self.engine, self.dialog, self.tab, self.record, self.field)
            if self.item != child['current_record']:
                raise ValueError(_('Unknown related record'))
            # Undelete should also restore edits made in this dialog.
            self.engine.save_record(self.dialog, child['current_record'])
        values = decode_value(stored.get('values', {}))
        relation_values = list(values.get(self.field) or [])
        modes, state = renderer.x2many_state(
            stored, self.field, field._type, attributes)
        deleted = state.setdefault('deleted', [])

        active = [
            (WidgetRenderer.x2many_item_key(value, index), value)
            for index, value in enumerate(relation_values)]
        removed = [
            (
                WidgetRenderer.x2many_item_key(
                    value, len(relation_values) + index),
                value)
            for index, value in enumerate(deleted)]
        all_items = active + removed
        keys = [key for key, value in all_items]
        tree_view = None
        if (self.action in {'select', 'toggle'} and state.get('view') == 'tree'
                and not picker and relation_access['read']):
            tree_view = renderer.x2many_view(definition, attributes, 'tree')
            renderer.restore_relation_tree(definition, tree_view, state)
            tree_records = {}
            if tree_view.get('field_childs'):
                tree_view, rows = renderer.x2many_rows(
                    definition, attributes, relation_values, state, 'tree')
                tree_records = {row['key']: row for row in rows}
                keys = list(tree_records)
        if state.get('sorted_ids'):
            positions = {str(id_): index
                for index, id_ in enumerate(state['sorted_ids'])}
            keys.sort(key=lambda key: positions.get(key, len(positions)))
        current = state.get('current')
        if current not in keys:
            current = keys[0] if keys else None
        previous_current = current
        stored_selection = state.get('selected')
        selected = (
            [key for key in stored_selection if key in keys]
            if stored_selection is not None else
            [current] if current else [])
        state['selected'] = selected

        changed = {self.field}
        update_value = False
        continuation = None
        if self.selection is not None and self.action in {
                'select', 'delete', 'remove', 'undelete', 'button'}:
            try:
                selected = json.loads(self.selection)
            except (TypeError, ValueError):
                raise ValueError(_('Unknown related record'))
            if (not isinstance(selected, list)
                    or any(str(key) not in keys for key in selected)):
                raise ValueError(_('Unknown related record'))
            selected = list(dict.fromkeys(str(key) for key in selected))
        if self.action == 'select':
            if self.mode == 'all':
                selected = keys if self.selected else []
                current = selected[0] if selected else None
            elif self.item not in keys:
                raise ValueError(_('Unknown related record'))
            elif self.selection is not None:
                current = (
                    self.current if self.current in keys else
                    selected[0] if selected else None)
            elif self.mode == 'toggle':
                if self.selected and self.item not in selected:
                    selected.append(self.item)
                    current = self.item
                elif not self.selected and self.item in selected:
                    selected.remove(self.item)
                    current = selected[0] if selected else None
            else:
                current = self.item
                selected = [self.item]
        if (previous_current and not readonly and attributes.get('pre_validate') == '1'
                and (self.action in {'new', 'switch', 'previous', 'next'}
                    or (self.action == 'select' and current != previous_current))):
            draft = dict(active).get(previous_current)
            if isinstance(draft, dict):
                self.engine.pre_validate_child(tab, stored, field,
                    draft.get('id'), draft.get('values', draft),
                    renderer.relation_context(definition))
        if self.action == 'select':
            state['selected'] = selected
        elif self.action == 'graph':
            if not relation_access['read'] or state['view'] != 'graph':
                raise ValueError(_('Unknown relation field'))
            selected_keys = json.loads(self.selection or '[]')
            if not isinstance(selected_keys, list) or not set(selected_keys) <= set(dict(active)):
                raise ValueError(_('Unknown related record'))
            ids = [int(k) for k in selected_keys if k.isdigit()]
            if not ids:
                return Response('', status=204)
            model = definition['relation']
            actions = Pool().get('ir.action.keyword').get_keyword('graph_open', (model, ids[0]))
            if not actions:
                return Response('', status=204)
            result = self.engine.open_action(actions[0],
                {'model': model, 'id': ids[0], 'ids': ids}, renderer.relation_context(definition))
            return result if isinstance(result, Response) else workspace_response(self.engine)
        elif self.action in {'period', 'event'}:
            if state['view'] != 'calendar' or not relation_access['read']:
                raise ValueError(_('Unknown relation field'))
            calendar = renderer.x2many_view(definition, attributes, 'calendar')
            if self.action == 'period':
                if self.mode in {'month', 'week', 'day'}:
                    state['calendar_mode'] = self.mode
                else:
                    calendar_navigate(state, parse_architecture(calendar), self.mode)
            else:
                if readonly or self.item not in dict(active):
                    raise ValueError(_('This relation field is read-only'))
                _calendar_view, rows = renderer.x2many_rows(definition, attributes,
                    relation_values, state, 'calendar', item_key=self.item)
                row = next(r for r in rows if r['key'] == self.item)
                if not relation_access['write' if row['id'] else 'create']:
                    raise ValueError(_('This relation field is read-only'))
                child = renderer.x2many_form_renderer(
                    self.field, definition, calendar, row, readonly, relation_access)
                changes = self.engine.calendar_changes(child.tab, row, calendar,
                    self.mode, self.days or 0, self.minutes or 0)
                data = self.engine._record_values(child.Model, row['values'])
                data[field.field] = self.engine.relation_parent(tab, stored)
                with Transaction().set_context(renderer.relation_context(definition)):
                    line = child.Model(row['id'], **data)
                    before = encode_value(self.engine._on_change_values(line))
                    for name, value in changes.items():
                        setattr(line, name, value)
                        line.on_change({name})
                        self.engine.apply_on_change_with(line, calendar, {name})
                    updates = self.engine._record_changes(line, before)
                    updates.pop(field.field, None)
                index = [key for key, value in active].index(self.item)
                item = relation_values[index]
                if not isinstance(item, dict):
                    item = relation_values[index] = {'id': item}
                draft = item.setdefault('values', {}) if row['id'] else item
                draft.update(updates)
                current = self.item
                update_value = True
        elif self.action == 'button':
            view_type = state.get('view', modes[0])
            if (not relation_access['read']
                    or decode_value(tab.get('context', {})).get('_datetime')
                    or renderer.relation_context(definition).get('_datetime')
                    or view_type not in modes
                    or (view_type == 'form' and self.item != current)):
                raise ValueError(_('This relation field is read-only'))
            Relation = Pool().get(definition['relation'])
            multiple = self.selection is not None
            if multiple and (not selected or view_type != 'tree' or picker
                    or field._type != 'one2many'):
                raise ValueError(_('Unknown related record'))
            button_keys = selected if multiple else [self.item]
            with check_access():
                relation_view, rows = renderer.x2many_rows(
                    definition, attributes, relation_values, state, view_type,
                    item_keys=set(button_keys))
                by_key = {r['key']: r for r in rows if not r['deleted']}
                if any(key not in by_key for key in button_keys):
                    raise ValueError(_('Unknown related record'))
                button_rows = [by_key[key] for key in button_keys]
                root = parse_architecture(relation_view)
                if self.button not in Relation._buttons:
                    raise ValueError(_('Unknown button %s') % self.button)
                instance = is_instance_method(Relation, self.button)
                if readonly and (instance or picker
                        or not renderer.can_run_tree_action(view_type)):
                    raise ValueError(_('This relation field is read-only'))
                nodes = [node for node in root.iter('button')
                    if node.get('name') == self.button
                    and (node.get('type') == 'instance') == instance
                    and (node.get('multiple', '0') == '1') == multiple]
                if not nodes or (multiple and instance):
                    raise ValueError(_('Unknown button %s') % self.button)
                child_tab = dict(tab, model=definition['relation'], relation_origin={
                        'parent_eval': renderer.parent_eval(self.field, definition),
                        })
                for row in button_rows:
                    child = WidgetRenderer(child_tab, row, relation_view,
                        endpoint='x2many', root=root)
                    for node in nodes:
                        locked, _required, hidden = child.states({}, node.attrib)
                        if not locked and not hidden:
                            break
                    else:
                        raise ValueError(_('Unknown button %s') % self.button)
                with Transaction().set_context(renderer.relation_context(definition)):
                    if instance:
                        row, = button_rows
                        if not relation_access['write' if row['id'] else 'create']:
                            raise ValueError(_('This relation field is read-only'))
                        parent = ((field.field, self.engine.relation_parent(tab, stored))
                            if field._type == 'one2many' else None)
                        changes = self.engine.instance_changes(Relation, row, self.button, parent)
                        index = [key for key, value in active].index(self.item)
                        item = relation_values[index]
                        if not isinstance(item, dict):
                            item = relation_values[index] = {'id': item}
                        draft = item.setdefault('values', {}) if row['id'] else item
                        draft.update(changes)
                        update_value = True
                        result = None
                    else:
                        if any(not r['id'] or r.get('dirty') for r in button_rows):
                            raise ValueError(_('Select a saved record first'))
                        # A class button writes immediately, even when other
                        # lines still belong to an unfinished parent draft.
                        ids = [r['id'] for r in button_rows]
                        targets = Relation.browse(ids)
                        versions = {r['id']: r for r in stored.get(
                                'baseline', {}).get(self.field + '.', [])}
                        for target in targets:
                            version = versions.get(target.id)
                            if version and version.get('_timestamp') is not None:
                                Transaction().timestamp[str(target)] = version['_timestamp']
                        result = getattr(Relation, self.button)(targets)
                        refresh = versions.keys() & set(ids)
                        if refresh:
                            for fresh in Relation.search_read([('id', 'in', list(refresh))],
                                    fields_names=['_timestamp']):
                                versions[fresh['id']].update(fresh)
                        if root.get('on_write'):
                            group = dict(model=Relation.__name__, on_write=[root.get('on_write')],
                                context=encode_value(renderer.relation_context(definition)))
                            self.engine._refresh_written(group,
                                self.engine._on_write_ids(group, ids))
            # A row action can change other fields on the parent, such as
            # statement lines created from a suggestion. Keep unsaved drafts.
            if readonly and self.engine.refresh_visible(tab) and not result:
                return workspace_response(self.engine, {
                    'HX-Retarget': '#workspace'})
            current = button_keys[0]
            if result:
                state.update(current=current, selected=button_keys)
                if isinstance(result, str):
                    self.engine.client_action(tab, result)
                else:
                    self.engine.follow_action(result, {
                        'model': definition['relation'],
                        'ids': ids, 'id': ids[0],
                        }, renderer.relation_context(definition))
                self.engine.save()
                return workspace_response(self.engine, {
                    'HX-Retarget': '#workspace',
                    'HX-Push-Url': active_workspace_url(self.engine)})
        elif self.action == 'sort':
            if not relation_access['read']:
                raise ValueError(_('This relation is not readable'))
            Relation = Pool().get(definition['relation'])
            relation_view = renderer.x2many_view(
                definition, attributes, 'tree' if picker else state.get('view', modes[0]))
            state.setdefault('order', definition.get('order'))
            order = self.engine.update_tree_order(
                Relation, relation_view, state, self.item)
            # Sort the display only. Keep drafts and pending removals in
            # the parent's original values and query Tryton just on click.
            ids = [int(key) for key in keys if key.isdigit()]
            # Tryton already returned the relation in its default order.
            # Resetting must also restore the order of pending deletions.
            if order and ids and state['order'] != state['default_order']:
                context = renderer.relation_context(definition)
                with Transaction().set_context(context), check_access(), inactive_records():
                    state['sorted_ids'] = [row.id for row in Relation.search(
                        [('id', 'in', ids)], order=order)]
            else:
                state.pop('sorted_ids', None)
        elif self.action == 'rows':
            relation_view = renderer.x2many_view(definition, attributes, 'tree')
            Pool().get('cassini.expanded.tree').toggle(relation_view)
        elif self.action == 'column':
            Relation = Pool().get(definition['relation'])
            if self.item.split(':', 1)[0] not in Relation._fields:
                raise ValueError(_('Unknown relation column'))
            relation_view = renderer.x2many_view(definition, attributes, 'tree')
            self.engine.set_column_visibility(relation_view, self.item, self.visible)
        elif self.action == 'toggle':
            if not tree_view or self.item not in keys:
                raise ValueError(_('Unknown related record'))
            expanded = state.setdefault('expanded', [])
            if self.item in expanded:
                self.engine.collapse_tree_branch(
                    expanded, self.item, tree_records, tree_view.get('field_childs'))
            else:
                expanded.append(self.item)
        elif self.action in {'previous', 'next'}:
            if current:
                index = keys.index(current)
                index += -1 if self.action == 'previous' else 1
                index = max(0, min(index, len(keys) - 1))
                current = keys[index]
        elif self.action == 'switch':
            if len(modes) > 1:
                current_view = state.get('view', modes[0])
                state['view'] = modes[
                    (modes.index(current_view) + 1) % len(modes)]
        elif self.action in {'delete', 'remove'}:
            linked = {key for key, _value in active if key.isdigit()}
            selected_keys = set(selected).intersection(k for k, _ in active)
            if deleting_from_dialog:
                if self.item not in {key for key, _ in active}:
                    raise ValueError(_('Unknown related record'))
                selected_keys = {self.item}
            elif self.mode == 'confirm':
                selected_keys = set(current_request().form.getlist('value'))
                if not selected_keys or not selected_keys <= linked:
                    raise ValueError(_('Unknown related record'))
            else:
                many = field._type == 'many2many'
                if (self.action == 'remove' and relation_access['read'] and linked
                        and (many or len(linked) == len(active)
                            or (selected_keys and selected_keys <= linked))
                        and (not selected_keys
                            or len(selected_keys) >= (20 if many else 2))):
                    state['selected'] = selected
                    self.engine.save()
                    search = Pool().get('cassini.relation.search')(
                        render=False, tab=self.tab, record=self.record,
                        field=self.field, operation=self.action)
                    dialog = search.render()
                    if isinstance(dialog, Response):
                        return dialog
                    return html_response(dialog, {
                            'HX-Retarget': ('#relation-modal'
                                if endpoint == 'preferences' else '#modal'),
                            'HX-Reswap': 'innerHTML',
                            })
            matches = [
                (index, key, value)
                for index, (key, value) in enumerate(active)
                if key in selected_keys]
            if matches:
                first_index = matches[0][0]
                for index, _key, _value in reversed(matches):
                    relation_values.pop(index)
                for _index, _key, value in matches:
                    if (self.action == 'remove' and isinstance(value, dict)
                            and not value.get('id')):
                        continue
                    deleted.append(value)
                    if field._type == 'one2many':
                        detached = state.setdefault('detached', [])
                        if self.action == 'remove' and _key not in detached:
                            detached.append(_key)
                        elif self.action == 'delete' and _key in detached:
                            detached.remove(_key)
                remaining_keys = [
                    WidgetRenderer.x2many_item_key(value, index)
                    for index, value in enumerate(relation_values)]
                current = (
                    remaining_keys[min(first_index, len(remaining_keys) - 1)]
                    if remaining_keys else None)
                update_value = True
        elif self.action == 'undelete':
            if field._type == 'one2many':
                restore = set(selected)
                matches = [(index, value) for index, (key, value) in enumerate(removed)
                    if key in restore]
                if not matches:
                    return Response('', status=204)
            else:
                matches = [(index, value) for index, (key, value) in enumerate(removed)
                    if key == current]
                if not matches and removed:
                    matches = [(len(removed) - 1, removed[-1][1])]
            if matches:
                for index, _value in reversed(matches):
                    deleted.pop(index)
                relation_values.extend(value for _index, value in matches)
                current = WidgetRenderer.x2many_item_key(
                    matches[0][1], len(relation_values) - len(matches))
                update_value = True
        elif self.action == 'add':
            if not self.value or not str(self.value).lstrip('-').isdigit():
                raise ValueError(_('Choose a related record to add'))
            record_id = int(self.value)
            existing_ids = {
                item.get('id') if isinstance(item, dict) else int(item)
                for item in relation_values
                if (isinstance(item, dict) and item.get('id'))
                or str(item).lstrip('-').isdigit()
                }
            if record_id not in existing_ids:
                deleted[:] = [
                    item for item in deleted
                    if not (
                        (item.get('id') if isinstance(item, dict) else item)
                        == record_id)]
                relation_values.append(record_id)
                update_value = True
            current = str(record_id)
        elif self.action == 'new':
            top = self.engine.insert_at_top(
                state.get('order', definition.get('order')), embedded=True)
            relation_view = renderer.x2many_view(
                definition, attributes, state.get('view', modes[0]))
            defaults = self.engine.new_relation_values(
                tab, stored, renderer, definition, field, relation_view)
            if attributes.get('product'):
                relation_tab = dict(tab, model=definition['relation'],
                    domain=encode_value(renderer.relation_domain(definition, include_add_remove=False)),
                    context=encode_value(renderer.relation_context(definition)),
                    relation_origin={'parent_eval': renderer.parent_eval(self.field, definition)})
                child = WidgetRenderer(relation_tab, {'key': 'new', 'new': True,
                        'values': defaults}, relation_view)
                targets, selections = {}, {}
                count = 1
                for name in reversed(attributes['product'].split(',')):
                    name = name.strip()
                    target = relation_view['fields'].get(name, {})
                    if (target.get('type') not in child.relation_widgets
                            or child.states(target, field_attributes(relation_view, name))[0]
                            or not child.model_access(target['relation'])['read']):
                        raise ValueError(_('Unknown relation field'))
                    targets[name] = target
                    ids = list(dict.fromkeys(int(i) for i in
                        current_request().form.getlist('product-' + name)))
                    if ids:
                        Target = Pool().get(target['relation'])
                        with Transaction().set_context(
                                child.relation_context(target, search=True)), check_access():
                            valid = Target.search([child.relation_domain(target),
                                    ('id', 'in', ids)], order=[])
                        if {r.id for r in valid} != set(ids):
                            raise ValueError(_('Invalid value for %s') % target['string'])
                        count *= len(ids)
                    selections[name] = ids
                if self.mode != 'confirm':
                    return html_response(self.product_dialog(child, definition, targets, selections))
                choices = {name: ids for name, ids in selections.items() if ids}
                if not choices:
                    return html_response(div(), headers={'HX-Retarget': '#modal',
                            'HX-Reswap': 'innerHTML'})
                offset = int(self.position or 0)
                if offset < 0 or offset >= count or offset > len(relation_values):
                    raise ValueError(_('Invalid value for %s') % definition['string'])
                renderer.check_relation_size(definition, len(relation_values) + count - offset)
                # Bound each request. Large products continue in the same dialog.
                stop = min(offset + RECORD_COUNT_LIMIT, count)
                if stop < count:
                    continuation = self.product_dialog(child, definition, targets,
                        selections, start=stop, total=count)
                rows = []
                for combination in islice(product(*choices.values()), offset, stop):
                    current = 'new-' + uuid.uuid4().hex
                    row = self.engine.new_relation_values(tab, stored, renderer,
                        definition, field, relation_view, dict(zip(choices, combination)))
                    rows.append(dict(row, __key__=current))
                if top:
                    relation_values[offset:offset] = rows
                else:
                    relation_values.extend(rows)
            else:
                current = 'new-%s' % uuid.uuid4().hex
                defaults['__key__'] = current
                if top:
                    relation_values.insert(0, defaults)
                else:
                    relation_values.append(defaults)
            update_value = True
        elif self.action == 'move':
            active_keys = [key for key, _value in active]
            if self.item not in active_keys or self.target not in active_keys:
                raise ValueError(_('Unknown related record'))
            if self.position not in {'before', 'after'}:
                raise ValueError(_('Unknown tree drop position'))
            source_index = active_keys.index(self.item)
            target_index = active_keys.index(self.target)
            item = relation_values.pop(source_index)
            if source_index < target_index:
                target_index -= 1
            if self.position == 'after':
                target_index += 1
            relation_values.insert(target_index, item)
            update_value = True
            current = self.item
        else:
            raise ValueError(_('Unknown x2many action'))

        if update_value and self.action in {'new', 'add', 'move'}:
            sequence = None
            if 'tree' in modes and field._type == 'one2many':
                tree = renderer.x2many_view(definition, attributes, 'tree')
                sequence = parse_architecture(tree).get('sequence')
            Relation = Pool().get(definition['relation'])
            if self.action == 'move' and sequence not in Relation._fields:
                raise ValueError(_('This tree can not be reordered'))
            if sequence in Relation._fields:
                with Transaction().set_context(renderer.relation_context(definition)):
                    top = self.engine.insert_at_top(
                        state.get('order', definition.get('order')), embedded=True)
                    self.engine.set_relation_sequence(Relation, relation_values, sequence, top)
                state.pop('sorted_ids', None)
        state['current'] = current
        if tree_view and state.get('tree_state'):
            self.engine.save_tree_state(dict(state, view=tree_view,
                    model=definition['relation'], records=tree_records))
        if update_value and self.action in {'add', 'new', 'undelete'}:
            renderer.check_relation_size(definition, len(relation_values))
        if self.action not in {'select', 'column', 'toggle', 'sort', 'rows'}:
            state['selected'] = [current] if current else []
        if update_value:
            (
                tab, stored, view, renderer,
                _Parent, _field, endpoint,
                ) = update_relation_source(
                    self.engine, self.tab, self.record,
                    self.field, view, endpoint, relation_values, changed=changed)
            if endpoint == 'context':
                screen = self.engine.interface.get_tab(self.tab)
                if self.mode == 'confirm':
                    return screen_and_close_modal_response(self.engine, screen)
                return screen_response(self.engine, screen, all_out_of_band=True)
            store_relation_values(
                self.engine, endpoint, tab, stored,
                self.field, relation_values)
            if picker:
                return relation_tree_response(self.engine, child)
            if deleting_from_dialog:
                order = child['record_order']
                index = order.index(self.item)
                order.remove(self.item)
                if not order:
                    return relation_tree_response(self.engine, child)
                key = order[min(index, len(order) - 1)]
                self.engine.show_form_record(child, key)
                return screen_response(self.engine, child)
            self.engine.save()
            if endpoint == 'record' and tab.get('view_type') == 'tree':
                return screen_and_close_modal_response(self.engine, tab)
        else:
            self.engine.save()
            if self.action == 'select' and self.mode == 'row':
                # Replace only the action bar, not the table or its editor.
                if (tree_view and field._type == 'one2many'
                        and 'multiple=' in tree_view['arch']):
                    screen = ViewRenderer(None)
                    root = parse_architecture(tree_view)
                    relation_tab = dict(id=tab['id'], model=definition['relation'],
                        context=encode_value(renderer.relation_context(definition)),
                        selected=selected, access=relation_access)
                    _all_columns, _columns, buttons = screen.tree_columns(
                        relation_tab, root)
                    if buttons:
                        target = '#' + renderer.field_id(self.field, attributes)
                        origin = {'record': self.record, 'field': self.field,
                            'target': target, 'editable': not readonly,
                            'class_buttons': renderer.can_run_tree_action('tree'),
                            'parent_eval': renderer.parent_eval(self.field, definition)}
                        _view, rows = renderer.x2many_rows(definition, attributes,
                            relation_values, state, 'tree', item_keys=set(selected))
                        relation_tab.update(relation_origin=origin,
                            records={r['key']: r for r in rows})
                        actions = screen.tree_multiple_actions(relation_tab,
                            tree_view, buttons, root, origin=origin)
                        return html_response(actions, {
                                'HX-Retarget': target + '-multiple-actions',
                                'HX-Reswap': 'outerHTML'})
                # The client already selected the row. Returning the panel
                # would let hx-preserve detach the active editor on swap=none.
                return Response('', status=204)
            if picker:
                return relation_tree_response(self.engine, child)
            if endpoint == 'nested':
                return html_response(renderer.render(self.field, attributes))

        (
            tab, stored, view, renderer,
            _Parent, _field, endpoint,
            ) = x2many_source(
                self.engine, self.tab, self.record, self.field)
        visible_changed = [
            name for name in changed
            if name in view.get('fields', {})]
        if self.field in visible_changed:
            visible_changed.remove(self.field)
        visible_changed.insert(0, self.field)
        focus_state = None
        if self.action == 'new':
            focus_state = stored.setdefault(
                'x2many', {}).setdefault(self.field, {})
            focus_state['_focus_record'] = current
        try:
            fragments = form_field_fragments(renderer, visible_changed)
        finally:
            if focus_state is not None:
                focus_state.pop('_focus_record', None)
        if self.mode == 'confirm' and self.action in {'delete', 'remove', 'new'}:
            modal = 'relation-modal' if endpoint == 'preferences' else 'modal'
            host = div(id=modal, cls=(
                    'vs-nested-modal-host' if endpoint == 'preferences' else 'vs-modal-host'))
            if continuation:
                host.add(continuation)
            fragments.append(Fragment(modal, host))
        # Navigation inside a relation leaves the parent record unchanged.
        if endpoint == 'record' and update_value:
            fragments.extend(toolbar_state_fragments(
                    self.engine.interface, tab))
            if self.engine.initial_tab_strip != self.engine.tab_strip_state():
                fragments.append(Fragment(
                        'workspace-tabs',
                        WorkspaceRenderer(self.engine.interface).tabs()))
        return FragmentResponse.response(
            fragments, stream=len(fragments) > 2)


class UpdateX2ManyField(CassiniEndpoint):
    'Update a Field in an Embedded Cassini X2Many View'
    __name__ = 'cassini.update.x2many.field'
    _url = (
        '/tab/<string:tab>/record/<string:record>/'
        'field/<string:field>/x2many/<string:item>/field/<string:child>')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    item = fields.Char('Item')
    child = fields.Char('Child Field')
    close_search = fields.Boolean('Close Search')
    remove = fields.Boolean('Remove')
    value = fields.Char('Value')

    @handle_endpoint_errors
    def render(self):
        return self.apply_value()

    def apply_value(self, *, refresh=True):
        (
            tab, stored, view, renderer, _Parent, parent_field, endpoint,
            ) = relation_source(
                self.engine, self.tab, self.record, self.field)
        definition = view.get('fields', {}).get(self.field, {})
        attributes = field_attributes(view, self.field)
        parent_readonly = (
            not renderer.editable
            or renderer.states(definition, attributes)[0])
        if parent_readonly:
            raise ValueError(_('This relation field is read-only'))

        ModelAccess = Pool().get('ir.model.access')
        relation = definition.get('relation')
        relation_access = ModelAccess.get_access([relation])[relation]
        values = decode_value(stored.get('values', {}))
        relation_values = list(values.get(self.field) or [])
        modes, state = renderer.x2many_state(
            stored, self.field, parent_field._type, attributes)
        view_type = state.get('view', modes[0])
        relation_view, rows = renderer.x2many_rows(
            definition, attributes, relation_values, state, view_type,
            item_key=self.item)
        row = next((row for row in rows if row['key'] == self.item), None)
        if not row or row.get('deleted'):
            raise ValueError(_('Unknown related record'))
        if not (
                relation_access['write']
                if row.get('id') else relation_access['create']):
            raise ValueError(_('This relation field is read-only'))

        Relation = Pool().get(relation)
        relation_definition = relation_view.get(
            'fields', {}).get(self.child)
        child_field = Relation._fields.get(self.child)
        if not relation_definition or not child_field:
            raise ValueError(_('Unknown relation field'))
        relation_record = {
            'key': row['key'],
            'dom_key': '%s-%s-%s' % (
                self.record, self.field, row['key']),
            'id': row.get('id'),
            'values': row['values'],
            'new': row.get('id') is None,
            }
        relation_tab = dict(tab)
        relation_tab.update({
                'model': relation,
                'domain_tabs': [],
                'column_visibility': state.get('column_visibility', {}),
                'exclude_fields': renderer.relation_excluded_fields(definition, parent_field),
                'domain': encode_value(renderer.relation_domain(definition, include_add_remove=False)),
                'context': encode_value(renderer.relation_context(definition)),
                'relation_origin': {
                    'parent_eval': renderer.parent_eval(self.field, definition),
                    'record': self.record,
                    'field': self.field,
                    'target': '#' + dom_id(
                        'field', self.tab, self.record, self.field),
                    'editable': True,
                    },
                })
        relation_root = parse_architecture(relation_view)
        child_renderer = WidgetRenderer(
            relation_tab, relation_record, relation_view,
            editable=True, endpoint='x2many', root=relation_root)
        request = current_request()
        part = request.form.get('temporal_part') if request else None
        child_attributes = field_attributes(
            relation_view, self.child, root=relation_root, temporal_part=part,
            editor=child_renderer)
        if child_renderer.states(
                relation_definition, child_attributes)[0]:
            raise ValueError(_('This relation field is read-only'))

        child_definition = dict(relation_definition)
        child_definition.update(child_attributes)
        uploaded = request.files.get('value') if request else None
        clearing_binary = (
            child_field._type == 'binary' and self.value == '')
        raw_values = request.form.getlist('value') if request else []
        raw_value = (
            uploaded.read()
            if uploaded and child_field._type == 'binary' else
            raw_values
            if relation_definition.get('type') in {
                'many2many', 'one2many', 'multiselection'}
            else self.value)
        if child_field._type == 'reference' and self.close_search:
            target = picker_definition(child_renderer, self.child)['relation']
            raw_value = '%s,%s' % (target, int(raw_value))
        parsed = self.engine.parse_value(
            child_field, raw_value, child_definition, tab=tab,
            values=row['values'], renderer=child_renderer)
        if child_field._type == 'many2many':
            if not self.close_search or not ModelAccess.check_relation(
                    relation, self.child):
                raise ValueError(_('This relation is not readable'))
            current = list(row['values'].get(self.child) or [])
            if self.remove:
                if str(child_attributes.get('delete', '1')).lower() in {
                        '0', 'false', 'no'}:
                    raise ValueError(_('Removing related records is not allowed'))
                parsed = [i for i in current if i not in parsed]
            else:
                Target = child_field.get_target()
                allowed = Target.search([
                        ('id', 'in', parsed),
                        child_renderer.relation_domain(relation_definition),
                        ])
                if {r.id for r in allowed} != set(parsed):
                    raise ValueError(_('Choose a related record'))
                parsed = list(dict.fromkeys(current + parsed))
                size = child_renderer.evaluate(child_definition.get('size'))
                if isinstance(size, int) and size >= 0 and len(parsed) > size:
                    raise ValueError(_('Choose a related record'))
        record_values = self.engine._record_values(
            Relation, row['values'])
        # Inline drafts omit the inverse, but on_change needs the live parent.
        if parent_field._type == 'one2many' and parent_field.field:
            record_values[parent_field.field] = self.engine.relation_parent(
                tab, stored)
        relation_instance = Relation(row.get('id'), **record_values)
        before = encode_value(self.engine._on_change_values(relation_instance))
        setattr(relation_instance, self.child, parsed)
        filename_field = (
            child_attributes.get('filename')
            or relation_definition.get('filename')
            or getattr(child_field, 'filename', None))
        if (
                filename_field in Relation._fields
                and (uploaded or clearing_binary)):
            setattr(
                relation_instance, filename_field,
                binary_filename(relation_definition, uploaded.filename)
                if uploaded else None)
        relation_instance.on_change({self.child})
        self.engine.apply_on_change_with(relation_instance, relation_view, {self.child})
        child_changes = self.engine._record_changes(
            relation_instance, before)
        child_changes[self.child] = getattr(relation_instance, self.child)
        if child_field._type in {'many2one', 'one2one'} and child_changes[self.child]:
            child_changes[self.child] = child_changes[self.child].id
        if child_field._type == 'reference' and child_changes[self.child]:
            child_changes[self.child] = str(child_changes[self.child])
        if child_field._type == 'many2many':
            child_changes[self.child] = tuple(r.id for r in child_changes[self.child])
        if filename_field in Relation._fields and (uploaded or clearing_binary):
            child_changes[filename_field] = (
                binary_filename(relation_definition, uploaded.filename)
                if uploaded else None)

        for index, relation_value in enumerate(relation_values):
            if WidgetRenderer.x2many_item_key(
                    relation_value, index) != self.item:
                continue
            if row.get('id'):
                draft = (
                    decode_value(relation_value.get('values', {}))
                    if isinstance(relation_value, dict) else {})
                baseline = row.get('baseline', row['values'])
                for name, value in child_changes.items():
                    if name in baseline and baseline[name] == value:
                        draft.pop(name, None)
                    else:
                        draft[name] = value
                # Keep the original links for removals at parent save, even
                # when a later edit changes another column of this row.
                original = (relation_value.get('baseline', {}).copy()
                    if isinstance(relation_value, dict) else {})
                for name in child_changes:
                    if (name in draft and name in baseline
                            and Relation._fields[name]._type == 'many2many'):
                        original.setdefault(name, baseline[name])
                if draft:
                    replacement = {'id': row['id'], 'values': draft}
                    if original:
                        replacement['baseline'] = original
                    relation_values[index] = replacement
                else:
                    relation_values[index] = row['id']
            else:
                draft = decode_value(
                    relation_value.get('values', relation_value))
                draft.update(child_changes)
                draft['__key__'] = self.item
                relation_values[index] = draft
            break
        else:
            raise ValueError(_('Unknown related record'))

        parent_changes = set()
        (
            tab, stored, view, renderer,
            _Parent, _field, endpoint,
            ) = update_relation_source(
                self.engine, self.tab, self.record,
                self.field, view, endpoint, relation_values, changed=parent_changes)
        if endpoint == 'context':
            return screen_response(self.engine,
                self.engine.interface.get_tab(self.tab), all_out_of_band=True)
        store_relation_values(
            self.engine, endpoint, tab, stored, self.field, relation_values)
        stored.setdefault('x2many', {}).setdefault(
            self.field, state)['current'] = self.item
        self.engine.save()
        if not refresh:
            return
        (
            tab, stored, view, renderer,
            _Parent, _field, endpoint,
            ) = relation_source(
                self.engine, self.tab, self.record, self.field)

        child_widget = (
            child_attributes.get('widget')
            or relation_definition.get('type', 'char'))
        preserve_self = not part and child_widget in WidgetRenderer.preserved_widgets
        if preserve_self or part or child_widget == 'timedelta':
            updated_row = dict(relation_record)
            updated_values = dict(row['values'])
            updated_values.update(child_changes)
            updated_row['values'] = updated_values
            updated_row['baseline'] = row.get('baseline', row['values'])
            updated_row['dirty'] = set(row.get('dirty', ())).union(child_changes)
            updated_renderer = WidgetRenderer(
                relation_tab, updated_row, relation_view,
                editable=True, endpoint='x2many', root=relation_root)
            visible_changed, changed_states = form_field_changes(
                child_renderer, updated_renderer, child_changes)
            fragments = form_field_fragments(updated_renderer, visible_changed,
                preserve=self.child if preserve_self and self.child not in changed_states else None)
        else:
            fragments = form_field_fragments(renderer, [self.field])
        if endpoint == 'record':
            parent_changes.discard(self.field)
            fragments.extend(form_field_fragments(
                renderer, parent_changes.intersection(view['fields'])))
            fragments.extend(
                toolbar_state_fragments(self.engine.interface, tab) + [
                    Fragment(
                        'workspace-tabs',
                        WorkspaceRenderer(self.engine.interface).tabs()),
                    ])
        if self.close_search:
            fragments.append(Fragment('modal', div(id='modal', cls='vs-modal-host')))
        headers = {}
        if preserve_self:
            headers['X-Cassini-Modified'] = str(int(
                updated_renderer.is_modified(self.child)))
        return FragmentResponse.response(
            fragments, stream=len(fragments) > 2,
            headers=headers, all_out_of_band=True)


class UpdateField(CassiniEndpoint):
    'Update Cassini Field'
    __name__ = 'cassini.update.field'
    _url = (
        '/tab/<string:tab>/record/<string:record>/field/<string:field>')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    value = fields.Char('Value')

    @handle_endpoint_errors
    def render(self):
        request = current_request()
        uploaded = request.files.get('value') if request else None
        tab = self.engine.interface.get_tab(self.tab)
        if self.record == 'context':
            definition = tab['context_form']['view']['fields'][self.field]
            value = (request.form.getlist('value')
                if definition.get('type') in {
                    'many2many', 'one2many', 'multiselection'}
                else self.value)
            tab = self.engine.update_context_field(self.tab, self.field, value)
            return html_response(ViewRenderer(self.engine.interface).screen(tab))
        view = decode_value(tab['view'])
        was_dirty = tab.get('dirty')
        previous_current = tab.get('current_record')
        record_dirty = bool(tab['records'][self.record].get('dirty'))
        previous_record = dict(tab['records'][self.record])
        previous_record['values'] = decode_value(
            previous_record.get('values', {}))
        root = parse_architecture(view)
        previous_renderer = WidgetRenderer(
            tab, previous_record, view, root=root)
        definition = view.get('fields', {}).get(self.field, {})
        part = request.form.get('temporal_part')
        attributes = field_attributes(view, self.field, root=root, temporal_part=part,
            editor=previous_renderer)
        filename_field = (
            attributes.get('filename')
            or definition.get('filename')
            or getattr(
                self.engine.pool.get(tab['model'])._fields.get(self.field),
                'filename', None))
        if uploaded:
            stored, changed = self.engine.update_binary(
                self.tab, self.record, self.field, uploaded.read(),
                filename_field, binary_filename(definition, uploaded.filename))
        elif definition.get('type') == 'binary' and self.value == '':
            stored, changed = self.engine.update_binary(
                self.tab, self.record, self.field, None, filename_field)
        else:
            raw_values = request.form.getlist('value')
            raw_value = (
                raw_values
                if definition.get('type') in {
                    'many2many', 'one2many', 'multiselection'}
                else self.value)
            stored, changed = self.engine.update_field(
                self.tab, self.record, self.field, raw_value,
                attributes)
        tab = self.engine.interface.get_tab(self.tab)
        renderer = WidgetRenderer(tab, stored, view, root=root)
        # Hidden pages have no DOM target for a field-only update.
        # Lazy page URLs also depend on the order of the visible pages.
        if any(previous_renderer.states({}, page.attrib)[2]
                != renderer.states({}, page.attrib)[2]
                for page in root.iter('page') if page.get('states')):
            return screen_response(self.engine, tab, all_out_of_band=True)
        visible_changed, changed_states = form_field_changes(
            previous_renderer, renderer, changed)
        for node in root.iter('field'):
            binary_name = node.attrib.get('name')
            if (
                    node.attrib.get('filename') == self.field
                    and binary_name in view.get('fields', {})
                    and binary_name not in visible_changed):
                visible_changed.append(binary_name)
            binary_field = view.get('fields', {}).get(binary_name, {})
            symbol = node.attrib.get('symbol') or binary_field.get('symbol')
            if (
                    symbol == self.field
                    and binary_name not in visible_changed):
                visible_changed.append(binary_name)
        widget = (
            attributes.get('widget')
            or definition.get('type', 'char'))
        preserve_self = not part and widget in WidgetRenderer.preserved_widgets
        if not preserve_self:
            if self.field in visible_changed:
                visible_changed.remove(self.field)
            visible_changed.insert(0, self.field)
        fragments = form_field_fragments(renderer, visible_changed,
            preserve=self.field if preserve_self and self.field not in changed_states else None)
        if tab.get('view_type') == 'tree':
            fragments.extend(tree_total_fragments(
                    ViewRenderer(self.engine.interface), tab, view, root,
                    changed=changed))
        notices = decode_value(tab.get('notice', []))
        if notices:
            with div(
                    id='notifications', cls='vs-notifications',
                    aria_live='polite') as host:
                for level, message in notices:
                    div(
                        message,
                        cls='vs-notice vs-notice-' + level,
                        role='status')
            fragments.append(Fragment('notifications', host))
        if (was_dirty != tab.get('dirty')
                or previous_current != tab.get('current_record')
                or record_dirty != bool(stored.get('dirty'))
                or any(previous_renderer.states({}, node.attrib)
                    != renderer.states({}, node.attrib)
                    for node in root.iter('button') if node.get('states'))):
            fragments.extend(toolbar_state_fragments(
                    self.engine.interface, tab, view=view, root=root))
        # Preserved editors receive no replacement markup, even on a 204.
        headers = {}
        if preserve_self:
            headers['X-Cassini-Modified'] = str(int(renderer.is_modified(self.field)))
        if not fragments:
            return Response('', status=204, headers=headers)
        if was_dirty != tab.get('dirty'):
            fragments.append(Fragment(
                    'workspace-tabs',
                    WorkspaceRenderer(self.engine.interface).tabs()))
        return FragmentResponse.response(
            fragments,
            stream=len(fragments) > 2,
            headers=headers, all_out_of_band=True)


class ScanCode(CassiniEndpoint):
    'Scan a Code into a Cassini Form'
    __name__ = 'cassini.scan.code'
    _url = '/tab/<string:tab>/record/<string:record>/scan'

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    code = fields.Char('Code')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        view = decode_value(tab.get('view', {}))
        root = ElementTree.fromstring(
            view.get('arch') or '<form/>')
        self.engine.scan_code(
            self.tab, self.record, self.code or '')
        if root.attrib.get('scan_code') == 'submit':
            self.engine.save_record(self.tab, self.record)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


def save_response(engine, tab_id, record_key=None):
    tab = engine.interface.get_tab(tab_id)
    origin = (tab or {}).get('relation_origin') or {}
    if tab and tab.get('relation_draft'):
        # The draft is merged into its parent, which remains unsaved.
        engine.save_relation_draft(tab_id)
    else:
        modal = tab and tab.get('relation_modal')
        return_tab = tab.get('return_tab') if modal else None
        if record_key is not None:
            engine.save_record(tab_id, record_key)
            if origin:
                parent = engine.interface.get_tab(origin.get('tab'))
                if parent and parent.get('resource_relation'):
                    engine.refresh_resource_relation(parent)
        elif tab and tab.get('resource_relation'):
            engine.save_resource_relation(tab_id)
        else:
            engine.save_records(tab_id)
        if not modal:
            return screen_response(engine, engine.interface.get_tab(tab_id))
        if origin.get('endpoint') == 'x2many':
            # Apply a newly created many2one to the same draft as a selection.
            _prefix, parent_key, name, item = origin['record'].split('~')
            update = Pool().get('cassini.update.x2many.field')(
                tab=return_tab, record=parent_key, field=name,
                item=item, child=origin['field'], value=tab['current_record'],
                render=False)
            update.apply_value(refresh=False)
        engine.close_tab(tab_id)
        if engine.interface.get_tab(return_tab):
            engine.activate_tab(return_tab)
    return workspace_response(
        engine, {'HX-Push-Url': active_workspace_url(engine)},
        [] if origin.get('endpoint') == 'company' else [
            Fragment('modal', div(id='modal', cls='vs-modal-host'))],
        all_out_of_band=True)


class SaveRecord(CassiniEndpoint):
    'Save Cassini Record'
    __name__ = 'cassini.save.record'
    _url = '/tab/<string:tab>/record/<string:record>/save'

    tab = fields.Char('Tab')
    record = fields.Char('Record')

    @handle_endpoint_errors
    def render(self):
        return save_response(self.engine, self.tab, self.record)


class SaveRecords(CassiniEndpoint):
    'Save Cassini Records'
    __name__ = 'cassini.save.records'
    _url = '/tab/<string:tab>/records/save'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        return save_response(self.engine, self.tab)


class DeleteRecord(CassiniEndpoint):
    'Delete Cassini Record'
    __name__ = 'cassini.delete.record'
    _url = '/tab/<string:tab>/record/<string:record>/delete'

    tab = fields.Char('Tab')
    record = fields.Char('Record')

    @handle_endpoint_errors
    def render(self):
        self.engine.delete_record(self.tab, self.record)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class DeleteRecords(CassiniEndpoint):
    'Delete Cassini Records'
    __name__ = 'cassini.delete.records'
    _url = '/tab/<string:tab>/records/delete'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        self.engine.delete_records(self.tab)
        tab = self.engine.interface.get_tab(self.tab)
        return screen_response(self.engine, tab)


class RevertRecord(CassiniEndpoint):
    'Revert Cassini Record'
    __name__ = 'cassini.revert.record'
    _url = '/tab/<string:tab>/record/<string:record>/revert'

    tab = fields.Char('Tab')
    record = fields.Char('Record')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        tab = engine.revert_record(self.tab, self.record)
        # Discarding an existing row leaves the order and lazy loader intact.
        # New rows are removed, and hierarchical edits can change the branches.
        if (engine.interface.is_locked(tab)
                or tab.get('view_type') != 'tree' or self.record not in tab['records']
                or tab.get('relation_modal') or tab.get('resource_relation')
                or tab.get('view', {}).get('field_childs')):
            return screen_response(engine, tab)
        renderer = ViewRenderer(engine.interface)
        view = decode_value(tab['view'])
        row = renderer.tree(tab, view, rows=[(self.record, 0, False)],
            replace_rows=True)
        fragments = tree_selection_fragments(engine.interface, tab)
        # A discarded editor must be replaced even when it still has focus.
        markup = normalize_htmx_markup(row.render(pretty=False))
        fragments.append(Fragment('', '<template>%s</template>'
                % markup.replace(' hx-preserve="true"', '')))
        if engine.initial_tab_strip != engine.tab_strip_state():
            fragments.append(Fragment('workspace-tabs',
                    WorkspaceRenderer(engine.interface).tabs()))
        return FragmentResponse.response(fragments, all_out_of_band=True,
            headers={'HX-Reswap': 'none'})


class DuplicateRecord(CassiniEndpoint):
    'Duplicate Cassini Record'
    __name__ = 'cassini.duplicate.record'
    _url = '/tab/<string:tab>/duplicate'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        tab = engine.interface.get_tab(self.tab)
        if has_unsaved_changes(tab):
            return unsaved_changes_response(
                engine, tab, 'duplicate')
        engine.duplicate(self.tab)
        tab = engine.interface.get_tab(self.tab)
        return screen_response(engine, tab)


def chat_window_buttons(message, links):
    with div(id=f'chat-windows-{message}', cls='vs-chat-windows') as group:
        for key, title in links:
            with button(type='button', cls='vs-button',
                    data_chat_window=key, data_open=_('Open tab'),
                    data_activate=_('Activate tab'), data_close=_('Close tab'),
                    hx_post=OpenChatWindow.url(window=key),
                    hx_target='#workspace', hx_swap='outerHTML'):
                span(_('Open tab'))
                strong(title)
    return group


class OpenChatWindow(CassiniEndpoint):
    'Reopen a Conversation Window'
    __name__ = 'cassini.open.chat.window'
    _url = '/help/chat/window/<int:window>'
    _method = ['POST']

    window = fields.Integer('Window')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        panel = Pool().get('cassini.help.panel')(render=False)
        conversation = panel.conversation(
            engine.interface.component('assistant').get('conversation'))
        if not conversation:
            raise ValueError(_('Unknown conversation'))
        Window = Pool().get('cassini.chat.window')
        with without_check_access():
            links = Window.search([
                ('id', '=', self.window),
                ('message.conversation', '=', conversation.id),
                ('message.create_uid', '=', Transaction().user),
                ], limit=1)
            if not links:
                raise ValueError(_('Unknown conversation'))
            definition = decode_value(json.loads(links[0].definition))
        for tab in engine.interface.tabs:
            if tab.get('chat_window') == self.window:
                engine.activate_tab(tab['id'])
                break
        else:
            tab = Window.open_window(engine, definition, conversation)
            tab['chat_window'] = self.window
            engine.save()
        return workspace_response(engine, {'HX-Push-Url': active_workspace_url(engine)})


class UndoDraft(CassiniEndpoint):
    'Undo Assistant Changes'
    __name__ = 'cassini.undo.draft'
    _url = '/help/chat/undo-draft/<int:snapshot>'
    _method = ['POST']

    snapshot = fields.Integer('Snapshot')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        change = engine.interface.data.get('assistant_change', {})
        # A second click or a delayed bus event may reference a spent undo.
        # Return the current workspace even then, without undoing a newer change.
        if self.snapshot and change.get('id') == self.snapshot:
            with without_check_access():
                snapshot = Pool().get('cassini.draft.snapshot')(self.snapshot)
            snapshot.undo(engine)
        extra = []
        if not self.snapshot and (message := change.get('message')):
            panel = Pool().get('cassini.help.panel')(render=False)
            conversation = panel.conversation(
                engine.interface.component('assistant').get('conversation'))
            if conversation:
                links = Pool().get('cassini.chat.window').for_conversation(
                    conversation, message).get(message)
                if links:
                    extra.append(Fragment(f'chat-windows-{message}',
                        chat_window_buttons(message, links)))
        return workspace_response(engine,
            {'HX-Replace-Url': active_workspace_url(engine)}, extra)


class ToggleLock(CassiniEndpoint):
    'Toggle editing in a Cassini window'
    __name__ = 'cassini.toggle.lock'
    _url = '/tab/<string:tab>/toggle-lock'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        if not tab or tab.get('kind') != 'window' or tab.get('relation_modal'):
            raise ValueError(_('Unknown tab'))
        if self.engine.interface.is_locked(tab):
            tab['unlocked'] = True
        else:
            tab.pop('unlocked', None)
        self.engine.save()
        return screen_response(self.engine, tab)


class ReloadTab(CassiniEndpoint):
    'Reload Cassini Tab'
    __name__ = 'cassini.reload.tab'
    _url = '/tab/<string:tab>/reload'

    tab = fields.Char('Tab')
    panel = fields.Char('Panel')
    record = fields.Char('Record')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        if self.panel:
            board = engine.interface.get_tab(self.tab)
            panel = (board or {}).get('panels', {}).get(self.panel)
            if not panel or self.record not in panel['records']:
                raise ValueError(_('Unknown record'))
            panel.update(current_record=self.record, selected=[self.record])
        if current_request().headers.get('X-Cassini-Refresh') == 'idle':
            tab = engine.interface.active_tab
            deferred = current_request().headers.get(
                'X-Cassini-Deferred') == 'true'
            if (not tab or tab['id'] != self.tab
                    or not engine.refresh_visible(tab, deferred=deferred)):
                return Response('', status=204)
            screen = ViewRenderer(engine.interface).screen(tab)
            screen['data-initial-focus'] = 'false'
            return html_response(screen)
        tab = engine.reload_tab(self.tab)
        return screen_response(engine, tab)


class RunButton(CassiniEndpoint):
    'Run Cassini Button'
    __name__ = 'cassini.run.button'
    _url = '/tab/<string:tab>/button/<string:button>'

    tab = fields.Char('Tab')
    button = fields.Char('Button')
    kind = fields.Char('Kind')
    record = fields.Char('Record')
    row = fields.Boolean('Row')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        if self.row:
            engine.select_record(self.tab, self.record, persist=False)
        tab = engine.run_button(
            self.tab, self.button, self.kind or 'class', self.record)
        if tab is None and engine.opened_conversation:
            shell = Pool().get('cassini.shell')(render=False)
            fragments = [Fragment('sidebar-host',
                    shell.sidebar(engine.interface.component('shell')))]
            if self.row:
                fragments.extend(tree_selection_fragments(
                        engine.interface, engine.interface.get_tab(self.tab)))
            return FragmentResponse.response(fragments, headers={
                    'HX-Retarget': '#sidebar-host', 'HX-Reswap': 'outerHTML'})
        return workspace_response(engine, {
                'HX-Push-Url': active_workspace_url(engine)})


class RunToolbarAction(CassiniEndpoint):
    'Run Cassini Toolbar Action'
    __name__ = 'cassini.toolbar.action'
    _url = '/tab/<string:tab>/action/<int:action>'

    tab = fields.Char('Tab')
    action = fields.Integer('Action')

    @handle_endpoint_errors
    def render(self):
        engine = self.engine
        response = engine.toolbar_action(self.tab, self.action)
        if isinstance(response, dict) and response.get('report_key'):
            ReportDownload = Pool().get('cassini.report.download')
            return workspace_response(engine, {
                    'HX-Trigger': json.dumps({
                            'voyager-download': {
                                'urls': [ReportDownload.url(
                                        key=response['report_key'])],
                                },
                            }),
                    })
        if isinstance(response, Response):
            return response
        return workspace_response(engine, {
                'HX-Push-Url': active_workspace_url(engine)})


class ShowCSVExport(CassiniEndpoint):
    'Show Cassini CSV Export'
    __name__ = 'cassini.csv.export.show'
    _url = '/tab/<string:tab>/export/dialog'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = csv_tab(self.engine, self.tab)
        return html_response(csv_dialog(self.engine, tab, 'export'))


class ShowCSVImport(CassiniEndpoint):
    'Show Cassini CSV Import'
    __name__ = 'cassini.csv.import.show'
    _url = '/tab/<string:tab>/import/dialog'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = csv_tab(self.engine, self.tab)
        if not self.engine.interface.window_access(tab).get('create', True):
            raise ValueError(_('You are not allowed to import records'))
        return html_response(csv_dialog(self.engine, tab, 'import'))


class CSVRelationFields(CassiniEndpoint):
    'Cassini CSV Relation Fields'
    __name__ = 'cassini.csv.relation.fields'
    _url = '/tab/<string:tab>/csv/fields'

    tab = fields.Char('Tab')
    kind = fields.Char('Kind')
    path = fields.Char('Path')

    @handle_endpoint_errors
    def render(self):
        tab = csv_tab(self.engine, self.tab)
        if self.kind not in {'export', 'import'}:
            raise ValueError(_('Unknown CSV operation'))
        Root = Pool().get(tab['model'])
        Model = csv_resolve_model(
            Root, self.path, import_=self.kind == 'import')
        with ul(
                id=csv_relation_host(self.tab, self.kind, self.path),
                cls='vs-csv-field-children') as host:
            csv_field_nodes(
                self.engine, tab, self.kind, Model,
                prefix=self.path + '/')
        return html_response(host)


class AutodetectCSVImport(CassiniEndpoint):
    'Autodetect Cassini CSV Import'
    __name__ = 'cassini.csv.import.autodetect'
    _url = '/tab/<string:tab>/import/autodetect'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = csv_tab(self.engine, self.tab)
        request = current_request()
        uploaded = request.files.get('file') if request else None
        if not uploaded or not uploaded.filename:
            raise ValueError(_('You must select an import file first.'))
        encoding = request.form.get('encoding') or 'utf-8'
        delimiter, quotechar = CassiniEngine._csv_parameters(
            request.form.get('delimiter'), request.form.get('quotechar'))
        try:
            codecs.lookup(encoding)
            text = uploaded.read().decode(encoding)
        except (LookupError, UnicodeDecodeError) as exception:
            raise ValueError(_(
                    'The CSV file could not be decoded with %(encoding)s') % {
                        'encoding': encoding}) from exception
        if text.startswith('\ufeff'):
            text = text[1:]
        reader = csv.reader(
            io.StringIO(text), delimiter=delimiter, quotechar=quotechar)
        try:
            headers = next(reader)
        except StopIteration:
            raise ValueError(_('The CSV file is empty'))
        if not headers or any(not header for header in headers):
            raise ValueError(_(
                    'The first CSV row must contain field names'))
        fields_names = [
            csv_import_path(self.engine, tab, header)
            for header in headers]
        return html_response(
            csv_selected_fields(tab, fields_names),
            {'HX-Trigger': json.dumps({'cassini-csv-autodetected': {}})})


class SaveCSVExport(CassiniEndpoint):
    'Save Cassini CSV Export'
    __name__ = 'cassini.csv.export.save'
    _url = '/tab/<string:tab>/export/save'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = csv_tab(self.engine, self.tab)
        request = current_request()
        fields_names = request.form.getlist('fields')
        if not fields_names:
            raise ValueError(_('Select at least one field'))
        export_id = request.form.get('profile_id')
        name = (request.form.get('export_name') or '').strip()
        Export = Pool().get('ir.export')
        values = {
            'name': name,
            'header': bool(request.form.get('header')),
            'records': request.form.get('records') or 'selected',
            'ignore_search_limit': bool(
                request.form.get('ignore_search_limit')),
            }
        if export_id:
            Export.update(int(export_id), values, fields_names)
        else:
            if not name:
                raise ValueError(_(
                        'Enter a name for the export'))
            values.update({
                    'resource': tab['model'],
                    'export_fields': [
                        {'name': field_name}
                        for field_name in fields_names],
                    })
            Export.set(values)
        Model = Pool().get(tab['model'])
        tab['toolbar'] = encode_value(Model.view_toolbar_get())
        tab['toolbar_loaded'] = True
        self.engine.save()
        return html_response(csv_dialog(self.engine, tab, 'export'))


class DeleteCSVExport(CassiniEndpoint):
    'Delete Cassini CSV Export'
    __name__ = 'cassini.csv.export.delete'
    _url = '/tab/<string:tab>/export/delete'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = csv_tab(self.engine, self.tab)
        request = current_request()
        export_id = request.form.get('profile_id') if request else None
        if not export_id:
            raise ValueError(_('Select a predefined export'))
        Export = Pool().get('ir.export')
        Export.unset(int(export_id))
        Model = Pool().get(tab['model'])
        tab['toolbar'] = encode_value(Model.view_toolbar_get())
        tab['toolbar_loaded'] = True
        self.engine.save()
        return html_response(csv_dialog(self.engine, tab, 'export'))


class CloseCSVDialog(CassiniEndpoint):
    'Close Cassini CSV Dialog'
    __name__ = 'cassini.csv.dialog.close'
    _url = '/tab/<string:tab>/csv/close'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = csv_tab(self.engine, self.tab)
        return screen_and_close_modal_response(self.engine, tab)


class ExportRecords(CassiniEndpoint):
    'Export Cassini Records'
    __name__ = 'cassini.export.records'
    _url = '/tab/<string:tab>/export'

    tab = fields.Char('Tab')
    export_id = fields.Integer('Export')

    @handle_endpoint_errors
    def render(self):
        request = current_request()
        if self.export_id:
            return self.engine.export(self.tab, self.export_id)
        return self.engine.export(
            self.tab,
            fields_names=request.args.getlist('fields'),
            header=bool(request.args.get('header')),
            records=request.args.get('records') or 'listed',
            ignore_search_limit=bool(
                request.args.get('ignore_search_limit')),
            delimiter=request.args.get('delimiter') or ',',
            quotechar=request.args.get('quotechar') or '"',
            locale_format=bool(request.args.get('locale')))


class ImportRecords(CassiniEndpoint):
    'Import Cassini Records'
    __name__ = 'cassini.import.records'
    _url = '/tab/<string:tab>/import'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        request = current_request()
        uploaded = request.files.get('file') if request else None
        if not uploaded or not uploaded.filename:
            raise ValueError(_('Choose a CSV file to import'))
        self.engine.import_csv(
            self.tab, uploaded.read(),
            fields_names=request.form.getlist('fields'),
            encoding=request.form.get('encoding') or 'utf-8',
            skip=request.form.get('skip') or 0,
            delimiter=request.form.get('delimiter') or ',',
            quotechar=request.form.get('quotechar') or '"')
        tab = self.engine.interface.get_tab(self.tab)
        return screen_and_close_modal_response(self.engine, tab)


class ShowRevisions(CassiniEndpoint):
    'Show Cassini Revisions'
    __name__ = 'cassini.show.revisions'
    _url = '/tab/<string:tab>/revisions'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.revisions(self.tab)
        return revision_dialog(tab)


class CloseRevisions(CassiniEndpoint):
    'Close Cassini Revisions'
    __name__ = 'cassini.close.revisions'
    _url = '/tab/<string:tab>/revisions/close'

    tab = fields.Char('Tab')

    @handle_endpoint_errors
    def render(self):
        self.engine.close_revisions(self.tab)
        return Response('', content_type='text/html')


class SetRevision(CassiniEndpoint):
    'Set Cassini Revision'
    __name__ = 'cassini.set.revision'
    _url = '/tab/<string:tab>/revision/<string:revision>'

    tab = fields.Char('Tab')
    revision = fields.Char('Revision')

    @handle_endpoint_errors
    def render(self):
        index = (
            None if self.revision == 'current'
            else int(self.revision))
        active = self.engine.interface.active_tab
        if active and active.get('log_info') and active.get('return_tab') == self.tab:
            self.engine.interface.close(active['id'])
        self.engine.set_revision(self.tab, index)
        empty_modal = div(id='modal', cls='vs-modal-host')
        return workspace_response(
            self.engine,
            extra_fragments=[Fragment('modal', empty_modal)])


def preferences_renderer(engine, view, state):
    user_id = Transaction().user
    values = decode_value(state.get('values', {}))
    if 'active' not in values:
        values['active'] = Pool().get('res.user')(user_id).active
    tab = {
        'id': 'preferences',
        'kind': 'preferences',
        'model': 'res.user',
        'pages': state.setdefault('pages', {}),
        'screen_width': engine.interface.data.get('screen_width'),
        }
    record = {
        'key': str(user_id),
        'id': user_id,
        'values': values,
        'x2many': state.setdefault('x2many', {}),
        }
    return WidgetRenderer(
        tab, record, view, editable=True, endpoint='preferences',
        root=parse_architecture(view))


def checked_company(company_id):
    # Recheck access on each request, including after a save/discard prompt.
    user = Pool().get('res.user')(Transaction().user)
    if company_id == 0 and getattr(user, 'companies', ()):
        return 0
    for company in getattr(user, 'companies', ()):
        if company.id == company_id:
            return company
    raise ValueError(_('Company not available'))


class SwitchCompany(CassiniEndpoint):
    'Switch Cassini Company'
    __name__ = 'cassini.switch.company'
    _url = '/company/<int:company>'
    _method = 'POST'

    company = fields.Integer('Company')
    company_filter = fields.Char('Company Filter')

    @handle_endpoint_errors
    def render(self):
        pool = Pool()
        company = checked_company(self.company)
        context = Transaction().context
        if self.company_filter and self.company_filter not in {'one', 'all'}:
            raise ValueError(_('Company not available'))
        if ((context.get('company') or 0) == self.company
                and (not self.company_filter
                    or self.company_filter == context.get('company_filter'))):
            return Response('', status=204)
        warning = ('cassini.switch_company_filter' if self.company_filter
            else 'cassini.switch_company')
        if (self.engine.interface.tabs
                and pool.get('res.user.warning').check(warning)):
            raise UserWarning(warning,
                _('Changing the company filter will close all open tabs.')
                if self.company_filter else _('Changing company will close all open tabs.'),
                _('Any unsaved changes will be reviewed before '
                    'each tab is closed.'))
        Preferences = pool.get('cassini.preferences')
        return Preferences(render=False).continue_after_closing_tabs(
            self.engine, company, self.company_filter)


class Preferences(CassiniEndpoint):
    'Cassini Preferences'
    __name__ = 'cassini.preferences'
    _url = '/preferences'

    def close_tabs_confirmation(self):
        with div(cls='vs-modal-backdrop') as backdrop:
            with section(
                    role='alertdialog', aria_modal='true',
                    aria_labelledby='close-tabs-title',
                    aria_describedby='close-tabs-description',
                    cls='vs-modal vs-unsaved-dialog'):
                with header(cls='vs-unsaved-header'):
                    with div(cls='vs-unsaved-icon'):
                        icon('warning')
                    with div():
                        h2(
                            _('Close all tabs?'),
                            id='close-tabs-title')
                        p(
                            _(
                                'Preferences require all open tabs to be '
                                'closed.'),
                            id='close-tabs-description', cls='vs-muted')
                with div(cls='vs-unsaved-explanation'):
                    p(_(
                            'Any unsaved changes will be reviewed before '
                            'each tab is closed.'))
                with div(cls='vs-dialog-actions vs-unsaved-actions'):
                    button(
                        _('Cancel'), type='button',
                        cls='vs-button', data_close_modal='true',
                        autofocus=True)
                    with button(
                            type='button',
                            cls='vs-button vs-button-primary',
                hx_post=Pool().get('cassini.preferences').url(),
                            hx_vals=json.dumps({'close_tabs': 'true'}),
                            hx_target='#workspace',
                            hx_swap='outerHTML'):
                        icon('close')
                        span(_('Close tabs and continue'))
        return backdrop

    def render_preferences(self, engine):
        User = Pool().get('res.user')
        view = User.get_preferences_fields_view()
        if engine.interface.data.get('preferences_open'):
            state = engine.interface.component('preferences')
        else:
            preferences = User.get_preferences(False)
            if 'company_filter' in preferences:
                context = Transaction().context
                preferences['company_filter'] = (engine.workspace.company_context or {}).get(
                    'company_filter', User(Transaction().user).company_filter)
                for name in User.cassini_context_relations():
                    if name in (engine.workspace.company_context or {}):
                        preferences[name] = context.get(name)
                        preferences.pop(name + '.rec_name', None)
            state = engine.open_preferences(preferences)
        renderer = preferences_renderer(engine, view, state)
        root = renderer.root
        view_renderer = ViewRenderer(self.engine.interface)
        SavePreferences = Pool().get('cassini.save.preferences')
        ClosePreferences = Pool().get('cassini.close.preferences')
        with div(
                cls='vs-modal-backdrop',
                data_close_url=ClosePreferences.url()) as backdrop:
            with section(
                    role='dialog', aria_modal='true',
                    aria_labelledby='preferences-title',
                    cls='vs-modal vs-resizable-dialog vs-preferences-dialog'):
                h2(_('Preferences'), id='preferences-title')
                with form(
                        id='preferences-form',
                        cls='vs-form',
                        method='post',
                        action=SavePreferences.url(),
                        style=view_renderer.form_grid_style(
                            root, root.attrib.get('col', 4))
                        ) as preferences_form:
                    view_renderer.form_children(
                        preferences_form,
                        root, renderer, renderer.tab, renderer.record)
                with div(cls='vs-dialog-actions'):
                    button(
                        _('Cancel'), type='button', cls='vs-button',
                        hx_post=ClosePreferences.url(),
                        hx_target='#modal',
                        hx_swap='innerHTML')
                    button(
                        _('Save'), type='submit', form='preferences-form',
                        cls='vs-button vs-button-primary')
                div(
                    id='relation-modal',
                    cls='vs-nested-modal-host')
        return backdrop

    def apply_preferences(self, engine, values, *, switch_company=False):
        User = Pool().get('res.user')
        relations = (User.cassini_context_relations()
            if hasattr(User, 'cassini_context_relations') else set())
        if (relations | {'company', 'employee', 'company_filter'}) & values.keys():
            context = Transaction().context
            selection = dict(engine.workspace.company_context or {})
            if 'company_filter' in values:
                mode = values.pop('company_filter')
                if mode not in {'one', 'all'}:
                    raise ValueError(_('Company not available'))
                selection['company_filter'] = mode
            company = checked_company(values.pop('company', context.get('company')) or 0)
            selection['all_companies'] = not company
            user = User(Transaction().user)
            user.company = company or None
            if (company.id if company else None) != context.get('company'):
                user.on_change_company()
                for name in relations:
                    selection.pop(name, None)
            changed = relations & values.keys()
            if changed:
                for name in changed:
                    setattr(user, name, values.pop(name) or None)
                    record = getattr(user, name)
                    selection[name] = record.id if record else 0
                User._validate([user], changed)
            employee = values.pop('employee', user.employee.id if user.employee else None)
            if employee and not any(e.id == employee and e.company == user.company
                    for e in user.employees):
                raise ValueError(_('Company not available'))
            selection.update(company=company.id if company else 0, employee=employee or None)
            engine.workspace.company_context = selection
        if values:
            # Tryton's set_preferences RPC restricts updates to the current
            # user's preference fields, even without res.user write access.
            with without_check_access():
                Pool().get('res.user').set_preferences(values)
            from trytond.modules.voyager.voyager import CacheManager
            CacheManager.clear()
            if self.cache:
                self.cache.clear()
        engine.close_preferences()
        if switch_company and is_htmx_request():
            # Start a fresh request with the new company context while
            # keeping the current document visible until the shell is ready.
            return redirect(
                Pool().get('cassini.shell').url() + '?company_changed=1',
                code=303)
        url = '%s?_cassini_reload=%s' % (
            Pool().get('cassini.shell').url(), uuid.uuid4().hex)
        if is_htmx_request():
            return Response('', headers={'HX-Redirect': url})
        return redirect(url, code=303)

    def continue_after_closing_tabs(self, engine, company=None, company_filter=None):
        changes = {}
        if company is not None:
            changes['company'] = company.id if company else 0
            if company_filter:
                changes['company_filter'] = company_filter
        while engine.interface.tabs:
            tab = engine.interface.tabs[0]
            if has_unsaved_changes(tab):
                engine.interface.activate(tab['id'])
                engine.save()
                if company is not None:
                    return unsaved_changes_response(
                        engine, tab, 'switch-company', changes)
                return unsaved_changes_response(
                    engine, tab, 'open-preferences')
            engine.close_tab(tab['id'], closing_all=True)

        if company is not None:
            return self.apply_preferences(engine, changes, switch_company=True)

        with div(id='modal', cls='vs-modal-host') as modal:
            modal.add(self.render_preferences(engine))
        return workspace_response(
            engine, {'HX-Push-Url': active_workspace_url(engine)},
            [Fragment('modal', modal)])

    def render(self):
        login = self.require_user()
        if login:
            return login
        engine = self.engine
        shell_state = engine.interface.component('shell', {})
        if shell_state.get('user_menu'):
            shell_state['user_menu'] = False
            engine.save()
        if not engine.interface.data.get('preferences_open'):
            request = current_request()
            close_tabs = bool(
                request and request.form.get('close_tabs') == 'true')
            if engine.interface.tabs and not close_tabs:
                return self.close_tabs_confirmation()
            if close_tabs:
                return self.continue_after_closing_tabs(engine)
        return self.render_preferences(engine)


class SwitchPreferencePage(CassiniEndpoint):
    'Switch Cassini Preferences Notebook Page'
    __name__ = 'cassini.switch.preference.page'
    _url = (
        '/preferences/notebook/<string:notebook>/page/<int:page>')

    notebook = fields.Char('Notebook')
    page = fields.Integer('Page')

    @handle_endpoint_errors
    def render(self):
        if not self.engine.interface.data.get('preferences_open'):
            raise ValueError(_('Preferences are not open'))
        path = self.notebook.removeprefix('n-').split('-')
        if (
                not self.notebook.startswith('n-')
                or not path
                or any(not item.isdigit() for item in path)
                or self.page < 0
                or self.page > 99):
            raise ValueError(_('Unknown preferences page'))
        state = self.engine.interface.component('preferences')
        state.setdefault('pages', {})[self.notebook] = self.page
        self.engine.save()
        return Response('', status=204)


class SavePreferences(CassiniEndpoint):
    'Save Cassini Preferences'
    __name__ = 'cassini.save.preferences'
    _url = '/preferences/save'

    @handle_endpoint_errors
    def render(self):
        User = Pool().get('res.user')
        view = User.get_preferences_fields_view()
        request = current_request()
        engine = self.engine
        state = engine.interface.component('preferences')
        draft = decode_value(state.get('values', {}))
        changed = set(state.get('changed', []))
        values = {
            name: draft[name]
            for name in view.get('fields', {})
            if name in draft and name in changed
            }
        for name, definition in view.get('fields', {}).items():
            if name not in changed:
                continue
            if name not in request.form:
                if definition.get('type') == 'boolean':
                    values[name] = False
                continue
            field = User._fields.get(name)
            raw_value = request.form.getlist(name)
            raw_value = (
                raw_value
                if definition.get('type') in {
                    'many2many', 'one2many', 'multiselection'}
                else raw_value[-1])
            if field:
                if definition.get('type') != field._type:
                    value = raw_value
                    if definition.get('type') == 'selection':
                        for key, title in definition.get('selection', []):
                            if str(key) == str(raw_value):
                                value = key
                                break
                    values[name] = value
                else:
                    values[name] = self.engine.parse_value(
                        field, raw_value, definition, values=draft, view=view)
            else:
                values[name] = raw_value
        Preferences = Pool().get('cassini.preferences')
        return Preferences(render=False).apply_preferences(engine, values)


class ClosePreferences(CassiniEndpoint):
    'Close Cassini Preferences'
    __name__ = 'cassini.close.preferences'
    _url = '/preferences/close'

    @handle_endpoint_errors
    def render(self):
        self.engine.close_preferences()
        return Response('', content_type='text/html')


class PreferenceBinary(CassiniEndpoint):
    'Cassini Preference Binary'
    __name__ = 'cassini.preference.binary'
    _url = '/preferences/binary/<string:field>'

    field = fields.Char('Field')

    @handle_endpoint_errors
    def render(self):
        if not self.engine.interface.data.get('preferences_open'):
            return Response('', status=404)
        User = Pool().get('res.user')
        view = User.get_preferences_fields_view()
        field = User._fields.get(self.field)
        if (
                self.field not in view.get('fields', {})
                or not field
                or field._type != 'binary'):
            return Response('', status=404)
        state = self.engine.interface.component('preferences')
        values = decode_value(state.get('values', {}))
        content = values.get(self.field)
        if not isinstance(content, bytes):
            content = getattr(User(Transaction().user), self.field) or b''
        if not content:
            return Response('', status=404)
        if content.startswith(b'\x89PNG\r\n\x1a\n'):
            content_type = 'image/png'
        elif content.startswith(b'\xff\xd8\xff'):
            content_type = 'image/jpeg'
        elif content.startswith((b'GIF87a', b'GIF89a')):
            content_type = 'image/gif'
        else:
            content_type = 'application/octet-stream'
        response = Response(content, content_type=content_type)
        response.headers['Content-Disposition'] = 'inline'
        response.headers['Cache-Control'] = 'no-store'
        return response


def dialog_field_response(renderer, field, changed):
    """Refresh preferences or wizard fields without interrupting typing."""
    view = renderer.view
    fields = view.get('fields', {})
    visible = [name for name in changed if name in fields and name != field]
    attributes = field_attributes(view, field, root=renderer.root)
    widget = (attributes.get('widget')
        or fields.get(field, {}).get('type', 'char'))
    if widget not in (
            WidgetRenderer.text_widgets
            | WidgetRenderer.textarea_widgets
            | WidgetRenderer.date_widgets):
        visible.insert(0, field)
    fragments = form_field_fragments(renderer, visible)
    return FragmentResponse.response(
        fragments, stream=len(fragments) > 1, all_out_of_band=True)


class UpdatePreferenceField(CassiniEndpoint):
    'Update Cassini Preference Field'
    __name__ = 'cassini.update.preference.field'
    _url = '/preferences/field/<string:field>'

    field = fields.Char('Field')

    @handle_endpoint_errors
    def render(self):
        User = Pool().get('res.user')
        view = User.get_preferences_fields_view()
        definition = view.get('fields', {}).get(self.field, {})
        request = current_request()
        uploaded = request.files.get(self.field) if request else None
        if uploaded:
            raw_value = uploaded.read()
        else:
            raw_values = request.form.getlist(self.field)
            raw_value = (
                raw_values
                if definition.get('type') in {
                    'many2many', 'one2many', 'multiselection'}
                else (raw_values[-1] if raw_values else None))
        state, changed = self.engine.update_preference(
            view, self.field, raw_value)
        renderer = preferences_renderer(self.engine, view, state)
        return dialog_field_response(renderer, self.field, changed)


class UpdateWizardField(CassiniEndpoint):
    'Update Cassini Wizard Field'
    __name__ = 'cassini.update.wizard.field'
    _url = '/tab/<string:tab>/wizard/field/<string:field>'

    tab = fields.Char('Tab')
    field = fields.Char('Field')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        view = decode_value(tab.get('view', {}))
        definition = view.get('fields', {}).get(self.field, {})
        request = current_request()
        raw_values = request.form.getlist(self.field)
        raw_value = (
            raw_values
            if definition.get('type') in {
                'many2many', 'one2many', 'multiselection'}
            else (raw_values[-1] if raw_values else None))
        tab, changed = self.engine.update_wizard_field(
            self.tab, self.field, raw_value)
        view = decode_value(tab['view'])
        pseudo_tab = {
            'id': tab['id'],
            'model': view['model'],
            'kind': 'wizard',
            'context': tab.get('context', {}),
            'pages': tab.get('pages', {}),
            }
        pseudo_record = {
            'key': 'wizard',
            'values': decode_value(tab.get('values', {})),
            }
        renderer = WidgetRenderer(
            pseudo_tab, pseudo_record, view,
            editable=True, endpoint='wizard', root=parse_architecture(view))
        return dialog_field_response(renderer, self.field, changed)


class WizardStep(CassiniEndpoint):
    'Continue Cassini Wizard'
    __name__ = 'cassini.wizard.step'
    _url = '/tab/<string:tab>/wizard/<string:state>'

    tab = fields.Char('Tab')
    state = fields.Char('State')

    @handle_endpoint_errors
    def render(self):
        tab = self.engine.interface.get_tab(self.tab)
        view = tab and tab.get('view')
        if not view:
            raise ValueError(_('Wizard has no current view'))
        view = decode_value(view)
        Model = Pool().get(view['model'])
        request = current_request()
        values = {}
        current_values = decode_value(tab.get('values', {}))
        for name, definition in view.get('fields', {}).items():
            field = Model._fields.get(name)
            if name in request.form:
                raw_values = request.form.getlist(name)
                raw_value = (
                    raw_values
                    if definition.get('type') in {
                        'many2many', 'one2many', 'multiselection'}
                    else raw_values[-1])
                values[name] = self.engine.parse_value(
                    field, raw_value, definition, tab=tab,
                    values=current_values, view=view)
            elif definition.get('type') == 'boolean':
                values[name] = False
            elif name in current_values:
                values[name] = current_values[name]
        engine = self.engine
        engine.wizard_step(self.tab, self.state, values)
        return workspace_response(engine, {'HX-Push-Url': active_workspace_url(engine)})


class ReportDownload(CassiniEndpoint):
    'Download Cassini Report'
    __name__ = 'cassini.report.download'
    _url = '/report/<string:key>'

    key = fields.Char('Key')

    @handle_endpoint_errors
    def render(self):
        return self.engine.download_report(self.key)


class DownloadBinary(CassiniEndpoint):
    'Download Cassini Binary'
    __name__ = 'cassini.download.binary'
    _url = (
        '/tab/<string:tab>/record/<string:record>/binary/<string:field>')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    inline = fields.Boolean('Inline')

    @handle_endpoint_errors
    def render(self):
        response = self.engine.binary_response(
            self.tab, self.record, self.field, inline=self.inline)
        if (self.field == 'chat_image'
                and self.engine.interface.get_tab(self.tab)['model'] == 'ir.attachment'
                and response.data and not response.data.startswith(b'\x89PNG')):
            # The binary field has no filename. Only serve validated SVG inline.
            preview = static_svg_preview(response.data)
            if preview:
                response.data = preview
                response.content_type = 'image/svg+xml'
                response.headers['Content-Disposition'] = 'inline'
                response.headers['Content-Security-Policy'] = SVG_PREVIEW_CSP
                response.headers['X-Content-Type-Options'] = 'nosniff'
        return response


class DownloadX2ManyBinary(CassiniEndpoint):
    'Download Cassini X2Many Binary'
    __name__ = 'cassini.download.x2many.binary'
    _url = (
        '/tab/<string:tab>/record/<string:record>/'
        'field/<string:field>/x2many/<string:item>/binary/<string:child>')

    tab = fields.Char('Tab')
    record = fields.Char('Record')
    field = fields.Char('Field')
    item = fields.Char('Item')
    child = fields.Char('Child Field')
    inline = fields.Boolean('Inline')

    @handle_endpoint_errors
    def render(self):
        (
            _tab, stored, view, renderer, _Parent, parent_field, _endpoint,
            ) = relation_source(
                self.engine, self.tab, self.record, self.field)
        definition = view.get('fields', {}).get(self.field, {})
        attributes = field_attributes(view, self.field)
        values = decode_value(stored.get('values', {}))
        relation_values = list(values.get(self.field) or [])
        modes, state = renderer.x2many_state(
            stored, self.field, parent_field._type, attributes)
        relation_view, rows = renderer.x2many_rows(
            definition, attributes, relation_values, state,
            state.get('view', modes[0]), item_key=self.item)
        row = next((row for row in rows if row['key'] == self.item), None)
        if not row or row.get('deleted'):
            raise ValueError(_('Unknown related record'))
        Relation = Pool().get(definition['relation'])
        relation_definition = relation_view.get(
            'fields', {}).get(self.child)
        binary_field = Relation._fields.get(self.child)
        if (
                not relation_definition
                or not binary_field
                or binary_field._type != 'binary'):
            raise ValueError(_('Unknown binary field'))
        content = row['values'].get(self.child)
        if not isinstance(content, bytes) and row.get('id'):
            content = getattr(Relation(row['id']), self.child) or b''
        child_attributes = field_attributes(relation_view, self.child)
        filename_field = (
            child_attributes.get('filename')
            or relation_definition.get('filename')
            or getattr(binary_field, 'filename', None))
        filename = row['values'].get(filename_field)
        if not filename and filename_field and row.get('id'):
            filename = getattr(Relation(row['id']), filename_field, None)
        return self.engine.binary_download_response(
            content, binary_filename(
                relation_definition, filename,
                row['values'].get('rec_name') or self.child),
            inline=self.inline)


def state_component_response(endpoint, state):
    name = endpoint.component
    content = render_state_component(name, state, {
            'session': endpoint.session,
            'user': endpoint.session.system_user,
            'site': endpoint.site,
            })
    with div(
            id=dom_id('component', name),
            cls='vs-state-component',
            data_component=name) as wrapper:
        wrapper.add(content)
    return wrapper


class StateComponent(CassiniEndpoint):
    """Render a registered custom component from its persistent state."""
    'Cassini State Component'
    __name__ = 'cassini.state.component'
    _url = '/component/<string:component>'

    component = fields.Char('Component')

    def render(self):
        login = self.require_user()
        if login:
            return login
        state = self.engine.interface.component(self.component)
        return state_component_response(self, state)


class UpdateStateComponent(CassiniEndpoint):
    """Merge JSON state and return only the affected custom component."""
    'Update Cassini State Component'
    __name__ = 'cassini.update.state.component'
    _url = '/component/<string:component>/state'

    component = fields.Char('Component')
    payload = fields.Text('Payload')

    @handle_endpoint_errors
    def render(self):
        login = self.require_user()
        if login:
            return login
        try:
            values = json.loads(self.payload or '{}')
        except json.JSONDecodeError as exception:
            raise ValueError(_('Component state must be valid JSON')) from exception
        if not isinstance(values, dict):
            raise ValueError(_('Component state must be a JSON object'))
        engine = self.engine
        state = engine.interface.component(self.component)
        state.update(values)
        engine.save()
        return state_component_response(self, state)
