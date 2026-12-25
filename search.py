import datetime
import io
import re
from collections import OrderedDict
from decimal import Decimal, InvalidOperation
from shlex import shlex
from types import GeneratorType
from xml.etree import ElementTree

from dateutil.parser import parse as parse_flexible_date
from dateutil.relativedelta import relativedelta
from trytond.modules.xgettext import _
from trytond.pool import Pool
from trytond.pyson import PYSONDecoder
from trytond.tools import timezone
from trytond.tools.domain_inversion import domain_inversion, unique_value
from trytond.transaction import Transaction

from .state import decode_value


OPERATORS = ('!=', '<=', '>=', '=', '!', '<', '>')
COMMON_SEARCH_FIELDS = (
    ('id', 'ID', 'integer'),
    ('create_uid', 'Created by', 'many2one'),
    ('create_date', 'Created at', 'datetime'),
    ('write_uid', 'Modified by', 'many2one'),
    ('write_date', 'Modified at', 'datetime'),
    )


def domain_defaults(Model, domain, names, values=None):
    """Infer unambiguous defaults for a new record from its screen domain."""
    defaults = {}
    if not domain:
        return defaults
    context = dict(values or {})
    for name in names:
        field = Model._fields[name]
        if field.readonly or name == 'id':
            continue
        inverted = domain_inversion(domain, name, context)
        single = field._type not in {
            'dict', 'many2many', 'multiselection', 'one2many'}
        unique, target, value = unique_value(inverted, single_value=single)
        if not unique:
            continue
        if field._type == 'reference' and target == name + '.id':
            model, record_id = value
            value = f'{model},{record_id}' if record_id is not None else None
        elif target != name:
            continue
        # A constraint on one member does not define the whole collection.
        if not single and not isinstance(value, (list, tuple, dict)):
            continue
        if field._type in {'many2one', 'one2one'} and value is not None:
            if type(value) is not int:
                continue
        defaults[name] = context[name] = value
    return defaults


def common_search_title(title):
    return {
        'ID': _('ID'),
        'Created by': _('Created by'),
        'Created at': _('Created at'),
        'Modified by': _('Modified by'),
        'Modified at': _('Modified at'),
        }[title]


class SearchLexer(shlex):
    """Sao's lexer for the human-readable domain language."""

    def __init__(self, value):
        super().__init__(io.StringIO(value), posix=True)
        self.commenters = ''
        self.quotes = '"'

        class WordCharacters:

            def __contains__(self, character):
                return character not in {
                    ':', '>', '<', '=', '!', '"', ';', '(', ')'}

        self.wordchars = WordCharacters()


def is_generator(value):
    return isinstance(value, (GeneratorType, type(iter([])), type(iter(()))))


def recursive_list(value):
    if is_generator(value) or isinstance(value, list):
        return [recursive_list(item) for item in value]
    return value


def simplify(value):
    if isinstance(value, list):
        if len(value) == 1 and isinstance(value[0], list):
            return simplify(value[0])
        if (len(value) == 2 and value[0] in ('AND', 'OR')
                and isinstance(value[1], list)):
            return simplify(value[1])
        if (len(value) == 3 and value[0] in ('AND', 'OR')
                and isinstance(value[1], list)
                and value[0] == value[1][0]):
            value = simplify(value[1]) + [value[2]]
        return [simplify(item) for item in value]
    return value


def group_operator(tokens):
    try:
        current = next(tokens)
    except StopIteration:
        return
    for following in tokens:
        if following == '=' and current and current + following in OPERATORS:
            yield current + following
            current = None
        else:
            if current is not None:
                yield current
            current = following
    if current is not None:
        yield current


def parenthesize(tokens):
    for token in tokens:
        if token == '(':
            yield iter(list(parenthesize(tokens)))
        elif token == ')':
            break
        else:
            yield token


def operatorize(tokens, operator):
    markers = {
        'or': ('|', ('|',)),
        'and': ('&', ('&',)),
        }[operator]
    try:
        current = next(tokens)
        while current in markers:
            current = next(tokens)
    except StopIteration:
        return
    if is_generator(current):
        current = operatorize(current, operator)
    following = None
    for following in tokens:
        if is_generator(following):
            following = operatorize(following, operator)
        if following in markers:
            try:
                following = next(tokens)
                while following in markers:
                    following = next(tokens)
                if is_generator(following):
                    following = operatorize(following, operator)
                current = iter([operator.upper(), current, following])
            except StopIteration:
                if current not in markers:
                    yield iter([operator.upper(), current])
                    current = None
            following = None
        else:
            if current not in markers:
                yield current
            current = following
    if following is not None and following not in markers:
        yield following
    elif current is not None and current not in markers:
        yield current


def likify(value, escape='\\'):
    if not value:
        return '%'
    escaped = value.replace(escape + '%', '').replace(escape + '_', '')
    if '%' in escaped or '_' in escaped:
        return value
    return '%' + value + '%'


def is_full_text(value, escape='\\'):
    if not isinstance(value, str):
        return False
    escaped = value
    if escaped.startswith('%') and escaped.endswith('%'):
        escaped = escaped[1:-1]
    escaped = escaped.replace(escape + '%', '').replace(escape + '_', '')
    return (
        '%' not in escaped and '_' not in escaped
        and value.startswith('%') and value.endswith('%'))


def is_like(value, escape='\\'):
    if not isinstance(value, str):
        return False
    escaped = value.replace(escape + '%', '').replace(escape + '_', '')
    return '%' in escaped or '_' in escaped


def unescape(value, escape='\\'):
    return value.replace(escape + '%', '%').replace(escape + '_', '_')


def quote(value, empty=False):
    if not isinstance(value, str):
        return value
    if empty and value == '':
        return '""'
    value = value.replace('\\', '\\\\').replace('"', '\\"')
    if any(test in value for test in (':', ' ', '(', ')') + OPERATORS):
        return '"%s"' % value
    return value


def default_operator(field):
    if field.get('type') in {
            'char', 'text', 'full_text', 'many2one', 'many2many', 'one2many',
            'reference', 'one2one'}:
        return 'ilike'
    if field.get('type') == 'multiselection':
        return 'in'
    return '='


def negate_operator(operator):
    return {
        'ilike': 'not ilike',
        '=': '!=',
        'in': 'not in',
        }.get(operator)


def search_selection(Model, field):
    selection = field.get('selection')
    if not isinstance(selection, str):
        return selection
    method = getattr(Model, selection, None)
    if not method:
        return None
    try:
        change_with = field.get('selection_change_with') or []
        if change_with:
            record = Model(**{name: None for name in change_with
                    if name != 'id' and name in Model._fields})
            return getattr(record, selection)()
        return method()
    except Exception:
        # A search aid must never prevent the screen from loading.
        return None


def valid_selection(field):
    selection = field.get('selection') or []
    if not isinstance(selection, (list, tuple)):
        return []
    return [
        (entry[0], entry[1])
        for entry in selection
        if isinstance(entry, (list, tuple)) and len(entry) == 2
        ]


def date_format(context):
    locale = context.get('locale') or {}
    return (
        context.get('date_format')
        or locale.get('date')
        or '%Y-%m-%d')


def time_format(field):
    format_ = field.get('format') or '%H:%M:%S'
    if isinstance(format_, str):
        try:
            decoded = PYSONDecoder({}).decode(format_)
            if isinstance(decoded, str):
                format_ = decoded
        except Exception:
            pass
    return format_


def parse_date(value, format_):
    # Match temporalParse in the browser, including compact searches
    # and Moment's two-digit year cutoff (different from dateutil's).
    value = value.strip()
    if re.fullmatch(r'\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?)?', value):
        return datetime.datetime.fromisoformat(value)
    if re.fullmatch(r'\d[\d./:\s,-]*(?:AM|PM)?', value, re.I):
        rest = value
        parts = {}
        for token in re.findall(r'%([YymdHIMSp])', format_):
            if not rest:
                break
            pattern = {'Y': r'\d{1,4}', 'p': 'AM|PM'}.get(token, r'\d{1,2}')
            match = re.match(pattern, rest, re.I)
            if not match:
                raise ValueError(value)
            raw = match.group()
            rest = rest[match.end():].lstrip('./: ,-\t\n\r')
            if token == 'p':
                parts[token] = raw.upper()
            elif token == 'y' or (token == 'Y' and len(raw) == 2):
                parts['Y'] = int(raw) + (1900 if int(raw) > 68 else 2000)
            else:
                parts[token] = int(raw)
        if not rest:
            today = datetime.date.today()
            day = 1 if 'Y' in parts or 'm' in parts else today.day
            month = 1 if 'Y' in parts else today.month
            hour = parts.get('H', parts.get('I', 0))
            if 'p' in parts:
                hour = hour % 12 + (12 if parts['p'] == 'PM' else 0)
            return datetime.datetime(
                parts.get('Y', today.year), parts.get('m', month),
                parts.get('d', day), hour, parts.get('M', 0), parts.get('S', 0))
    try:
        return datetime.datetime.strptime(value, format_)
    except (TypeError, ValueError):
        sample = datetime.date(1988, 7, 16).strftime(format_)
        day_first = sample.find('16') == 0
        month_position = sample.find('7')
        month_first = 0 <= month_position <= 1
        return parse_flexible_date(
            value, dayfirst=day_first,
            yearfirst=not day_first and not month_first,
            ignoretz=True)


def parse_number(value, context, decimal=False):
    locale_ = context.get('locale') or {}
    thousands = locale_.get('thousands_sep') or ''
    decimal_point = locale_.get('decimal_point') or '.'
    value = str(value).replace(' ', '')
    if thousands:
        value = value.replace(thousands, '')
    if decimal_point != '.':
        value = value.replace(decimal_point, '.')
    return Decimal(value) if decimal else float(value)


def to_server_datetime(value, context):
    zone = context.get('timezone')
    if zone and value.tzinfo is None:
        value = value.replace(
            tzinfo=timezone.get_tzinfo(zone)).astimezone(
                timezone.UTC).replace(tzinfo=None)
    return value


def to_local_datetime(value, context):
    zone = context.get('timezone')
    if zone and value.tzinfo is None:
        value = value.replace(tzinfo=timezone.UTC).astimezone(
            timezone.get_tzinfo(zone)).replace(tzinfo=None)
    return value


TIME_UNITS = {'h': 3600, 'm': 60, 's': 1}
DURATION_UNITS = {
    'Y': 31536000, 'M': 2592000, 'w': 604800, 'd': 86400, **TIME_UNITS,
    }


def timedelta_converter(field, context):
    return context.get(field.get('converter')) or DURATION_UNITS


def timedelta_units():
    return {
        'Y': _('Y'), 'M': _('M'), 'w': _('w'), 'd': _('d'),
        'h': _('h'), 'm': _('m'), 's': _('s'),
        }


def parse_timedelta(value, field, context):
    if isinstance(value, datetime.timedelta):
        return value
    if value is None or value == '':
        return None
    converter = timedelta_converter(field, context)
    units = {label: key for key, label in timedelta_units().items()}
    text = str(value)
    # Separate adjacent units (1h30m) without splitting a clock (1:30).
    for label in units:
        text = text.replace(label, label + ' ')
    seconds = 0
    for part in text.split():
        if ':' in part:
            amounts = zip(part.split(':'), ('h', 'm', 's'))
        elif part[-1] in units:
            amounts = [(part[:-1], units[part[-1]])]
        else:
            amounts = [(part, None)]
        for amount, unit in amounts:
            try:
                number = abs(float(amount.replace(',', '.')))
            except ValueError:
                continue
            factor = converter.get(unit) if unit else 1
            seconds += number * (factor or 0)
    try:
        return datetime.timedelta(seconds=-seconds if '-' in text else seconds)
    except (ValueError, OverflowError) as exception:
        raise ValueError(_('Invalid date or time')) from exception


def relative_date(value, context):
    """Resolve calendar offsets in the user's zone before UTC conversion."""
    if not isinstance(value, str):
        return
    text = value.strip().casefold()
    keywords = {'today': 0, 'avui': 0, 'hoy': 0, 'yesterday': -1, 'ahir': -1,
        'ayer': -1, 'tomorrow': 1, 'demà': 1, 'mañana': 1}
    match = re.fullmatch(r'(?:today|avui|hoy)?([+-]\d+)([dwmy])', text)
    if not match and text not in keywords:
        return
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    today = to_local_datetime(now, context).date()
    if not match:
        return today + datetime.timedelta(days=keywords[text])
    unit = dict(d='days', w='weeks', m='months', y='years')[match[2]]
    try:
        return today + relativedelta(**{unit: int(match[1])})
    except (ValueError, OverflowError) as error:
        raise ValueError(_('Invalid date or time')) from error


def search_day(value, context):
    day = relative_date(value, context)
    if day is not None:
        return day
    for fmt in (date_format(context), '%Y-%m-%d'):
        try:
            return datetime.datetime.strptime(value, fmt).date()
        except (TypeError, ValueError):
            continue


def convert_value(field, value, context):
    type_ = field.get('type')
    if type_ in {'date', 'datetime', 'timestamp'}:
        day = relative_date(value, context)
        if day is not None:
            if type_ == 'date':
                return day
            return to_server_datetime(datetime.datetime.combine(day, datetime.time()), context)
    if type_ == 'boolean':
        if not isinstance(value, str):
            return None
        tests = {
            '1', 't', 'true', 'y', 'yes', 's', 'si', 'sí',
            str(_('True')).casefold(),
            str(_('Yes')).casefold(),
            }
        test = value.casefold()
        return any(candidate.startswith(test) for candidate in tests)
    if type_ in {'float', 'integer', 'numeric'}:
        factor = Decimal(str(field.get('factor', 1) or 1))
        try:
            result = parse_number(value, context, decimal=True) / factor
        except (ValueError, InvalidOperation, TypeError):
            return None
        return int(result) if type_ == 'integer' else result
    if type_ in {'selection', 'multiselection', 'reference'}:
        if type_ == 'reference' and value == '':
            return None
        if isinstance(value, str):
            for key, text in valid_selection(field):
                if value.casefold() == str(text).casefold():
                    return key
        return value
    if type_ in {'datetime', 'timestamp'}:
        if not value:
            return None
        try:
            parsed = parse_date(
                value, date_format(context) + ' ' + time_format(field))
        except (TypeError, ValueError, OverflowError):
            return None
        return to_server_datetime(parsed, context)
    if type_ == 'date':
        if not value:
            return None
        try:
            return parse_date(value, date_format(context)).date()
        except (TypeError, ValueError, OverflowError):
            return None
    if type_ == 'time':
        if not value:
            return None
        try:
            return parse_date(value, time_format(field)).time()
        except (TypeError, ValueError, OverflowError):
            return None
    if type_ == 'timedelta':
        return parse_timedelta(value, field, context)
    if type_ == 'many2one' and value == '':
        return None
    return value


def format_timedelta(value, field, context, *, time_only=False):
    if value is None or value == '':
        return ''
    if not isinstance(value, datetime.timedelta):
        value = datetime.timedelta(seconds=float(value))
    sign = '-' if value < datetime.timedelta() else ''
    value = abs(value)
    seconds = value.days * 86400 + value.seconds
    converter = TIME_UNITS if time_only else timedelta_converter(field, context)
    parts = []
    clock = []
    labels = None
    for unit in DURATION_UNITS:
        factor = converter.get(unit)
        amount = 0
        if factor:
            amount, seconds = divmod(seconds, factor)
        if unit in TIME_UNITS:
            clock.append(amount)
        elif amount:
            if labels is None:
                labels = timedelta_units()
            parts.append('%d%s' % (amount, labels[unit]))
    hours, minutes, seconds = clock
    show_clock = any(clock) or not parts
    if show_clock:
        time = '%02d:%02d' % (hours, minutes)
        if seconds or value.microseconds:
            time += ':%02d' % seconds
        parts.append(time)
    result = sign + ' '.join(parts)
    if value.microseconds:
        if not show_clock:
            result += ' '
        result += '.%06d' % value.microseconds
    return result


def format_value(field, value, context, target=None, quote_empty=False):
    type_ = field.get('type')
    if isinstance(value, (list, tuple)):
        return ';'.join(format_value(
                field, item, context, quote_empty=True)
            for item in value)
    if type_ == 'boolean':
        result = _('False') if value is False else (
            _('True') if value else '')
    elif type_ in {'selection', 'multiselection'}:
        result = dict(valid_selection(field)).get(value, value) or ''
    elif type_ == 'reference':
        selections = dict(valid_selection(field))
        result = (
            '%s,%s' % (selections.get(target, target), value or '')
            if target else selections.get(value, value) or '')
    elif type_ in {'datetime', 'timestamp'}:
        if not value:
            result = ''
        elif not isinstance(value, datetime.datetime):
            result = value.strftime(date_format(context))
        else:
            value = to_local_datetime(value, context)
            format_ = date_format(context)
            if value.time() != datetime.time.min:
                format_ += ' ' + time_format(field)
            result = value.strftime(format_)
    elif type_ == 'date':
        result = value.strftime(date_format(context)) if value else ''
    elif type_ == 'time':
        result = value.strftime(time_format(field)) if value else ''
    elif type_ == 'timedelta':
        result = format_timedelta(value, field, context)
    elif type_ == 'integer':
        if (isinstance(value, bool)
                or not isinstance(value, (int, float, Decimal))):
            result = ''
        else:
            factor = Decimal(str(field.get('factor', 1) or 1))
            result = str(int(Decimal(str(value)) * factor))
    elif type_ in {'float', 'numeric'}:
        if (isinstance(value, bool)
                or not isinstance(value, (int, float, Decimal))):
            result = ''
        else:
            factor = Decimal(str(field.get('factor', 1) or 1))
            result = str(Decimal(str(value)) * factor)
    elif value is None:
        result = ''
    else:
        result = str(value)
    return quote(str(result), empty=quote_empty)


class DomainParser:
    """Server-side port of Sao.common.DomainParser."""

    def __init__(self, fields, context=None):
        self.fields = OrderedDict()
        self.strings = OrderedDict()
        self.context = context or {}

        def update_fields(definitions, prefix='', string_prefix=''):
            for name, original in definitions.items():
                if not original or not original.get('searchable', True):
                    continue
                field = dict(original)
                full_name = '.'.join(filter(None, (prefix, name)))
                title = field.get('string') or name
                full_title = '.'.join(filter(None, (string_prefix, title)))
                field.update(name=full_name, string=full_title)
                self.fields[full_name] = field
                self.strings[full_title.casefold()] = field
                if field.get('relation_fields'):
                    update_fields(
                        field['relation_fields'], full_name, full_title)

        update_fields(fields)

    def parse(self, value, *, expand_selection=False):
        self.selection_expanded = False
        try:
            tokens = group_operator(iter(SearchLexer(value)))
            tokens = parenthesize(tokens)
            tokens = self.group(tokens)
            tokens = operatorize(tokens, 'or')
            tokens = operatorize(tokens, 'and')
            return simplify(recursive_list(
                    self.parse_clause(tokens, expand_selection)))
        except ValueError as exception:
            if str(exception) == 'No closing quotation':
                return self.parse(value + '"', expand_selection=expand_selection)
            raise

    def group(self, tokens):
        def group_parts(parts):
            try:
                colon = parts.index(':')
            except ValueError:
                for part in parts:
                    yield (part,)
                return
            for start in range(colon):
                title = ' '.join(parts[start:colon])
                if title.casefold() not in self.strings:
                    continue
                if parts[:start]:
                    for part in parts[:start]:
                        yield (part,)
                else:
                    yield (None,)
                clause = (title,)
                if (colon + 1 < len(parts)
                        and parts[colon + 1] in ('',) + OPERATORS):
                    clause += (parts[colon + 1],)
                    colon += 1
                else:
                    clause += (None,)
                values = []
                while colon + 2 < len(parts) and parts[colon + 2] == ';':
                    values.append(parts[colon + 1])
                    colon += 2
                for grouped in group_parts(parts[colon + 1:]):
                    if clause:
                        if values:
                            if grouped[0] is not None:
                                values.append(grouped[0])
                            yield clause + (values,)
                        else:
                            yield clause + grouped
                        clause = None
                    else:
                        yield grouped
                if clause:
                    yield clause + ((values,) if values else (None,))
                break

        parts = []
        for token in tokens:
            if is_generator(token):
                for grouped in group_parts(parts):
                    if grouped != (None,):
                        yield grouped
                parts = []
                yield self.group(token)
            else:
                parts.append(token)
        for grouped in group_parts(parts):
            if grouped != (None,):
                yield grouped

    def parse_clause(self, tokens, expand_selection):
        for clause in tokens:
            if is_generator(clause):
                yield self.parse_clause(clause, expand_selection)
                continue
            if clause in ('OR', 'AND'):
                yield clause
                continue
            if len(clause) == 1:
                yield ('rec_name', 'ilike', likify(clause[0]))
                continue
            title, operator, value = clause
            field = self.strings[title.casefold()]
            field_name = field['name']
            target = None
            if field.get('type') == 'reference':
                if isinstance(value, str):
                    for key, label in valid_selection(field):
                        prefix = str(label) + ','
                        if value.casefold().startswith(prefix.casefold()):
                            target = key
                            value = value[len(prefix):].lstrip()
                            field_name += '.rec_name'
                            break
            elif (expand_selection and value
                    and field.get('type') in {'selection', 'multiselection'}
                    and operator in (None, '', '=', '!', '!=')):
                labels = {str(label).casefold(): str(label)
                    for _, label in valid_selection(field)}
                expanded = []
                for item in value if isinstance(value, list) else [value]:
                    test = item.casefold()
                    if not test or test in labels:
                        expanded.append(labels.get(test, item))
                        continue
                    matches = [label for text, label in labels.items()
                        if test in text]
                    if matches:
                        self.selection_expanded = True
                    expanded.extend(matches or [item])
                expanded = list(dict.fromkeys(expanded))
                value = expanded[0] if len(expanded) == 1 else expanded
            if (field.get('type') == 'multiselection'
                    and value is not None and not isinstance(value, list)):
                value = [value]
            if not operator:
                operator = default_operator(field)
            if isinstance(value, list) and field.get('type') != 'multiselection':
                operator = 'not in' if operator in {'!', '!='} else 'in'
            if operator == '!':
                operator = negate_operator(default_operator(field))
            if value is None and operator.endswith('in'):
                operator = '!=' if operator.startswith('not') else '='
            if field.get('type') in {
                    'integer', 'float', 'numeric', 'datetime', 'timestamp',
                    'date', 'time', 'timedelta'}:
                if isinstance(value, str) and '..' in value:
                    left, right = value.split('..', 1)
                    bounds = []
                    if left:
                        bounds.append((field_name, '>=', convert_value(field, left, self.context)))
                    if right:
                        day = (search_day(right, self.context)
                            if field['type'] in {'datetime', 'timestamp'} else None)
                        if day:
                            stop = datetime.datetime.combine(
                                day + datetime.timedelta(days=1), datetime.time())
                            bounds.append((field_name, '<', to_server_datetime(stop, self.context)))
                        else:
                            bounds.append((field_name, '<=', convert_value(field, right, self.context)))
                    if bounds:
                        yield iter(bounds)
                        continue
                if (isinstance(value, str)
                        and field.get('type') in {'datetime', 'timestamp'}
                        and operator == '='):
                    day = search_day(value, self.context)
                    if day:
                        start = datetime.datetime.combine(day, datetime.time())
                        yield iter([
                            (field_name, '>=', to_server_datetime(start, self.context)),
                            (field_name, '<', to_server_datetime(
                                    start + datetime.timedelta(days=1), self.context)),
                            ])
                        continue
            if field.get('type') in {
                    'many2one', 'one2many', 'many2many', 'one2one'} and value:
                field_name += '.rec_name'
            if isinstance(value, list):
                value = [
                    convert_value(field, item, self.context)
                    for item in value]
            else:
                value = convert_value(field, value, self.context)
            if 'like' in operator and field.get('type') != 'full_text':
                value = likify(value)
            leaf = (field_name, operator, value)
            yield leaf + ((target,) if target else ())

    def string(self, domain):
        def stringify_clause(clause):
            if not clause:
                return ''
            if not isinstance(clause[0], str) or clause[0] in {'AND', 'OR'}:
                return '(%s)' % self.string(clause)
            name, operator, value = clause[:3]
            if name.endswith('.rec_name') and (value or len(clause) > 3):
                name = name[:-9]
            if name not in self.fields:
                if is_full_text(value):
                    value = value[1:-1]
                return quote(str(value)) if value is not None else ''
            field = self.fields[name]
            target = clause[3] if len(clause) > 3 else None
            if 'ilike' in operator and field.get('type') != 'full_text':
                if is_full_text(value):
                    value = value[1:-1]
                elif not is_like(value):
                    operator = '=' if operator == 'ilike' else '!'
                    value = unescape(value)
            default = default_operator(field)
            if default == operator.strip():
                operator = ''
                if value in OPERATORS:
                    operator = '"" '
            elif default in operator and ('not' in operator or '!' in operator):
                operator = operator.replace(default, '').replace(
                    'not', '!').strip()
            if operator.endswith('in'):
                if isinstance(value, (list, tuple)) and len(value) == 1:
                    operator = '!=' if operator == 'not in' else '='
                else:
                    operator = '!' if operator == 'not in' else ''
            formatted = format_value(field, value, self.context, target)
            if (operator in OPERATORS
                    and field.get('type') in {'char', 'text', 'selection'}
                    and value == ''):
                formatted = '""'
            return '%s: %s%s' % (
                quote(field['string']), operator, formatted)

        if not domain:
            return ''
        separator = ' '
        if domain[0] in ('AND', 'OR'):
            separator = ' | ' if domain[0] == 'OR' else ' '
            domain = domain[1:]
        return separator.join(stringify_clause(clause) for clause in domain)

    def completion(self, value):
        domain = self.parse(value)
        closing = 0
        for character in reversed(value):
            if character not in {')', ' '}:
                break
            if character == ')':
                closing += 1
        ending, depth = self.ending_clause(domain)
        # A relation name is free text. Quoting the field label or adding
        # whitespace is not a completion for the value being typed.
        if ending and len(ending) == 3 and ending[0].endswith('.rec_name'):
            return
        depth -= closing

        def trim_depth(text):
            return text[:-depth] if depth > 0 else text

        canonical = trim_depth(self.string(domain))
        if (value.endswith(';') and ending and len(ending) == 3
                and isinstance(ending[2], list)
                and self.fields.get(ending[0], {}).get('type') in {
                    'selection', 'multiselection'}):
            # The parser drops the empty value after a trailing separator.
            ending = (*ending[:2], [*ending[2], ''])
        elif canonical.strip() != value.strip():
            yield canonical
        if ending is not None and closing == 0:
            for completed in self.complete(ending):
                yield trim_depth(self.string(recursive_list(
                    self.replace_ending_clause(domain, completed))))
        if value:
            if value[-1] != ' ':
                return
            if len(value) >= 2 and value[-2] == ':':
                return
        for field in self.strings.values():
            operator = default_operator(field)
            field_value = '%' if 'ilike' in operator else ''
            yield trim_depth(self.string(recursive_list(
                self.append_ending_clause(
                    domain, (field['name'], operator, field_value), depth))))

    def complete(self, clause):
        if len(clause) == 1:
            name, = clause
            operator = value = None
        elif len(clause) == 3:
            name, operator, value = clause
        else:
            name, operator, value, target = clause
            if name.endswith('.rec_name') and value:
                name = name[:-9]
            value = target
        if name == 'rec_name' and operator == 'ilike':
            escaped = value.replace('%%', '__')
            if escaped.startswith('%') and escaped.endswith('%'):
                value = value[1:-1]
            elif '%' not in escaped:
                value = value.replace('%%', '%')
            operator = None
            name, value = value, ''
        name = name or ''
        if name.casefold() not in self.strings and name not in self.fields:
            for field in self.strings.values():
                if field['string'].casefold().startswith(name.casefold()):
                    operator = default_operator(field)
                    field_value = '%' if 'ilike' in operator else ''
                    yield field['name'], operator, field_value
            return
        field = self.fields.get(name) or self.strings[name.casefold()]
        if not operator:
            operator = default_operator(field)
            field_value = '%' if 'ilike' in operator else ''
            yield field['name'], operator, field_value
            return
        if field.get('type') == 'multiselection' and value is None:
            operator = 'not in' if operator == '!=' else 'in'
        for completed in self.complete_value(field, value):
            yield field['name'], operator, completed

    def complete_value(self, field, value):
        type_ = field.get('type')
        if type_ == 'boolean':
            if value is None:
                yield True
                yield False
            elif value:
                yield False
            else:
                yield True
        elif type_ in {'selection', 'multiselection', 'reference'}:
            test = value[-1] if isinstance(value, list) and value else value
            test = str(test or '').strip('%').casefold()
            for key, title in valid_selection(field):
                label = str(title).casefold()
                if (label.startswith(test) if type_ == 'reference'
                        else test in label):
                    if isinstance(value, list):
                        yield value[:-1] + [key]
                    elif type_ == 'reference':
                        yield likify(str(key))
                    else:
                        yield key
        elif type_ in {'datetime', 'timestamp'}:
            now = datetime.datetime.now(datetime.timezone.utc).replace(
                tzinfo=None, microsecond=0)
            yield to_local_datetime(now, self.context).date()
            yield now
        elif type_ == 'date':
            yield datetime.date.today()
        elif type_ == 'time':
            yield datetime.datetime.now().time().replace(microsecond=0)

    def ending_clause(self, domain, depth=0):
        if not domain:
            return None, depth
        if isinstance(domain[-1], list):
            return self.ending_clause(domain[-1], depth + 1)
        return domain[-1], depth

    def replace_ending_clause(self, domain, clause):
        for item in domain[:-1]:
            yield item
        if isinstance(domain[-1], list):
            yield self.replace_ending_clause(domain[-1], clause)
        else:
            yield clause

    def append_ending_clause(self, domain, clause, depth):
        if not domain:
            yield clause
            return
        for item in domain[:-1]:
            yield item
        if isinstance(domain[-1], list):
            yield self.append_ending_clause(domain[-1], clause, depth - 1)
        else:
            yield domain[-1]
            if depth == 0:
                yield clause


def add_common_search_fields(definitions):
    for name, title, type_ in COMMON_SEARCH_FIELDS:
        if name not in definitions:
            definitions[name] = {
                'name': name,
                'string': common_search_title(title),
                'type': type_,
                }
            if type_ == 'datetime':
                definitions[name]['format'] = '"%H:%M:%S"'


def search_field_definitions(view):
    definitions = {
        name: dict(definition)
        for name, definition in view.get('fields', {}).items()
        }
    add_common_search_fields(definitions)
    return definitions


def parser_field_definitions(view):
    fields = view.get('fields', {})
    try:
        root = ElementTree.fromstring(view.get('arch') or '<tree/>')
    except ElementTree.ParseError:
        root = ElementTree.fromstring('<tree/>')
    definitions = OrderedDict()
    for node in root:
        if node.tag != 'field':
            continue
        name = node.attrib.get('name')
        if not name or name in definitions or name not in fields:
            continue
        definition = dict(fields[name])
        for attribute in ('string', 'factor'):
            if node.attrib.get(attribute):
                definition[attribute] = node.attrib[attribute]
        definitions[name] = definition
        symbol = node.attrib.get('symbol')
        if symbol and symbol not in definitions and symbol in fields:
            definitions[symbol] = dict(fields[symbol])
    if not definitions:
        definitions.update(
            (name, dict(definition))
            for name, definition in fields.items())
    add_common_search_fields(definitions)
    return definitions


def search_domain_parser(tab, view=None):
    Model = Pool().get(tab['model'])
    stored_context = decode_value(tab.get('search_context', {}))
    if stored_context:
        context = dict(stored_context)
    else:
        context = dict(
            Pool().get('res.user').get_preferences(context_only=True))
    context.update(Transaction().context)
    context.update(decode_value(tab.get('context', {})))
    context['locale'] = context.get('locale') or {}
    context.setdefault(
        'date_format', context['locale'].get('date') or '%Y-%m-%d')
    view = view or decode_value(tab.get('view', {}))
    try:
        root = ElementTree.fromstring(view.get('arch') or '<tree/>')
    except ElementTree.ParseError:
        root = None
    if root is None or root.tag != 'tree':
        view_types = tab.get('view_types', [])
        view_ids = tab.get('view_ids', [])
        view_id = None
        if 'tree' in view_types:
            index = view_types.index('tree')
            if index < len(view_ids):
                view_id = view_ids[index]
        with Transaction().set_context(context):
            view = Model.fields_view_get(
                view_id=view_id, view_type='tree')
    definitions = parser_field_definitions(view)
    with Transaction().set_context(context):
        for definition in definitions.values():
            if isinstance(definition.get('selection'), str):
                definition['selection'] = search_selection(Model, definition) or []
    return DomainParser(definitions, context)
