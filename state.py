import base64
import copy
import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from time import time_ns
from types import MappingProxyType

from dominate.tags import div
from trytond.cache import Cache
from trytond.model import ModelSQL, ModelView, Unique, fields
from trytond.modules.xgettext import _
from trytond.modules.voyager.voyager import Component
from trytond.pool import Pool
from trytond.pyson import PYSON, PYSONEncoder
from trytond.transaction import Transaction, without_check_access
from werkzeug.wrappers import Response

# Compare startup with the time a page/view was built, not with a worker
# ID. Requests can alternate between workers that were already running.
SERVER_STARTED = time_ns() // 1_000_000

# Use a content digest shared by all workers of the same deployment.
_MODULE = Path(__file__).parent
# Serve the same bytes we hashed, even during an in-place deployment.
ASSETS = {}
ASSET_VERSIONS = {}
_client_digest = hashlib.sha256()
for _path in [
        *sorted(_MODULE.glob('*.py')),
        *sorted((_MODULE / 'locale').glob('*.po')),
        *sorted((_MODULE / 'static').glob('*.css')),
        *sorted((_MODULE / 'static').glob('*.js')),
        ]:
    _data = _path.read_bytes()
    _client_digest.update(_data)
    if _path.suffix in {'.js', '.css'}:
        ASSETS[_path.name] = _data
        ASSET_VERSIONS[_path.name] = hashlib.sha256(_data).hexdigest()[:16]
CLIENT_VERSION = _client_digest.hexdigest()[:16]
STATE_VERSION = 1
WORKSPACE_SESSION_UNIQUE = (
    'cassini.msg_a_cassini_session_can_only_have_one_workspace_4bb90d57')
_WORKSPACE_CACHE = Cache(
    'cassini.workspace.session', duration=10 * 60, context=False)
# Match Dominate's literal attribute prefix. A leading word boundary
# scans every character of large text nodes, including message bodies.
_HTMX_ATTRIBUTE = re.compile(r' hx_([a-z_]+)(?==")')


def normalize_htmx_markup(markup):
    """Translate Python-safe HTMX attribute names to their HTML spelling."""
    return _HTMX_ATTRIBUTE.sub(
        lambda match: ' hx-' + match.group(1).replace('_', '-'),
        markup)


def encode_value(value):
    """Return a JSON-safe representation which preserves Tryton value types."""
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, datetime):
        return {'__type__': 'datetime', 'value': value.isoformat()}
    if isinstance(value, date):
        return {'__type__': 'date', 'value': value.isoformat()}
    if isinstance(value, time):
        return {'__type__': 'time', 'value': value.isoformat()}
    if isinstance(value, timedelta):
        return {'__type__': 'timedelta', 'value': value.total_seconds()}
    # Char.size may be a PYSON object, unlike the already encoded x2many size.
    if isinstance(value, PYSON):
        return PYSONEncoder().encode(value)
    if isinstance(value, Decimal):
        return {'__type__': 'decimal', 'value': str(value)}
    if isinstance(value, bytes):
        return {
            '__type__': 'bytes',
            'value': base64.b64encode(value).decode('ascii'),
            }
    if isinstance(value, tuple):
        return {
            '__type__': 'tuple',
            'value': [encode_value(item) for item in value],
            }
    if isinstance(value, set):
        return {
            '__type__': 'set',
            'value': [encode_value(item) for item in value],
            }
    if isinstance(value, list):
        return [encode_value(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key): encode_value(item)
            for key, item in value.items()
            }
    if hasattr(value, 'id') and hasattr(value, '__name__'):
        return {
            '__type__': 'record',
            'model': value.__name__,
            'id': value.id,
            }
    return value


def decode_value(value):
    """Restore a value produced by :func:`encode_value`."""
    if value is None or type(value) in (str, int, float, bool):
        return value
    # fields.Dict freezes sequences as tuples when values leave its cache.
    # InterfaceState is intentionally mutable, so normalise those tuples at
    # the storage boundary. Explicit tuple values use the tagged form below.
    if isinstance(value, (tuple, list)):
        return [decode_value(item) for item in value]
    if not isinstance(value, (dict, MappingProxyType)):
        return value
    type_ = value.get('__type__')
    if type_ == 'datetime':
        return datetime.fromisoformat(value['value'])
    if type_ == 'date':
        return date.fromisoformat(value['value'])
    if type_ == 'time':
        return time.fromisoformat(value['value'])
    if type_ == 'timedelta':
        return timedelta(seconds=value['value'])
    if type_ == 'decimal':
        return Decimal(value['value'])
    if type_ == 'bytes':
        return base64.b64decode(value['value'])
    if type_ == 'tuple':
        return tuple(decode_value(item) for item in value['value'])
    if type_ == 'set':
        return {decode_value(item) for item in value['value']}
    if type_ == 'record':
        from trytond.pool import Pool
        return Pool().get(value['model'])(value['id'])
    return {
        key: decode_value(item)
        for key, item in value.items()
        }


def empty_state():
    return {
        'version': STATE_VERSION,
        'active_tab': None,
        'tabs': [],
        'components': {},
        'preferences_open': False,
        'notice': None,
        }


class InterfaceState:
    """Mutable, UI-agnostic workspace document.

    The class deliberately knows nothing about Tryton XML views. Custom web
    applications may use ``components`` only and still obtain the same
    persistence and fragment update semantics as the Sao-compatible client.
    """

    def __init__(self, data=None):
        self.data = data if data is not None else empty_state()
        self.data.setdefault('version', STATE_VERSION)
        self.data.setdefault('tabs', [])
        self.data.setdefault('components', {})
        self.data.setdefault('active_tab', None)
        for tab in self.tabs:
            if tab.get('kind') == 'window':
                if tab.get('exclude_field'):
                    tab['exclude_fields'] = [tab.pop('exclude_field')]
                for record in tab.get('records', {}).values():
                    if ('baseline' in record and record['baseline'] is None
                            and isinstance(record.get('values'), dict)):
                        record['baseline'] = record['values'].copy()

    @property
    def tabs(self):
        return self.data['tabs']

    @property
    def active_tab(self):
        tab_id = self.data.get('active_tab')
        return self.get_tab(tab_id) if tab_id else None

    def get_tab(self, tab_id):
        for tab in self.tabs:
            if tab['id'] == tab_id:
                return tab
            for tree in tab.get('document_trees', {}).values():
                if tree['id'] == tab_id:
                    return tree
        return None

    @property
    def auto_lock(self):
        shell = self.data['components'].get('shell', {})
        if shell.get('compact'):
            return shell.get('mobile_auto_lock', True)
        return shell.get('auto_lock', False)

    def is_locked(self, tab):
        if not self.auto_lock:
            return False
        # A relation dialog is part of the window that opened it.
        while tab and tab.get('relation_modal'):
            tab = self.get_tab(tab.get('return_tab'))
        return bool(tab and tab.get('kind') == 'window' and not tab.get('unlocked'))

    def window_access(self, tab):
        access = tab.get('access', {})
        if self.is_locked(tab):
            return dict(access, write=False, create=False, delete=False)
        return access

    def add_tab(self, values):
        tab = {
            'id': uuid.uuid4().hex,
            'title': values.get('title') or values.get('model') or 'Tryton',
            'kind': values.get('kind', 'window'),
            'dirty': False,
            }
        tab.update(values)
        self.tabs.append(tab)
        self.data['active_tab'] = tab['id']
        return tab

    def activate(self, tab_id):
        if not self.get_tab(tab_id):
            raise KeyError(_('Unknown tab %s') % tab_id)
        self.data['active_tab'] = tab_id

    def close(self, tab_id):
        index = next((
                index for index, tab in enumerate(self.tabs)
                if tab['id'] == tab_id), None)
        if index is None:
            return
        closed = self.tabs.pop(index)
        if self.data.get('active_tab') == tab_id:
            if (closed.get('kind') == 'wizard' and not closed.get('window')
                    and self.get_tab(closed.get('return_tab'))):
                self.data['active_tab'] = closed['return_tab']
            elif self.tabs:
                self.data['active_tab'] = self.tabs[
                    min(index, len(self.tabs) - 1)]['id']
            else:
                self.data['active_tab'] = None

    def column_visibility(self, view, tab):
        # Tabs opened before the preference was saved may have a cached view.
        preferences = self.data['components'].get('column_visibility', {})
        tree = str(view.get('view_id') or view.get('model'))
        return tab.get('column_visibility', {}) | preferences.get(tree, {})

    def component(self, key, default=None):
        components = self.data['components']
        if key not in components:
            components[key] = copy.deepcopy(default or {})
        return components[key]


class ExpandedTree(ModelSQL):
    'Cassini Expanded Tree'
    __name__ = 'cassini.expanded.tree'

    user = fields.Many2One('res.user', 'User', required=True, ondelete='CASCADE')
    tree = fields.Char('Tree', required=True)
    _expanded = Cache('cassini.expanded.tree', context=False)

    @classmethod
    def __setup__(cls):
        super().__setup__()
        table = cls.__table__()
        cls._sql_constraints += [
            ('user_tree_unique', Unique(table, table.user, table.tree),
                'cassini.msg_expanded_tree_unique'),
            ]

    @classmethod
    def is_expanded(cls, view):
        user = Transaction().user
        trees = cls._expanded.get(user)
        if trees is None:
            with without_check_access():
                trees = frozenset(r.tree for r in cls.search([('user', '=', user)]))
            cls._expanded.set(user, trees)
        return str(view.get('view_id') or view['model']) in trees

    @classmethod
    def toggle(cls, view):
        # Generated trees have no view ID and are specific to their model.
        tree = str(view.get('view_id') or view['model'])
        user = Transaction().user
        with without_check_access():
            rows = cls.search([('user', '=', user), ('tree', '=', tree)])
            if rows:
                cls.delete(rows)
            else:
                cls.create([{'user': user, 'tree': tree}])
        cls._expanded.clear()


class Workspace(ModelSQL, ModelView):
    'Cassini Workspace'
    __name__ = 'cassini.workspace'
    _order = [('id', 'ASC')]

    session = fields.Many2One(
        'www.session', 'Session', required=True, ondelete='CASCADE')
    user = fields.Many2One(
        'res.user', 'User', required=True, ondelete='CASCADE')
    window = fields.Char('Window', required=True)
    revision = fields.Integer('Revision', required=True)
    company_context = fields.Dict(None, 'Company Context')
    state = fields.Dict(None, 'State', required=True)

    @staticmethod
    def default_window():
        return 'main'

    @classmethod
    def __register__(cls, module_name):
        table = cls.__table_handler__(module_name)
        if not table.column_exist('window'):
            table.drop_constraint('session_unique')
        super().__register__(module_name)

    @classmethod
    def __setup__(cls):
        super().__setup__()
        table = cls.__table__()
        cls._sql_constraints += [
            ('session_window_unique', Unique(table, table.session, table.window),
                WORKSPACE_SESSION_UNIQUE),
            ]

    @staticmethod
    def default_state():
        return empty_state()

    @staticmethod
    def default_revision():
        return 0

    @classmethod
    def get(cls, session, user):
        window = Transaction().context.get('_cassini_window', 'main')
        key = (session.id, window)
        cached = _WORKSPACE_CACHE.get(key)
        if cached and cached[1] == user.id:
            return cls(cached[0])
        workspaces = cls.search([
                ('session', '=', session.id),
                ('window', '=', window),
                ], limit=1)
        if workspaces:
            workspace, = workspaces
            if workspace.user != user:
                workspace.company_context = None
                workspace.user = user
                workspace.state = empty_state()
                workspace.revision = workspace.revision + 1
                workspace.save()
            _WORKSPACE_CACHE.set(
                key, (workspace.id, user.id))
            return workspace
        if window != 'main':
            return None
        workspace = cls(
            window=window,
            session=session,
            user=user,
            state=empty_state(),
            revision=0)
        workspace.save()
        _WORKSPACE_CACHE.set(
            key, (workspace.id, user.id))
        return workspace

    @classmethod
    def delete(cls, workspaces):
        super().delete(workspaces)
        _WORKSPACE_CACHE.clear()

    def window_context(self):
        User = Pool().get('res.user')
        if 'company' not in User._fields:
            return {}
        user = User(self.user.id)
        selection = self.company_context
        if selection is None:
            selection = {'company': user.company.id if user.company else 0,
                'employee': user.employee.id if user.employee else None}
            self.company_context = selection
            self.save()
        company_filter = selection.get('company_filter', user.company_filter)
        company = selection.get('company') or None
        # Selecting all companies overrides the filter only until a company is chosen.
        if not company and selection.get('all_companies'):
            company_filter = 'all'
        employee = selection.get('employee')
        companies = {c.id: c for c in user.companies}
        employees = {e.id: e for e in user.employees}
        if ((company and company not in companies)
                or (not company and company_filter != 'all' and user.company)):
            # Never render cached records from a company no longer available.
            self.state = empty_state()
            company = user.company.id if user.company in companies.values() else None
            employee = None
            company_filter = user.company_filter
            selection = self.company_context = {'company': company or 0}
            self.save()
        context = {'company_filter': company_filter}
        if user.company != companies.get(company):
            user.company = companies.get(company)
            user.on_change_company()
            for name, value in user._default_values.items():
                if name in User._context_fields and name not in {
                        'company', 'employee', 'company_filter', 'language', 'groups'}:
                    context[name] = value
        for name in User.cassini_context_relations() & selection.keys():
            context[name] = selection[name] or None
            context[name + '.rec_name'] = None
        if employee not in employees or employees[employee].company != companies.get(company):
            employee = None
        context.update(company=company, employee=employee,
            _cassini_user=user.id,
            _companies=tuple(companies) if company_filter == 'all'
            else ((company,) if company else ()))
        for name, record in [('company', companies.get(company)),
                ('employee', employees.get(employee))]:
            context[name + '.rec_name'] = record.rec_name if record else None
        return context

    def interface(self):
        return InterfaceState(decode_value(self.state))

    def store(self, interface):
        # A clean row's baseline is identical to its values. Store it
        # once without dropping any of the rows loaded by a lazy tree.
        data = interface.data.copy()
        data['tabs'] = []
        for tab in interface.tabs:
            if tab.get('kind') == 'window' and tab.get('records'):
                tab = tab.copy()
                records = tab['records'].copy()
                for key, record in records.items():
                    if (not record.get('dirty') and not record.get('new')
                            and 'values' in record
                            and record.get('baseline') == record['values']):
                        records[key] = dict(record, baseline=None)
                tab['records'] = records
            data['tabs'].append(tab)
        self.state = encode_value(data)
        self.revision += 1
        self.save()

    def reset(self):
        self.state = empty_state()
        self.revision += 1
        self.save()


class StatefulComponent(Component):
    """Base Voyager component backed by the current persistent workspace."""
    'Stateful Component'
    __name__ = 'cassini.stateful.component'
    _cached = False

    component_id = fields.Char('Component ID')

    @property
    def workspace(self):
        if not self.session or not self.session.system_user:
            return None
        return Workspace.get(self.session, self.session.system_user)

    def get_component_state(self, default=None):
        workspace = self.workspace
        if not workspace:
            return copy.deepcopy(default or {})
        return workspace.interface().component(
            self.component_id or self.__name__, default)

    def update_component_state(self, values):
        workspace = self.workspace
        if not workspace:
            return
        interface = workspace.interface()
        interface.component(self.component_id or self.__name__).update(values)
        workspace.store(interface)

    def render(self):
        return div()


_STATE_COMPONENTS = {}


def register_state_component(name, renderer):
    """Register a reusable renderer for a custom, non-XML UI component."""
    if not name or not callable(renderer):
        raise ValueError(_('A component name and callable renderer are required'))
    _STATE_COMPONENTS[name] = renderer


def render_state_component(name, component_state, context=None):
    try:
        renderer = _STATE_COMPONENTS[name]
    except KeyError:
        raise ValueError(_('Unknown state component %s') % name)
    return renderer(component_state, context or {})


@dataclass
class Fragment:
    target: str
    content: object
    swap: str = 'outerHTML'

    def render(self, out_of_band=False):
        content = self.content
        if hasattr(content, 'render'):
            if out_of_band:
                content['hx-swap-oob'] = '%s:#%s' % (
                    self.swap, self.target)
            return normalize_htmx_markup(content.render(pretty=False))
        return str(content)


class FragmentResponse:
    """Build one HTMX response from one or more independently rendered parts."""

    @classmethod
    def response(
            cls, fragments, stream=False, status=200, headers=None,
            all_out_of_band=False):
        fragments = list(fragments)
        if not fragments:
            return Response('', status=status, headers=headers)

        def generate():
            for index, fragment in enumerate(fragments):
                yield fragment.render(
                    out_of_band=all_out_of_band or index > 0)

        if stream:
            headers = dict(headers or {})
            headers.setdefault('X-Accel-Buffering', 'no')
            return Response(
                generate(), status=status, headers=headers,
                content_type='text/html')
        return Response(
            ''.join(generate()), status=status, headers=headers,
            content_type='text/html')


def state_as_json(state):
    return json.dumps(
        encode_value(state), ensure_ascii=False, separators=(',', ':'))


def current_request():
    context = Transaction().context.get('voyager_context')
    # VoyagerContext inherits dict but stores request metadata on attributes;
    # the dictionary itself is empty and therefore false-y.
    return context.request if context is not None else None
