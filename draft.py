"""Message-bound Cassini interface operations and undo."""
from copy import deepcopy
import hashlib
import json
import re
import uuid
from xml.etree import ElementTree

from trytond.bus import Bus
from trytond.model import ModelSQL, fields
from trytond.pool import Pool, PoolMeta
from trytond.transaction import Transaction, check_access, without_check_access

from .engine import CassiniEngine, chat_view
from .state import decode_value, encode_value
from .widgets import WidgetRenderer


SENSITIVE = re.compile('password|secret|token|private_key|api_key', re.I)


def form_fields(renderer):
    tab = renderer.tab
    definitions = renderer.view['fields']

    def walk(node, locked=False):
        for child in node:
            name = child.get('name')
            definition = definitions.get(name, {})
            readonly, _, invisible = renderer.states(definition, child.attrib)
            if invisible:
                continue
            if child.tag != 'field':
                yield from walk(child, locked or readonly)
            elif (definition and name not in tab.get('exclude_fields', ())
                    and definition['type'] not in {'binary', 'dict'}
                    and child.get('widget') not in {'password', 'binary', 'image'}
                    and not SENSITIVE.search(name)):
                yield name, (definition, dict(child.attrib),
                    locked or readonly or WidgetRenderer.company_field(renderer.Model, name))
    return dict(walk(renderer.root))


class ChatWindow(ModelSQL):
    'Conversation Window'
    __name__ = 'cassini.chat.window'

    message = fields.Many2One('nantic.chat.message', 'Message',
        required=True, ondelete='CASCADE')
    title = fields.Char('Title', required=True)
    definition = fields.Text('Window Definition', required=True)

    @classmethod
    def for_conversation(cls, conversation, message=None):
        # The owner may use these links from any of their workspaces. Never
        # accept window definitions or record IDs from the browser.
        domain = [
            ('message.conversation', '=', conversation.id),
            ('message.conversation.create_uid', '=', Transaction().user),
            ('message.create_uid', '=', Transaction().user),
            ]
        if message:
            domain.append(('message', '=', message))
        result = {}
        with without_check_access():
            for link in cls.search(domain, order=[('id', 'ASC')]):
                result.setdefault(link.message.id, []).append((link.id, link.title))
        return result

    @staticmethod
    def open_window(engine, definition, conversation):
        pool = Pool()
        data = {}
        if menu := definition.get('menu'):
            if not pool.get('ir.ui.menu').search([('id', '=', menu)], limit=1):
                raise ValueError('Unknown menu item.')
            actions = pool.get('ir.action.keyword').get_keyword(
                'tree_open', ('ir.ui.menu', menu))
            if (not actions or actions[0]['type'] != 'ir.action.act_window'
                    or definition.setdefault('model', actions[0]['res_model'])
                    != actions[0]['res_model']):
                raise ValueError('Only window actions are supported.')
            action = dict(actions[0])
            data = {'model': 'ir.ui.menu', 'id': menu, 'ids': [menu]}
        model = definition['model']
        if not isinstance(model, str) or not model:
            raise ValueError('Expected a model.')
        agent = conversation.get_active_agent()
        if agent and not agent.has_model_permission(model, 'read'):
            raise ValueError('Model unavailable.')
        Model = engine.readable_model(model)
        if not menu:
            action = {'type': 'ir.action.act_window', 'res_model': model,
                'name': pool.get('ir.model').get_name(model)}
            if record := definition.get('record'):
                Model.read([record], ['id'])
                action['res_id'] = record
        if title := definition.get('title'):
            if not isinstance(title, str) or len(title) > 200:
                raise ValueError('Invalid title.')
            action['name'] = title
        if 'limit' in definition:
            limit = definition['limit']
            if type(limit) is not int or not 1 <= limit <= 1000:
                raise ValueError('Invalid limit.')
            action['limit'] = limit
        if 'domain' in definition:
            domain = definition['domain']
            if not isinstance(domain, list):
                raise ValueError('Expected a domain.')
            # Keep the menu's own domain when applying additional filters.
            action['pyson_search_value'] = domain
        if 'order' in definition:
            order = definition['order']
            if not isinstance(order, list) or not all(
                    isinstance(pair, list) and len(pair) == 2
                    and pair[0] in Model._fields and pair[1] in ('ASC', 'DESC')
                    for pair in order):
                raise ValueError('Invalid order.')
            action['pyson_order'] = order
        arches = {}
        specs = definition.get('views')
        if 'fields' in definition:
            names = definition['fields']
            if (specs is not None or not isinstance(names, list) or not names
                    or not all(isinstance(n, str) and n in Model._fields for n in names)):
                raise ValueError('Expected a list of model fields.')
            root = ElementTree.Element('tree')
            for name in names:
                ElementTree.SubElement(root, 'field', name=name)
            specs = [{'type': 'tree',
                'arch': ElementTree.tostring(root, encoding='unicode')}, 'form']
        if specs is not None:
            if not isinstance(specs, list) or not 1 <= len(specs) <= 2:
                raise ValueError('Expected tree and/or form views.')
            views = []
            for item in specs:
                if isinstance(item, str):
                    item = {'type': item}
                kind = item['type']
                identifier, arch = item.get('id'), item.get('arch')
                if kind not in ('tree', 'form') or any(v == kind for _, v in views):
                    raise ValueError('Invalid view.')
                if identifier is not None:
                    if (type(identifier) is not int or identifier <= 0
                            or arch is not None or not pool.get('ir.ui.view').search([
                                ('id', '=', identifier), ('model', '=', model),
                                ('type', '=', kind)], limit=1)):
                        raise ValueError('Invalid view ID.')
                if arch is not None:
                    if (not isinstance(arch, str) or len(arch) > 65536
                            or not chat_view(model, kind, arch)):
                        raise ValueError('Invalid view architecture.')
                    arches[kind] = arch
                views.append((identifier, kind))
            action['views'] = views
        return engine._open_window(action, data, {}, reuse=False, chat_arches=arches)


class ChatMessage(metaclass=PoolMeta):
    __name__ = 'nantic.chat.message'

    def _format(self, format_context=None):
        items = super()._format(format_context)
        if self.type == 'user' and Transaction().context.get('_cassini_chat'):
            for item in items:
                item['cassini_message'] = self.id
        return items


class Snapshot(ModelSQL):
    'Assistant Draft Snapshot'
    __name__ = 'cassini.draft.snapshot'

    workspace = fields.Many2One('cassini.workspace', 'Workspace',
        required=True, ondelete='CASCADE')
    message = fields.Many2One('nantic.chat.message', 'Message',
        required=True, ondelete='CASCADE')
    payload = fields.Dict(None, 'Snapshot', required=True)

    journal = fields.Dict(None, 'Undo')

    @classmethod
    def capture(cls, engine, tab, message):
        tabs = {}
        data = {}
        for window in engine.interface.tabs:
            if not regular(window):
                continue
            alias = 't%d' % (len(tabs) + 1)
            tabs[alias] = {
                'id': window['id'], 'title': window['title'],
                'model': window['model'], 'view': window.get('view_type'),
                'modified': bool(window.get('dirty')), 'stamp': stamp(window),
                'current': window.get('current_record')}
            if window is tab or window['id'] == (tab or {}).get('id'):
                data.update(cls.form(window) or {})
                data['active'] = alias
        data['tabs'] = tabs
        data['company'] = Transaction().context.get('company')
        with without_check_access():
            cls.create([{
                'workspace': engine.workspace.id, 'message': message,
                'payload': encode_value(data),
                }])

    @staticmethod
    def form(tab):
        key = tab.get('current_record')
        record = tab.get('records', {}).get(key)
        if (not record or tab.get('kind') != 'window'
                or tab.get('view_type') != 'form' or tab.get('relation_modal')
                or tab.get('resource_relation')
                or decode_value(tab.get('context', {})).get('_datetime')):
            return
        # A reload, save or discard replaces the record and invalidates
        # outstanding edits even if the database ID stays the same.
        record.setdefault('draft_identity', uuid.uuid4().hex)
        renderer = WidgetRenderer(tab, record, decode_value(tab['view']))
        available = form_fields(renderer)
        excluded = {name for name, field in Pool().get(tab['model'])._fields.items()
            if field._type == 'binary' or SENSITIVE.search(name)}
        excluded.update(node.get('name') for node in renderer.root.iter('field')
            if node.get('widget') == 'password' and node.get('name'))
        snapshot = {k: record.get(k) for k in ('id', 'new', 'dirty', 'draft_identity')}
        snapshot['values'] = {k: v for k, v in record.get('values', {}).items()
            if k in available and k not in excluded}
        return {
            'tab': tab['id'], 'key': key, 'model': tab['model'],
            'excluded': sorted(excluded), 'record': snapshot,
            'fields': {name: {
                'type': definition['type'],
                'relation': definition.get('relation'),
                'readonly': readonly,
                } for name, (definition, _, readonly) in available.items()},
            }

    @classmethod
    def for_message(cls, message):
        if (not message or not Transaction().user
                or Transaction().context.get('nantic_chat_database')):
            return
        with without_check_access():
            rows = cls.search([
                ('message', '=', message.id),
                ('message.create_uid', '=', Transaction().user),
                ('workspace.user', '=', Transaction().user),
                ], limit=1)
            if rows:
                return rows[0]

    def undo(self, engine):
        ui = engine.interface
        if (self.workspace.id != engine.workspace.id
                or self.workspace.user.id != Transaction().user
                or ui.data.get('assistant_change', {}).get('id') != self.id):
            raise ValueError('This change is no longer available.')
        with without_check_access():
            journal = decode_value(self.journal)
        if not journal:
            raise ValueError('This change is no longer available.')
        for key, expected in journal['after'].items():
            if stamp(ui.get_tab(key)) != expected:
                raise ValueError('A changed tab has since been edited or saved.')
        for key, previous in journal['before'].items():
            if previous and not engine.can_read_tab(previous):
                raise ValueError('Tab no longer available.')
        active = ui.data.get('active_tab')
        for key in journal['before']:
            ui.close(key)
        for index, key in enumerate(journal['order']):
            previous = journal['before'].get(key)
            if previous:
                ui.tabs.insert(index, previous)
        if active == journal.get('last_active') or not ui.get_tab(active):
            active = journal.get('active')
        if ui.get_tab(active):
            ui.activate(active)
        elif not ui.active_tab and ui.tabs:
            ui.activate(ui.tabs[0]['id'])
        ui.data.pop('assistant_change', None)
        with without_check_access():
            type(self).write([self], {'journal': None})
            engine.workspace.store(ui)


def regular(tab):
    return (tab.get('kind') == 'window' and not tab.get('relation_modal')
        and not tab.get('resource_relation') and not tab.get('relation_draft')
        and not decode_value(tab.get('context', {})).get('_datetime'))


def stamp(tab):
    if not tab:
        return None
    # Ignore scroll, lazy loading, selection and other presentation changes.
    edits = {key: (row.get('values'), row.get('dirty'), row.get('deleted'),
            row.get('relation_translations')) for key, row in tab.get('records', {}).items()
        if row.get('new') or row.get('dirty') or row.get('deleted')}
    return hashlib.sha256(json.dumps(encode_value(edits),
        sort_keys=True, default=str).encode()).hexdigest()


def draft_context(conversation, data, record, names=None):
    from trytond.modules.nantic_connection.chat_tools import sanitize_wizard_value

    model = data['model']
    pool = Pool()
    Model = pool.get(model)
    agent = conversation.get_active_agent()
    if agent and not agent.has_model_permission(model, 'read'):
        raise ValueError('Draft unavailable.')
    with check_access():
        pool.get('ir.model.access').check(model)
        if record.get('id'):
            Model.read([record['id']], ['id'])
        values = decode_value(record['values'])
        result = {}
        for name, definition in data['fields'].items():
            if names is not None and name not in names:
                continue
            if name not in Model._fields or not pool.get(
                    'ir.model.field.access').check(model, [name], raise_exception=False):
                continue
            value = values.get(name)
            relation = definition.get('relation')
            if definition['type'] == 'reference' and value:
                relation = str(value).split(',')[0]
            if relation and (not pool.get('ir.model.access').check(
                    relation, raise_exception=False)
                    or (agent and not agent.has_model_permission(relation, 'read'))):
                continue
            kind = definition['type']
            if kind in {'many2one', 'one2one'} and isinstance(value, (tuple, list)):
                value = value[0] if value else None
            if kind in {'many2many', 'one2many'}:
                if not relation:
                    continue
                rows = value or []
                ids = {item.get('id') if isinstance(item, dict) else item for item in rows}
                ids.discard(None)
                Target = pool.get(relation)
                if ids:
                    Target.read(list(ids), ['id'])
                # Clean rows only need a tag. Inline edits and new rows also
                # carry scalar fields that cannot be read from the database.
                children = []
                for item in rows:
                    identifier = item.get('id') if isinstance(item, dict) else item
                    tag = sanitize_wizard_value(identifier, definition,
                        conversation=conversation) if identifier else None
                    if not isinstance(item, dict):
                        children.append(tag)
                        continue
                    changes = item.get('values', {}) if identifier else item
                    fields_ = {k: v for k, v in changes.items()
                        if k in Target._fields and k != 'id' and not SENSITIVE.search(k)
                        and Target._fields[k]._type in {'char', 'text', 'selection',
                            'date', 'datetime', 'time', 'integer', 'float', 'numeric',
                            'timedelta', 'boolean'}
                        and pool.get('ir.model.field.access').check(
                            relation, [k], raise_exception=False)}
                    children.append({'id': tag, 'values': fields_})
                result[name] = children
                continue
            result[name] = sanitize_wizard_value(
                value, definition, conversation=conversation)
    return json.dumps({
        'model': model, 'is_new': bool(record.get('new')),
        'modified': bool(record.get('dirty')),
        'modified_fields': sorted(set(record.get('dirty', ())).intersection(result)),
        'readonly': [k for k in result if data['fields'][k]['readonly']],
        'values': result,
        }, ensure_ascii=False, default=str)


class Conversation(metaclass=PoolMeta):
    __name__ = 'nantic.chat.conversation'

    @classmethod
    def get_available_tools(cls):
        from trytond.modules.nantic_connection.chat_tools import Interface
        tools = super().get_available_tools()
        tools[Interface.name] = Interface
        return tools

    def get_tools(self):
        from trytond.modules.nantic_connection.chat_tools import (
            Interface, get_latest_context_message)
        tools = super().get_tools()
        # Only Cassini's own interface requires an open draft.
        if tools.get('interface') is not Interface:
            return tools
        if ('user_context' not in tools
                or not Pool().get('cassini.draft.snapshot').for_message(
                    get_latest_context_message(self))):
            tools.pop('interface', None)
        return tools

    def get_draft_context(self, message):
        snapshot = Pool().get('cassini.draft.snapshot').for_message(message)
        if snapshot:
            data = decode_value(snapshot.payload)
            agent = self.get_active_agent()
            tabs = {}
            for alias, info in data['tabs'].items():
                model = info['model']
                if ((not agent or agent.has_model_permission(model, 'read'))
                        and Pool().get('ir.model.access').check(
                            model, raise_exception=False)):
                    tabs[alias] = {k: v for k, v in info.items() if k not in ('id', 'stamp', 'current')}
            result = {'tabs': tabs, 'active': data.get('active')}
            if 'record' in data:
                result['form'] = json.loads(draft_context(self, data, data['record']))
            return json.dumps(result, ensure_ascii=False)

    def apply_interface(self, operations):
        from trytond.modules.nantic_connection.chat_tools import get_latest_context_message

        pool = Pool()
        Snapshot = pool.get('cassini.draft.snapshot')
        message = get_latest_context_message(self)
        snapshot = Snapshot.for_message(message)
        if (not snapshot or self.execution_state == 'wait_confirmation'
                or not {'user_context', 'interface'} <= self.get_tools().keys()):
            raise ValueError('No interface for this request.')
        if not isinstance(operations, list) or not 1 <= len(operations) <= 50:
            raise ValueError('Expected 1 to 50 operations.')
        if operations == [{'action': 'help'}]:
            from trytond.modules.nantic_connection.chat_tools import Interface
            return Interface.definition()['function']['description']
        if operations == [{'action': 'inspect'}]:
            return self.get_draft_context(message)
        with Transaction().new_transaction() as transaction, check_access():
            with without_check_access():
                engine = BatchEngine(pool.get('cassini.workspace')(snapshot.workspace.id))
                current = Snapshot(snapshot.id)
                if (current.workspace.id != engine.workspace.id
                        or engine.user.id != transaction.user):
                    raise ValueError('Workspace unavailable.')
                batch = Batch(engine, current, self)
            with transaction.set_context(engine.context()):
                return batch.run(operations)


class BatchEngine(CassiniEngine):
    def save(self):
        # The entire message batch is persisted once, after validation.
        pass


class Batch:
    def __init__(self, engine, snapshot, conversation):
        self.engine = engine
        self.ui = engine.interface
        self.snapshot = snapshot
        self.conversation = conversation
        self.data = decode_value(snapshot.payload)
        self.journal = decode_value(snapshot.journal) or {
            'order': [t['id'] for t in self.ui.tabs],
            'active': self.ui.data.get('active_tab'), 'before': {}, 'after': {},
            'targets': {},
            'aliases': {a: t['id'] for a, t in self.data['tabs'].items()}}
        self.aliases = self.journal['aliases']
        self.default = self.data.get('active')
        self.effect = {}
        self.touched = set()

    def run(self, operations):
        tx = Transaction()
        marker = self.ui.data.get('assistant_change', {})
        if (self.data.get('company') != tx.context.get('company')
                or (self.journal['after'] and marker.get('id') != self.snapshot.id)
                or (self.ui.active_tab and not regular(self.ui.active_tab))):
            raise ValueError('Workspace changed or busy.')
        counter = tx.counter
        if operations == [{'action': 'undo'}]:
            self.snapshot.undo(self.engine)
            result = 'Changes undone.'
        else:
            for key, expected in self.journal['after'].items():
                if stamp(self.ui.get_tab(key)) != expected:
                    raise ValueError('This draft is no longer available.')
            for op in operations:
                if not isinstance(op, dict):
                    raise ValueError('Invalid operation.')
                self.apply(op)
            if tx.counter != counter:
                raise ValueError('Unexpected write during interface operation.')
            self.journal['last_active'] = self.ui.data.get('active_tab')
            revision = uuid.uuid4().hex
            self.ui.data['assistant_change'] = {
                'id': self.snapshot.id, 'revision': revision,
                'conversation': self.conversation.identifier,
                'after': self.journal['after'].copy(), **self.effect}
            with without_check_access(), tx.set_context(nantic_chat_conversation=None):
                SnapshotModel = type(self.snapshot)
                if marker and marker['id'] != self.snapshot.id:
                    previous = SnapshotModel.search([
                        ('workspace', '=', self.engine.workspace.id),
                        ('id', '=', marker['id'])])
                    if previous:
                        SnapshotModel.write(previous, {'journal': None})
                Window = Pool().get('cassini.chat.window')
                for key, definition in self.journal.get('windows', {}).items():
                    tab = self.ui.get_tab(key)
                    if not tab or key not in self.touched:
                        continue
                    values = {'title': tab['title'], 'definition': json.dumps(encode_value(definition))}
                    if tab.get('chat_window'):
                        Window.write([Window(tab['chat_window'])], values)
                    else:
                        link, = Window.create([dict(values, message=self.snapshot.message.id)])
                        tab['chat_window'] = link.id
                    self.ui.data['assistant_change']['message'] = self.snapshot.message.id
                if (self.journal.get('windows') and all(
                        k in self.journal['windows'] and self.ui.get_tab(k)
                        and not self.ui.get_tab(k).get('dirty')
                        for k in self.journal['before'])):
                    self.ui.data['assistant_change']['windows_only'] = True
                SnapshotModel.write([self.snapshot], {'journal': encode_value(self.journal)})
                self.engine.workspace.store(self.ui)
            result = json.dumps(self.results(), ensure_ascii=False)
        Bus.publish(f'user:{tx.user}', {
            'type': 'cassini-draft', 'workspace': self.engine.workspace.id,
            'revision': self.ui.data.get('assistant_change', {}).get('revision', '')})
        return result

    def results(self):
        result = {}
        for alias, key in self.aliases.items():
            if key not in self.touched:
                continue
            tab = self.ui.get_tab(key)
            if not tab:
                result[alias] = 'closed'
                continue
            info = result[alias] = {'model': tab['model'], 'view': tab['view_type'],
                'active': tab is self.ui.active_tab, 'count': tab.get('count')}
            data = Snapshot.form(tab) if self.touched_records(key) else None
            if data:
                info['form'] = json.loads(draft_context(
                    self.conversation, data, data['record']))
        return result

    def touched_records(self, key):
        return key == self.data.get('tab') or self.journal['before'].get(key) is None

    def access(self, model, mode='read'):
        if not isinstance(model, str) or not model:
            raise ValueError('Expected a model name.')
        agent = self.conversation.get_active_agent()
        if agent and not agent.has_model_permission(model, mode):
            raise ValueError('Model unavailable.')
        Pool().get('ir.model.access').check(model, mode)
        return self.engine.readable_model(model)

    def reference(self, value, relation=None):
        from trytond.modules.nantic_connection.chat import runtime_reference_value
        from trytond.modules.nantic_connection.chat_tools import PROVISIONAL_RECORD_CONTEXT_KEY
        Reference = Pool().get('nantic.chat.reference')
        if not isinstance(value, str):
            raise ValueError('Expected a record tag.')
        tag = Reference.normalize_llm_id(value)
        context = Transaction().context
        runtime = context.get('nantic_chat_runtime_reference_ids', {})
        pair = runtime_reference_value(runtime.get(tag))
        if not pair:
            ref = Reference.get_by_llm_id(tag, conversation=self.conversation)
            if ref:
                pair = (ref.reference_model, ref.reference_id)
        if (not pair or not pair[0] or (relation and pair[0] != relation)
                or '%s:%s' % pair in context.get(PROVISIONAL_RECORD_CONTEXT_KEY, ())):
            raise ValueError('Expected a confirmed record tag.')
        self.access(pair[0]).read([pair[1]], ['id'])
        return pair

    def apply(self, op):
        action = op['action']
        engine = self.engine
        if action == 'open':
            alias = op.get('as', 't%d' % (len(self.aliases) + 1))
            if alias in self.aliases or not re.fullmatch('[a-zA-Z][a-zA-Z0-9_]{0,40}', alias):
                raise ValueError('Expected a new tab alias.')
            definition = {k: op[k] for k in (
                'title', 'fields', 'views', 'domain', 'order', 'limit') if k in op}
            if 'menu' in op:
                _, definition['menu'] = self.reference(op['menu'], 'ir.ui.menu')
            else:
                model = op.get('model')
                if op.get('record'):
                    model, definition['record'] = self.reference(op['record'], model)
                definition['model'] = model
            tab = ChatWindow.open_window(engine, definition, self.conversation)
            self.journal.setdefault('windows', {})[tab['id']] = definition
            key = self.aliases[alias] = tab['id']
            self.default = alias
            self.journal['before'][key] = None
        else:
            alias = op.get('tab', self.default)
            key = self.aliases[alias]
            tab = self.ui.get_tab(key)
            original = self.data['tabs'].get(alias, {})
            expected = self.journal['after'].get(key, original.get('stamp'))
            if (not tab or not regular(tab) or stamp(tab) != expected
                    or not engine.can_read_tab(tab)):
                raise ValueError('This draft is no longer available.')
            self.access(tab['model'])
            if action not in ('activate', 'close'):
                target = self.journal['targets'].get(key, original.get('current'))
                if target != tab.get('current_record'):
                    raise ValueError('The selected record changed.')
            if key not in self.journal['before']:
                if key == self.data.get('tab'):
                    row = tab['records'].get(tab.get('current_record'), {})
                    if row.get('draft_identity') != self.data['record']['draft_identity']:
                        raise ValueError('This draft is no longer available.')
                self.journal['before'][key] = deepcopy(tab)
            with Transaction().set_context(engine.context(decode_value(tab.get('context', {})))):
                self.change(tab, op)
        definition = self.journal.get('windows', {}).get(key)
        if definition and action == 'search':
            definition['domain'] = decode_value(tab['search_domain'])
        if definition and action == 'sort':
            definition['order'] = decode_value(tab['order'])
        self.touched.add(key)
        self.journal['targets'][key] = tab.get('current_record')
        self.journal['after'][key] = stamp(self.ui.get_tab(key))

    def change(self, tab, op):
        key = tab['id']
        action = op['action']
        engine = self.engine
        if action == 'activate':
            self.ui.activate(key)
        elif action in {'set', 'add', 'remove', 'move', 'focus', 'highlight', 'page'}:
            self.edit(tab, op)
        elif tab.get('dirty'):
            raise ValueError('Save or discard this draft first.')
        elif action == 'close':
            self.ui.close(key)
        elif action == 'new':
            self.access(tab['model'], 'create')
            if not tab.get('access', {}).get('create', True):
                raise ValueError('Read-only tab.')
            if tab['view_type'] != 'form':
                engine.switch_view(key, 'form')
            engine.new_record(key)
        elif action == 'switch':
            engine.switch_view(key, op['view'])
        elif action == 'search':
            text = op.get('text', '')
            if 'domain' in op:
                text = engine.search_domain_text(tab, decode_value(tab['view']), op['domain'])
            engine.search(key, text)
        elif action == 'sort':
            field = op['field']
            engine.update_tree_order(self.access(tab['model']),
                decode_value(tab['view']), tab, field)
            if 'direction' in op:
                if op['direction'] not in ('ASC', 'DESC'):
                    raise ValueError('Invalid direction.')
                tab['order'] = encode_value([(field, op['direction'])])
            tab['offset'] = 0
            engine.load_tab(tab)
        elif action == 'select' and tab['view_type'] == 'tree':
            keys = [str(self.reference(tag, tab['model'])[1]) for tag in op['records']]
            engine.select_record(key, keys[0], selection=keys)
        else:
            raise ValueError('Unsupported interface operation.')

    def edit(self, tab, op):
        data = Snapshot.form(tab)
        if not data:
            raise ValueError('Select a form record first.')
        record = tab['records'][data['key']]
        action = op['action']
        if action in ('page', 'focus', 'highlight'):
            self.reveal(tab, record, op)
            return
        mode = 'create' if record.get('new') else 'write'
        self.access(tab['model'], mode)
        if not tab.get('access', {}).get(mode, True):
            raise ValueError('Draft is read-only.')
        values = op['values'] if action == 'set' else {op['field']: None}
        if not isinstance(values, dict) or not values:
            raise ValueError('Expected field values.')
        for name, value in values.items():
            renderer = WidgetRenderer(tab, record, decode_value(tab['view']))
            available = form_fields(renderer)
            if name not in available or available[name][2]:
                raise ValueError('Field unavailable: ' + name)
            definition, attrs, _ = available[name]
            Pool().get('ir.model.field.access').check(tab['model'], [name], mode)
            if action == 'set':
                value = self.scalar(definition, value)
            else:
                value = self.relation(renderer, definition, attrs, op)
            record, affected = self.engine.update_field(
                tab['id'], data['key'], name, value, attrs, persist=False)
            protected = affected.intersection(data['excluded'])
            # Office regenerates a read-only HTML preview from the text.
            # Only allow this side effect, never a direct binary edit.
            if (tab['model'] == 'ir.attachment' and name == 'content'
                    and action == 'set' and record['values'].get('type') == 'text'
                    and 'content_preview' in protected):
                preview = renderer.Model._fields['content_preview']
                if (isinstance(preview, fields.Function) and not preview.setter
                        and preview.getter == 'on_change_with_content_preview'):
                    protected.remove('content_preview')
            if protected:
                raise ValueError('This change affects a protected field.')
            if action != 'set':
                record['values'][name] = encode_value(value)

    def scalar(self, definition, value):
        kind = definition['type']
        if kind not in {'char', 'text', 'selection', 'boolean', 'integer',
                'numeric', 'float', 'date', 'datetime', 'time', 'timedelta',
                'many2one', 'reference'} or isinstance(value, (dict, list)):
            raise ValueError('Unsupported field value.')
        if value is None:
            return ''
        if kind == 'boolean':
            if str(value).lower() not in ('true', 'false'):
                raise ValueError('Expected true or false.')
            return str(value).lower()
        if kind in ('many2one', 'reference') and value != '':
            model, identifier = self.reference(value, definition.get('relation'))
            if kind == 'many2one':
                return identifier
            if model not in dict(definition.get('selection') or []):
                raise ValueError('Invalid reference model.')
            return f'{model},{identifier}'
        if (kind == 'selection' and value
                and isinstance(definition.get('selection'), (list, tuple))
                and str(value) not in {str(k) for k, _ in definition['selection']}):
            raise ValueError('Invalid selection.')
        return str(value)

    def relation(self, renderer, definition, attrs, op):
        kind = definition['type']
        if kind not in ('one2many', 'many2many'):
            raise ValueError('Expected a relation list.')
        model = definition['relation']
        Target = self.access(model)
        record = renderer.record
        name = op['field']
        rows = list(decode_value(record['values']).get(name) or [])
        _, state = renderer.x2many_state(record, name, kind, attrs)
        action = op['action']
        if action == 'add':
            if kind == 'many2many':
                _, identifier = self.reference(op['record'], model)
                if identifier in rows or not Target.search([
                        ('id', '=', identifier), renderer.relation_domain(definition)], limit=1):
                    raise ValueError('Invalid related record.')
                rows.append(identifier)
            else:
                self.access(model, 'create')
                if str(attrs.get('create', '1')).lower() in ('0', 'false', 'no'):
                    raise ValueError('Creation unavailable.')
                rows.append(self.child(renderer, definition, attrs, op))
            index = len(rows) - 1
        else:
            index = op['index']
            if not isinstance(index, int) or not 0 <= index < len(rows):
                raise ValueError('Invalid row index.')
            row = rows.pop(index)
            if action == 'remove':
                if str(attrs.get('delete', '1')).lower() in ('0', 'false', 'no'):
                    raise ValueError('Removal unavailable.')
                if kind == 'one2many' and (not isinstance(row, dict) or row.get('id')):
                    self.access(model, 'delete')
                state.setdefault('deleted', []).append(row)
                index = min(index, len(rows) - 1)
            else:
                from .views import parse_architecture
                self.access(model, 'write')
                view = renderer.x2many_view(definition, attrs, 'tree')
                sequence = parse_architecture(view).get('sequence')
                index = op['to']
                if (kind != 'one2many' or not sequence or sequence not in Target._fields
                        or not isinstance(index, int) or not 0 <= index <= len(rows)):
                    raise ValueError('Invalid move.')
                Pool().get('ir.model.field.access').check(model, [sequence], 'write')
                rows.insert(index, row)
                for pos, item in enumerate(rows):
                    if not isinstance(item, dict):
                        item = rows[pos] = {'id': item}
                    values = item.setdefault('values', {}) if item.get('id') else item
                    values[sequence] = (pos + 1) * 10
        state['current'] = renderer.x2many_item_key(rows[index], index) if rows else None
        state['selected'] = [state['current']] if rows else []
        return rows

    def child(self, renderer, definition, attrs, op):
        # Use the same on_change path as the relation dialog. A temporary
        # window supplies the inverse parent without persisting a child.
        name = op['field']
        view = renderer.x2many_view(definition, attrs, 'form')
        values = self.engine.new_relation_values(
            renderer.tab, renderer.record, renderer, definition,
            renderer.Model._fields[name], view)
        inverse = definition.get('relation_field') or renderer.Model._fields[name].field
        values.pop(inverse, None)
        key = 'new-' + uuid.uuid4().hex
        row = {'key': key, 'new': True, 'id': None, 'values': encode_value(values),
            'baseline': {}, 'dirty': sorted(values)}
        tab = {'kind': 'window', 'id': uuid.uuid4().hex, 'model': definition['relation'],
            'view': encode_value(view), 'view_type': 'form', 'current_record': key,
            'records': {key: row}, 'exclude_fields': [inverse],
            'context': renderer.tab.get('context', {})}
        self.ui.tabs.append(tab)
        try:
            tab['relation_origin'] = {'tab': renderer.tab['id'], 'record': renderer.record['key']}
            tab['relation_parent_field'] = inverse
            tab['relation_draft'] = True
            self.edit(tab, {'action': 'set', 'values': op['values']})
            values = decode_value(row['values'])
            values.pop(inverse, None)
            return dict(values, __key__=key)
        finally:
            self.ui.close(tab['id'])

    def reveal(self, tab, record, op):
        renderer = WidgetRenderer(tab, record, decode_value(tab['view']))
        name = op.get('field')
        if op['action'] != 'page' and name not in form_fields(renderer):
            raise ValueError('Unknown form field.')

        def walk(node, path=()):
            if node.tag == 'field' and name and node.get('name') == name:
                return True
            visible = 0
            for index, child in enumerate(node):
                if renderer.states({}, dict(child.attrib))[2]:
                    continue
                page = child.tag == 'page'
                if ((page and op['action'] == 'page'
                        and op['page'] in (child.get('name'), child.get('string')))
                        or walk(child, path + (index,))):
                    if page:
                        self.engine.switch_page(tab['id'], 'n-' + '-'.join(map(str, path)), visible)
                    return True
                if page:
                    visible += 1
            return False
        if not walk(renderer.root):
            raise ValueError('Unknown page or field.')
        self.ui.activate(tab['id'])
        self.effect = {'action': op['action'], 'field': name, 'tab': tab['id']}
