import base64
import json
import math
import mimetypes
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import cached_property
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit
from xml.etree import ElementTree

from dominate.tags import (
    a, button, datalist, div, iframe, img, input_, label, object_, option,
    select, span, textarea, ul)
from trytond import __series__
from trytond.model import DictSchemaMixin, fields
from trytond.model.exceptions import AccessError
from trytond.modules.xgettext import _
from trytond.pool import Pool
from trytond.protocols.jsonrpc import JSONEncoder
from trytond.pyson import PYSONDecoder
from trytond.tools import timezone
from trytond.tools.domain_inversion import (
    concat, domain_inversion, eval_domain, extract_reference_models, filter_leaf,
    is_leaf, localize_domain, parse as parse_domain, prepare_reference_domain,
    unique_value)
from trytond.transaction import (
    Transaction, check_access, inactive_records, without_check_access)

from .icons import icon, list_layout_icon, password_icon, toolbox_icon
from .markdown_view import markdown_div
from .search import date_format, domain_defaults, format_timedelta, to_local_datetime
from .state import decode_value, encode_value


TRYTON_SERIES = tuple(map(int, __series__.split('.')))


def image_url(url, attributes, size):
    # Tryton serves relative images from the web root, even on nested tabs.
    url = urljoin('/', url)
    parameter = attributes.get('url_size')
    if not parameter:
        return url
    parts = urlsplit(url)
    query = [(key, value) for key, value in parse_qsl(
        parts.query, keep_blank_values=True) if key != parameter]
    query.append((parameter, size))
    return parts._replace(query=urlencode(query)).geturl()


def dict_keys(definition, context, names, query=None, limit=None, *, screen_domain=None):
    """Fetch existing entries (including inactive ones) or available keys."""
    if query is None and not names:
        return []
    Schema = Pool().get(definition['schema_model'])
    decoder = PYSONDecoder(context)
    domain = definition.get('domain') or []
    extra = definition.get('context') or {}
    if isinstance(domain, str):
        domain = decoder.decode(domain)
    if screen_domain:
        domain = concat(localize_domain(screen_domain), domain)
    if isinstance(extra, str):
        extra = decoder.decode(extra)
    with Transaction().set_context(dict(context['context'], **extra)), check_access():
        if query is None:
            keys = Schema.search_get_keys([
                    ('name', 'in', list(names)), domain])
            return [key for key in keys if key['name'] in names]
        if not issubclass(Schema, DictSchemaMixin):
            # Virtual schemas such as BABI expose keys without a search API.
            return [key for key in Schema.search_get_keys(domain)
                if key['name'] not in names
                and query.casefold() in key['string'].casefold()][:limit]
        domain = [domain, ('name', 'not in', list(names))]
        if query:
            domain.append(('rec_name', 'ilike', '%' + query + '%'))
        # Choices need no selection translations, digits or validation rules.
        return Schema.search_read(domain, limit=limit,
            fields_names=['name', 'string', 'help'])


def invalid_dict_key(key, values):
    return key.get('domain') and not eval_domain(
        PYSONDecoder().decode(key['domain']), values)


def binary_filename(definition, filename, fallback=None):
    """Strip the configured extension on upload and append it on download."""
    extension = (definition.get('filename_ext') or '').lstrip('.')
    name = filename or fallback
    if not extension or not name:
        return name
    suffix = '.' + extension
    if name.lower().endswith(suffix.lower()):
        return name[:-len(suffix)] if fallback is None else name
    return name if fallback is None else name + suffix


def restore_empty_binaries(Model, rows, names):
    """Older size reads conflate SQL NULL and empty blobs."""
    if TRYTON_SERIES >= (8, 2):
        return
    for name in names:
        field = Model._fields.get(name)
        if not isinstance(field, fields.Binary) or field.file_id:
            continue
        ambiguous = {row['id']: row for row in rows if row.get(name) == 0}
        if ambiguous:
            for record in Model.search([
                    ('id', 'in', list(ambiguous)), (name, '!=', None)]):
                ambiguous[record.id][name] = b''


def list_layout_picker(tab, view, field=None):
    transaction = Transaction()
    key = [transaction.database.name, transaction.user, tab['model'],
        tab.get('action_id'), view.get('view_id')]
    if field:
        key.append(field)
    with label(cls='vs-icon-button vs-list-layout', title=_('List layout')):
        list_layout_icon()
        with select(aria_label=_('List layout'), data_layout_key=json.dumps(key)):
            option(_('Record name only'), value='name')
            option(_('Table'), value='table')
            option(_('Cards'), value='cards')


class TreeHierarchy:
    """Group loaded rows in the same sibling order for display and counters."""

    def __init__(self, order, records, child_field):
        self.children = {}
        self.branches = set()
        self.parents = {}
        positions = {
            key: index for index, key in enumerate(order)}
        for key in order:
            children_ids = decode_value(
                records[key].get('values', {}).get(child_field)) or []
            if children_ids:
                self.branches.add(key)
            keys = sorted([
                str(record_id)
                for record_id in children_ids
                if str(record_id) in records
                ], key=lambda child: positions.get(child, len(order)))
            self.children[key] = keys
            for index, child in enumerate(keys):
                self.parents.setdefault(child, (key, index))
        self.roots = [key for key in order if key not in self.parents]
        if not self.roots:
            self.roots = list(order)
        self.root_indexes = {key: i for i, key in enumerate(self.roots)}

    def position(self, key, offset=0):
        """Number each level from one, applying pagination only to roots."""
        path = []
        while key not in self.root_indexes:
            if key not in self.parents or len(path) >= len(self.parents):
                return '_'
            key, index = self.parents[key]
            path.append(index + 1)
        path.append(offset + self.root_indexes[key] + 1)
        return ','.join(map(str, reversed(path)))


def tree_column_keys(root):
    """Number occurrences before filtering hidden or optional columns."""
    occurrences = {}
    for node in root.findall('field'):
        name = node.get('name')
        occurrence = occurrences[name] = occurrences.get(name, 0) + 1
        key = name if occurrence == 1 else f'{name}:{occurrence}'
        yield node, key, occurrence


def dom_id(*parts):
    return '-'.join(
        str(part).replace('.', '-').replace('_', '-').replace('/', '-')
        for part in parts)


def stringify(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, datetime):
        zone = Transaction().context.get('timezone')
        if zone and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.UTC).astimezone(
                timezone.get_tzinfo(zone)).replace(tzinfo=None)
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value.total_seconds())
    if isinstance(value, (list, tuple, set)):
        return ','.join(str(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, indent=2, default=str)
    return str(value)


class HierarchyWidget:
    """Shared hierarchy presentation for menus and tree views with children."""

    @staticmethod
    def row(
            content, toggle=None, depth=0, expanded=False, extra_class=''):
        classes = ['vs-hierarchy-row']
        if depth:
            classes.append('vs-hierarchy-child')
        if expanded:
            classes.append('vs-hierarchy-expanded')
        if extra_class:
            classes.append(extra_class)
        with div(
                cls=' '.join(classes),
                style='--vs-hierarchy-depth:%d' % max(0, depth)) as row:
            if toggle is not None:
                row.add(toggle)
            else:
                span(
                    '', cls='vs-hierarchy-toggle-placeholder',
                    aria_hidden='true')
            with div(cls='vs-hierarchy-content') as body:
                body.add(content)
        return row

    @staticmethod
    def children(items):
        with ul(cls='vs-hierarchy-children') as children:
            for item in items:
                children.add(item)
        return children


def temporal_input(
        widget, local_value, date_format_, time_format_, common, title,
        readonly=False, *, lazy_picker=False):
    if widget == 'date':
        format_ = date_format_
        input_type = 'date'
    elif widget == 'time':
        format_ = time_format_
        input_type = 'time'
    else:
        format_ = '%s %s' % (date_format_, time_format_)
        input_type = 'datetime-local'

    display_value = (
        local_value.strftime(format_) if local_value else '')
    if isinstance(local_value, datetime):
        picker_value = local_value.isoformat(timespec='seconds')
    elif isinstance(local_value, time):
        picker_value = local_value.isoformat(timespec='seconds')
    elif isinstance(local_value, date):
        picker_value = local_value.isoformat()
    else:
        picker_value = ''

    common['data_temporal_input'] = 'true'
    common['data_temporal_kind'] = widget
    common['data_temporal_value'] = picker_value
    common['data_temporal_format'] = format_
    common['cls'] += ' vs-temporal-entry'
    with div(
            cls='vs-temporal-widget',
            data_temporal_widget='true') as control:
        input_(type='text', value=display_value,
            autocomplete='off', **common)
        if not readonly:
            with span(cls='vs-temporal-picker'):
                with button(
                        type='button', tabindex='-1',
                        cls='vs-temporal-picker-button',
                        title=title):
                    icon('date')
                input_(
                    type='button' if lazy_picker else input_type,
                    value=picker_value,
                    tabindex='-1', aria_hidden='true',
                    cls='vs-temporal-picker-input',
                    data_temporal_picker_input=input_type)
    return control


class WidgetRenderer:
    """Dominate renderer for every field/widget family supported by Sao."""

    text_widgets = {
        'char', 'password', 'color', 'url', 'email', 'callto', 'sip',
        'pyson',
        }
    url_widgets = {'url', 'email', 'callto', 'sip'}
    textarea_widgets = {'code', 'text', 'full_text', 'richtext', 'html'}
    progress_widgets = {'progress', 'progressbar'}
    numeric_widgets = {'integer', 'float', 'numeric'}
    date_widgets = {'date', 'datetime', 'timestamp', 'time'}
    debounced_widgets = text_widgets | textarea_widgets | numeric_widgets
    preserved_widgets = debounced_widgets | date_widgets
    relation_widgets = {'many2one', 'one2one'}
    x2many_widgets = {'one2many', 'many2many'}
    binary_widgets = {'binary', 'image', 'document'}

    def __init__(
            self, tab, record, view, editable=True, endpoint='record',
            root=None, format_context=None, language=None,
            render_cache=None):
        self.tab = tab
        self.record = record
        self.view = view
        self.editable = editable
        self.endpoint = endpoint
        self.format_context = format_context
        self.language = language
        self.render_cache = render_cache if render_cache is not None else {}
        self.pool = Pool()
        self.Model = self.pool.get(tab['model'])
        self.values = decode_value(record.get('values', {}))
        self.root = (
            root if root is not None
            else ElementTree.fromstring(self.view.get('arch') or '<form/>'))
        if self.root.tag == 'form':
            relation_models = {
                definition['relation']
                for name, definition in self.view.get('fields', {}).items()
                if (
                    definition.get('relation')
                    and self.Model._fields.get(name)
                    and self.Model._fields[name]._type in {
                        'many2one', 'one2one', 'one2many', 'many2many'})
                }
            access_cache = self.render_cache.setdefault('model_access', {})
            missing_models = relation_models - set(access_cache)
            if missing_models:
                access_cache.update(self.pool.get(
                        'ir.model.access').get_access(sorted(missing_models)))

    @cached_property
    def record_context(self):
        # Plain tree cells have no PYSON to evaluate.
        context = {}
        for name, value in self.values.items():
            field = self.Model._fields.get(name)
            if field and field._type in {'many2one', 'one2one'}:
                if isinstance(value, (list, tuple)):
                    value = value[0] if value else None
            elif field and field._type in {'one2many', 'many2many'}:
                value = [
                    item.get('id') if isinstance(item, dict) else item
                    for item in (value or [])
                    ]
            context[name] = value
        for name in self.view.get('fields', {}):
            if name in context or name not in self.Model._fields:
                continue
            field = self.Model._fields[name]
            if field._type in {
                    'many2many', 'multiselection', 'one2many'}:
                context[name] = []
            elif field._type == 'boolean':
                context[name] = False
            else:
                context[name] = None
        record_id = self.record.get('id')
        if record_id is None and self.record.get('new'):
            record_id = -1
        context['id'] = record_id
        origin = self.tab.get('relation_origin') or {}
        context.update(origin.get('parent_eval', {}))
        return context

    def parent_eval(self, name, definition):
        # Like Sao's EvalEnvironment, expose the live parent values (including
        # drafts) under the inverse field, without merging session defaults.
        if definition.get('type') != 'one2many':
            return {}
        inverse = definition.get('relation_field') or self.Model._fields[name].field
        if not inverse:
            return {}
        # A draft omits the inverse from its write payload, but PYSON needs
        # both Eval(inverse) and the parent's fields, even before the first save.
        parent = self.record_context
        context = {'_parent_' + inverse: parent}
        field = self.pool.get(definition['relation'])._fields.get(inverse)
        if field and parent['id'] is not None:
            if field._type == 'many2one':
                context[inverse] = parent['id']
            elif field._type == 'reference':
                context[inverse] = '%s,%s' % (self.Model.__name__, parent['id'])
        return context

    @cached_property
    def state_context(self):
        transaction_context = dict(Transaction().context)
        transaction_context.update(decode_value(self.tab.get('context', {})))
        # A parent action can set "type" in the context, for example on
        # supplier invoices. Eval('type') must still read the line's own type.
        context = transaction_context.copy()
        context.update(self.record_context)
        context['context'] = transaction_context
        return context

    def is_modified(self, name):
        if (self.record.get('new') or not self.record.get('id')
                or name not in self.record.get('dirty', ())):
            return False
        if (name in self.record.get('company_values', {})
                or name in self.record.get('translations', {})
                or name in self.record.get('relation_translations', {})):
            return True
        baseline = self.record.get('baseline', {})
        return (name not in baseline
            or self.values.get(name) != decode_value(baseline[name]))

    @staticmethod
    def company_field(Model, name):
        if not isinstance(Model._fields.get(name), fields.MultiValue):
            return False
        context = Transaction().context
        return (context.get('company_filter') == 'all'
            and not context.get('company')
            and 'company' in Model.multivalue_model(name)._fields)

    def company_button(self, name):
        return button(_('(multiple values)'), type='button',
            cls='vs-link vs-company-values', aria_haspopup='dialog',
            disabled=not self.record.get('id'),
            hx_get=self.pool.get('cassini.company.values').url(
                tab=self.tab['id'], record=self.record['key'], field=name),
            hx_target='#modal')

    def field_id(self, name, attributes, occurrence=1):
        field_id = dom_id('field', self.tab['id'],
            self.record.get('dom_key', self.record['key']), name)
        widget = attributes.get('widget')
        if (widget in {'date', 'time'}
                and (self.root.tag == 'tree' or widget == 'time')
                and self.view['fields'][name].get('type') in {'datetime', 'timestamp'}):
            field_id += '-part-' + widget
        if occurrence > 1:
            field_id += '-column-%d' % occurrence
        return field_id

    def render(self, name, attributes=None, compact=False, *, occurrence=1):
        attributes = dict(attributes or {})
        definition = self.view.get('fields', {}).get(name, {})
        widget = attributes.get('widget') or definition.get('type', 'char')
        value = self.values.get(name)
        readonly, required, invisible = self.states(definition, attributes)
        field = self.Model._fields.get(name)
        if field and hasattr(field, 'setter') and not field.setter:
            readonly = True
        readonly = readonly or not self.editable
        field_id = self.field_id(name, attributes, occurrence)
        style = attributes.get('_layout_style')
        if not compact and style is None:
            rules = []
            try:
                columns = max(1, int(attributes.get(
                        '_columns', self.root.attrib.get('col', 4))))
                colspan = max(1, int(attributes.get('colspan', 1)))
                rules.append(
                    'grid-column: span %d' % min(columns, colspan))
            except (TypeError, ValueError):
                pass
            try:
                rowspan = max(1, int(attributes.get('rowspan', 1)))
                if rowspan > 1:
                    rules.append('grid-row: span %d' % rowspan)
            except (TypeError, ValueError):
                pass
            if str(attributes.get('width', '')).isdigit():
                rules.append('min-width: %spx' % attributes['width'])
            if str(attributes.get('height', '')).isdigit():
                rules.append('min-height: %spx' % attributes['height'])
            if str(attributes.get('xfill', '1')).lower() in {
                    '0', 'false', 'no'}:
                try:
                    xalign = float(attributes.get('xalign', 0))
                except (TypeError, ValueError):
                    xalign = 0
                rules.append(
                    'justify-self: %s' % (
                        'end' if xalign >= .75
                        else 'center' if xalign >= .25
                        else 'start'))
            if str(attributes.get('yfill', '1')).lower() in {
                    '0', 'false', 'no'}:
                try:
                    yalign = float(attributes.get('yalign', .5))
                except (TypeError, ValueError):
                    yalign = .5
                rules.append(
                    'align-self: %s' % (
                        'end' if yalign >= .75
                        else 'center' if yalign >= .25
                        else 'start'))
            style = ';'.join(rules) or None
        if not compact:
            width = None
            if widget == 'integer':
                width = attributes.get('width')
                width = int(width) if str(width).isdecimal() and int(width) else 8
            elif widget in {'float', 'numeric'}:
                factor = self.evaluate(attributes.get('factor'), 1) or 1
                whole, places = self.numeric_digits(definition, attributes, factor)
                attributes['_numeric_digits'] = (whole, places)
                width = ((16 if whole is None else whole)
                    + (2 if places is None else places))
            elif widget in self.text_widgets:
                size = self.evaluate(definition.get('size'))
                if type(size) is int and size > 0:
                    width = size
            if width is not None:
                style = (style or '') + f';width:{width + 5}ch;max-width:100%'
            elif (widget == 'char' and not attributes.get('width')
                    and str(attributes.get('xexpand', '1')).lower() in {
                        '0', 'false', 'no'}):
                # Reserve room for short identifiers on min-content tracks.
                width = min(22, max(12, len(stringify(value)) + 2))
                style = (style or '') + f';min-inline-size:{width}ch'
        help_text = attributes.get('help') or definition.get('help')
        help_field = attributes.get('help_field')
        if help_field:
            help_text = self.values.get(help_field) or help_text

        with div(
                id=field_id,
                cls='vs-field%s%s%s' % (
                    ' vs-field-modified' if self.is_modified(name) else '',
                    ' vs-field-compact' if compact else '',
                    ' vs-hidden' if invisible else ''),
                data_field=name,
                data_widget=widget,
                data_required_editable='true' if required and not readonly
                    and not compact else None,
                data_accesskey=attributes.get('_accesskey'),
                title=help_text,
                style=style) as wrapper:
            if self.endpoint == 'record' and self.company_field(self.Model, name):
                self.company_button(name)
                return wrapper
            control = self.control(
                name, widget, value, definition, attributes,
                field_id, readonly, required, invisible)
            symbol, position = self.get_symbol(
                value, definition, attributes)
            if symbol:
                with div(cls='vs-monetary-widget') as monetary:
                    if position < .5:
                        monetary.add(span(
                            symbol, cls='vs-field-symbol vs-symbol-start'))
                    monetary.add(control)
                    if position >= .5:
                        monetary.add(span(
                            symbol, cls='vs-field-symbol vs-symbol-end'))
            else:
                wrapper.add(control)
            if (field and field._type in {'char', 'text'}
                    and getattr(field, 'translate', False) and self.can_translate()):
                title = _('Translate')
                with button(type='button', cls='vs-icon-button vs-translate',
                        title=title, aria_label=title, disabled=not self.record.get('id'),
                        hx_get=self.pool.get('cassini.translations').url(
                            tab=self.tab['id'], record=self.relation_source_key(), field=name),
                        hx_target='#modal'):
                    icon('translate')
        return wrapper

    def can_translate(self):
        if self.root.tag != 'form' or self.endpoint not in {'record', 'x2many'}:
            return False
        if self.endpoint == 'record' and not self.tab.get('relation_draft'):
            return True
        # A child translation needs a saved parent to own the draft.
        return (self.tab.get('kind') == 'window'
            and self.tab['relation_origin']['record'].isdigit()
            and self.tab['relation_origin'].get('can_translate', True))

    def get_symbol(self, value, definition, attributes):
        """Return the symbol and position defined for a numeric field."""
        symbol_name = attributes.get('symbol') or definition.get('symbol')
        if not symbol_name:
            return '', 1
        symbol_field = self.Model._fields.get(symbol_name)
        if not symbol_field:
            return stringify(symbol_name), 1
        symbol_value = self.values.get(symbol_name)
        if symbol_field._type not in {'many2one', 'one2one'}:
            return stringify(symbol_value), 1
        if isinstance(symbol_value, (list, tuple)):
            symbol_value = symbol_value[0] if symbol_value else None
        try:
            symbol_id = int(symbol_value)
        except (TypeError, ValueError):
            return '', 1
        if symbol_id <= 0:
            return '', 1
        try:
            if value is None or value == 0:
                sign = 0
            elif value < 0:
                sign = -1
            else:
                sign = 1
            cache = self.render_cache.setdefault('symbols', {})
            cache_key = (symbol_field.model_name, symbol_id, sign)
            if cache_key not in cache:
                cache[cache_key] = self.pool.get(
                    symbol_field.model_name)(symbol_id).get_symbol(sign)
            symbol, position = cache[cache_key]
            return stringify(symbol), float(position)
        except Exception:
            return '', 1

    def model_access(self, model):
        """Return the cached access rights for a related model."""
        if not model:
            return {}
        cache = self.render_cache.setdefault('model_access', {})
        if model not in cache:
            ModelAccess = self.pool.get('ir.model.access')
            cache[model] = ModelAccess.get_access([model])[model]
        return cache[model]

    def states(self, definition, attributes):
        readonly = bool(definition.get('readonly'))
        required = bool(definition.get('required'))
        invisible = False
        expressions = [definition.get('states')]
        if attributes.get('states') != expressions[0]:
            expressions.append(attributes.get('states'))
        for expression in expressions:
            states = self.evaluate(expression, {})
            if isinstance(states, dict):
                readonly |= bool(states.get('readonly')) or not states.get('editable', True)
                required = bool(states.get('required', required))
                invisible |= bool(states.get('invisible'))
        for name in ('readonly', 'required', 'invisible'):
            raw_value = attributes.get(name)
            if raw_value is not None:
                value = str(raw_value).lower() in {'1', 'true', 'yes'}
                if name == 'readonly':
                    readonly |= value
                elif name == 'required':
                    required = value
                else:
                    invisible = value
        # A unique value imposed by an AND screen domain is fixed.
        # An alternative in an OR may become available after another edit.
        name = definition.get('name')
        if (not readonly and name and self.tab.get('domain')
                and self.tab['domain'][0] != 'OR'
                and definition.get('type') not in {
                    'dict', 'many2many', 'multiselection', 'one2many'}):
            unique, target, value = unique_value(self.screen_domain(name))
            if unique and target == name + '.id' and definition.get('type') == 'reference':
                model, id_ = value
                target, value = name, f'{model},{id_}' if id_ is not None else None
            if unique and target == name and self.record_context.get(name) == value:
                readonly = True
        if (definition.get('type') in self.x2many_widgets
                and definition.get('datetime_field')):
            readonly |= bool(self.relation_context(definition).get('_datetime'))
        return readonly, required, invisible

    def evaluate(self, value, default=None):
        if value in (None, ''):
            return default
        if not isinstance(value, str):
            return value
        try:
            # PYSON expressions are JSON objects. Literal formats and digits
            # need neither a record context nor a decoder per cell.
            if '{' not in value:
                key = ('literal', value)
                if key not in self.render_cache:
                    self.render_cache[key] = json.loads(value)
                return self.render_cache[key]
            return PYSONDecoder(self.state_context).decode(value)
        except Exception:
            return default

    def format_numeric(self, name, value, attributes=None):
        """Format a numeric value like the corresponding Tryton field."""
        attributes = attributes or {}
        definition = self.view.get('fields', {}).get(name, {})
        widget = attributes.get('widget') or definition.get('type', 'char')
        if widget == 'timedelta':
            context = self.format_context
            if context is None:
                context = dict(Transaction().context)
                context.update(decode_value(self.tab.get('context', {})))
            return format_timedelta(value, definition, context)
        return self.localized_number(*self.numeric_display(
            value, widget, definition, attributes))

    def numeric_digits(self, definition, attributes, factor):
        digits = self.evaluate(
            attributes.get('digits', definition.get('digits')))
        if isinstance(digits, str):
            # Tryton delegates precision to a related unit or currency.
            field = self.Model._fields.get(digits)
            identifier = self.record_context.get(digits)
            digits = None
            if (field and field._type in {'many2one', 'one2one'}
                    and isinstance(identifier, int) and identifier > 0):
                key = ('digits', field.model_name, identifier)
                if key not in self.render_cache:
                    Target = self.pool.get(field.model_name)
                    try:
                        self.render_cache[key] = (
                            Target(identifier).get_digits()
                            if 'get_digits' in Target.__rpc__ else None)
                    except AccessError:
                        self.render_cache[key] = None
                digits = self.render_cache[key]
        if not isinstance(digits, (list, tuple)) or len(digits) < 2:
            return None, None
        whole, places = digits[:2]
        if factor != 1:
            shift = math.floor(math.log10(abs(factor)) + .5)
            if whole is not None:
                whole += shift
            if places is not None:
                places -= shift
        return whole, places

    def numeric_display(self, value, widget, definition, attributes):
        factor = self.evaluate(attributes.get('factor'), 1) or 1
        if factor != 1 and value not in (None, ''):
            value = (
                value * Decimal(str(factor))
                if isinstance(value, Decimal)
                else value * factor)
        grouping = str(attributes.get('grouping', '1')).lower() not in {
            '0', 'false', 'no'}
        _, digits = (attributes.get('_numeric_digits')
            or self.numeric_digits(definition, attributes, factor))
        if digits is None and widget == 'integer':
            digits = 0
        if digits is not None:
            digits = max(0, digits)
        if digits == 0 and isinstance(value, float) and value.is_integer():
            value = int(value)  # Keep the unformatted editor free of trailing .0 too.
        return value, digits, grouping

    def localized_number(self, value, digits, grouping):
        if value in (None, ''):
            return stringify(value)
        try:
            if self.language is not None:
                # The tree shares one language and cache for this render.
                # Preserve decimal precision and the sign of negative zero.
                numbers = self.render_cache.setdefault('numbers', {})
                key = (repr(value), digits, grouping)
                if key not in numbers:
                    numbers[key] = self.language.format_number(
                        value, digits=digits, grouping=grouping)
                return numbers[key]
            return self.pool.get('ir.lang').get().format_number(
                value, digits=digits, grouping=grouping)
        except (ArithmeticError, TypeError, ValueError):
            return stringify(value)

    def htmx(self, name, field_id, widget):
        if self.endpoint == 'preferences':
            UpdateField = self.pool.get('cassini.update.preference.field')
            url = UpdateField.url(field=name)
        elif self.endpoint == 'wizard':
            UpdateField = self.pool.get('cassini.update.wizard.field')
            url = UpdateField.url(tab=self.tab['id'], field=name)
        elif self.endpoint == 'x2many':
            UpdateField = self.pool.get('cassini.update.x2many.field')
            origin = self.tab['relation_origin']
            url = UpdateField.url(
                tab=self.tab['id'], record=origin['record'],
                field=origin['field'], item=self.record['key'], child=name)
        elif self.endpoint in {'record', 'context'}:
            UpdateField = self.pool.get('cassini.update.field')
            record = (
                'context' if self.endpoint == 'context' else self.record['key'])
            if self.endpoint == 'record' and self.root.tag == 'tree':
                key = ('field_url', self.tab['id'], name)
                if key not in self.render_cache:
                    self.render_cache[key] = UpdateField.url(
                        tab=self.tab['id'], record='__record__', field=name)
                url = self.render_cache[key].replace(
                    '/record/__record__/', f'/record/{record}/')
            else:
                url = UpdateField.url(
                    tab=self.tab['id'], record=record, field=name)
        else:
            return {}

        trigger = 'change'
        target = '#' + field_id
        swap = 'outerHTML'
        if self.endpoint == 'context':
            target = '#screen-' + self.tab['id']
        else:
            if widget in self.debounced_widgets:
                trigger = (
                    'input changed delay:400ms, change changed, cassini-flush')
            if widget in self.preserved_widgets:
                swap = 'none'
        return {
            'data_record_editor': ('true' if self.endpoint in {'record', 'x2many'}
                and widget in self.preserved_widgets | {'timedelta'} else None),
            'hx_post': url,
            'hx_trigger': trigger,
            'hx_target': target,
            'hx_swap': swap,
            'hx_include': 'this',
            'hx_sync': 'body:queue all',
            }

    @staticmethod
    def binary_size(value):
        """Return the byte size represented by a binary field value."""
        if isinstance(value, (bytes, bytearray, memoryview)):
            return len(value)
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def binary_present(value):
        return value is not None and (TRYTON_SERIES >= (8, 2) or value != 0)

    @classmethod
    def humanize_binary_size(cls, value):
        """Format a byte size with the same SI units as Sao."""
        if not cls.binary_present(value):
            return ''
        size = cls.binary_size(value)
        units = ['', 'k', 'M', 'G', 'T', 'P', 'E', 'Z', 'Y', 'R', 'Q']
        unit = ''
        for unit in units:
            if size <= 1000:
                break
            size /= 1000
        return '%s%sB' % (
            format(size, '.2f').rstrip('0').rstrip('.'), unit)

    def binary_href(self, name, value, inline=False):
        if not self.binary_present(value):
            return None
        if self.endpoint == 'record':
            Download = self.pool.get('cassini.download.binary')
            return Download.url(
                tab=self.tab['id'], record=self.record['key'], field=name,
                inline=inline)
        if self.endpoint == 'preferences':
            PreferenceBinary = self.pool.get('cassini.preference.binary')
            return PreferenceBinary.url(field=name)
        if self.endpoint == 'x2many':
            Download = self.pool.get('cassini.download.x2many.binary')
            origin = self.tab['relation_origin']
            return Download.url(
                tab=self.tab['id'], record=origin['record'],
                field=origin['field'], item=self.record['key'], child=name,
                inline=inline)
        return None

    def common_attributes(
            self, name, field_id, widget, readonly, required):
        if readonly and self.root.tag == 'tree' and widget in self.textarea_widgets:
            # Disabled textareas swallow clicks before they reach the row.
            return {
                'id': field_id + '-input',
                'cls': 'vs-input',
                'readonly': 'readonly',
                }
        values = {
            'id': field_id + '-input',
            'name': (
                'value'
                if self.endpoint in {'record', 'context', 'x2many'} else name),
            'disabled': readonly or None,
            'required': required or None,
            'aria_required': str(bool(required)).lower(),
            'aria_invalid': ('true' if self.endpoint == 'context'
                and name in self.tab.get('invalid', []) else None),
            'cls': 'vs-input',
            'hx_preserve': 'true',
            }
        if self.endpoint == 'company':
            values['name'] = field_id
            values.pop('hx_preserve')
        values.update(self.htmx(name, field_id, widget))
        return values

    @cached_property
    def temporal_context(self):
        if self.format_context is not None:
            return self.format_context
        context = dict(
            self.pool.get('res.user').get_preferences(context_only=True))
        context.update(Transaction().context)
        context.update(decode_value(self.tab.get('context', {})))
        return context

    def temporal_control(
            self, widget, value, definition, common, readonly):
        context = self.temporal_context
        date_format_ = date_format(context)
        time_format_ = self.evaluate(
            definition.get('format'), '%H:%M:%S') or '%H:%M:%S'
        if isinstance(value, datetime):
            value = to_local_datetime(value, context)
            if widget == 'date':
                value = value.date()
            elif widget == 'time':
                value = value.time()
        if (widget in {'date', 'time'}
                and definition.get('type') in {'datetime', 'timestamp'}):
            common['hx_vals'] = json.dumps({'temporal_part': widget})
        return temporal_input(
            widget, value, date_format_, time_format_, common,
            definition.get('string') or '', readonly,
            lazy_picker=self.root.tag == 'tree')

    def url_control(
            self, widget, value, definition, attributes, common, readonly,
            invisible):
        input_type = {
            'email': 'email',
            }.get(widget, 'url')
        if invisible:
            input_type = 'text'
        prefix = {
            'email': 'mailto:',
            'callto': 'callto:',
            'sip': 'sip:',
            }.get(widget, '')
        text = stringify(value)
        href = prefix + text if text else ''
        icon_name = attributes.get('icon')
        if icon_name in self.Model._fields:
            icon_name = self.values.get(icon_name)
        icon_name = stringify(icon_name or 'public').removeprefix('tryton-')
        common['cls'] += ' vs-url-entry'
        if readonly:
            common.pop('disabled', None)
            common['readonly'] = 'readonly'
            for name in list(common):
                if name.startswith('hx_'):
                    del common[name]
        with div(
                cls='vs-url-widget',
                data_url_widget='true',
                data_url_prefix=prefix) as control:
            input_(
                type=input_type, value=text, autocomplete='off',
                data_url_input='true', **common)
            with a(
                    href=href or None,
                    target='_blank', rel='noreferrer noopener',
                    cls='vs-url-open',
                    title=text or None,
                    aria_label=(
                        attributes.get('string')
                        or definition.get('string')
                        or text),
                    hidden=not bool(text) or None,
                    data_url_open='true'):
                icon(icon_name)
        return control

    def dict_control(
            self, name, values, definition, attributes, field_id, common,
            readonly):
        keys = dict_keys(definition, self.state_context, values,
            screen_domain=self.screen_domain(name))
        common.pop('hx_preserve', None)
        common.pop('required', None)
        with div(cls='vs-dict') as control:
            input_(type='hidden', data_dict_update='true', **common)
            with div(cls='vs-x2many-toolbar vs-dict-toolbar'):
                span(attributes.get('string') or definition['string'])
                if not readonly and str(attributes.get('create', 1)) != '0':
                    source = self.relation_source_key()
                    url = self.pool.get('cassini.dict.keys').url(
                        tab=self.tab['id'], record=source, field=name)
                    suggestions = field_id + '-suggestions'
                    completion = str(attributes.get('completion', 1)) != '0'
                    with div(cls='vs-relation', data_x2many_add_widget='true'):
                        input_(
                            type='text', cls='vs-input', name='query',
                            id=field_id + '-query', autocomplete='off',
                            placeholder=_('Search'), aria_label=_('Search'),
                            data_x2many_add_input='true',
                            hx_get=url if completion else None,
                            hx_trigger='input changed delay:200ms',
                            hx_target='#' + suggestions, hx_swap='outerHTML',
                            hx_sync='this:replace')
                        div(id=suggestions, cls='vs-relation-completion',
                            role='listbox', data_open='false')
                    modal = ('#relation-modal'
                        if self.endpoint == 'preferences' else '#modal')
                    with button(
                            type='button', cls='vs-icon-button',
                            title=_('Add'), aria_label=_('Add'),
                            data_x2many_add='true', hx_get=url,
                            hx_vals='{"picker":true}',
                            hx_include='#' + field_id + '-query',
                            hx_target=modal,
                            hx_swap='innerHTML'):
                        icon('add')
            for key in sorted(keys, key=lambda k: (
                    isinstance(k.get('sequence'), str), k.get('sequence') or 0)):
                entry = key['name']
                entry_id = field_id + '-key-' + entry.encode().hex()
                kind = key['type']
                with div(cls='vs-dict-row', data_dict_key=entry,
                        aria_invalid='true' if invalid_dict_key(
                            key, values) else None):
                    label(key['string'] + ':', _for=entry_id + '-input',
                        title=key.get('help'))
                    with div(cls='vs-dict-value', data_widget=kind):
                        if kind == 'color':
                            input_(type='color', value=values[entry],
                                data_dict_entry='true', disabled=readonly or None,
                                aria_label=key['string'])
                            kind = 'char'
                        self.control(name, kind, values[entry], key,
                            {'widget': kind, 'digits': key.get('digits')},
                            entry_id, readonly, False, dict_entry=True)
                    if not readonly and str(attributes.get('delete', 1)) != '0':
                        with button(type='button', cls='vs-icon-button',
                                data_dict_remove='true', title=_('Remove'),
                                aria_label=_('Remove')):
                            icon('remove')
        return control

    def control(
            self, name, widget, value, definition, attributes,
            field_id, readonly, required, invisible=False, *, dict_entry=False):
        if dict_entry:
            common = {'id': field_id + '-input', 'cls': 'vs-input',
                'disabled': readonly or None, 'data_dict_entry': 'true'}
        else:
            common = self.common_attributes(
                name, field_id, widget, readonly, required)
        common['placeholder'] = attributes.get('help')
        common['accesskey'] = attributes.get('_accesskey')
        common['autofocus'] = (
            str(attributes.get('autofocus', '')).lower()
            in {'1', 'true', 'yes'} or None)
        if attributes.get('spell') is not None:
            language = self.evaluate(attributes['spell'], attributes['spell'])
            enabled = bool(language) and language not in ('false', 'no')
            common['spellcheck'] = str(enabled).lower()
            if enabled and isinstance(language, str) and language != 'true':
                common['lang'] = language.replace('_', '-')
        if widget in self.text_widgets or widget in self.textarea_widgets:
            size = self.evaluate(definition.get('size'))
            if type(size) is int and size >= 0:
                common['maxlength'] = size
        if (widget in self.text_widgets and widget not in {'password', 'color'}
                and not readonly and not invisible and not dict_entry
                and definition.get('autocomplete') and attributes.get('completion') != '0'):
            method = 'autocomplete_' + name
            if method in self.Model.__rpc__:
                record = self.dependency_record(definition['autocomplete'])
                with Transaction().set_context(decode_value(self.tab.get('context', {}))):
                    suggestions = getattr(record, method)()
                if suggestions:
                    common['list'] = field_id + '-choices'
                    with datalist(id=common['list']):
                        for suggestion in suggestions:
                            option(value=suggestion)

        if widget in self.url_widgets and self.root.tag == 'form':
            return self.url_control(
                widget, value, definition, attributes, common, readonly,
                invisible)

        if widget == 'password':
            with div(cls='vs-password') as control:
                common['spellcheck'] = 'false'
                input_(type='password', value=stringify(value),
                    autocomplete='off', **common)
                with button(type='button', aria_controls=common['id']):
                    password_icon()
                    span(_('Show password'), cls='vs-visually-hidden vs-show')
                    span(_('Hide password'), cls='vs-visually-hidden vs-hide')
            return control

        if widget in self.text_widgets:
            input_type = {
                'color': 'color',
                'email': 'email',
                'url': 'url',
                'callto': 'tel',
                'sip': 'text',
                }.get(widget, 'text')
            return input_(
                type=input_type, value=stringify(value),
                autocomplete='off', **common)

        if widget == 'code' and 'widgets' in self.pool._modules:
            try:
                height = max(200, int(attributes.get('height') or 400))
            except (TypeError, ValueError):
                height = 400
            language = (
                attributes.get('language')
                or attributes.get('mode')
                or 'plaintext')
            if '/' in language:
                language = language.rsplit('/', 1)[-1]
            language = language.removeprefix('x-')
            if language.endswith('+json'):
                language = 'json'
            elif language.endswith('+xml'):
                language = 'xml'
            common['cls'] += ' vs-code-source'
            common['data_code_source'] = 'true'
            with div(
                    cls='vs-code-widget',
                    data_code_widget='true',
                    data_code_language=language,
                    data_code_readonly=str(bool(readonly)).lower(),
                    style='min-height:%dpx' % height) as control:
                textarea(stringify(value), rows=12, **common)
                div(
                    cls='vs-code-editor',
                    data_code_editor='true',
                    style='height:%dpx' % height)
            return control

        if widget == 'dict' and definition.get('schema_model'):
            return self.dict_control(name, value or {}, definition, attributes,
                field_id, common, readonly)

        if widget in self.textarea_widgets or widget == 'dict':
            # Tryton expresses height in pixels, not in textarea rows.
            height = attributes.get('height')
            if str(height).isdigit():
                common['style'] = 'height:%spx;min-height:0' % height
            if widget == 'richtext' and attributes.get('toolbar', '1') != '0' and not readonly:
                with div(cls='vs-richtext') as editor:
                    with div(role='toolbar', aria_label=definition.get('string') or name):
                        for tag, text in [('b', 'B'), ('i', 'I'), ('u', 'U'), ('s', 'S')]:
                            button(text, type='button', data_richtext_tag=tag, cls='vs-button')
                    textarea('\n' + stringify(value), rows=5, **common)
                return editor
            # The HTML parser consumes one leading newline in a textarea.
            return textarea(
                '\n' + stringify(value), rows=6 if widget == 'dict' else 5, **common)

        if widget == 'chart':
            try:
                height = max(120, int(attributes.get('height') or 450))
            except (TypeError, ValueError):
                height = 450
            payload = base64.b64encode(
                stringify(value).encode('utf-8')).decode('ascii')
            return div(
                cls='vs-chart',
                data_cassini_chart='true',
                data_chart_payload=payload,
                style='min-height:%dpx' % height,
                role='img',
                aria_label=(
                    attributes.get('string')
                    or definition.get('string')
                    or name))

        if widget in self.progress_widgets:
            return self.progress_bar(name, value, definition, attributes)

        if widget == 'timedelta':
            common['disabled'] = self.record['key'] == 'empty' or None
            if 'hx_trigger' in common:
                common['hx_trigger'] = 'change, cassini-flush'
            return input_(
                type='text', value=self.format_numeric(name, value, attributes),
                autocomplete='off', readonly=readonly or None, **common)

        if widget in self.numeric_widgets:
            step = '1' if widget == 'integer' else 'any'
            display_value, digits, grouping = self.numeric_display(
                value, widget, definition, attributes)
            display_attributes = {
                'id': common['id'],
                'type': 'text',
                'value': self.localized_number(display_value, digits, grouping),
                'readonly': 'readonly' if readonly else None,
                'cls': 'vs-input vs-numeric-input vs-numeric-display',
                'placeholder': common.get('placeholder'),
                'accesskey': common.get('accesskey'),
                'autofocus': common.get('autofocus'),
                'aria_required': common.get('aria_required'),
                'data_numeric_display': 'true',
                }
            common.update({
                    'id': field_id + '-editor',
                    'cls': 'vs-input vs-numeric-input',
                    'autofocus': None,
                    'accesskey': None,
                    'hidden': 'hidden',
                    'data_numeric_editor': 'true',
                    })
            with div(
                    cls='vs-numeric-widget',
                    data_numeric_widget='true',
                    data_numeric_kind=widget,
                    data_numeric_grouping=str(grouping).lower(),
                    data_numeric_digits=(
                        stringify(digits) if digits is not None else None),
                    data_numeric_editable=str(not readonly).lower()) as control:
                input_(**display_attributes)
                if not readonly:
                    input_(
                        type='number', step=step,
                        value=stringify(display_value), **common)
            return control

        if widget in self.date_widgets:
            return self.temporal_control(
                widget, value, definition, common, readonly)

        if widget == 'boolean':
            common.pop('required', None)
            return input_(
                type='checkbox', value='true', checked=bool(value) or None,
                **common)

        if widget in {'selection', 'multiselection'}:
            choices = self.selection(definition)
            if widget == 'selection' and not dict_entry and not definition.get('relation'):
                domain = concat(self.screen_domain(name), self.evaluate(definition.get('domain')))
                if domain:
                    choices = [(key, title) for key, title in choices
                        if eval_domain(domain, {name: key})]
            multiple = widget == 'multiselection'
            selected = (
                {str(item) for item in (value or [])}
                if multiple else {value})
            with select(
                    multiple=multiple or None,
                    size=max(2, len(choices)) if multiple else None,
                    **common) as control:
                has_selected_choice = any(
                    key in selected for key, _label in choices)
                if not multiple and not has_selected_choice and value not in (None, ''):
                    # An existing value may no longer be selectable.
                    title = (self.relation_title(definition, value) if definition.get('relation')
                        else dict(self.selection(definition)).get(value, value))
                    option(str(title), value=stringify(value), disabled=True, selected=True)
                if (
                        not multiple
                        and (not required or not has_selected_choice)
                        and not any(key in (None, '') for key, _ in choices)):
                    option('', value='', selected=value in (None, ''))
                for key, title in choices:
                    option(
                        title, value=stringify(key),
                        title=(definition.get('help_selection') or {}).get(key),
                        selected=(
                            str(key) in selected if multiple
                            else key in selected) or None)
            return control

        reference = widget == 'reference'
        if reference or widget in self.relation_widgets:
            source_key = self.relation_source_key()
            relation_value = value
            if reference:
                model, _separator, target = (value or '').partition(',')
                relation_value = int(target) if target.isdigit() else None
            if isinstance(relation_value, (list, tuple)):
                relation_value = (
                    relation_value[0] if relation_value else None)
            related = (None if reference or definition.get('datetime_field')
                else self.values.get(name + '.'))
            title = (
                related.get('rec_name', '')
                if isinstance(related, dict) else '')
            relation = model if reference else definition.get('relation')
            if not title and relation_value:
                title = self.relation_title(dict(definition, relation=relation), relation_value)
            suggestions_id = field_id + '-suggestions'
            RelationAutocomplete = self.pool.get(
                'cassini.relation.autocomplete')
            RelationSearch = self.pool.get(
                'cassini.relation.search')
            OpenRelationNew = self.pool.get(
                'cassini.open.relation.new')
            OpenRelationRecord = self.pool.get(
                'cassini.open.relation.record')
            OpenResource = self.pool.get(
                'cassini.open.resource')
            relation_access = {
                'read': False, 'write': False,
                'create': False, 'delete': False}
            if relation:
                relation_access.update(self.model_access(relation))
            modal_target = (
                '#relation-modal'
                if self.endpoint in {'preferences', 'company'} else '#modal')
            hidden = dict(common)
            hidden['id'] = field_id + '-value'
            if self.endpoint == 'company' and not readonly:
                hidden.update(hx_get=self.pool.get('cassini.company.values').url(
                        tab=self.tab['id'], record=self.record['key'],
                        field=name, company=self.record['company']),
                    hx_target='#' + field_id, hx_trigger='change',
                    hx_swap='outerHTML', hx_sync='this:replace')
            with div(
                    cls='vs-relation vs-reference' if reference else 'vs-relation',
                    data_relation_widget='true') as control:
                if reference:
                    with select(
                            cls='vs-input vs-reference-model',
                            disabled=readonly or None,
                            aria_label=definition.get('string') or name,
                            data_reference_model='true'):
                        option('', value='', selected=not model or None)
                        for choice, label_ in self.selection(definition):
                            if not choice:
                                continue
                            option(label_, value=choice,
                                selected=choice == model or None)
                with div(cls='vs-relation-input-group'):
                    can_open = relation_value and relation_access['read']
                    if can_open:
                        with button(
                                type='button',
                                cls=(
                                    'vs-relation-icon '
                                    'vs-relation-icon-primary'),
                                title=_('Open the record'),
                                aria_label=_('Open the record'),
                                tabindex='-1',
                                hx_post=OpenRelationRecord.url(
                                    tab=self.tab['id'],
                                    model=relation,
                                    record=relation_value,
                                    source_record=source_key,
                                    field=name),
                                hx_target='#workspace',
                                hx_swap='outerHTML',
                                data_relation_open='true',
                                data_open_tab_url=OpenResource.url(
                                    model=relation,
                                    record=relation_value)):
                            icon('open')
                    completion = str(attributes.get(
                        'completion', '1')).lower() not in {'0', 'false', 'no'}
                    # A POST collects all inputs named query in a dialog form.
                    lookup = ('hx_get' if self.endpoint in {'company', 'wizard'}
                        else 'hx_post')
                    input_(
                        id=field_id + '-input',
                        type='text',
                        name='query',
                        value=title or '',
                        autofocus=hidden.pop('autofocus'),
                        autocomplete='off',
                        disabled=readonly or not relation_access['read'] or None,
                        required=(required and not reference) or None,
                        cls='vs-input vs-relation-entry',
                        data_relation_input='true',
                        data_relation_value=field_id + '-value',
                        data_relation_selected_title=title or '',
                        hx_trigger='input changed delay:250ms' if completion else None,
                        hx_target='#' + suggestions_id,
                        hx_swap='outerHTML',
                        hx_sync='this:replace',
                        hx_include='this',
                        **{lookup: RelationAutocomplete.url(tab=self.tab['id'],
                                record=source_key, field=name) if completion else None})
                    if can_open and not readonly:
                        with button(
                                type='button',
                                cls=(
                                    'vs-relation-icon '
                                    'vs-relation-icon-secondary'),
                                title=_('Clear the field'),
                                aria_label=_('Clear the field'),
                                tabindex='-1',
                                data_relation_clear='true'):
                            icon('clear')
                    elif not readonly and relation_access['read']:
                        with button(
                                type='button',
                                cls=(
                                    'vs-relation-icon '
                                    'vs-relation-icon-secondary'),
                                title=_('Search a record'),
                                aria_label=_('Search a record'),
                                tabindex='-1',
                                hx_get=RelationSearch.url(
                                    tab=self.tab['id'],
                                    record=source_key,
                                    field=name),
                                hx_include='#' + field_id + '-input',
                                hx_target=modal_target,
                                hx_swap='innerHTML'):
                            icon('search')
                input_(
                    type='hidden',
                    value=(value if reference else relation_value) or '',
                    data_relation_hidden='true',
                    **hidden)
                control.add(self.relation_suggestions(
                        suggestions_id, [],
                        search_url=RelationSearch.url(
                            tab=self.tab['id'],
                            record=source_key,
                            field=name),
                        new_url=(
                            OpenRelationNew.url(
                                tab=self.tab['id'],
                                record=source_key,
                                field=name)
                            if (
                                not readonly
                                and relation_access['create']
                                and str(attributes.get(
                                        'create', '1')).lower()
                                not in {'0', 'false', 'no'})
                            else None),
                        modal_target=modal_target,
                        input_id=field_id + '-input'))
            return control

        if widget in self.x2many_widgets:
            return self.x2many(
                name, widget, value, definition, attributes,
                field_id, readonly, required)

        if widget in self.binary_widgets:
            binary_htmx = self.htmx(name, field_id, widget)
            binary_htmx['hx_encoding'] = 'multipart/form-data'
            filename_field = (
                attributes.get('filename')
                or definition.get('filename')
                or getattr(self.Model._fields.get(name), 'filename', None))
            filename = self.values.get(filename_field)
            download_name = binary_filename(
                definition, filename, self.values.get('rec_name') or name)
            present = self.binary_present(value)
            href = self.binary_href(name, value, inline=widget == 'document')
            binary_name = (
                'value'
                if self.endpoint in {'record', 'context', 'wizard', 'x2many'} else name)
            if widget == 'document':
                mimetype = mimetypes.guess_type(stringify(download_name))[0]
                style = []
                for dimension in ('height', 'width'):
                    try:
                        pixels = int(attributes.get(dimension))
                    except (TypeError, ValueError):
                        continue
                    style.append('%s:%dpx' % (dimension, pixels))
                content_attributes = {
                    'cls': 'vs-document-content',
                    'style': ';'.join(style) or None,
                    }
                with div(cls='vs-document-widget') as control:
                    if attributes.get('assistant_markdown') == '1':
                        markdown_div(self.values.get('content') or '',
                            source={'tab': self.tab['id'], 'record': self.record['key']},
                            cls='vs-document-content vs-chat-content',
                            style=content_attributes['style'],
                            data_document_markdown='true')
                    elif mimetype and mimetype.startswith('image/'):
                        img(
                            src=href or None,
                            alt=filename or definition.get('string') or name,
                            **content_attributes)
                    elif mimetype == 'application/pdf':
                        object_(
                            data=href or None, type=mimetype,
                            aria_label=(
                                filename or definition.get('string') or name),
                            **content_attributes)
                    else:
                        iframe(
                            src=href or None,
                            data_inherit_theme=(
                                '1' if attributes.get('inherit_theme') == '1'
                                else None),
                            sandbox=('allow-same-origin'
                                if mimetype in {'text/html', 'text/plain'}
                                else ''),
                            title=filename or definition.get('string') or name,
                            **content_attributes)
                return control
            if widget == 'image':
                try:
                    width = max(24, int(attributes.get('width', 300)))
                except (TypeError, ValueError):
                    width = 300
                try:
                    height = max(24, int(attributes.get('height', 100)))
                except (TypeError, ValueError):
                    height = 100
                border = attributes.get('border', 'square')
                with div(cls='vs-binary vs-image-widget') as control:
                    with div(
                            cls='vs-image-frame',
                            style='width:%spx;height:%spx' % (
                                width, height)):
                        if value and href:
                            img(
                                src=href,
                                alt=definition.get('string', name),
                                cls='vs-image-preview vs-image-' + border)
                        else:
                            title = stringify(
                                self.values.get('name')
                                or definition.get('string')
                                or name)
                            span(
                                title[:1].upper(),
                                cls=(
                                    'vs-image-placeholder '
                                    'vs-image-' + border),
                                aria_hidden='true')
                    if not readonly or (present and href):
                        with div(
                                cls='vs-image-toolbar',
                                role='group',
                                aria_label=_('Image actions')):
                            if present and href:
                                with a(
                                        href=href,
                                        cls='vs-icon-button',
                                        title=_('Save as'),
                                        aria_label=_('Save as'),
                                        download=download_name):
                                    icon('download')
                            elif not present and not readonly:
                                with label(
                                        cls=(
                                            'vs-icon-button '
                                            'vs-file-select'),
                                        title=_('Select'),
                                        aria_label=_('Select')):
                                    input_(
                                        id=field_id + '-input',
                                        name=binary_name,
                                        type='file',
                                        accept=attributes.get('filters') or (
                                            'image/png,image/jpeg,image/gif,'
                                            '.png,.jpg,.jpeg,.gif,.tif,.xpm'),
                                        cls='vs-file-input',
                                        **binary_htmx)
                                    icon('search')
                            if present and not readonly:
                                clear_values = self.htmx(
                                    name, field_id, widget)
                                clear_values['hx_trigger'] = 'click'
                                clear_values['hx_vals'] = json.dumps({
                                        binary_name: ''})
                                with button(
                                        type='button',
                                        cls='vs-icon-button',
                                        title=_('Clear'),
                                        aria_label=_('Clear'),
                                        **clear_values):
                                    icon('clear')
                return control
            filename_visible = (
                filename_field
                and str(attributes.get(
                    'filename_visible', '0')).lower()
                not in {'0', 'false', 'no'})
            with div(
                    cls='vs-binary-widget',
                    data_binary_filename_visible=(
                        'true' if filename_visible else None)) as control:
                with div(cls='vs-binary-input-group'):
                    if filename_visible:
                        filename_id = field_id + '-filename'
                        filename_attributes = self.common_attributes(
                            filename_field, filename_id, 'char',
                            readonly, False)
                        filename_attributes.update({
                                'id': filename_id + '-input',
                                'value': stringify(filename),
                                'cls': 'vs-input vs-binary-filename',
                                'data_binary_filename': 'true',
                                'hx_target': '#' + field_id,
                                'hx_swap': 'none',
                                'hx_trigger': 'change',
                                })
                        input_(type='text', **filename_attributes)
                    input_(
                        type='text', readonly=True,
                        value=self.humanize_binary_size(value),
                        cls='vs-input vs-binary-size',
                        aria_label=_('Size'), data_binary_size='true')
                    with div(
                            cls='vs-binary-actions', role='group',
                            aria_label=_('Binary actions')):
                        if href:
                            with a(
                                    href=href,
                                    cls='vs-icon-button',
                                    title=_('Save as'),
                                    aria_label=_('Save as'),
                                    download=download_name):
                                icon('download')
                        if not present and not readonly:
                            with label(
                                    cls=(
                                        'vs-icon-button '
                                        'vs-file-select'),
                                    title=_('Select'),
                                    aria_label=_('Select'),
                                    data_binary_select='true'):
                                input_(
                                    id=field_id + '-input',
                                    name=binary_name,
                                    type='file', cls='vs-file-input',
                                    accept=attributes.get('filters'),
                                    **binary_htmx)
                                icon('search')
                        if present and not readonly:
                            clear_values = self.htmx(name, field_id, widget)
                            clear_values['hx_trigger'] = 'click'
                            clear_values['hx_vals'] = json.dumps({
                                    binary_name: ''})
                            with button(
                                    type='button', cls='vs-icon-button',
                                    title=_('Clear'), aria_label=_('Clear'),
                                    **clear_values):
                                icon('clear')
            return control

        return input_(type='text', value=stringify(value), **common)

    @staticmethod
    def x2many_state(record, name, widget, attributes):
        """Share allowed views and initial selection across relation actions."""
        modes = (
            ['tree']
            if widget == 'many2many' else [
                mode.strip() for mode in attributes.get(
                    'mode', 'tree,form').split(',')
                if mode.strip() in {'tree', 'form', 'list-form', 'calendar', 'graph'}])
        if not modes:
            modes = ['tree']
        state = record.setdefault(
            'x2many', {}).setdefault(name, {
                'view': modes[0],
                'current': None,
                'deleted': [],
                })
        return modes, state

    @staticmethod
    def x2many_item_key(item, index):
        if isinstance(item, dict) and item.get('__key__'):
            return str(item['__key__'])
        if isinstance(item, dict) and item.get('id'):
            return str(item['id'])
        if isinstance(item, int):
            return str(item)
        if str(item).lstrip('-').isdigit():
            return str(item)
        return 'new-%d' % index

    def x2many_view(self, definition, attributes, view_type):
        Relation = self.pool.get(definition['relation'])
        modes = [
            mode.strip() for mode in attributes.get(
                'mode', 'tree,form').split(',')
            if mode.strip()]
        view_ids = [
            view_id.strip() for view_id in attributes.get(
                'view_ids', '').split(',')]
        view_id = None
        if view_type in modes:
            index = modes.index(view_type)
            if index < len(view_ids):
                reference = view_ids[index]
                if reference.isdigit():
                    view_id = int(reference)
                elif '.' in reference:
                    module, fs_id = reference.split('.', 1)
                    try:
                        view_id = self.pool.get(
                            'ir.model.data').get_id(module, fs_id)
                    except KeyError:
                        view_id = None
        views = definition.get('views', {})
        view = views.get(str(view_id)) if view_id else views.get(view_type)
        if view:
            return view
        # Match the context and arguments used by Tryton to prefetch
        # the first relation view when parsing its parent form.
        context = {}
        if self.tab.get('view_type') == 'form' and self.tab.get('search_context'):
            context.update(decode_value(self.tab['search_context']))
            context.update(Transaction().context)
            context.update(decode_value(self.tab.get('context', {})))
            if not self.tab.get('active_only', True):
                context['active_test'] = False
        context.update(self.relation_context(definition))
        screen_width = self.tab.get('screen_width')
        if screen_width:
            context['screen_size'] = (int(screen_width), 0)
        with Transaction().set_context(context):
            if view_id and modes[0] == view_type:
                return Relation.fields_view_get(view_id=view_id)
            return Relation.fields_view_get(
                view_id=view_id, view_type=view_type)

    @staticmethod
    def related_names(Relation, ids):
        if not ids:
            return {}
        with check_access(), inactive_records():
            return {row['id']: row['rec_name'] or ''
                for row in Relation.search_read(
                    [('id', 'in', list(ids))], order=[], fields_names=['rec_name'])}

    @classmethod
    def tree_cache(cls, view, columns, records, context, *, expanded=False):
        """Batch labels or expanded relation records for the loaded rows."""
        relations = {}
        for node in columns:
            name = node.get('name')
            definition = view.get('fields', {}).get(name, {})
            if (node.tag == 'field' and definition.get('relation')
                    and (node.get('widget') or definition.get('type'))
                    in cls.x2many_widgets):
                relations[name] = definition['relation']
        if not relations:
            return {}
        pool = Pool()
        access = pool.get('ir.model.access').get_access(set(relations.values()))
        pending = {}
        for record in records:
            for name, model in relations.items():
                values = decode_value(record['values'].get(name)) or []
                if (not access[model]['read']
                        or view['fields'][name].get('datetime_field')):
                    continue
                if expanded:
                    ids = pending.setdefault(name, set())
                else:
                    if (len(values) > 3 and record.get('id')
                            and name not in record.get('dirty', [])):
                        continue
                    ids = pending.setdefault(model, set())
                for item in values:
                    id_ = item.get('id') if isinstance(item, dict) else item
                    if id_:
                        ids.add(id_)
        if expanded:
            return {'model_access': access, 'expanded_ids': pending, 'expanded_rows': {}}
        with Transaction().set_context(decode_value(context or {})):
            names = {model: cls.related_names(pool.get(model), ids)
                for model, ids in pending.items()}
        return {'model_access': access, 'x2many_names': names}

    @staticmethod
    def tree_read_fields(view, Model):
        """Return every model field required by the shared tree renderer."""
        root = ElementTree.fromstring(view.get('arch') or '<tree/>')
        names = [
            name for name in view.get('fields', {})
            if name in Model._fields
            and Model._fields[name]._type != 'binary']
        for node in root.iter('field'):
            name = node.attrib.get('name')
            definition = view.get('fields', {}).get(name, {})
            if (
                    name in Model._fields
                    and Model._fields[name]._type == 'binary'
                    and name not in names):
                names.append(name)
            filename = (
                node.attrib.get('filename')
                or getattr(Model._fields.get(name), 'filename', None))
            if filename in Model._fields and filename not in names:
                names.append(filename)
            symbol = node.attrib.get('symbol') or definition.get('symbol')
            if symbol in Model._fields and symbol not in names:
                names.append(symbol)
            candidates = [name, node.get('icon'), node.get('help_field')]
            for affix in node:
                if affix.tag not in {'prefix', 'suffix'}:
                    continue
                candidates.extend([
                        affix.attrib.get('name', node.attrib.get('name')),
                        affix.attrib.get('icon'),
                        ])
            for name in candidates:
                if (
                        name in Model._fields
                        and Model._fields[name]._type != 'binary'
                        and name not in names):
                    names.append(name)
        child_field = view.get('field_childs')
        if (
                child_field in Model._fields
                and Model._fields[child_field]._type != 'binary'
                and child_field not in names):
            names.append(child_field)
        if 'rec_name' not in names:
            names.append('rec_name')
        return names

    def restore_relation_tree(self, definition, view, state):
        parent = self.record.get('id')
        if not parent or parent < 0:
            return
        if ElementTree.fromstring(view['arch']).get('tree_state') != '1':
            state.pop('tree_state', None)
            return
        domain = list(self.relation_domain(definition, include_add_remove=False))
        domain.append([definition.get('relation_field'), '=', parent])
        key = json.dumps(domain, cls=JSONEncoder)
        if state.get('tree_state') == key:
            return
        with without_check_access():
            expanded, selected = self.pool.get('ir.ui.view_tree_state').get(
                definition['relation'], key, view.get('field_childs'))
        state['tree_state'] = key
        state['expanded'] = [str(path[-1]) for path in json.loads(expanded) if path]
        selection = [str(path[-1]) for path in json.loads(selected) if path]
        if selection:
            state['selected'] = selection
            state['current'] = selection[0]

    def x2many_rows(
            self, definition, attributes, values, state, view_type, *,
            item_key=None, item_keys=None):
        if item_key is not None:
            item_keys = {item_key}
        deleted = list(state.get('deleted', []))
        detached = set(state.get('detached', ()))
        entries = []
        for index, item in enumerate(list(values or []) + deleted):
            entries.append({
                    'key': self.x2many_item_key(item, index),
                    'item': item,
                    'id': (
                        item.get('id') if isinstance(item, dict)
                        else int(item)
                        if str(item).lstrip('-').isdigit()
                        else None),
                    'deleted': index >= len(values or []),
                    })
            entry = entries[-1]
            if entry['deleted']:
                entry['removed'] = (
                    definition.get('type') == 'many2many'
                    or entry['key'] in detached)
        if state.get('sorted_ids'):
            positions = {id_: index
                for index, id_ in enumerate(state['sorted_ids'])}
            entries.sort(key=lambda entry: positions.get(
                entry['id'], len(positions)))
        relation_view = self.x2many_view(
            definition, attributes, view_type)
        if view_type == 'tree' and item_keys is None:
            self.restore_relation_tree(definition, relation_view, state)
        # Keep every key for navigation, but only read the requested rows.
        visible = entries
        if item_keys is not None:
            visible = [entry for entry in entries if entry['key'] in item_keys]
        elif view_type == 'form' and entries:
            current = state.get('current')
            visible = [next((entry for entry in entries
                        if entry['key'] == current), entries[0])]
        if not visible:
            return relation_view, entries
        Relation = self.pool.get(definition['relation'])
        read_fields = self.tree_read_fields(relation_view, Relation)
        for field_name in list(read_fields):
            field = Relation._fields.get(field_name)
            related_name = field_name + '.rec_name'
            if (
                    field and field._type in {'many2one', 'one2one'}
                and related_name not in read_fields):
                read_fields.append(related_name)
        ids = [entry['id'] for entry in visible if entry['id']]
        binary_context = {
            '%s.%s' % (Relation.__name__, name): 'size'
            for name in read_fields
            if (name in Relation._fields
                and Relation._fields[name]._type == 'binary')
            }
        # Expanded trees share one read per column across parent rows.
        # Include locally removed records and keep drafts out of the cache.
        cache = self.render_cache.get('expanded_rows')
        context = self.relation_context(definition)
        if (cache is not None and view_type == 'tree'
                and not definition.get('datetime_field')
                and definition.get('context') in (None, '{}')):
            name = attributes['name']
            records = cache.setdefault((name, tuple(read_fields)), {})
            ids = list((set(ids) | self.render_cache['expanded_ids'].pop(name, set()))
                - records.keys())
        else:
            records = {}
        if ids:
            with Transaction().set_context(context, **binary_context):
                loaded = Relation.read(ids, read_fields)
                if binary_context:
                    restore_empty_binaries(Relation, loaded, read_fields)
                records.update((record['id'], record) for record in loaded)
        child = relation_view.get('field_childs')
        if child and view_type == 'tree' and state.get('expanded') and item_keys is None:
            # Descendants are visible in the tree, but are not direct members
            # of the relation. Never add them to the parent's write payload.
            expanded = set(state['expanded'])
            known = {entry['id'] for entry in entries}
            level = [entry['id'] for entry in entries if entry['id']]
            while level:
                level = list(dict.fromkeys(id_ for parent in level
                    if str(parent) in expanded
                    for id_ in records.get(parent, {}).get(child) or [] if id_ not in known))
                if not level:
                    break
                with Transaction().set_context(context, **binary_context), check_access():
                    loaded = Relation.read(level, read_fields)
                known.update(level)
                records.update((row['id'], row) for row in loaded)
                entries.extend({'key': str(id_), 'id': id_, 'item': id_,
                        'deleted': False, 'descendant': True} for id_ in level)
        for entry in visible:
            item = entry['item']
            if entry['id']:
                entry['values'] = records.get(entry['id'], {})
                if isinstance(item, dict):
                    draft = decode_value(item.get('values', {}))
                    entry['baseline'] = entry['values']
                    entry['dirty'] = list(draft)
                    entry['values'] = {**entry['values'], **draft}
                    for name in draft:
                        entry['values'].pop(name + '.', None)
            elif isinstance(item, dict):
                entry['values'] = decode_value(
                    item.get('values', item))
                if (Relation.__name__ == 'ir.note'
                        and 'message_wrapped' in read_fields):
                    note = Relation(message=entry['values'].get('message'))
                    entry['values']['message_wrapped'] = (
                        note.on_change_with_message_wrapped())
                entry['values'].setdefault(
                    'rec_name',
                    entry['values'].get(
                        Relation._rec_name, _('New record')))
            else:
                entry['values'] = {'rec_name': stringify(item)}
        return relation_view, entries

    def tree_hidden(self, node):
        definition = self.view['fields'].get(node.get('name'), {})
        return bool((definition.get('states') or node.get('states')
                or node.get('invisible'))
            and self.states(definition, node.attrib)[2])

    def tree_content(self, node, occurrence, *, editable, expanded, autofocus=False):
        """Render the same cell, including its affixes, on initial and partial loads."""
        name = node.get('name')
        definition = self.view['fields'].get(name, {})
        widget = node.get('widget') or definition.get('type', 'char')
        target = 'cell-' + self.field_id(name, node.attrib, occurrence) if editable else None

        def affixes(kind):
            for affix in node.findall(kind):
                attributes = dict(affix.attrib)
                attributes.setdefault('name', name)
                self.tree_affix(attributes)

        # Let Dominate append both affixes and value in creation order.
        with div(id=target, cls='vs-tree-content') as content:
            if self.tree_hidden(node):
                return content
            if widget in self.url_widgets:
                self.tree_affix(node.attrib, protocol=widget)
            if node.get('icon'):
                self.tree_affix(node.attrib)
            affixes('prefix')
            if expanded and widget in self.textarea_widgets | self.x2many_widgets:
                self.render(name, node.attrib, compact=True, occurrence=occurrence)
            elif widget == 'url' and self.states(definition, node.attrib)[0]:
                # Sao shows only the link icon for read-only URLs.
                pass
            elif editable and widget not in self.x2many_widgets:
                attributes = dict(node.attrib)
                if widget in self.textarea_widgets:
                    # Preserve multiline drafts even in a collapsed row.
                    text = self.values.get(name) or ''
                    attributes['widget'] = 'text' if '\n' in text or '\r' in text else 'char'
                if autofocus and not self.states(definition, attributes)[0]:
                    attributes['autofocus'] = '1'
                self.render(name, attributes, compact=True, occurrence=occurrence)
            else:
                self.display(name, node.attrib)
                if editable and widget == 'many2many':
                    self.tree_relation_actions(name, definition, node.attrib)
            affixes('suffix')
        return content

    def tree_affix(self, attributes, protocol=None):
        attributes = dict(attributes)
        name = attributes.get('name')
        definition = self.view.get('fields', {}).get(name, {})
        if name and self.states(definition, attributes)[2]:
            return None
        value = self.values.get(name)
        icon_name = attributes.get('icon')
        if icon_name and icon_name in self.Model._fields:
            icon_name = self.values.get(icon_name)
        icon_type = attributes.get('icon_type', 'icon')
        title = attributes.get('string', '')
        border = attributes.get('border')
        image_class = 'vs-tree-affix'
        if border in {'rounded', 'circle'}:
            image_class += ' vs-image-' + border
        if protocol:
            href = stringify(value)
            if href:
                href = {
                    'email': 'mailto:',
                    'callto': 'callto:',
                    'sip': 'sip:',
                    }.get(protocol, '') + href
            with a(
                    href=href or None,
                    target='_blank', rel='noreferrer noopener',
                    cls=image_class,
                    title=title or stringify(value)) as link:
                icon(icon_name or 'public')
            return link
        if icon_name:
            if icon_type == 'url':
                return img(
                    src=image_url(icon_name, attributes, 20), alt=title,
                    cls=image_class)
            if icon_type == 'color':
                from .views import css_color
                color = css_color(icon_name)
                return span(
                    '', cls=image_class + ' vs-tree-affix-color',
                    style=(
                        'background-color:%s' % color if color else None),
                    title=title)
            with span(cls=image_class, title=title) as image:
                icon(str(icon_name).removeprefix('tryton-'))
            return image
        if attributes.get('icon'):
            # An empty dynamic icon must not repeat the field as text.
            return None
        text = title if title else stringify(value)
        if text:
            return span(text, cls=image_class)
        return None

    def x2many_suggestions(
            self, id_, choices, name, field_id, can_create=False,
            modal_target='#modal', input_id=None, open_=False):
        X2ManyAction = self.pool.get('cassini.x2many.action')
        RelationSearch = self.pool.get('cassini.relation.search')
        OpenRelationNew = self.pool.get('cassini.open.relation.new')
        include = '#' + input_id if input_id else None
        with div(
                id=id_, cls='vs-relation-completion',
                role='listbox',
                data_open=str(bool(open_)).lower()) as suggestions:
            for record_id, title in choices:
                button(
                    title, type='button',
                    cls='vs-relation-option',
                    role='option',
                    data_many2many_choice=record_id,
                    hx_post=X2ManyAction.url(
                        tab=self.tab['id'],
                        record=self.record['key'],
                        field=name,
                        action='add'),
                    hx_vals=json.dumps({'value': record_id}),
                    hx_target='#' + field_id,
                    hx_swap='outerHTML')
            with div(cls='vs-relation-completion-actions'):
                button(
                    _('Search…'), type='button',
                    cls='vs-relation-completion-action',
                    hx_get=RelationSearch.url(
                        tab=self.tab['id'],
                        record=self.record['key'],
                        field=name),
                    hx_include=include,
                    hx_target=modal_target,
                    hx_swap='innerHTML')
                if can_create and self.endpoint != 'preferences':
                    button(
                        _('Create…'), type='button',
                        cls='vs-relation-completion-action',
                        hx_post=OpenRelationNew.url(
                            tab=self.tab['id'],
                            record=self.record['key'],
                            field=name),
                        hx_include=include,
                        hx_target='#workspace',
                        hx_swap='outerHTML')
        return suggestions

    def can_run_tree_action(self, view_type):
        # A saved row can have its own actions even in a computed list.
        return (view_type == 'tree' and self.editable
            and self.endpoint == 'record' and self.tab.get('view_type') == 'form'
            and not self.tab.get('_x2many_form_depth')
            and bool(self.record.get('id')))

    def x2many(
            self, name, widget, value, definition, attributes,
            field_id, readonly, required, *, fixed_rows=None, dialog=None):
        X2ManyAction = self.pool.get('cassini.x2many.action')
        RelationAutocomplete = self.pool.get(
            'cassini.relation.autocomplete')
        OpenRelationNew = self.pool.get(
            'cassini.open.relation.new')
        RelationSearch = self.pool.get(
            'cassini.relation.search')
        OpenRelationRecord = self.pool.get(
            'cassini.open.relation.record')
        relation = definition.get('relation')
        if fixed_rows is not None:
            # Effective company values are accessed through the owning
            # model. The value model need not even implement ModelView.
            relation_access = dict(read=True, write=not readonly,
                create=False, delete=False)
        else:
            relation_access = self.model_access(relation) if relation else {}
            if not relation_access.get('read'):
                return div(id=field_id + '-input', cls='vs-hidden')
        depth = self.tab.get('_x2many_form_depth', 0)
        record_key = self.record['key']
        # Nested lines use the draft dialog, never the inline editor.
        popup_create = (depth == 1 and not readonly and widget == 'one2many'
            and self.tab.get('kind') == 'window'
            and self.tab['relation_origin'].get('type') == 'one2many')
        if depth:
            readonly = True
            record_key = self.record['relation_key']
            if depth >= 2 or self.tab.get('kind') not in {'window', 'wizard'}:
                with div(id=field_id + '-input', cls='vs-x2many-panel') as control:
                    with div(cls='vs-x2many-menu'):
                        label(attributes.get('string') or definition.get('string')
                            or name, cls='vs-x2many-string')
                        span(str(len(value or [])), cls='vs-x2many-badge')
                return control
        modal_target = (
            '#relation-modal'
            if self.endpoint == 'preferences' else '#modal')
        modes, state = self.x2many_state(self.record, name, widget, attributes)
        view_type = state.get('view')
        if view_type not in modes:
            view_type = modes[0]
            state['view'] = view_type
        if dialog:
            view_type = 'tree'
        if fixed_rows is None:
            relation_view, rows = self.x2many_rows(
                definition, attributes, value, state, view_type)
        else:
            relation_view = definition['views']['tree']
            rows = [{'key': key, 'id': None, 'deleted': False, 'values': {}}
                for key in fixed_rows]
            state['selected'] = []
        relation_root = ElementTree.fromstring(
            relation_view.get('arch') or '<tree/>')
        inline_create = (
            not depth and widget == 'one2many'
            and (view_type in {'form', 'list-form'} or (
                view_type == 'tree'
                and relation_root.attrib.get('editable') in {'1', 'top', 'bottom'}
                and str(relation_root.attrib.get('creatable', '1')).lower()
                not in {'0', 'false', 'no'})))
        row_keys = [row['key'] for row in rows]
        current = state.get('current')
        if current not in row_keys:
            current = row_keys[0] if row_keys else None
            state['current'] = current
        stored_selection = state.get('selected')
        if stored_selection:
            keys = set(row_keys)
            selected = [key for key in stored_selection if key in keys]
        else:
            selected = [current] if stored_selection is None and current else []
        state['selected'] = selected
        position = row_keys.index(current) + 1 if current else 0
        hierarchy = None
        badge = '%s / %s' % (position or '_', len(rows))
        if view_type == 'tree' and relation_view.get('field_childs'):
            hierarchy = TreeHierarchy(row_keys, {row['key']: row for row in rows},
                relation_view['field_childs'])
            badge = '%s / %s' % (hierarchy.position(current), len(hierarchy.roots))
        current_row = next(
            (row for row in rows if row['key'] == current), None)
        can_create = (
            (not readonly or popup_create)
            and relation_access['create']
            and str(attributes.get('create', '1')).lower()
            not in {'0', 'false', 'no'})
        can_delete = (
            not readonly
            and (
                widget == 'many2many'
                or relation_access['delete'])
            and str(attributes.get('delete', '1')).lower()
            not in {'0', 'false', 'no'})
        size = self.evaluate(attributes.get('size', definition.get('size')))
        size_limit = (
            isinstance(size, (int, float))
            and not isinstance(size, bool)
            and size >= 0
            and len(value or []) >= size)
        has_add_remove = (
            widget == 'many2many'
            or attributes.get(
                'add_remove', definition.get('add_remove')) is not None)
        can_add = (
            has_add_remove
            and not readonly
            and relation_access['read']
            and not size_limit)
        if size_limit:
            can_create = False
        target = '#screen-' + dialog if dialog else '#' + field_id

        active_rows = [row for row in rows if not row['deleted']]
        restore_selection = (definition.get('type') == 'one2many'
            and can_delete and bool(state.get('deleted')))

        def action_button(
                action, image, title, disabled=False, values=None,
                include=None):
            with button(
                    type='button',
                    cls='vs-icon-button',
                    title=title,
                    aria_label=title,
                    disabled=disabled or None,
                    data_x2many_action=action,
                    data_restore_selection=(
                        'true' if action == 'undelete' and restore_selection else None),
                    data_relation_remove=(
                        'true' if action in {'remove', 'delete'} else None),
                    hx_post=(
                        X2ManyAction.url(
                            tab=self.tab['id'],
                            record=record_key,
                            field=name,
                            action=action)
                        if not disabled or action in {'previous', 'next'}
                        or (action == 'undelete' and restore_selection)
                        else None),
                    hx_vals=json.dumps(values) if values else None,
                    hx_include=include,
                    hx_target=target, hx_swap='outerHTML'):
                icon(image)

        def render_menu():
            with div(cls='vs-x2many-menu'):
                label(
                    attributes.get('string')
                    or definition.get('string')
                    or name,
                    cls='vs-x2many-string%s' % (
                        ' vs-label-required' if required and not readonly else ''))
                with div(
                        cls='vs-x2many-toolbar',
                        role='toolbar',
                        aria_label=_('Relation actions')):
                    if view_type == 'tree':
                        list_layout_picker(self.tab, relation_view, name)
                    if has_add_remove:
                        suggestions_id = field_id + '-suggestions'
                        entry_id = field_id + '-relation-input'
                        if can_add:
                            with button(
                                    type='button',
                                    cls='vs-icon-button vs-relation-search',
                                    title=_('Search'), aria_label=_('Search'),
                                    aria_expanded='false',
                                    aria_controls=entry_id):
                                icon('search')
                        with div(
                                cls=(
                                    'vs-relation '
                                    'vs-many2many-entry'),
                                data_x2many_add_widget='true',
                                data_many2many_widget=(
                                    'true'
                                    if widget == 'many2many' else None)) as entry:
                            input_(
                                id=entry_id,
                                type='text', name='query',
                                autocomplete='off',
                                disabled=not can_add or None,
                                cls='vs-input vs-x2many-add-input',
                                placeholder=attributes.get('help'),
                                data_x2many_add_input='true',
                                data_many2many_input=(
                                    'true'
                                    if widget == 'many2many' else None),
                                hx_post=(
                                    RelationAutocomplete.url(
                                        tab=self.tab['id'],
                                        record=record_key,
                                        field=name)
                                    if can_add and str(attributes.get(
                                        'completion', '1')).lower()
                                    not in {'0', 'false', 'no'} else None),
                                hx_trigger=(
                                    'input changed delay:250ms'
                                    if can_add and str(attributes.get(
                                        'completion', '1')).lower()
                                    not in {'0', 'false', 'no'} else None),
                                hx_target='#' + suggestions_id,
                                hx_swap='outerHTML',
                                hx_sync='this:replace',
                                hx_include='this')
                            entry.add(self.x2many_suggestions(
                                    suggestions_id, [], name, field_id,
                                    can_create=can_create,
                                    modal_target=modal_target,
                                    input_id=entry_id))
                        with button(
                                type='button',
                                cls='vs-icon-button',
                                title=_('Add'),
                                aria_label=_('Add'),
                                disabled=not can_add or None,
                                hx_get=(
                                    RelationSearch.url(
                                        tab=self.tab['id'],
                                        record=record_key,
                                        field=name)
                                    if can_add else None),
                                hx_include=(
                                    '#' + entry_id if can_add else None),
                                hx_target=modal_target,
                                hx_swap='innerHTML',
                                data_x2many_add='true',
                                data_many2many_add=(
                                    'true'
                                    if widget == 'many2many' else None)):
                            icon('add')
                    if widget == 'many2many':
                        span(
                            badge, cls='vs-x2many-badge', title=badge,
                            data_tree_size=len(hierarchy.roots) if hierarchy else None)
                    else:
                        action_button(
                            'switch', 'switch', _('Switch'),
                            disabled=len(modes) < 2 or not rows)
                        action_button(
                            'previous', 'back', _('Previous'),
                            disabled=position <= 1)
                        span(
                            badge, cls='vs-x2many-badge', title=badge,
                            data_tree_size=len(hierarchy.roots) if hierarchy else None)
                        action_button(
                            'next', 'forward', _('Next'),
                            disabled=not position or position >= len(rows))
                        with button(
                                type='button',
                                cls='vs-icon-button',
                                title=_('New'),
                                aria_label=_('New'),
                                disabled=not can_create or None,
                                hx_post=(
                                    X2ManyAction.url(
                                        tab=self.tab['id'],
                                        record=record_key,
                                        field=name,
                                        action='new')
                                    if (inline_create or attributes.get('product')) and can_create else
                                    OpenRelationNew.url(
                                        tab=self.tab['id'],
                                        record=record_key,
                                        field=name)
                                    if can_create else None),
                                hx_include=(
                                    '#' + entry_id
                                    if has_add_remove else None),
                                hx_target=(
                                    modal_target if attributes.get('product') else
                                    target if inline_create
                                    else '#workspace'),
                                hx_swap='innerHTML' if attributes.get('product') else 'outerHTML',
                                data_x2many_action='new',
                                data_x2many_inline_new=(
                                    'true' if inline_create else None)):
                            icon('create')
                        with button(
                                type='button',
                                cls='vs-icon-button',
                                title=_('Open'),
                                aria_label=_('Open'),
                                data_x2many_action='open',
                                disabled=(
                                    not current_row
                                    or (
                                        current_row['id']
                                        and not relation_access['read'])
                                    or (
                                        not current_row['id']
                                        and not can_create)) or None,
                                hx_post=(
                                    (
                                        OpenRelationRecord.url(
                                            tab=self.tab['id'],
                                            model=definition.get('relation'),
                                            record=current_row['id'],
                                            source_record=record_key,
                                            field=name)
                                        if current_row['id'] else
                                        OpenRelationNew.url(
                                            tab=self.tab['id'],
                                            record=record_key,
                                            field=name,
                                            item=current_row['key']))
                                    if current_row and (
                                        (
                                            current_row['id']
                                            and relation_access['read'])
                                        or (
                                            not current_row['id']
                                            and can_create))
                                    else None),
                                hx_target='#workspace',
                                hx_swap='outerHTML'):
                            icon('open')
                    if can_delete and widget != 'many2many':
                        with button(
                                type='button',
                                cls='vs-icon-button vs-mobile-tools',
                                title=_('Tools'), aria_label=_('Tools'),
                                aria_expanded='false',
                                aria_controls=field_id + '-tools'):
                            toolbox_icon()
                    with div(cls='vs-relation-tools', id=field_id + '-tools'):
                        if has_add_remove:
                            action_button(
                                'remove', 'remove', _('Remove'),
                                disabled=not can_delete or not active_rows)
                        if widget != 'many2many':
                            action_button(
                                'delete', 'delete', _('Delete'),
                                disabled=not can_delete or not active_rows)
                        action_button(
                            'undelete', 'undo', _('Undelete'),
                            disabled=not can_delete or not state.get('deleted')
                            or (restore_selection and not any(
                                row['deleted'] and row['key'] in selected
                                for row in rows)))

        with div(
                id=field_id + '-input',
                cls='vs-x2many-panel%s' % (
                    ' vs-many2many-panel'
                    if widget == 'many2many' else ' vs-one2many-panel'),
                data_x2many=name,
                data_orientation=attributes.get(
                    'orientation', 'left_to_right')) as control:
            if fixed_rows is None and not dialog:
                render_menu()
            with div(
                    cls='vs-x2many-content',
                    style=(
                        'min-height:%spx;max-height:%spx'
                        % (attributes['height'], attributes['height'])
                        if str(attributes.get('height', '')).isdigit()
                        else None)) as content:
                if view_type in {'tree', 'calendar', 'graph'}:
                    from .views import ViewRenderer

                    records = {}
                    for row in rows:
                        records[row['key']] = {
                            'key': row['key'],
                            'relation_key': 'nested~%s~%s~%s' % (
                                record_key, name, row['key']),
                            'dom_key': '%s-%s-%s' % (
                                self.record.get('dom_key', self.record['key']),
                                name, row['key']),
                            'id': row['id'],
                            'values': row['values'],
                            'baseline': row.get('baseline', {}),
                            'dirty': row.get('dirty', ()),
                            'new': fixed_rows is None and row['id'] is None,
                            'deleted': row['deleted'],
                            'descendant': row.get('descendant', False),
                            'removed': row.get('removed', False),
                            'x2many': state.get('children', {}).get(row['key'], {}),
                            }
                    order = state.get('order', definition.get('order'))
                    # A function field can return records in any order.
                    if (isinstance(self.Model._fields.get(name), fields.Function)
                            and not state.get('sorted_ids')):
                        order = []
                    relation_tab = {
                        'id': self.tab['id'],
                        'kind': self.tab.get('kind'),
                        '_x2many_form_depth': depth + 1,
                        'relation_picker': dialog,
                        'model': definition['relation'],
                        'domain': encode_value(self.relation_domain(
                                definition, include_add_remove=False)) if fixed_rows is None else [],
                        'exclude_fields': self.relation_excluded_fields(
                            definition, self.Model._fields.get(name)),
                        'records': records,
                        'record_order': row_keys,
                        '_hierarchy': hierarchy,
                        'order': order,
                        'current_record': current,
                        'selected': selected,
                        'expanded': state.setdefault('expanded', []),
                        'column_visibility': state.setdefault(
                            'column_visibility', {}),
                        'access': dict(relation_access),
                        'context': encode_value(self.relation_context(definition)),
                        'screen_width': self.tab.get('screen_width'),
                        'focus_record': state.get('_focus_record'),
                        'relation_origin': {
                            # Fixed rows have no inverse field on the parent.
                            'parent_eval': (self.parent_eval(name, definition)
                                if fixed_rows is None else {}),
                            'record': record_key,
                            'field': name,
                            'target': target,
                            'editable': not readonly,
                            'class_buttons': (
                                not dialog and self.can_run_tree_action(view_type)),
                            'type': widget,
                            },
                        }
                    relation_tab['access']['write'] = (
                        relation_tab['access']['write'] and not readonly)
                    relation_tab['access']['create'] = (
                        relation_tab['access']['create'] and not readonly)
                    screen = ViewRenderer(None)
                    if view_type == 'tree':
                        content.add(screen.tree(relation_tab, relation_view, fixed_rows=fixed_rows))
                    else:
                        relation_tab.update(
                            title=definition['string'],
                            search_context=relation_tab['context'],
                            record_order=[row['key'] for row in active_rows],
                            calendar_mode=state.get('calendar_mode', relation_root.get('mode', 'month')),
                            calendar_date=state.get('calendar_date'))
                        relation_tab['access']['create'] = can_create and not size_limit
                        if view_type == 'calendar':
                            screen.calendar(relation_tab, relation_view, relation_root)
                        else:
                            screen.graph(relation_tab, relation_view, relation_root)
                elif view_type == 'list-form':
                    with div(cls='vs-list-form'):
                        for row in rows:
                            with div(cls='vs-card', data_record_key=row['key']):
                                self.x2many_form(name, definition, relation_view, row,
                                    readonly, relation_access)
                else:
                    self.x2many_form(
                        name, definition, relation_view,
                        current_row, readonly, relation_access)
        return control

    @staticmethod
    def pending_relation_attributes(record):
        if not record or not record.get('deleted'):
            return {}
        removed = record.get('removed')
        message = (
            _('This record will be unlinked when you save.')
            if removed else _('This record will be deleted when you save.'))
        return {
            'data_pending_relation': 'remove' if removed else 'delete',
            'title': message,
            'aria_description': message,
            }

    def x2many_form(
            self, name, definition, relation_view,
            current_row, readonly, relation_access):
        # Sao keeps rendering the form view when the relation is empty.  The
        # disabled fields explain what a new row will contain and, crucially,
        # preserve the layout selected by ``mode="form,tree"``.
        from .views import ViewRenderer

        renderer = self.x2many_form_renderer(
            name, definition, relation_view, current_row, readonly, relation_access)
        root = renderer.root
        with div(
                cls='vs-form vs-x2many-form',
                data_record_key=current_row['key'] if current_row else None,
                style=ViewRenderer.form_grid_style(
                    root, root.attrib.get('col', 4)),
                **self.pending_relation_attributes(current_row)) as form:
            ViewRenderer(None).form_children(
                form, root, renderer, renderer.tab, renderer.record,
                inherited_readonly=not renderer.editable,
                columns=root.attrib.get('col', 4))

    def x2many_form_renderer(
            self, name, definition, relation_view, current_row, readonly,
            relation_access):
        from .views import parse_architecture

        values = current_row['values'] if current_row else {}
        record_id = current_row['id'] if current_row else None
        # Draft rows omit the inverse field from the write payload. Domains
        # for autocomplete and search still need the parent in their context.
        if (current_row and not record_id and self.record.get('id')
                and definition.get('type') == 'one2many'):
            inverse = definition.get('relation_field') or self.Model._fields[name].field
            field = self.pool.get(definition['relation'])._fields.get(inverse)
            if field and field._type == 'many2one':
                values = {**values, inverse: self.record['id']}
            elif field and field._type == 'reference':
                values = {**values, inverse: '%s,%s' % (
                        self.Model.__name__, self.record['id'])}
        item = current_row['key'] if current_row else 'empty'
        parent_key = self.record.get('relation_key', self.record['key'])
        dom_key = self.record.get('dom_key', self.record['key'])
        relation_tab = dict(self.tab)
        relation_tab.update({
                'model': definition['relation'],
                'domain': encode_value(self.relation_domain(definition, include_add_remove=False)),
                'context': encode_value(self.relation_context(definition)),
                'view': relation_view,
                'exclude_fields': self.relation_excluded_fields(
                    definition, self.Model._fields.get(name)),
                'relation_origin': {
                    'parent_eval': self.parent_eval(name, definition),
                    'type': definition['type'],
                    'record': parent_key,
                    'can_translate': self.can_translate(),
                    'field': name,
                    'target': '#' + dom_id(
                        'field', self.tab['id'], dom_key, name),
                    'editable': not readonly,
                    },
                '_x2many_form_depth': (
                    self.tab.get('_x2many_form_depth', 0) + 1),
                })
        can_edit = bool(
            current_row and not current_row.get('deleted') and not readonly
            and (
                relation_access['write']
                if current_row.get('id') else relation_access['create']))
        relation_record = {
            'key': item,
            'relation_key': 'nested~%s~%s~%s' % (parent_key, name, item),
            'dom_key': '%s-%s-%s' % (dom_key, name, item),
            'id': record_id,
            'values': values,
            'baseline': current_row.get('baseline', {}) if current_row else {},
            'dirty': current_row.get('dirty', ()) if current_row else (),
            'new': record_id is None,
            'x2many': self.record.setdefault('x2many', {}).setdefault(
                name, {}).setdefault('children', {}).setdefault(item, {}),
            }
        return WidgetRenderer(
            relation_tab, relation_record, relation_view,
            editable=can_edit, endpoint='x2many',
            root=parse_architecture(relation_view))

    def dependency_record(self, dependencies):
        values = {}
        for name in dependencies:
            if name.startswith('_parent_') and '.' in name:
                # Model.__init__ accepts dotted parent arguments, just as
                # supplied by Sao's _get_on_change_args for a draft.
                value = self.record_context
                for part in name.split('.'):
                    if not isinstance(value, dict) or part not in value:
                        break
                    value = value[part]
                else:
                    values[name] = value
                continue
            if name == 'id' or name not in self.Model._fields:
                continue
            value = self.values.get(name)
            field = self.Model._fields[name]
            if field._type in {'many2one', 'one2one'}:
                if isinstance(value, (list, tuple)):
                    value = value[0] if value else None
                if value is not None and not isinstance(value, (dict, int)):
                    continue
            values[name] = value
        return self.Model(self.record.get('id'), **values)

    def screen_domain(self, name):
        """Like Sao Group.domain4inversion, ignore constraints on readonly fields."""
        def clean(domain):
            if is_leaf(domain):
                if self.view['fields'].get(domain[0], {}).get('readonly'):
                    return []
                return domain
            return [clean(part) if isinstance(part, (tuple, list)) else part
                for part in domain]

        domain = decode_value(self.tab.get('domain', []))
        if not domain or not name:
            return []
        inverted = domain_inversion(clean(domain), name, self.record_context)
        if inverted is False:
            return [('id', '=', None)]
        return [] if inverted is True else inverted

    def selection(self, definition):
        if definition.get('relation'):
            return self.relation_choices(definition, limit=None)
        selection = definition.get('selection') or []
        if isinstance(selection, str):
            record = self.dependency_record(definition.get('selection_change_with') or [])
            method = getattr(record, selection, None)
            with Transaction().set_context(decode_value(self.tab.get('context', {}))):
                selection = method() if method else []
        if definition.get('type') == 'reference':
            name = definition.get('name')
            domain = self.screen_domain(name)
            if domain:
                prepared = prepare_reference_domain(domain, name)
                models = extract_reference_models(prepared, name) if prepared else set()
                if models:
                    selection = [(model, title) for model, title in selection if model in models]
        if definition.get('sort', True):
            selection = sorted(selection, key=lambda pair: (pair[1] or '').casefold())
        return selection

    def check_relation_size(self, definition, count):
        size = self.evaluate(definition.get('size'))
        if type(size) is int and 0 <= size < count:
            raise ValueError(_('Invalid value for %s') % definition['string'])

    def relation_context(self, definition, *, search=False):
        # Defaults belong to the parent model. Apply the relation's own
        # defaults below without leaking e.g. invoice.type into line.type.
        context = {k: v for k, v in decode_value(self.tab.get('context', {})).items()
            if not k.startswith('default_')}
        context.update(self.evaluate(definition.get('context'), {}) or {})
        timestamp = definition.get('datetime_field')
        if timestamp:
            context['_datetime'] = self.values.get(timestamp)
        if search:
            context.update(self.evaluate(definition.get('search_context'), {}) or {})
        return context

    def relation_order(self, definition):
        order = self.evaluate(definition.get('search_order'))
        if isinstance(order, dict):
            order = order.get(definition.get('relation'))
        return order

    def relation_excluded_fields(self, definition, field):
        """Hide the inverse link and other many2ones fixed by the parent."""
        inverse = definition.get('relation_field') or getattr(field, 'field', None)
        excluded = [inverse] if inverse else []
        if (definition.get('type') != 'one2many'
                or definition.get('domain') in (None, '', '[]', [])):
            return excluded
        # add_remove only restricts the picker, not existing rows.
        domain = self.relation_domain(definition, include_add_remove=False)
        if domain:
            Relation = self.pool.get(definition['relation'])
            expression = parse_domain(domain)
            for name in sorted(expression.variables):
                target = Relation._fields.get(name)
                if not target or target._type != 'many2one' or name == inverse:
                    continue
                single, key, value = unique_value(expression.inverse(name, {}))
                if single and key == name and type(value) is int:
                    excluded.append(name)
        return excluded

    def relation_domain(self, definition, *, include_add_remove=True):
        relation = definition.get('relation')
        if not relation:
            return []
        attributes = next((
                node.attrib for node in self.root.iter('field')
                if node.attrib.get('name') in self.view.get('fields', {})
                and self.view['fields'][node.attrib['name']] is definition), {})
        domain = definition.get('domain', attributes.get('domain')) or []
        add_remove = definition.get(
            'add_remove', attributes.get('add_remove')) if include_add_remove else None
        if isinstance(domain, str) or isinstance(add_remove, str):
            try:
                decoder = PYSONDecoder(self.state_context)
                if isinstance(domain, str):
                    domain = decoder.decode(domain)
                if isinstance(add_remove, str):
                    add_remove = decoder.decode(add_remove)
            except Exception:
                domain = []
                add_remove = None
        if definition.get('type') == 'reference':
            name = definition.get('name')
            if isinstance(domain, dict):
                domain = domain.get(relation, [])
            screen = self.screen_domain(name)
            if screen:
                screen = prepare_reference_domain(filter_leaf(screen, name, relation), name)
                domain = concat(localize_domain(screen, name, strip_target=True), domain)
        elif definition.get('type') in self.relation_widgets | self.x2many_widgets:
            name = definition.get('name')
            screen = self.screen_domain(name)
            if screen:
                domain = concat(localize_domain(screen, name), domain)
        if add_remove is not None:
            domain = [domain, add_remove]
        return domain

    def relation_defaults(self, definition):
        """Return values imposed by the domain of a relation field.

        Sao validates each field of a newly-created related record against
        the inverted relation domain.  When the inversion has one possible
        value, it assigns that value before running on-change methods.  The
        server must do the same before it renders the first form fragment.
        """
        relation = definition.get('relation')
        if not relation:
            return {}
        Relation = self.pool.get(relation)
        domain = self.relation_domain(definition)
        return domain_defaults(Relation, domain, Relation._fields)

    def relation_choices(self, definition, text=None, limit=100):
        relation = definition.get('relation')
        if not relation:
            return []
        Relation = self.pool.get(relation)
        domain = self.relation_domain(definition)
        order = self.relation_order(definition)
        try:
            with Transaction().set_context(self.relation_context(definition, search=True)):
                if text:
                    return [
                        (value['id'], value['name'])
                        for value in Relation.autocomplete(text, domain, limit, order=order)
                        if value.get('id')]
                records = Relation.search(domain, limit=limit, order=order)
                return [(record.id, record.rec_name) for record in records]
        except Exception:
            return []

    def relation_title(self, definition, record_id):
        if not record_id:
            return ''
        try:
            relation = definition['relation']
            cache = self.render_cache.setdefault('relation_titles', {})
            context = self.relation_context(definition)
            key = relation, int(record_id), json.dumps(encode_value(context))
            if key not in cache:
                with Transaction().set_context(context):
                    cache[key] = self.related_names(
                        self.pool.get(relation), [key[1]]).get(key[1], '')
            return cache[key]
        except Exception:
            return ''

    @staticmethod
    def relation_suggestions(
            id_, choices, search_url=None, new_url=None, open_=False,
            modal_target='#modal', input_id=None):
        include = '#' + input_id if input_id else None
        with div(
                id=id_, cls='vs-relation-completion',
                role='listbox',
                data_open=str(bool(open_)).lower()) as suggestions:
            for record_id, title in choices:
                button(
                    title, type='button',
                    cls='vs-relation-option',
                    role='option',
                    data_relation_choice=record_id,
                    data_relation_title=title)
            if not search_url:
                return suggestions
            with div(cls='vs-relation-completion-actions'):
                button(
                    _('Search…'), type='button',
                    cls='vs-relation-completion-action',
                    hx_get=search_url,
                    hx_include=include,
                    hx_target=modal_target,
                    hx_swap='innerHTML')
                if new_url:
                    button(
                        _('Create…'), type='button',
                        cls='vs-relation-completion-action',
                        hx_post=new_url,
                        hx_include=include,
                        hx_target='#workspace',
                        hx_swap='outerHTML')
        return suggestions

    def progress_bar(self, name, value, definition, attributes, *, text_only=False):
        maximum = Decimal(attributes.get('max') or '1')
        percent = Decimal(0)
        text = ''
        if value not in (None, '') and maximum > 0:
            percent = Decimal(str(value)) * 100 / maximum
            digits = self.evaluate(attributes.get('digits', definition.get('digits')))
            if (isinstance(digits, (list, tuple)) and len(digits) > 1
                    and digits[1] is not None):
                # Sao shifts the field precision when applying a factor of 100.
                places = max(0, digits[1] - 2)
            else:
                places = max(0, -round(percent, 3).normalize().as_tuple().exponent)
            text = self.format_numeric(name, percent, {
                    'widget': 'numeric', 'digits': (None, places),
                    }) + '%'
        if text_only:
            return text
        width = min(100, max(0, percent))
        direction = {
            'right_to_left': 'left',
            'top_to_bottom': 'bottom',
            'bottom_to_top': 'top',
            }.get(attributes.get('orientation'), 'right')
        return div(
            span(text), cls='vs-progress', role='progressbar',
            aria_label=attributes.get('string') or definition.get('string') or name,
            aria_valuemin='0', aria_valuemax='100', aria_valuenow=float(width),
            aria_valuetext=text or None, title=text or None,
            style=f'--vs-progress-width:{width:f}%;--vs-progress-direction:{direction}')

    def relation_source_key(self):
        key = self.record['key']
        if self.endpoint == 'company':
            return 'company~%s~%s' % (key, self.record['company'])
        if self.endpoint == 'x2many':
            origin = self.tab['relation_origin']
            return 'child~%s~%s~%s' % (origin['record'], origin['field'], key)
        return key

    def tree_relation_actions(self, name, definition, attributes):
        readonly, _required, invisible = self.states(definition, attributes)
        if (not self.editable or readonly or invisible
                or not self.model_access(definition['relation'])['read']):
            return
        Search = self.pool.get('cassini.relation.search')
        count = len(self.values.get(name) or [])
        size = self.evaluate(attributes.get('size', definition.get('size')))
        for action, title in [('add', _('Add')), ('remove', _('Remove'))]:
            if action == 'remove':
                if not count or str(attributes.get('delete', 1)) == '0':
                    continue
            elif isinstance(size, int) and size >= 0 and count >= size:
                continue
            with button(type='button', cls='vs-relation-icon',
                    title=title, aria_label=title, data_tree_relation_action=action,
                    hx_get=Search.url(tab=self.tab['id'], record=self.relation_source_key(),
                        field=name, operation='remove' if action == 'remove' else ''),
                    hx_target='#modal', hx_swap='innerHTML'):
                icon(action)

    def tree_relation(self, name, items, definition, attributes, text_only):
        relation = definition.get('relation')
        count = len(items)
        text = '(%d)' % count
        if not relation or not self.model_access(relation)['read']:
            return text if text_only else span(text, cls='vs-value')
        entries = []
        url = None
        if (count > 3 and self.record.get('id')
                and name not in self.record.get('dirty', [])):
            if text_only:
                return text
            url = self.pool.get('cassini.tree.relation.names').url(
                tab=self.tab['id'], model=self.tab['model'],
                record=self.record['id'], field=name)
        elif items:
            if definition.get('datetime_field'):
                ids = [item.get('id') if isinstance(item, dict) else item
                    for item in items]
                with Transaction().set_context(self.relation_context(definition)):
                    labels = self.related_names(self.pool.get(relation),
                        [id_ for id_ in ids if id_])
            else:
                labels = self.render_cache.get('x2many_names', {}).get(relation, {})
            OpenResource = self.pool.get('cassini.open.resource')
            for item in items:
                if isinstance(item, dict):
                    id_ = item.get('id')
                    values = item.get('values', item)
                    title = values.get('rec_name') or values.get(
                        self.pool.get(relation)._rec_name)
                    title = title or labels.get(id_, _('New record'))
                else:
                    id_ = item
                    title = labels.get(id_)
                if title is not None:
                    link = (OpenResource.url(model=relation, record=id_)
                        if not text_only and id_ and id_ > 0 else None)
                    entries.append((str(title), link))
            if len(entries) == count <= 3:
                text = ', '.join(title for title, _ in entries)
        if text_only:
            return text
        if count == 1:
            if not entries or not entries[0][1]:
                return span(text, cls='vs-value')
            return span(text, cls='vs-value vs-tree-relation-link',
                data_relation_open='true', data_open_tab_url=entries[0][1])
        return span(text, cls='vs-value vs-tree-relation-link',
            data_relation_open='true',
            data_relation_label=attributes.get('string') or definition.get('string') or name,
            data_relation_url=url,
            data_relation_entries=json.dumps(entries, ensure_ascii=False) if not url else None)

    def display(self, name, attributes=None, *, text_only=False):
        if self.endpoint == 'record' and self.company_field(self.Model, name):
            return '' if text_only else self.company_button(name)
        attributes = attributes or {}
        definition = self.view.get('fields', {}).get(name, {})
        widget = attributes.get('widget') or definition.get('type', 'char')
        value = self.values.get(name)
        if widget in self.progress_widgets:
            return self.progress_bar(
                name, value, definition, attributes, text_only=text_only)
        symbol_value = value
        relation_value = None
        relation = definition.get('relation')
        if widget in self.relation_widgets and value:
            try:
                if isinstance(value, (list, tuple)):
                    value = value[0] if value else None
                relation_value = value
                related = self.values.get(name + '.')
                if related and not definition.get('datetime_field'):
                    value = related.get('rec_name', value)
                else:
                    value = self.relation_title(definition, value)
            except Exception:
                pass
        elif widget == 'reference' and value:
            try:
                model, record_id = value.split(',', 1)
                if record_id == '-1':
                    value = dict(self.selection(definition)).get(model, model)
                else:
                    value = self.relation_title(dict(definition, relation=model), record_id)
                    relation, relation_value = model, record_id
            except Exception:
                pass
        elif widget in self.x2many_widgets:
            return self.tree_relation(name, value or [], definition, attributes, text_only)
        elif widget in self.binary_widgets:
            present = self.binary_present(value)
            if text_only:
                return self.humanize_binary_size(value) if present else ''
            if not present:
                return span('', cls='vs-value vs-tree-binary')
            if widget == 'image' and (src := self.binary_href(name, value)):
                return img(src=src, alt=definition.get('string', name),
                    width=attributes.get('width', 300),
                    height=attributes.get('height', 100),
                    loading='lazy', cls='vs-tree-image')
            filename_field = (
                attributes.get('filename')
                or definition.get('filename')
                or getattr(self.Model._fields.get(name), 'filename', None))
            filename = self.values.get(filename_field)
            download_name = binary_filename(
                definition, filename, self.values.get('rec_name') or name)
            href = self.binary_href(name, value)
            with span(cls='vs-value vs-tree-binary') as binary:
                span(
                    self.humanize_binary_size(value),
                    cls='vs-tree-binary-size')
                if href:
                    with a(
                            href=href, cls='vs-icon-button',
                            title=_('Save as'), aria_label=_('Save as'),
                            download=download_name):
                        icon('download')
            return binary
        elif widget in {'selection', 'multiselection'}:
            choices = self.render_cache.get(('selection', name))
            if choices is None:
                choices = {
                    str(key): title
                    for key, title in self.selection(definition)
                    }
                if (not definition.get('relation') and isinstance(
                            definition.get('selection'), (list, tuple))):
                    self.render_cache['selection', name] = choices
            if widget == 'multiselection':
                value = ', '.join(
                    choices.get(str(item), stringify(item))
                    for item in (value or []))
            else:
                value = choices.get(str(value), stringify(value))
        elif widget == 'boolean':
            value = '✓' if value else ''
        elif widget == 'dict':
            value = '(%d)' % len(value or {})
        elif widget == 'html':
            if text_only:
                return value or ''
            return div(value or '', cls='vs-value vs-html')
        elif widget in self.date_widgets and value:
            context = self.temporal_context
            if isinstance(value, datetime):
                value = to_local_datetime(value, context)
            date_format_ = date_format(context)
            time_format_ = self.evaluate(
                definition.get('format'), '%H:%M:%S') or '%H:%M:%S'
            if widget == 'date' and isinstance(value, (date, datetime)):
                value = value.strftime(date_format_)
            elif widget == 'time' and isinstance(value, (time, datetime)):
                value = value.strftime(time_format_)
            elif isinstance(value, datetime):
                value = value.strftime('%s %s' % (
                    date_format_, time_format_))
            elif isinstance(value, date):
                value = value.strftime(date_format_)
            elif isinstance(value, time):
                value = value.strftime(time_format_)
        if widget == 'timedelta' or widget in self.numeric_widgets:
            value = self.format_numeric(name, value, attributes)
        symbol, position = self.get_symbol(
            symbol_value, definition, attributes)
        if text_only:
            text = stringify(value)
            if symbol and text:
                return f'{symbol} {text}' if position < .5 else f'{text} {symbol}'
            if symbol:
                return symbol
            return text
        if symbol:
            with span(cls='vs-value vs-monetary-value') as monetary:
                if position < .5:
                    span(symbol, cls='vs-monetary-symbol vs-symbol-start')
                span(stringify(value), cls='vs-monetary-amount')
                if position >= .5:
                    span(symbol, cls='vs-monetary-symbol vs-symbol-end')
            return monetary
        if relation_value and relation:
            try:
                relation_id = int(relation_value)
            except (TypeError, ValueError):
                relation_id = None
            if (relation_id and relation_id > 0
                    and self.model_access(relation)['read']):
                OpenResource = self.pool.get('cassini.open.resource')
                return span(
                    stringify(value), cls='vs-value vs-tree-relation-link',
                    data_relation_open='true',
                    data_open_tab_url=OpenResource.url(
                        model=relation, record=relation_id))
        if widget == 'text' and isinstance(value, str):
            # Keep the entire value selectable. Isolate very long tails so
            # the browser can skip shaping off-screen text until needed.
            if len(value) > 8192:
                return span(value[:8192], span(value[8192:], cls='vs-text-tail'),
                    cls='vs-value vs-tree-text', __pretty=False)
            return span(value, cls='vs-value vs-tree-text')
        return span(
            stringify(value),
            cls='vs-value%s' % (
                ' vs-temporal-value' if widget in self.date_widgets
                else ' vs-numeric-value'
                if widget in self.numeric_widgets else ''))
