import base64
import colorsys
import json
from hashlib import blake2s
import mimetypes
import re
import unicodedata
from contextlib import nullcontext
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote
from xml.etree import ElementTree

from dominate.tags import (
    a, article, aside, button, col, colgroup, details, div, fieldset, form,
    h2, h3, h4, header, hr, iframe, img, input_, label, legend, li, nav,
    ol, option, p,
    section, select, span, strong, summary, table, tbody, td, th, thead,
    textarea, tfoot, tr, ul, wbr)
from dominate.util import container, escape, raw
from trytond.modules.xgettext import _
from trytond.pool import Pool
from trytond.pyson import PYSONEncoder
from trytond.tools.domain_inversion import concat, domain_inversion, unique_value
from trytond.transaction import Transaction, check_access, without_check_access

from .engine import (
    RECORD_COUNT_LIMIT, CassiniEngine, calendar_days, combine_domains, evaluate,
    menu_action_url, search_field_definitions)
from .icons import (
    calendar_mode_icon, filter_icon, icon, lock_icon, share_icon, sort_icon,
    toolbox_icon)
from .search import (
    date_format, format_timedelta, search_domain_parser, search_selection, time_format,
    to_local_datetime, valid_selection)
from .state import decode_value
from .markdown_view import markdown_div
from .widgets import (
    HierarchyWidget, WidgetRenderer, dom_id, image_url, list_layout_picker, stringify,
    temporal_input, tree_column_keys)


def search_placeholder(assistant_available):
    text = (_('%(icon)s Search or ✦ chat with the assistant')
        if assistant_available else _('Search %(icon)s'))
    before, after = text.split('%(icon)s', 1)
    with span(cls='vs-search-hint', aria_hidden='true') as hint:
        hint.add(before)
        hint.add(span(cls='vs-search-magnifier'))
        hint.add(after)
    return (before + after).strip().replace('✦ ', '')


def window_title(label, title):
    # Sao shows the path in either the tab or the toolbar, based on width.
    path, separator, name = title.rpartition(' / ')
    if separator or len(title) > 80:
        label['title'] = title
    if len(title) > 80 and separator:
        label.add(span(title[:77] + '...', cls='vs-title-path'))
        label.add(span(name if len(name) <= 80 else name[:77] + '...',
                cls='vs-title-short'))
    else:
        if separator:
            label.add(span(path + separator, cls='vs-title-path'))
        label.add(name if len(name) <= 80 else name[:77] + '...')


def help_updates(tab, filter_, *, wizard=None, update=None):
    """Use the active view and toolbar for contextual notification searches.

    The Sao RPC serializes HTML, tickets and model fields for every result.
    Keep Tryton records here so only the opened update needs rendering.
    """
    pool = Pool()
    Notification = pool.get('nantic_connection.notification')
    view = decode_value(tab.get('view', {})) if tab else {}
    wizards = {wizard} if wizard else set()
    clauses = []
    if view.get('view_id'):
        model = view.get('model') or tab.get('model')
        if model:
            models = {model}
            models.update(field['relation']
                for field in view.get('fields', {}).values()
                if field.get('type') == 'one2many' and field.get('relation'))
            clauses.append(('models.name', 'in', sorted(models)))
            toolbar = (decode_value(tab['toolbar']) if tab.get('toolbar_loaded')
                else pool.get(model).view_toolbar_get()) or {}
            wizards.update(action['wiz_name']
                for action in toolbar.get('action', []) if action.get('wiz_name'))
            reports = {action['report_name']
                for action in toolbar.get('print', []) if action.get('report_name')}
            if reports:
                clauses.append(('reports.name', 'in', sorted(reports)))
    if wizards:
        clauses.append(('wizards.name', 'in', sorted(wizards)))
    if view.get('view_id') and not clauses:
        return []
    domain = [['OR', *clauses]] if clauses else []
    if update:
        # Opening a pending update marks it as read before the panel redraws.
        domain.append(('id', '=', int(update)))
        return Notification.search(domain, limit=1)
    if filter_ == 'unread':
        # A different reader must not make an already read update pending.
        domain.append(('read_users', 'not where', [
                    ('id', '=', Transaction().user),
                    ]))
    return Notification.search(domain,
        order=[('datetime', 'DESC'), ('id', 'DESC')],
        limit=25 if filter_ == 'latest' or not clauses else None)


def parse_architecture(view):
    architecture = view.get('arch') or '<form/>'
    root = ElementTree.fromstring(architecture)
    fields = view.get('fields', {})
    for node in root.iter():
        name = node.attrib.get('name')
        definition = fields.get(name, {})
        if (
                node.tag not in {'prefix', 'suffix'}
                and 'string' not in node.attrib
                and definition.get('string') is not None):
            node.attrib['string'] = definition['string']
        if node.tag == 'field':
            for permission in ('create', 'delete'):
                if not definition.get(permission, True):
                    node.set(permission, '0')
        for attribute in ('states', 'invisible'):
            if (
                    attribute not in node.attrib
                    and definition.get(attribute) is not None):
                value = definition[attribute]
                if attribute == 'states' and not isinstance(value, str):
                    value = PYSONEncoder().encode(value)
                elif not isinstance(value, str):
                    value = '1' if value else '0'
                node.attrib[attribute] = value
    return root


def css_color(value):
    value = str(value or '')
    if re.fullmatch(
            r'(#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}|'
            r'rgba?\([0-9.,% ]+\)|hsla?\([0-9.,% ]+\))',
            value):
        return value
    return None


def form_accesskey(value):
    for character in str(value or '').lower():
        if character not in {'d', 'e', 'f', 'i', 'n', 't', 'w'}:
            return character
    return None


def humanize(value):
    """Format a number with Sao's decimal units and precision."""
    value = Decimal(str(value))
    units = ['', 'k', 'M', 'G', 'T', 'P', 'E', 'Z', 'Y', 'R', 'Q']
    unit = units[0]
    for unit in units:
        if abs(value) <= 1000:
            break
        value /= 1000
    value = value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    language = Pool().get('ir.lang').get()
    formatted = language.format_number(value, digits=2, grouping=False)
    decimal_point = language.decimal_point or '.'
    formatted = formatted.rstrip('0').rstrip(decimal_point)
    return formatted + unit


class ViewRenderer:
    """Render Tryton XML views as server-owned Dominate components."""

    def __init__(self, interface):
        self.interface = interface
        self.pool = Pool()

    @staticmethod
    def document_content(tab):
        markdown = tab['markdown']
        mime = 'text/markdown'
        if tab.get('attachment'):
            Attachment = Pool().get('ir.attachment')
            with check_access():
                values, = Attachment.read([tab['attachment']], ['document_mimetype'])
                mime = values['document_mimetype']
                if mime == 'text/markdown':
                    values, = Attachment.read([tab['attachment']], ['content'])
                    markdown = values['content']
        return mime, markdown

    def screen(self, tab):
        if tab.get('view_type') == 'document' and tab.get('kind') == 'window':
            from .library import library_screen
            return library_screen(tab)
        if tab.get('kind') == 'document':
            mime, markdown = self.document_content(tab)
            with section(id='screen-' + tab['id'], cls='vs-screen vs-document-page',
                    data_tab=tab['id'], data_view='document') as screen:
                if mime == 'text/markdown':
                    markdown_div(markdown or '', source={'tab': tab['id']},
                        cls='vs-chat-content vs-markdown-page',
                        data_document_markdown='true')
                elif mime:
                    url = self.pool.get('cassini.attachment.data').url(
                        tab=tab['id'], attachment=tab['attachment'])
                    if mime == 'application/pdf':
                        iframe(src=url, title=tab['title'])
                    else:
                        img(src=url, alt=tab['title'])
            return screen
        if tab.get('document_tree'):
            view = decode_value(tab['view'])
            with section(id='screen-' + tab['id'], cls='vs-screen',
                    data_tab=tab['id'], data_view='tree',
                    hx_sync='body:queue all') as screen:
                screen.add(self.toolbar(tab, view=view))
                screen.add(self.tree(tab, view))
            return screen
        if tab.get('kind') in {'board', 'dashboard'}:
            return self.dashboard(tab)
        tab = dict(tab)
        tab['screen_width'] = self.interface.data.get('screen_width')
        view = decode_value(tab.get('view', {}))
        root = parse_architecture(view)
        screen = section(
            id='screen-' + tab['id'],
            cls='vs-screen',
            hx_sync='body:queue all',
            data_tab=tab['id'],
            data_initial_focus='true',
            data_refresh_url=(
                self.pool.get('cassini.reload.tab').url(tab=tab['id'])
                if tab.get('view_type') in {'form', 'tree'}
                and not tab.get('relation_modal')
                and not tab.get('resource_relation') else None),
            data_view=tab.get('view_type'))
        info = {}
        if tab.get('relation_modal'):
            screen.add(self.relation_dialog_header(tab))
            if tab.get('log_info'):
                screen.add(self.log_details(tab))
                info = decode_value(tab['log_info'])
                if info.get('history'):
                    ShowRevisions = self.pool.get('cassini.show.revisions')
                    screen.add(button(_('Revisions'), type='button',
                            cls='vs-button', style='justify-self:start',
                            hx_get=ShowRevisions.url(tab=tab['return_tab']),
                            hx_target='#modal', hx_swap='innerHTML'))
        else:
            screen.add(self.toolbar(tab, view=view, root=root))
        if tab.get('resource_relation'):
            content = self.resource_relation(tab, view, root=root)
        elif 'relation_picker' in tab:
            content = tab['relation_picker']
        elif tab.get('view_type') == 'tree':
            content = self.tree(tab, view, root=root)
        elif tab.get('view_type') == 'form':
            content = self.form(tab, view, root=root)
        elif tab.get('view_type') == 'list-form':
            content = self.list_form(tab, view, root=root)
        elif tab.get('view_type') == 'graph':
            content = self.graph(tab, view, root)
        elif tab.get('view_type') == 'calendar':
            content = self.calendar(tab, view, root=root)
        else:
            content = p(
                    _('Unsupported view: %s') % tab.get('view_type'),
                    cls='vs-notice vs-notice-error')
        if info.get('events'):
            OpenRelated = self.pool.get('cassini.open.related')
            active = 'events' if tab['model'] == 'nantic.chat.event' else 'logs'
            pages = [('logs', _('Logs')), ('events', _('Conversations'))]
            content = self.remote_notebook('log-' + tab['id'], pages, active,
                content, '#workspace', lambda key: OpenRelated.url(
                    tab=tab['id'], resource=key))
        if tab.get('record_chat'):
            Chat = self.pool.get('cassini.record.chat')
            record = tab['record_chat']
            params = {'tab': tab['id'], 'record': record}
            with div(cls='vs-window-content') as window_content:
                window_content.add(content)
                with aside(cls='vs-attachment-preview vs-record-chat',
                        aria_label=_('Chat')):
                    chat_record = tab['records'].get(str(record), {})
                    strong(chat_record.get('values', {}).get('rec_name')
                        or tab['title'])
                    button(_('Close'), type='button', cls='vs-button',
                        hx_post=Chat.url(action='close', **params),
                        hx_target='#screen-' + tab['id'], hx_swap='outerHTML')
                    div(id='chat-log-' + tab['id'], role='log',
                        cls='vs-record-messages',
                        hx_post=Chat.url(action='read', **params),
                        hx_trigger='load, every 5s', hx_swap='innerHTML')
                    with form(hx_post=Chat.url(action='post', **params),
                            hx_target='#chat-log-' + tab['id'],
                            hx_swap='innerHTML'):
                        textarea(name='content', required=True,
                            cls='vs-input', aria_label=_('Message'))
                        button(_('Send'), type='submit', cls='vs-button')
            screen.add(window_content)
        elif tab.get('attachment_preview'):
            with div(cls='vs-window-content') as window_content:
                window_content.add(content)
                window_content.add(self.attachment_preview(tab))
            screen.add(window_content)
        else:
            screen.add(content)
        if tab.get('relation_modal'):
            screen.add(self.relation_dialog_actions(tab))
        return screen

    def resource_relation(self, tab, view, root=None):
        """Render attachment and note management with the one2many widget."""
        relation = tab['resource_relation']
        record = tab['records']['resource']
        renderer = WidgetRenderer(
            tab, record, view, root=root,
            editable=self.interface.window_access(tab).get('write', True))
        with div(cls='vs-resource-relation') as content:
            content.add(renderer.render(relation['field']))
        return content

    def attachment_preview(self, tab):
        Attachment = self.pool.get('ir.attachment')
        AttachmentData = self.pool.get('cassini.attachment.data')
        AttachmentPreview = self.pool.get('cassini.attachment.preview')
        AttachmentPreviewNavigate = self.pool.get(
            'cassini.attachment.preview.navigate')
        record = tab.get('records', {}).get(tab.get('current_record'), {})
        attachments = Attachment.search([
                ('resource', '=', '%s,%s' % (tab['model'], record.get('id'))),
                ('type', '=', 'data'),
                ]) if record.get('id') else []
        attachment_ids = [attachment.id for attachment in attachments]
        selected = tab.get('attachment_preview')
        position = (
            attachment_ids.index(selected)
            if selected in attachment_ids else 0)
        current = attachments[position] if attachments else None
        with aside(
                cls='vs-attachment-preview',
                aria_label=_('Attachment preview')) as preview:
            with header(cls='vs-attachment-preview-toolbar'):
                with div(
                        cls='vs-attachment-preview-navigation',
                        role='group', aria_label=_('Record navigation')):
                    with button(
                            type='button', cls='vs-icon-button',
                            title=_('Previous'), aria_label=_('Previous'),
                            disabled=not attachments or position == 0 or None,
                            hx_post=AttachmentPreviewNavigate.url(
                                tab=tab['id'], direction='previous'),
                            hx_target='#screen-' + tab['id'],
                            hx_swap='outerHTML'):
                        icon('back')
                    span('%s/%s' % (
                        position + 1 if attachments else 0,
                        len(attachments)), cls='vs-attachment-preview-count')
                    with button(
                            type='button', cls='vs-icon-button',
                            title=_('Next'), aria_label=_('Next'),
                            disabled=(not attachments
                                or position >= len(attachments) - 1) or None,
                            hx_post=AttachmentPreviewNavigate.url(
                                tab=tab['id'], direction='next'),
                            hx_target='#screen-' + tab['id'],
                            hx_swap='outerHTML'):
                        icon('forward')
                with button(
                        type='button', cls=(
                            'vs-icon-button vs-attachment-preview-close'),
                        title=_('Close'), aria_label=_('Close'),
                        hx_post=AttachmentPreview.url(tab=tab['id']),
                        hx_target='#screen-' + tab['id'], hx_swap='outerHTML'):
                    icon('close')
            if not current:
                p(_('No attachments'), cls='vs-popup-empty')
            else:
                h4(current.name)
                url = AttachmentData.url(
                    tab=tab['id'], attachment=current.id)
                content_type = (
                    mimetypes.guess_type(current.name or '')[0] or '')
                if content_type.startswith('image/'):
                    img(
                        src=url, alt=current.name,
                        cls='vs-attachment-preview-image')
                elif content_type == 'application/pdf':
                    iframe(
                        src=url, title=current.name,
                        cls='vs-attachment-preview-frame')
                else:
                    a(
                        _('Open attachment'), href=url, target='_blank',
                        rel='noreferrer noopener', cls='vs-button')
        return preview

    def dashboard(self, tab):
        ReloadTab = self.pool.get('cassini.reload.tab')
        with section(
                id='screen-' + tab['id'],
                cls='vs-screen vs-dashboard-screen',
                data_tab=tab['id'],
                data_view=tab['kind']) as screen:
            with header(cls='vs-toolbar vs-dashboard-toolbar'):
                h2(tab['title'], cls='vs-dashboard-title')
                with button(
                        type='button',
                        cls='vs-icon-button',
                        title=_('Reload/Undo'),
                        aria_label=_('Reload/Undo'),
                        hx_post=ReloadTab.url(tab=tab['id']),
                        hx_target='#screen-' + tab['id'],
                        hx_swap='outerHTML'):
                    icon('refresh')
            if tab['kind'] == 'board':
                view = tab['view']
                root = parse_architecture(view)
                record = {'key': 'board', 'id': None, 'values': {}}
                renderer = WidgetRenderer(tab, record, view, editable=False, root=root)
                with div(cls='vs-form', style=self.form_grid_style(root, 4)) as grid:
                    self.form_children(grid, root, renderer, tab, record)
            else:
                self.dashboard_items(decode_value(tab.get('dashboard_items', [])))
        return screen

    def board_panel(self, tab, panel_name, panel, style):
        view = decode_value(panel['view'])
        root = parse_architecture(view)
        OpenAction = self.pool.get('cassini.open.action')
        with article(cls='vs-dashboard-item', style=style) as item:
            button(panel['title'], type='button', cls='vs-link-button',
                hx_post=OpenAction.url(action=panel['action_id']),
                hx_target='#workspace', hx_swap='outerHTML')
            if panel['view_type'] == 'graph':
                self.graph(panel, view, root, board=tab, panel=panel_name)
            else:
                columns = [node for node in root.iter('field')
                    if node.get('name') in view['fields']
                    and node.get('invisible') != '1' and node.get('widget') != 'password'
                    and not evaluate(node.get('tree_invisible'),
                        decode_value(panel['context']), False)]
                Reload = self.pool.get('cassini.reload.tab')
                with table(cls='vs-board-table'):
                    with thead(), tr():
                        for node in columns:
                            th(node.get('string') or view['fields'][node.get('name')]['string'])
                    with tbody():
                        for key in panel['record_order']:
                            record = panel['records'][key]
                            renderer = WidgetRenderer(panel, record, view, editable=False,
                                root=root)
                            with tr(aria_selected=str(key in panel['selected']).lower()):
                                for index, node in enumerate(columns):
                                    name = node.get('name')
                                    hidden = renderer.states(view['fields'][name], node.attrib)[2]
                                    value = '' if hidden else renderer.display(
                                        name, node.attrib, text_only=True)
                                    with td():
                                        if not index:
                                            button(value or key, type='button', cls='vs-link-button',
                                                hx_post=Reload.url(tab=tab['id'],
                                                    panel=panel_name, record=key),
                                                hx_target='#screen-' + tab['id'], hx_swap='outerHTML')
                                        else:
                                            span(value)
        return item

    def dashboard_items(self, items):
        with div(cls='vs-dashboard-grid') as grid:
            for item in items:
                colspan = max(1, min(4, int(item.get('colspan') or 1)))
                height = max(120, int(item.get('height') or 450))
                chart = str(item.get('chart') or '')
                payload = base64.b64encode(
                    chart.encode('utf-8')).decode('ascii')
                with article(
                        cls='vs-dashboard-item',
                        style=(
                            'grid-column:span %d;min-height:%dpx'
                            % (colspan, height))):
                    if item.get('widget'):
                        div(
                            cls='vs-chart',
                            data_cassini_chart='true',
                            data_chart_payload=payload,
                            style='min-height:%dpx' % height,
                            role='img',
                            aria_label=_('Dashboard chart'))
                    children = item.get('children') or []
                    if children:
                        self.dashboard_items(children)
        return grid

    @staticmethod
    def remote_notebook(prefix, pages, active, content, target, url):
        with section(cls='vs-notebook vs-remote-notebook') as notebook:
            with nav(cls='vs-notebook-tabs vs-local-tabs vs-tab-strip',
                    aria_label=_('Notebook pages')):
                with ul(cls='vs-tab-list', role='tablist'):
                    for key, title in pages:
                        selected = key == active
                        with li(role='presentation', cls='vs-local-tab' + (
                                ' vs-local-tab-active' if selected else '')):
                            button(title, type='button', role='tab',
                                id=dom_id(prefix, 'tab', key),
                                aria_controls=dom_id(prefix, 'page', key),
                                aria_selected=str(selected).lower(),
                                cls='vs-local-tab-title',
                                hx_post=url(key) if not selected else None,
                                hx_target=target, hx_swap='outerHTML')
            # Only render the selected page. HTMX loads the other on demand.
            for key, _title in pages:
                with div(cls='vs-page', role='tabpanel',
                        id=dom_id(prefix, 'page', key),
                        aria_labelledby=dom_id(prefix, 'tab', key),
                        hidden=key != active or None) as panel:
                    if key == active:
                        panel.add(content)
        return notebook

    def log_details(self, tab):
        info = decode_value(tab['log_info'])
        context = dict(Transaction().context)
        context.update(decode_value(tab.get('context', {})))
        fields = [(_('Model'), info['model']), (_('ID'), info['id'])]
        if info.get('xml_id'):
            module, xml_id = info['xml_id'].split('.', 1)
            fields.extend([(_('Module'), module), (_('XML ID'), xml_id)])
        for prefix, user_label, date_label in (
                ('create', _('Created by'), _('Created at')),
                ('write', _('Modified by'), _('Modified at'))):
            user = info.get(prefix + '_uid.') or {}
            stamp = info.get(prefix + '_date')
            fields.append((user_label, user.get('rec_name', '')))
            fields.append((date_label, to_local_datetime(stamp, context).strftime(
                        date_format(context) + ' %H:%M:%S') if stamp else ''))
        with div(cls='vs-log-details') as details_:
            for title, value in fields:
                with label():
                    span(title)
                    input_(cls='vs-input', value=str(value), readonly=True)
        return details_

    def relation_dialog_header(self, tab):
        SelectNeighbor = self.pool.get('cassini.select.neighbor')
        current = tab.get('current_record')
        record_order = tab.get('record_order', [])
        position = (
            record_order.index(current) + 1
            if tab.get('relation_navigation')
            and current in record_order else 0)
        with header(cls='vs-relation-dialog-header') as header_:
            h2(tab['title'], cls='vs-relation-dialog-title')
            if tab.get('log_info') or tab.get('relation_draft'):
                SwitchView = self.pool.get('cassini.switch.view')
                tree = tab['view_type'] == 'tree'
                with button(type='button', cls='vs-icon-button',
                        title=_('Switch view'), aria_label=_('Switch view'),
                        disabled=tree and not current or None,
                        data_relation_switch='true' if 'relation_picker' in tab else None,
                        hx_post=SwitchView.url(tab=tab['id'],
                            view='form' if tree else 'tree'),
                        hx_target='#screen-' + tab['id'], hx_swap='outerHTML'):
                    icon('switch')
            if tab.get('relation_navigation'):
                with div(
                        hidden='relation_picker' in tab or None,
                        cls='vs-toolbar-group vs-relation-navigation',
                        role='group',
                        aria_label=_('Relation actions')):
                    with button(
                            type='button', cls='vs-icon-button',
                            title=_('Previous'),
                            aria_label=_('Previous'),
                            disabled=(not position or position <= 1) or None,
                            hx_post=SelectNeighbor.url(
                                tab=tab['id'], direction='previous'),
                            hx_target='#screen-' + tab['id'],
                            hx_swap='outerHTML'):
                        icon('back')
                    span(
                        '%s / %s' % (
                            position if position else '_',
                            len(record_order)),
                        cls='vs-relation-navigation-position')
                    with button(
                            type='button', cls='vs-icon-button',
                            title=_('Next'),
                            aria_label=_('Next'),
                            disabled=(
                                not position
                                or position >= len(record_order)) or None,
                            hx_post=SelectNeighbor.url(
                                tab=tab['id'], direction='next'),
                            hx_target='#screen-' + tab['id'],
                            hx_swap='outerHTML'):
                        icon('forward')
                origin = tab.get('relation_origin', {})
                if tab.get('relation_draft') and not origin.get('readonly'):
                    params = dict(tab=origin['tab'], record=origin['record'],
                        field=origin['field'], dialog=tab['id'])
                    with div(cls='vs-toolbar-group vs-record-controls'):
                        picker = tab.get('relation_picker') is not None
                        actions = [('create', _('New'), 'create'),
                            ('delete', _('Delete'), 'delete')]
                        if picker:
                            actions.append(('undelete', _('Undelete'), 'undo'))
                        for action, title, image in actions:
                            if action == 'create':
                                url = self.pool.get('cassini.open.relation.new').url(**params)
                                enabled = origin.get('create')
                            else:
                                url = self.pool.get('cassini.x2many.action').url(
                                    action=action, **params, **({} if picker else {'item': current}))
                                enabled = origin.get('delete') and (
                                    not picker or tab.get(action + '_enabled'))
                            with button(type='button', cls='vs-icon-button',
                                    data_picker_action=(action if picker and action != 'create'
                                        and origin.get('delete') else None),
                                    data_relation_new='true' if action == 'create' else None,
                                    aria_keyshortcuts='Alt+N' if action == 'create' else None,
                                    title=title, aria_label=title,
                                    disabled=not enabled or None,
                                    hx_post=url, hx_target=('#screen-' + tab['id']
                                        if action != 'create' else '#workspace'),
                                    hx_swap='outerHTML'):
                                icon(image)
        return header_

    def relation_dialog_actions(self, tab):
        CloseTab = self.pool.get('cassini.close.tab')
        SaveRecords = self.pool.get('cassini.save.records')
        with div(cls='vs-dialog-actions vs-relation-dialog-actions') as tag:
            if tab.get('log_info'):
                button(_('Close'), type='button', cls='vs-button vs-button-primary',
                    data_modal_cancel='true', hx_post=CloseTab.url(tab=tab['id']),
                    hx_target='#workspace', hx_swap='outerHTML')
                return tag
            if not tab.get('relation_draft'):
                button(_('Cancel'), type='button', cls='vs-button',
                    data_modal_cancel='true', hx_post=CloseTab.url(tab=tab['id']),
                    hx_target='#workspace', hx_swap='outerHTML')
            button(
                _('Close') if tab.get('relation_draft') else _('OK'), type='button',
                data_modal_cancel='true' if tab.get('relation_draft') else None,
                cls='vs-button vs-button-primary',
                hx_post=SaveRecords.url(tab=tab['id']),
                hx_target='#workspace', hx_swap='outerHTML')
        return tag

    @staticmethod
    def page_selection_count(tab):
        selected = tab.get('selected', [])
        if scope := tab.get('selection_scope'):
            return len(set(scope['page']).intersection(selected))
        return len(selected)

    def document_selection(self, tab):
        # The selection and clipboard handlers also count unloaded rows.
        size = len(tab.get('record_order', [])) + max(0,
            tab.get('tree_end_offset', 0) - tab.get('tree_next_offset', 0))
        selected = len(tab.get('selected', []))
        page_selected = self.page_selection_count(tab)
        count = tab.get('count', 0)
        with div(id='toolbar-heading-state-' + tab['id'],
                cls='vs-window-heading', data_selected_count=selected,
                data_page_selected=page_selected, data_selection_size=size) as heading:
            if (not tab.get('count_limited') and not tab['view'].get('field_childs')
                    and 0 < size == page_selected < count and selected < count):
                SelectAll = self.pool.get('cassini.select.all.records')
                label = self.pool.get('ir.lang').get().format_number(
                    count, digits=0, grouping=True)
                button(_('Select all %(count)s records') % {'count': label},
                    type='button', cls='vs-count-link vs-select-matching',
                    hx_post=SelectAll.url(tab=tab['id'], selected=True, all_pages=True),
                    hx_target='#screen-' + tab['id'], hx_swap='outerHTML')
        return heading

    def toolbar(self, tab, state_only=False, view=None, root=None):
        if tab.get('document_tree'):
            with div(id='toolbar-' + tab['id']) as toolbar:
                toolbar.add(self.search_toolbar(tab, view or decode_value(tab['view'])))
                toolbar.add(self.document_selection(tab))
            return toolbar
        NewRecord = self.pool.get('cassini.new.record')
        CloseTab = self.pool.get('cassini.close.tab')
        DeleteRecords = self.pool.get('cassini.delete.records')
        DuplicateRecord = self.pool.get('cassini.duplicate.record')
        ReloadTab = self.pool.get('cassini.reload.tab')
        RevertRecord = self.pool.get('cassini.revert.record')
        RunButton = self.pool.get('cassini.run.button')
        SaveRecords = self.pool.get('cassini.save.records')
        ShowRevisions = self.pool.get('cassini.show.revisions')
        SelectNeighbor = self.pool.get('cassini.select.neighbor')
        SwitchView = self.pool.get('cassini.switch.view')
        SwitchDomain = self.pool.get('cassini.switch.domain')
        ExportRecords = self.pool.get('cassini.export.records')
        ShowCSVExport = self.pool.get('cassini.csv.export.show')
        ShowCSVImport = self.pool.get('cassini.csv.import.show')
        OpenRelated = self.pool.get('cassini.open.related')
        AttachmentData = self.pool.get('cassini.attachment.data')
        AttachmentPreview = self.pool.get('cassini.attachment.preview')
        AttachmentUpload = self.pool.get('cassini.attachment.upload')
        RunToolbarAction = self.pool.get('cassini.toolbar.action')
        ShareTabLink = self.pool.get('cassini.share.tab.link')

        current = tab.get('current_record')
        record = tab.get('records', {}).get(current) if current else None
        record_order = tab.get('record_order', [])
        try:
            record_position = record_order.index(current) + 1
        except ValueError:
            record_position = 0
        relation_position = (
            record_position if tab.get('relation_navigation') else 0)
        selected_count = len(tab.get('selected', []))
        page_selected = self.page_selection_count(tab)
        has_selection = bool(selected_count or (tab['view_type'] == 'form' and record))
        page_size = len(record_order)
        if tab.get('view_type') == 'tree':
            page_size += max(0, tab.get('tree_end_offset', 0)
                - tab.get('tree_next_offset', 0))
        offset = int(tab.get('offset') or 0)
        limit = int(tab.get('limit') or RECORD_COUNT_LIMIT)
        total_count = int(tab.get('count') or len(record_order))
        page_count = min(total_count, offset + limit)
        has_next = (
            record_position < len(record_order)
            or (tab['view_type'] == 'form'
                and offset + record_position < tab.get('tree_end_offset', 0)))
        record_status = str(
            offset + record_position
            if record_position else '_')
        if selected_count > 1:
            record_status += '#%s' % selected_count
        if page_count < total_count:
            record_status += '@%s/' % page_count
        else:
            record_status += '/'
        exact_count = None
        if not tab.get('count_limited'):
            record_status += humanize(total_count)
            exact_count = self.pool.get('ir.lang').get().format_number(
                total_count, digits=0, grouping=True)
        locked = self.interface.is_locked(tab)
        access = self.interface.window_access(tab) or {
            'read': True, 'write': True, 'create': True, 'delete': True}
        revision = decode_value(
            tab.get('context', {})).get('_datetime')
        view_types = tab.get('view_types', [])
        if tab.get('view_type') in view_types:
            view_index = view_types.index(tab['view_type'])
            next_view = view_types[(view_index + 1) % len(view_types)]
        else:
            next_view = view_types[0] if view_types else ''
        searchable_views = {'tree', 'calendar', 'list-form', 'graph'}
        show_search = tab.get('view_type') in searchable_views
        search_view = next((
                view_type for view_type in view_types
                if view_type in searchable_views), '')
        dirty_records = [
            item for item in tab.get('records', {}).values()
            if item.get('dirty')]
        can_save = all(
            access['create'] if item.get('new') else access['write']
            for item in dirty_records)
        if view is None:
            view = decode_value(tab.get('view', {}))
        if root is None:
            root = parse_architecture(view)
        view_creatable = str(
            root.attrib.get('creatable', '1')).lower() not in {
                '0', 'false', 'no'}
        toolbar_data = decode_value(tab.get('toolbar', {}))
        view_buttons = list(root.iter('button'))
        renderer = (
            WidgetRenderer(tab, record, view, editable=False, root=root)
            if record and view_buttons else None)
        resource_counts = {
            'attachment_count': 0,
            'note_count': 0,
            'note_unread': 0,
            }
        attachments = []
        if record and record.get('id'):
            Model = self.pool.get(tab['model'])
            resource = Model(record['id'])
            resource_counts.update(resource.resources())
            if resource_counts['attachment_count']:
                Attachment = self.pool.get('ir.attachment')
                attachments = Attachment.search([
                        ('resource', '=', str(resource)),
                        ], limit=20)

        def action_definitions(category):
            items = []
            for action in toolbar_data.get(category, []):
                if category == 'relate' and action.get('res_model') == 'nantic.chat.event':
                    continue
                external = action.get('type') == 'ir.action.url'
                items.append({
                        'title': action['name'],
                        'icon': action.get('icon'),
                        'disabled': not has_selection,
                        'href': external and has_selection,
                        'url': (
                            None if not has_selection else
                            action['url'] if external
                            else RunToolbarAction.url(
                                tab=tab['id'], action=action['id'])),
                        })
            action_count = len(items)
            for node in view_buttons:
                attributes = dict(node.attrib)
                if attributes.get('keyword', 'action') != category:
                    continue
                readonly = locked or not record or not has_selection
                invisible = False
                if renderer:
                    state_readonly, _required, invisible = renderer.states(
                        {}, attributes)
                    readonly = readonly or state_readonly
                multiple = str(
                    attributes.get('multiple', '0')).lower() in {
                        '1', 'true', 'yes'}
                if multiple and not tab.get('selected'):
                    readonly = True
                if invisible:
                    continue
                title = (
                    attributes.get('string')
                    or attributes.get('name')
                    or _('Action'))
                items.append({
                        'title': title,
                        'icon': attributes.get('icon'),
                        'disabled': readonly,
                        'confirm': attributes.get('confirm'),
                        'url': RunButton.url(
                            tab=tab['id'],
                            button=attributes.get('name', ''),
                            kind=attributes.get('type', 'class'),
                            record=current),
                        })
            return items, action_count

        save_on_input = not tab.get('dirty') and can_save and not revision and not locked
        discard = bool(dirty_records)
        controls = (
            ('create', _('New'), NewRecord.url(tab=tab['id']),
                not tab.get('access', {}).get('create', True)
                or not view_creatable
                or (record and record.get('new')
                    and not CassiniEngine.editable_tree(tab, root))
                or bool(revision), None),
            ('save', _('Save'), SaveRecords.url(tab=tab['id']),
                not tab.get('dirty') or not can_save or bool(revision),
                None),
            ('undo' if discard else 'refresh',
                _('Discard changes') if discard else _('Reload/Undo'), (
                    RevertRecord.url(
                        tab=tab['id'], record=current)
                    if record and record.get('dirty')
                    else ReloadTab.url(tab=tab['id'])),
                False, (
                    _('Discard the unsaved changes to this record?')
                    if record and record.get('dirty') else None)),
            ('copy', _('Duplicate'),
                DuplicateRecord.url(tab=tab['id']),
                (not record and not selected_count) or (record and record.get('new'))
                or not access['create'] or bool(revision), None),
            ('delete', _('Delete'),
                DeleteRecords.url(tab=tab['id']),
                (not record and not selected_count)
                or not access['delete'] or bool(revision),
                (_('Delete this record?') if selected_count <= 1 else
                    _('Delete the %(count)s selected records?') % {
                        'count': selected_count})),
            )
        with div(
                id='toolbar-' + tab['id'],
                cls='vs-toolbar') as toolbar:
            if search_view and search_view != tab.get('view_type'):
                button(
                    type='button', hidden=True,
                    data_search_view_switch='true',
                    hx_post=SwitchView.url(
                        tab=tab['id'], view=search_view),
                    hx_target='#screen-' + tab['id'],
                    hx_swap='outerHTML')
            window_heading = div(
                id='toolbar-heading-state-' + tab['id'],
                cls='vs-window-heading',
                data_current_record=current,
                data_model=tab['model'],
                data_record_id=record.get('id') if record else None,
                data_selected_count=selected_count,
                data_page_selected=page_selected,
                data_selection_size=page_size)
            with window_heading:
                with details(
                        id='window-menu-' + tab['id'],
                        cls='vs-popup vs-window-menu'):
                    with summary(
                            cls='vs-window-title',
                            title=_('Window actions'),
                            aria_label='%s: %s' % (
                                _('Window actions'), tab['title'])
                            ):
                        with span(cls='vs-window-title-icon'):
                            span('', cls='vs-window-title-caret')
                        with span(cls='vs-window-heading-label'):
                            window_title(span(cls='vs-window-title-text'), tab['title'])
                            if tab.get('dirty'):
                                span(
                                    '•', cls='vs-window-dirty',
                                    title=_('Unsaved'))
                                span(
                                    _('Unsaved changes'),
                                    cls='vs-window-dirty-status')
                    with div(
                            cls='vs-popup-menu vs-window-menu-list',
                            role='menu'):
                        with button(
                                type='button',
                                cls=(
                                    'vs-popup-item '
                                    'vs-popup-item-icon'),
                                role='menuitem',
                                data_shortcut_action='share',
                                data_share_tab=ShareTabLink.url(tab=tab['id']),
                                data_share_title=tab['title']):
                            share_icon()
                            span(_('Share tab'))
                        hr(cls='vs-popup-separator')
                        with button(
                                type='button',
                                cls='vs-popup-item vs-popup-item-icon',
                                role='menuitem',
                                disabled=len(view_types) < 2 or None,
                                data_shortcut_action='switch',
                                data_next_view=next_view,
                                hx_post=SwitchView.url(
                                    tab=tab['id'], view=next_view),
                                hx_target='#screen-' + tab['id'],
                                hx_swap='outerHTML'):
                            icon('switch')
                            span(_('Switch view'))
                        for direction, image, title in (
                                ('previous', 'back', _('Previous')),
                                ('next', 'forward', _('Next'))):
                            with button(
                                    type='button',
                                    cls=(
                                        'vs-popup-item '
                                        'vs-popup-item-icon'),
                                    role='menuitem',
                                    disabled=(
                                        not tab.get('record_order') or None),
                                    data_shortcut_action=direction,
                                    hx_post=SelectNeighbor.url(
                                        tab=tab['id'], direction=direction),
                                    hx_target='#screen-' + tab['id'],
                                    hx_swap='outerHTML'):
                                icon(image)
                                span(title)
                        with button(
                                type='button',
                                cls='vs-popup-item vs-popup-item-icon',
                                role='menuitem',
                                data_shortcut_action='search'):
                            icon('search')
                            span(_('Search'))
                        hr(cls='vs-popup-separator')
                        for image, title, url, disabled, confirm in controls:
                            with button(
                                    type='button',
                                    cls=(
                                        'vs-popup-item '
                                        'vs-popup-item-icon'),
                                    role='menuitem',
                                    data_save_on_input=('true'
                                        if image == 'save' and save_on_input else None),
                                    disabled=disabled or None,
                                    data_shortcut_action={
                                        'create': 'new',
                                        'save': 'save',
                                        'refresh': 'reload', 'undo': 'reload',
                                        'copy': 'duplicate',
                                        'delete': 'delete',
                                        }[image],
                                    hx_confirm=confirm,
                                    hx_post=url,
                                    hx_target='#screen-' + tab['id'],
                                    hx_swap='outerHTML'):
                                icon(image)
                                span(title)
                        hr(cls='vs-popup-separator')
                        with button(
                                type='button',
                                cls='vs-popup-item vs-popup-item-icon',
                                role='menuitem',
                                disabled=(
                                    not record or record.get('new') or None),
                                data_shortcut_action='logs',
                                hx_post=OpenRelated.url(
                                    tab=tab['id'], resource='logs'),
                                hx_target='#workspace',
                                hx_swap='outerHTML'):
                            icon('log')
                            span(_('View logs'))
                        if tab.get('history'):
                            with button(
                                    type='button',
                                    cls='vs-popup-item vs-popup-item-icon',
                                    role='menuitem',
                                    disabled=(
                                        not record or record.get('new') or None),
                                    hx_get=ShowRevisions.url(tab=tab['id']),
                                    hx_target='#modal',
                                    hx_swap='innerHTML'):
                                icon('history')
                                span(_('Revisions'))
                        hr(cls='vs-popup-separator')
                        for resource, image, title in (
                                ('attachments', 'attach',
                                    _('Attachments')),
                                ('notes', 'note', _('Notes'))):
                            with button(
                                    type='button',
                                    cls='vs-popup-item vs-popup-item-icon',
                                    role='menuitem',
                                    disabled=(
                                        not record or record.get('new') or None),
                                    data_menu_shortcut=image,
                                    hx_post=OpenRelated.url(
                                        tab=tab['id'], resource=resource),
                                    hx_target='#workspace',
                                    hx_swap='outerHTML'):
                                icon(image)
                                span(title)
                        for category, image, title in (
                                ('action', 'launch', _('Action')),
                                ('relate', 'link', _('Relate')),
                                ('print', 'print', _('Print'))):
                            if category == 'relate':
                                hr(cls='vs-popup-separator')
                            with button(
                                    type='button',
                                    cls=(
                                        'vs-popup-item '
                                        'vs-popup-item-icon'),
                                    role='menuitem',
                                    data_open_toolbar_popup=category):
                                icon(image)
                                span(title)
                        hr(cls='vs-popup-separator')
                        with button(
                                type='button',
                                cls='vs-popup-item vs-popup-item-icon',
                                role='menuitem',
                                hx_get=ShowCSVExport.url(tab=tab['id']),
                                hx_target='#modal',
                                hx_swap='innerHTML'):
                            icon('export')
                            span(_('Export'))
                        with button(
                                type='button',
                                cls='vs-popup-item vs-popup-item-icon',
                                role='menuitem',
                                disabled=(
                                    not access['create']
                                    or bool(revision) or None),
                                hx_get=ShowCSVImport.url(tab=tab['id']),
                                hx_target='#modal',
                                hx_swap='innerHTML'):
                            icon('import')
                            span(_('Import'))
                        hr(cls='vs-popup-separator')
                        with button(
                                type='button',
                                cls='vs-popup-item vs-popup-item-icon',
                                role='menuitem',
                                data_shortcut_action='close',
                                hx_post=CloseTab.url(tab=tab['id']),
                                hx_target='#workspace',
                                hx_swap='outerHTML'):
                            icon('close')
                            span(_('Close tab'))

            with div(
                    id='toolbar-actions-state-' + tab['id'],
                    cls='vs-toolbar-actions') as toolbar_actions:
                if tab.get('relation_navigation'):
                    with div(
                            cls=(
                                'vs-toolbar-group '
                                'vs-relation-navigation'),
                            role='group',
                            aria_label=_('Relation actions')):
                        with button(
                                type='button',
                                cls='vs-icon-button',
                                title=_('Previous'),
                                aria_label=_('Previous'),
                                disabled=(
                                    not relation_position
                                    or relation_position <= 1) or None,
                                data_shortcut_action='previous',
                                hx_post=SelectNeighbor.url(
                                    tab=tab['id'], direction='previous'),
                                hx_target='#screen-' + tab['id'],
                                hx_swap='outerHTML'):
                            icon('back')
                        span(
                            '%s / %s' % (
                                relation_position
                                if relation_position else '_',
                                len(record_order)),
                            cls='vs-relation-navigation-position')
                        with button(
                                type='button',
                                cls='vs-icon-button',
                                title=_('Next'),
                                aria_label=_('Next'),
                                disabled=(
                                    not relation_position
                                    or relation_position
                                    >= len(record_order)) or None,
                                data_shortcut_action='next',
                                hx_post=SelectNeighbor.url(
                                    tab=tab['id'], direction='next'),
                                hx_target='#screen-' + tab['id'],
                                hx_swap='outerHTML'):
                            icon('forward')
                with button(
                        type='button',
                        cls='vs-icon-button',
                        title=_('Switch view'),
                        aria_label=_('Switch view'),
                        disabled=len(view_types) < 2 or None,
                        data_shortcut_action='switch',
                        data_next_view=next_view,
                        hx_post=SwitchView.url(
                            tab=tab['id'], view=next_view),
                        hx_target='#screen-' + tab['id'],
                        hx_swap='outerHTML'):
                    icon('switch')
                if not tab.get('relation_navigation'):
                    with div(
                            cls=(
                                'vs-toolbar-group '
                                'vs-record-navigation'),
                            role='group',
                            aria_label=_('Record navigation')):
                        with button(
                                type='button', cls='vs-icon-button',
                                title=_('Previous record'),
                                aria_label=_('Previous record'),
                                disabled=(
                                    not record_position
                                    or record_position <= 1) or None,
                                data_shortcut_action='previous',
                                hx_post=SelectNeighbor.url(
                                    tab=tab['id'], direction='previous'),
                                hx_target='#screen-' + tab['id'],
                                hx_swap='outerHTML'):
                            icon('back')
                        with span(
                                cls='vs-relation-navigation-position '
                                    'vs-record-navigation-position'):
                            self.record_counter(
                                tab, record_status, exact_count)
                            if (tab['view_type'] == 'tree' and not view.get('field_childs')
                                    and not tab.get('relation_modal') and exact_count
                                    and 0 < page_size == page_selected < total_count
                                    and selected_count < total_count):
                                SelectAll = self.pool.get('cassini.select.all.records')
                                button(_('Select all %(count)s records') % {'count': exact_count},
                                    type='button', cls='vs-count-link vs-select-matching',
                                    hx_post=SelectAll.url(tab=tab['id'],
                                        selected=True, all_pages=True),
                                    hx_target='#screen-' + tab['id'], hx_swap='outerHTML')
                        with button(
                                type='button', cls='vs-icon-button',
                                title=_('Next record'),
                                aria_label=_('Next record'),
                                disabled=(
                                    not record_position or not has_next) or None,
                                data_shortcut_action='next',
                                hx_post=SelectNeighbor.url(
                                    tab=tab['id'], direction='next'),
                                hx_target='#screen-' + tab['id'],
                                hx_swap='outerHTML'):
                            icon('forward')
                with div(cls='vs-toolbar-group vs-record-controls', role='group'):
                    if self.interface.auto_lock:
                        label_text = _('Unlock') if locked else _('Lock')
                        with button(
                                type='button', cls='vs-icon-button vs-window-lock',
                                title=label_text, aria_label=label_text,
                                hx_post=self.pool.get('cassini.toggle.lock').url(
                                    tab=tab['id']),
                                hx_target='#screen-' + tab['id'],
                                hx_swap='outerHTML'):
                            lock_icon(locked)
                    for (
                            image, title, url,
                            disabled, confirm) in controls[:3]:
                        with button(
                                type='button',
                                cls='vs-icon-button',
                                title=_('Discard') if image == 'undo' else title,
                                aria_label=title,
                                data_save_on_input=('true'
                                    if image == 'save' and save_on_input else None),
                                disabled=disabled or None,
                                data_shortcut_action={
                                    'create': 'new',
                                    'save': 'save',
                                    'refresh': 'reload', 'undo': 'reload',
                                    }[image],
                                hx_confirm=confirm,
                                hx_post=url,
                                hx_target='#screen-' + tab['id'],
                                hx_swap='outerHTML'):
                            icon(image)
                if tab.get('view_type') == 'tree':
                    list_layout_picker(tab, view)
                if show_search:
                    with button(
                            type='button', cls='vs-icon-button vs-mobile-search',
                            title=_('Search'), aria_label=_('Search'),
                            aria_expanded='false',
                            aria_controls='search-toolbar-' + tab['id']):
                        icon('search')
                with button(
                        type='button', cls='vs-icon-button vs-mobile-tools',
                        title=_('Tools'), aria_label=_('Tools'),
                        aria_expanded='false',
                        aria_controls='tools-' + tab['id']):
                    toolbox_icon()
                with div(
                        id='tools-' + tab['id'],
                        cls='vs-toolbar-group vs-toolbar-secondary',
                        role='group', aria_label=_('Tools')):
                    if record and record.get('id'):
                        attachment_count = resource_counts[
                            'attachment_count']
                        with details(
                                cls=(
                                    'vs-popup vs-resource-popup '
                                    'vs-attachment-popup'),
                                data_attachment_drop='true'):
                            with summary(
                                    cls='vs-icon-button',
                                    title=(
                                        '%s (%s)' % (
                                            _('Attachments'),
                                            attachment_count)
                                        if attachment_count else
                                        _('Attachments')),
                                    aria_label=(
                                        '%s (%s)' % (
                                            _('Attachments'),
                                            attachment_count)
                                        if attachment_count else
                                        _('Attachments')),
                                    data_tool_label=_('Attachments'),
                                    data_shortcut_action='attach'):
                                icon('attach')
                                if attachment_count:
                                    span(
                                        '99+' if attachment_count > 99
                                        else str(attachment_count),
                                        cls='vs-resource-badge',
                                        aria_hidden='true')
                                span(
                                    '▾', cls='vs-popup-caret',
                                    aria_hidden='true')
                            with div(
                                    cls='vs-popup-menu', role='menu'):
                                for attachment in attachments:
                                    filename = attachment.name
                                    with a(title=filename, aria_label=filename,
                                            href=(
                                                attachment.link
                                                if attachment.type == 'link'
                                                else AttachmentData.url(
                                                    tab=tab['id'],
                                                    attachment=attachment.id)),
                                            target='_blank',
                                            rel='noreferrer noopener',
                                            cls=(
                                                'vs-popup-item '
                                                'vs-popup-item-icon'),
                                            role='menuitem'):
                                        icon(
                                            'link'
                                            if attachment.type == 'link'
                                            else 'attach')
                                        # Let the browser elide only the prefix.
                                        split = max(len(filename) - 10, len(filename) // 2)
                                        with span(cls='vs-attachment-name'):
                                            span(filename[:split])
                                            span(filename[split:])
                                if attachments:
                                    hr(cls='vs-popup-separator')
                                with form(
                                        cls='vs-attachment-upload-form',
                                        hx_post=AttachmentUpload.url(
                                            tab=tab['id']),
                                        hx_encoding='multipart/form-data',
                                        hx_target='#screen-' + tab['id'],
                                        hx_swap='outerHTML'):
                                    with label(
                                            cls=(
                                                'vs-popup-item '
                                                'vs-popup-item-icon%s' % (
                                                    ' vs-popup-item-disabled'
                                                    if (not access['write']
                                                        or revision)
                                                    else '')),
                                            role='menuitem'):
                                        icon('create')
                                        span(_('Add...'))
                                        input_(
                                            type='file', name='attachments',
                                            multiple=True,
                                            cls='vs-file-input',
                                            disabled=(
                                                not access['write']
                                                or bool(revision) or None),
                                            data_attachment_input='true',
                                            hx_post=AttachmentUpload.url(
                                                tab=tab['id']),
                                            hx_trigger='change',
                                            hx_encoding=(
                                                'multipart/form-data'),
                                            hx_target=(
                                                '#screen-' + tab['id']),
                                            hx_swap='outerHTML',
                                            hx_include='this')
                                with button(
                                        type='button',
                                        cls=(
                                            'vs-popup-item '
                                            'vs-popup-item-icon'),
                                        role='menuitem',
                                        hx_post=AttachmentPreview.url(
                                            tab=tab['id']),
                                        hx_target='#screen-' + tab['id'],
                                        hx_swap='outerHTML'):
                                    icon('open')
                                    span(_('Preview'))
                                    span(
                                        cls=(
                                            'vs-attachment-preview-toggle%s'
                                            % (
                                                ' '
                                                'vs-attachment-preview-toggle-active'
                                                if tab.get(
                                                    'attachment_preview')
                                                else '')),
                                        aria_hidden='true')
                                with button(
                                        type='button',
                                        cls=(
                                            'vs-popup-item '
                                            'vs-popup-item-icon'),
                                        role='menuitem',
                                        hx_post=OpenRelated.url(
                                            tab=tab['id'],
                                            resource='attachments'),
                                        hx_target='#workspace',
                                        hx_swap='outerHTML'):
                                    icon('menu')
                                    span(_('Manage...'))
                    else:
                        with button(
                                type='button', cls='vs-icon-button',
                                title=_('Attachments'),
                                aria_label=_('Attachments'),
                                disabled=True,
                                data_tool_label=_('Attachments'),
                                data_shortcut_action='attach'):
                            icon('attach')
                    note_count = resource_counts['note_count']
                    note_unread = resource_counts['note_unread']
                    note_title = (
                        '%s (%s/%s)' % (
                            _('Notes'), note_unread, note_count)
                        if note_unread else
                        '%s (%s)' % (_('Notes'), note_count)
                        if note_count else _('Notes'))
                    with button(
                            type='button',
                            cls='vs-icon-button vs-resource-button',
                            title=note_title,
                            aria_label=note_title,
                            disabled=(
                                not record or record.get('new') or None),
                            data_tool_label=_('Notes'),
                            data_shortcut_action='note',
                            hx_post=OpenRelated.url(
                                tab=tab['id'], resource='notes'),
                            hx_target='#workspace',
                            hx_swap='outerHTML'):
                        icon('note')
                        if note_count:
                            note_label = '%s/%s' % (
                                '99+' if note_unread > 99 else note_unread,
                                '99+' if note_count > 99 else note_count)
                            span(
                                note_label,
                                cls='vs-resource-badge%s' % (
                                    ' vs-resource-badge-unread'
                                    if note_unread else ''),
                                aria_hidden='true')
                    for category, image, title, tool_label in (
                            ('action', 'launch', _('Action'), _('Actions')),
                            ('relate', 'link', _('Relate'), _('Related')),
                            ('print', 'print', _('Print'), _('Print'))):
                        items, action_count = action_definitions(category)
                        with details(
                                cls='vs-popup vs-action-popup',
                                data_action_category=category):
                            with summary(
                                    cls='vs-icon-button',
                                    title=title, aria_label=title,
                                    data_tool_label=tool_label,
                                    data_shortcut_action=category):
                                icon(image)
                                span(
                                    '▾', cls='vs-popup-caret',
                                    aria_hidden='true')
                            with div(cls='vs-popup-menu', role='menu'):
                                if items:
                                    for index, item in enumerate(items):
                                        if action_count and index == action_count:
                                            hr(cls='vs-popup-separator')
                                        if item.get('href'):
                                            with a(
                                                    href=item['url'],
                                                    target='_blank',
                                                    rel='noreferrer noopener',
                                                    cls=(
                                                        'vs-popup-item '
                                                        'vs-popup-item-icon'),
                                                    role='menuitem'):
                                                if item.get('icon'):
                                                    icon(item['icon'].removeprefix(
                                                            'tryton-'))
                                                span(item['title'])
                                        else:
                                            with button(
                                                    type='button',
                                                    cls=(
                                                        'vs-popup-item '
                                                        'vs-popup-item-icon'),
                                                    role='menuitem',
                                                    disabled=(
                                                        item.get('disabled')
                                                        or None),
                                                    hx_confirm=item.get(
                                                        'confirm'),
                                                    hx_post=item['url'],
                                                    hx_target='#workspace',
                                                    hx_swap='outerHTML'):
                                                if item.get('icon'):
                                                    icon(item['icon'].removeprefix(
                                                            'tryton-'))
                                                span(item['title'])
                                exports = (
                                    toolbar_data.get('exports', [])
                                    if category == 'print' else [])
                                if items and exports:
                                    hr(cls='vs-popup-separator')
                                for export in exports:
                                    if has_selection or export.get('records') == 'listed':
                                        item = a(href=ExportRecords.url(
                                                tab=tab['id'], export_id=export['id']))
                                    else:
                                        item = button(type='button', disabled=True)
                                    item['class'] = 'vs-popup-item vs-popup-item-icon'
                                    item['role'] = 'menuitem'
                                    with item:
                                        icon('export')
                                        span(export.get('name') or '%s #%s' % (
                                                _('Export'), export['id']))
                                if not items and not exports:
                                    span(
                                        _('No actions'),
                                        cls='vs-popup-empty')
                    if tab.get('relation_modal'):
                        with button(
                                type='button',
                                cls='vs-icon-button',
                                title=_('Close'),
                                aria_label=_('Close'),
                                hx_post=CloseTab.url(tab=tab['id']),
                                hx_target='#workspace',
                                hx_swap='outerHTML'):
                            icon('close')
            if revision:
                span(
                    _('Revision %s') % stringify(revision),
                    cls='vs-revision')


            if state_only:
                return window_heading, toolbar_actions

            domains = decode_value(tab.get('domain_tabs', []))
            domain_counts = decode_value(tab.get('domain_counts', []))
            if domains and show_search:
                with nav(
                        cls=(
                            'vs-domain-tabs vs-local-tabs '
                            'vs-tab-strip'),
                        aria_label=_('Domains')):
                    with ul(cls='vs-tab-list', role='tablist'):
                        for index, domain in enumerate(domains):
                            selected = (
                                index == tab.get('active_domain', 0))
                            with li(
                                    role='presentation',
                                    cls='vs-local-tab%s' % (
                                        ' vs-local-tab-active'
                                        if selected else '')):
                                with button(
                                        type='button', role='tab',
                                        aria_selected=str(selected).lower(),
                                        cls='vs-local-tab-title',
                                        hx_include='#search-input-' + tab['id'],
                                        hx_post=SwitchDomain.url(
                                            tab=tab['id'], domain=index),
                                        hx_target='#screen-' + tab['id'],
                                        hx_swap='outerHTML'):
                                    span(domain['name'])
                                    count = (
                                        domain_counts[index]
                                        if index < len(domain_counts)
                                        else None)
                                    if domain.get('count') and count is not None:
                                        span(
                                            '99+' if count > 99 else str(count),
                                            cls='vs-domain-count',
                                            title=(
                                                '%s+' if count >= 1000
                                                else '%s') % count,
                                            aria_hidden='true')
        if show_search:
            if tab.get('context_form'):
                context = tab['context_form']
                context_view = decode_value(context['view'])
                root = parse_architecture(context_view)
                record = context['record']
                renderer = WidgetRenderer(
                    context, record, context_view,
                    endpoint='context', root=root)
                with div(
                        cls='vs-form vs-context-form',
                        data_context_model=context['model'],
                        style=self.form_grid_style(
                            root, root.attrib.get('col', 4))) as parameters:
                    self.form_children(
                        parameters, root, renderer, context, record)
                toolbar.add(parameters)
            toolbar.add(self.search_toolbar(tab, view))
        return toolbar

    def record_counter(self, tab, record_status, exact_count):
        CountRecords = self.pool.get('cassini.count.records')
        position, total = record_status.split('/', 1)
        span(position + '/', wbr(), total, title=exact_count)
        if tab.get('count_limited'):
            button(
                '+1k',
                type='button',
                cls='vs-count-link vs-record-count-link',
                aria_label='+1k',
                title=_('Click to see the number of records'),
                hx_post=CountRecords.url(tab=tab['id']),
                hx_target='#toolbar-' + tab['id'],
                hx_swap='outerHTML')

    def search_controls(self, tab, view, submit, draft_url, *, popup=False):
        definitions = search_field_definitions(view)
        search_filters = decode_value(tab.get('search_filters', {}))
        date_format_ = date_format(decode_value(tab.get('search_context', {})))
        with details(cls='vs-popup vs-filter-popup'):
            with summary(
                    cls='vs-icon-button',
                    title=_('Filters'), aria_label=_('Filters')):
                filter_icon()
            with div(
                    cls='vs-popup-menu vs-filter-menu',
                    role='dialog', aria_label=_('Filters')):
                with form(
                        cls='vs-filter-form',
                        **submit):
                    for name, definition in definitions.items():
                        if ('.' in name
                                or definition.get('searchable') is False
                                or definition.get('type') in {
                                    'binary', 'image', 'document',
                                    'dict', 'one2many', 'many2many'}):
                            continue
                        if definition.get('type') in {'selection', 'multiselection'}:
                            definition['selection'] = search_selection(
                                self.pool.get(tab['model']), definition)
                        self.search_filter_control(
                            name, definition,
                            search_filters.get(name, {}), date_format_)
                    with div(cls='vs-dialog-actions'):
                        button(
                            _('Find'), type='submit',
                            cls='vs-button vs-button-primary')
        query_group = div(cls='vs-search-query-group')
        search_form = form(
            cls='vs-search-form vs-relation-search-form' if popup else 'vs-search-form',
            # The focused input is preserved across submitted searches.
            hx_vals=json.dumps({'applied': tab.get('search', '')}),
            **submit)
        query_group.add(search_form)
        with search_form:
            input_(
                type='search', name='query',
                id='search-input-' + tab['id'],
                value=tab.get(
                    'search_draft', tab.get('search', '')),
                placeholder=_('Search'),
                autocomplete='off',
                cls='vs-search-input',
                data_search_autocomplete='true',
                aria_autocomplete='list',
                aria_controls='search-completion-' + tab['id'],
                aria_expanded='false',
                hx_trigger='input changed delay:350ms, cassini-flush',
                hx_post=draft_url,
                hx_target='#search-completion-' + tab['id'],
                hx_swap='outerHTML',
                hx_sync='this:replace',
                autofocus=popup or None, hx_preserve=None if popup else 'true')
            self.search_completion(tab, view)
            with button(
                    type='submit', cls='vs-icon-button',
                    title=_('Search'), aria_label=_('Search')):
                icon('search')
        return query_group

    def search_toolbar(self, tab, view):
        Search = self.pool.get('cassini.search')
        SearchDraft = self.pool.get('cassini.search.draft')
        ToggleActive = self.pool.get('cassini.toggle.active')
        ApplySearchBookmark = self.pool.get(
            'cassini.apply.search.bookmark')
        ViewSearch = self.pool.get('ir.ui.view_search')

        search_domain = decode_value(tab.get('search_domain', []))
        with without_check_access():
            bookmarks = ViewSearch.get().get(tab['model'], [])
        bookmark_id = int(tab.get('search_bookmark') or 0)
        current_bookmark = next((
                bookmark for bookmark in bookmarks
                if int(bookmark[0]) == bookmark_id), None)
        if current_bookmark is None:
            current_bookmark = next((
                bookmark for bookmark in bookmarks
                if tab.get('search_draft', tab.get('search', ''))
                == tab.get('search', '')
                if (PYSONEncoder().encode(bookmark[2])
                    == PYSONEncoder().encode(search_domain))), None)

        with div(id='search-toolbar-' + tab['id'],
                cls='vs-search-toolbar') as search_toolbar:
            query_group = self.search_controls(tab, view, {
                    'hx_post': Search.url(tab=tab['id']),
                    'hx_target': '#screen-' + tab['id'],
                    'hx_swap': 'outerHTML',
                    }, SearchDraft.url(tab=tab['id']))
            bookmark_control = self.search_bookmark_control(
                tab, current_bookmark)
            query_group.add(bookmark_control)
            if bookmarks:
                bookmark_popup = details(cls='vs-popup vs-bookmark-popup')
                query_group.add(bookmark_popup)
                with bookmark_popup:
                    with summary(
                            cls='vs-icon-button',
                            title=_('Bookmarks'), aria_label=_('Bookmarks')):
                        icon('bookmarks')
                    with div(cls='vs-popup-menu', role='menu'):
                        for bookmark_id, name, _domain, _access in bookmarks:
                            button(
                                name, type='button',
                                cls='vs-popup-item',
                                role='menuitem',
                                hx_post=ApplySearchBookmark.url(
                                    tab=tab['id'],
                                    bookmark=bookmark_id),
                                hx_target='#screen-' + tab['id'],
                                hx_swap='outerHTML')
            else:
                empty = button(type='button', disabled=True,
                    cls='vs-icon-button vs-bookmark-popup',
                    title=_('No bookmarks'), aria_label=_('Bookmarks'))
                with empty:
                    icon('bookmarks')
                query_group.add(empty)
            if 'active' in view.get('fields', {}):
                active_only = tab.get('active_only', True)
                toggle_label = (_('Show inactive records') if active_only
                    else _('Show active records'))
                with button(
                        type='button', cls='vs-icon-button',
                        title=toggle_label, aria_label=toggle_label,
                        aria_pressed=str(not active_only).lower(),
                        hx_post=ToggleActive.url(tab=tab['id']),
                        hx_include='#search-input-' + tab['id'],
                        hx_target='#screen-' + tab['id'],
                        hx_swap='outerHTML'):
                    icon('archive' if active_only else 'unarchive')
            with div(cls='vs-search-navigation') as navigation:
                pagination = self.search_pagination(tab)
                navigation.add(pagination)
        return search_toolbar

    def search_bookmark_control(self, tab, current_bookmark=None):
        SearchBookmarkDialog = self.pool.get(
            'cassini.search.bookmark.dialog')
        DeleteSearchBookmark = self.pool.get(
            'cassini.delete.search.bookmark')
        search_domain = decode_value(tab.get('search_domain', []))
        current_draft = tab.get('search_draft', tab.get('search', ''))
        if current_draft != tab.get('search', ''):
            current_bookmark = None
        if current_bookmark and current_bookmark[3]:
            with button(
                    type='button', cls='vs-icon-button',
                    id='search-bookmark-control-' + tab['id'],
                    title=_('Remove this bookmark'),
                    aria_label=_('Remove this bookmark'),
                    hx_post=DeleteSearchBookmark.url(
                        tab=tab['id'], bookmark=current_bookmark[0]),
                    hx_target='#screen-' + tab['id'],
                    hx_swap='outerHTML') as control:
                icon('star')
            return control
        with button(
                type='button', cls='vs-icon-button',
                id='search-bookmark-control-' + tab['id'],
                title=_('Bookmark this filter'),
                aria_label=_('Bookmark this filter'),
                disabled=(
                    not search_domain
                    or current_draft != tab.get('search', '')) or None,
                hx_get=SearchBookmarkDialog.url(tab=tab['id']),
                hx_target='#modal', hx_swap='innerHTML') as control:
            icon('star' if current_bookmark else 'star-border')
        return control

    def search_pagination(self, tab):
        CountRecords = self.pool.get('cassini.count.records')
        PageRecords = self.pool.get('cassini.page.records')
        offset = int(tab.get('offset') or 0)
        limit = int(tab.get('limit') or 1000)
        count = int(tab.get('count') or len(tab.get('record_order', [])))
        current_page = offset // limit + 1 if count else 0
        page_count = (count + limit - 1) // limit if count else 0
        def page_button(direction, label, glyph, disabled):
            with button(
                    type='button', cls='vs-icon-button',
                    title=label, aria_label=label,
                    disabled=disabled or None,
                    hx_post=PageRecords.url(tab=tab['id'], direction=direction),
                    hx_target='#screen-' + tab['id'], hx_swap='outerHTML'):
                icon(glyph)

        with nav(
                cls='vs-page-navigation',
                aria_label=_('Record pages')) as pagination:
            page_button('first', _('First page'), 'back', not offset)
            page_button('previous', _('Previous page'), 'back', not offset)
            with span(cls='vs-page-navigation-position',
                    title=None if tab.get('count_limited') else
                    self.pool.get('ir.lang').get().format_number(
                        page_count, digits=0, grouping=True)):
                span('%s %s / ' % (_('Page:'), current_page))
                if tab.get('count_limited'):
                    button(
                        '+%s' % current_page, type='button',
                        cls='vs-count-link vs-page-count-link',
                        title=_('Click to see the number of pages'),
                        hx_post=CountRecords.url(tab=tab['id']),
                        hx_target='#toolbar-' + tab['id'],
                        hx_swap='outerHTML')
                else:
                    span(str(page_count))
            last = offset + limit >= count
            page_button('next', _('Next page'), 'forward', last)
            page_button('last', _('Last page'), 'forward', last)
        return pagination

    def search_completion(self, tab, view=None):
        with div(
                id='search-completion-' + tab['id'],
                cls='vs-search-completion',
                data_search_completion_list='true',
                role='listbox', hidden=True) as completion:
            query = tab.get('search_draft', tab.get('search', ''))
            parser = search_domain_parser(tab, view)
            suggestions = dict.fromkeys(parser.completion(query))
            if query:
                completion['data-query'] = query
                completion['data-match-count'] = str(len(suggestions))
                suggestions.update(dict.fromkeys(parser.completion('')))
            for value in suggestions:
                button(
                    value, type='button',
                    cls='vs-search-completion-option',
                    role='option',
                    data_search_completion_option=value)
        return completion

    @staticmethod
    def search_filter_control(
            name, definition, values, date_format_):
        title = definition.get('string') or name
        type_ = definition.get('type')
        prefix = 'filter__%s__' % name
        with label(cls='vs-filter-field'):
            span(title)
            if type_ == 'boolean':
                with select(
                        name=prefix + 'value',
                        cls='vs-input'):
                    for value, text in (
                            ('', ''),
                            ('true', _('True')),
                            ('false', _('False'))):
                        option(
                            text, value=value,
                            selected=(
                                values.get('value') == value) or None)
            elif (
                    type_ in {'selection', 'multiselection'}
                    and definition.get('selection') is not None):
                with select(
                        name=prefix + 'value',
                        cls='vs-input'):
                    option('', value='')
                    for value, text in valid_selection(definition):
                        if value in (None, ''):
                            continue
                        option(
                            text, value=value,
                            selected=(
                                str(values.get('value')) == str(value))
                            or None)
            elif type_ in {
                    'integer', 'bigint', 'float', 'numeric',
                    'date', 'datetime', 'timestamp', 'time'}:
                kind = 'datetime' if type_ == 'timestamp' else type_
                temporal = {'date': date, 'datetime': datetime, 'time': time}
                with div(cls='vs-filter-range'):
                    for bound, hint in [('from', _('From')), ('to', _('To'))]:
                        if bound == 'to':
                            span('..', aria_hidden='true')
                        value = values.get(bound, '')
                        common = {
                            'name': prefix + bound, 'placeholder': hint,
                            'cls': 'vs-input', 'aria_label': f'{title} ({hint})',
                            }
                        if kind in temporal:
                            local = (
                                temporal[kind].fromisoformat(value)
                                if value else None)
                            temporal_input(
                                kind, local, date_format_,
                                time_format(definition), common, title)
                        else:
                            input_(type='number', value=value, step='any',
                                **common)
            else:
                input_(
                    type='text', name=prefix + 'value',
                    value=values.get('value', ''),
                    placeholder=title, cls='vs-input')

    def tree_columns(self, tab, root, view=None, *, layout=None):
        # Index the original XML nodes, including hidden fields, repeated
        # fields and buttons. Never change the occurrence used for widths.
        nodes = [node for node in root if node.tag in {'field', 'button'}]
        if view is not None:
            signature = [tab['model'], view.get('view_id'),
                [(node.tag, node.get('name')) for node in nodes]]
            key = blake2s(json.dumps(signature).encode(), digest_size=16).hexdigest()
            # Embedded trees may be rendered outside the main screen.
            context = Transaction().context.get('voyager_context')
            engine = getattr(context, 'cassini_engine', None)
            interface = self.interface or (engine and engine.interface)
            orders = (interface.data['components'].get('column_orders', {})
                if interface else {})
            order = orders.get(key, ())
            if len(order) != len(nodes):
                order = list(range(len(nodes)))
            if layout is not None:
                layout.update(key=key, order=order, indexes={
                        node: index for index, node in enumerate(nodes)})
            nodes = [nodes[i] for i in order]

        tree_context = dict(Transaction().context)
        tree_context.update(decode_value(tab.get('context', {})))
        tree_context['context'] = dict(tree_context)

        def visible_in_tree(node):
            return not bool(evaluate(
                    node.attrib.get('tree_invisible'), tree_context, False))

        excluded = set(tab.get('exclude_fields', ()))
        if view and not view.get('field_childs'):
            # Only the action and its active tab constrain the columns.
            tabs = decode_value(tab.get('domain_tabs', []))
            index = tab.get('active_domain', 0)
            domain = concat(decode_value(tab.get('domain', [])),
                tabs[index]['domain'] if 0 <= index < len(tabs) else [])
            if domain:
                for name in {n.get('name') for n in nodes if n.tag == 'field'}:
                    definition = view.get('fields', {}).get(name, {})
                    single = definition.get('type') not in {
                        'dict', 'many2many', 'multiselection', 'one2many'}
                    if unique_value(domain_inversion(domain, name),
                            single_value=single)[0]:
                        excluded.add(name)
        if tab.get('log_info'):
            # The dialog title already identifies the single resource.
            excluded.update(('resource', 'record', 'record_name'))
        if tab.get('document_tree'):
            nodes = [node for node in nodes if node.tag == 'field']
        multiple_buttons = [
            node for node in root
            if node.tag == 'button' and not tab.get('document_tree')
            and visible_in_tree(node)
            and str(node.attrib.get('multiple', '0')).lower() in {
                '1', 'true', 'yes'}
            ]
        all_columns = [
            node for node in nodes
            if node not in multiple_buttons
            and not (
                node.tag == 'field'
                and node.get('name') in excluded)
            and visible_in_tree(node)
            ]
        visibility = tab.get('column_visibility', {})
        keys = {node: key for node, key, _ in tree_column_keys(root)}
        columns = []
        for node in all_columns:
            if node.tag != 'field':
                columns.append(node)
                continue
            optional = str(node.attrib.get('optional', '0')).lower() in {
                '1', 'true', 'yes'}
            if visibility.get(keys[node], not optional):
                columns.append(node)
        return all_columns, columns, multiple_buttons

    def tree_total_row(
            self, tab, view, columns, out_of_band=False, *, root=None):
        total_row_id = 'tree-total-' + tab['id']
        order = tab.get('record_order', [])
        records = tab.get('records', {})
        total_renderer = WidgetRenderer(
            tab, {
                'key': 'total',
                'values': records[order[0]].get('values', {}) if order else {},
                }, view, editable=False, root=root)
        selected = set(tab.get('selected', []))
        page_loaded = (
            tab.get('kind') != 'window'
            or int(tab.get('tree_next_offset') or 0) >= int(
                tab.get('tree_end_offset') or 0))
        selection_loaded = selected.issubset(order)
        row = tr(
            id=total_row_id,
            cls='vs-tree-total-row',
            hx_swap_oob=(
                'outerHTML:#' + total_row_id if out_of_band else None))
        with row:
            td(cls='vs-drag-column')
            td(cls='vs-select-column')
            for node in columns:
                if (
                        node.tag != 'field'
                        or str(node.attrib.get('sum', '0')).lower()
                        not in {'1', 'true', 'yes'}):
                    td()
                    continue
                name = node.attrib['name']
                # Intermediate pages have no page total. Only decode the
                # requested column, preserving row order for floating sums.
                selected_total = page_total = None
                if page_loaded or (selection_loaded and selected):
                    for key in order:
                        if not page_loaded and key not in selected:
                            continue
                        value = decode_value(
                            records[key].get('values', {}).get(name))
                        if value is None:
                            continue
                        if page_loaded:
                            page_total = (value if page_total is None
                                else page_total + value)
                        if key in selected:
                            selected_total = (value if selected_total is None
                                else selected_total + value)
                selected_total = selected_total or 0
                page_total = page_total or 0
                definition = view.get('fields', {}).get(name, {})
                widget = (
                    node.attrib.get('widget')
                    or definition.get('type', 'char'))

                if widget == 'timedelta' or widget in WidgetRenderer.numeric_widgets:
                    selected_formatted = total_renderer.format_numeric(
                        name, selected_total, node.attrib)
                    page_formatted = (
                        total_renderer.format_numeric(
                            name, page_total, node.attrib)
                        if page_loaded else '-')
                else:
                    selected_formatted = stringify(selected_total)
                    page_formatted = (
                        stringify(page_total) if page_loaded else '-')

                if not selection_loaded:
                    selected_formatted = '-'
                with td(cls='vs-tree-total%s' % (
                            ' vs-tree-total-numeric'
                            if widget in WidgetRenderer.numeric_widgets
                            else '')):
                    span(
                        selected_formatted,
                        cls='vs-tree-total-selected')
                    span(
                        page_formatted,
                        cls='vs-tree-total-page')
        return row

    def tree_order_labels(self, tab, view, columns):
        Model = self.pool.get(tab['model'])
        order = decode_value(tab.get('order'))
        if order is None or order is False:
            order = getattr(Model, '_order', None)
        if not order:
            return []

        definitions = search_field_definitions(view)
        labels = []
        for expression, direction in order:
            names = expression.split('.')
            Target = Model
            path = []
            for index, name in enumerate(names):
                definition = definitions.get(name) if not index else None
                if not definition:
                    definition = Target.fields_get([name]).get(name)
                if not definition:
                    return []
                title = definition['string']
                if not index:
                    title = next((node.get('string') for node in columns
                            if node.tag == 'field' and node.get('name') == name
                            and node.get('string')), title)
                path.append(title)
                if index + 1 < len(names):
                    if not definition.get('relation'):
                        return []
                    Target = self.pool.get(definition['relation'])
            direction, _sep, nulls = (direction or 'ASC').upper().partition(' ')
            if direction not in {'ASC', 'DESC'}:
                return []
            sense = _('ascending') if direction == 'ASC' else _('descending')
            if nulls == 'NULLS FIRST':
                sense += ', ' + _('empty values first')
            elif nulls == 'NULLS LAST':
                sense += ', ' + _('empty values last')
            labels.append(f'{" / ".join(path)} ({sense})')
        return labels

    def tree(self, tab, view, rows=None, root=None, *, fixed_rows=None,
            replace_rows=False):
        picker = tab.get('relation_picker')
        if root is None:
            root = parse_architecture(view)
        relation_origin = tab.get('relation_origin')
        # Relation record dialogs keep their parent origin too, but only an
        # embedded x2many tree has an HTMX target in that origin.  Treating a
        # dialog as an embedded tree used to crash while rendering its search
        # result because ``target`` is intentionally absent there.
        if relation_origin and not relation_origin.get('target'):
            relation_origin = None
        relation_search_origin = tab.get('relation_search_origin')
        embedded = relation_origin or relation_search_origin
        tree_target = (
            relation_origin['target'] if relation_origin
            else relation_search_origin['target']
            if relation_search_origin else '#screen-' + tab['id'])
        # Collapsed hierarchy branches may contain selected records
        # that are absent from the DOM.
        selection_target = (
            tree_target
            if embedded or tab.get('relation_modal') or view.get('field_childs')
            else '#toolbar-heading-state-' + tab['id'])
        # Embedded trees already inherit their parent's effective permissions.
        access = (self.interface.window_access(tab) if self.interface
            else tab.get('access', {}))
        editable = (
            not picker and not relation_search_origin
            and root.attrib.get('editable') in {'top', 'bottom', '1'}
            and access.get('write', True)
            and (
                not relation_origin
                or relation_origin.get('editable', True))
            and not decode_value(
                tab.get('context', {})).get('_datetime'))
        layout = {}
        all_columns, columns, multiple_buttons = self.tree_columns(
            tab, root, view, layout=layout)
        if picker:
            columns = [node for node in columns if node.tag == 'field']
            multiple_buttons = []
        SelectRecord = self.pool.get('cassini.select.record')
        SelectAll = self.pool.get('cassini.select.all.records')
        SortRecords = self.pool.get('cassini.sort.records')
        ToggleColumn = self.pool.get('cassini.toggle.column')
        ToggleTreeNode = self.pool.get('cassini.toggle.tree.node')
        MoveTreeRecord = self.pool.get(
            'cassini.move.tree.record')
        ResizeTreeColumns = self.pool.get(
            'cassini.resize.tree.columns')
        if relation_origin:
            X2ManyAction = self.pool.get('cassini.x2many.action')
            OpenRelationRecord = self.pool.get(
                'cassini.open.relation.record')
            OpenRelationNew = self.pool.get('cassini.open.relation.new')
        sequence_field = root.attrib.get('sequence')
        reorderable = bool(
            sequence_field
            and not relation_search_origin
            and access.get('write', True)
            and not decode_value(tab.get('context', {})).get('_datetime')
            and (
                not relation_origin
                or (
                    relation_origin.get('editable', True)
                    and relation_origin.get('type') == 'one2many')))
        select_column_class = 'vs-select-column'
        selected_keys = set(tab.get('selected', []))
        partial_tree = rows is not None
        if rows is None:
            rows = self.tree_rows(tab, view)
        widgets = {
            node.attrib.get('widget')
            or view.get('fields', {}).get(
                node.attrib.get('name'), {}).get('type', 'char')
            for node in columns if node.tag == 'field'}
        multiline = WidgetRenderer.textarea_widgets | WidgetRenderer.x2many_widgets
        expandable = (fixed_rows is None and not relation_search_origin
            and bool(widgets & multiline))
        expanded_rows = expandable and self.pool.get(
            'cassini.expanded.tree').is_expanded(view)
        format_context = None
        if widgets & WidgetRenderer.date_widgets or 'timedelta' in widgets:
            format_context = dict(
                self.pool.get('res.user').get_preferences(context_only=True))
            format_context.update(Transaction().context)
            format_context.update(decode_value(tab.get('context', {})))
        language = (
            self.pool.get('ir.lang').get()
            if widgets & (WidgetRenderer.numeric_widgets
                | WidgetRenderer.progress_widgets) else None)
        lazy_tree = (
            tab.get('kind') == 'window'
            and not embedded
            and int(tab.get('tree_next_offset') or 0) < int(
                tab.get('tree_end_offset') or 0))
        first_field = next((
                node for node in root if node.tag == 'field' and node in columns), None)

        column_occurrences = {
            node: (key, occurrence)
            for node, key, occurrence in tree_column_keys(root)}

        def full_table():
            order = decode_value(tab.get('order')) or []
            sort_field = None
            sort_direction = None
            if (len(order) == 1
                    and isinstance(order[0], (list, tuple))
                    and len(order[0]) >= 2):
                direction = str(order[0][1]).strip().split(' ', 1)[0].upper()
                if direction in {'ASC', 'DESC'}:
                    sort_field = order[0][0]
                    sort_direction = direction
            optional_columns = [
                node for node in all_columns
                if node.tag == 'field' and node.attrib.get('optional')]
            stored_widths = {}
            if fixed_rows is None and tab.get('screen_width'):
                ViewTreeWidth = self.pool.get('ir.ui.view_tree_width')
                stored_widths = ViewTreeWidth.get_width(
                    tab['model'], int(tab['screen_width']))
            with table(
                    cls='vs-table%s%s%s' % (
                        ' vs-resizable-table' if fixed_rows is None else '',
                        ' vs-x2many-table' if relation_origin else '',
                        ' vs-relation-search-table'
                        if relation_search_origin else ''),
                data_row_scope=(
                    f"{tree_target}:{view.get('view_id')}" if expanded_rows else None),
                data_rows_expanded=str(expanded_rows).lower() if expandable else None,
                data_clipboard_url=(self.pool.get('cassini.load.tree.records').url(
                        tab=tab['id'], clipboard=True)
                    if not embedded and tab.get('kind') == 'window' and not picker else None),
                data_column_layout=layout['key'] if fixed_rows is None else None,
                data_column_order=json.dumps(layout['order']) if fixed_rows is None else None,
                data_move_url=(self.pool.get('cassini.shell.control').url(
                        action='move-column') if fixed_rows is None else None),
                data_column_model=tab['model'] if fixed_rows is None else None,
                data_column_resize_url=(ResizeTreeColumns.url()
                    if fixed_rows is None else None)) as tree_table:
                fixed_widths = bool(columns)
                weights = {}
                if expand := any(int(node.get('expand', 0)) > 0 for node in columns):
                    # Normalise Sao's column weights so that CSS overrides
                    # (e.g. the log dialog) can still use percentage widths.
                    for node in columns:
                        if node.get('width', '').isdigit():
                            continue
                        definition = view['fields'].get(node.get('name'), {})
                        widget = node.get('widget') or definition.get('type')
                        weight = {
                            'integer': 8, 'selection': 9, 'reference': 20,
                            'one2many': 5, 'many2many': 5, 'boolean': 3,
                            'binary': 20,
                            }.get(widget, 10)
                        if node.get('symbol'):
                            weight += 2
                        weights[node] = weight * (1 + max(0, int(node.get('expand', 0))))
                    total_weight = sum(weights.values())
                with colgroup():
                    if fixed_rows is None:
                        col(cls='vs-drag-column')
                        col(cls=select_column_class)
                    for node in columns:
                        name = node.attrib['name']
                        default = node.get('width')
                        width = button_key = occurrence = None
                        if node.tag == 'field':
                            occurrence = column_occurrences[node][1]
                            field_widths = stored_widths.get(name, [])
                            if occurrence <= len(field_widths):
                                width = field_widths[occurrence - 1]
                        else:
                            # Buttons are not ir.model.field records. Identify
                            # them independently of optional/hidden columns.
                            transaction = Transaction()
                            button_key = json.dumps([
                                transaction.database.name, transaction.user,
                                tab['model'], view.get('view_id'), name,
                                root.findall('button').index(node)])
                        flexible = None
                        if node in weights:
                            flexible = f'--vs-column-width:{100 * weights[node] / total_weight}%'
                        if not width:
                            fixed_widths = False
                            width = default
                        col(
                            style=';'.join(filter(None, (flexible,
                                f'width:{width}px' if str(width).isdigit() else None))) or None,
                            data_column_field=name if node.tag == 'field' else None,
                            data_column_button=button_key,
                            data_column_default_width=(
                                default if str(default).isdigit() else None),
                            data_column_occurrence=occurrence)
                # Widths are stored per model and screen breakpoint. A list
                # opened from another view may have more room than the one
                # that saved them. Let expandable columns use that space.
                if fixed_widths and not expand:
                    tree_table['style'] = 'width:0px'
                with thead():
                    with tr():
                        if fixed_rows is None:
                            with th(cls='vs-drag-column'), details(
                                    cls='vs-popup vs-column-popup',
                                    data_column_popup=tab['id']):
                                with summary(
                                        cls='vs-tree-menu',
                                        title=_('Columns'),
                                        aria_label=_('Columns')):
                                    icon('menu')
                                with div(
                                        cls='vs-popup-menu',
                                        role='menu',
                                        aria_label=_('Optional columns')):
                                    if optional_columns:
                                        for node in optional_columns:
                                            name = node.attrib['name']
                                            definition = view.get(
                                                'fields', {}).get(name, {})
                                            key = column_occurrences[node][0]
                                            visible = node in columns
                                            with label(
                                                    cls='vs-column-option'):
                                                input_(
                                                    type='checkbox',
                                                    name='visible',
                                                    value='true',
                                                    checked=(visible or None),
                                                    hx_post=(
                                                        X2ManyAction.url(
                                                            tab=tab['id'],
                                                            record=(
                                                                relation_origin[
                                                                    'record']),
                                                            field=(
                                                                relation_origin[
                                                                    'field']),
                                                            action='column')
                                                        if relation_origin
                                                        else None
                                                        if relation_search_origin
                                                        else ToggleColumn.url(
                                                            tab=tab['id'],
                                                            field=key)),
                                                    hx_get=(
                                                        relation_search_origin[
                                                            'url']
                                                        if relation_search_origin
                                                        else None),
                                                    hx_vals=(
                                                        '{"item":"%s"}' % key
                                                        if relation_origin
                                                        else '{"column":"%s"}'
                                                        % key
                                                        if relation_search_origin
                                                        else None),
                                                    hx_trigger='change',
                                                    hx_target=tree_target,
                                                    hx_swap='outerHTML',
                                                    hx_include='this')
                                                span(
                                                    node.attrib.get('string')
                                                    or definition.get('string')
                                                    or name)
                                    else:
                                        span(
                                            _('No optional columns'),
                                            cls='vs-popup-empty')
                                    if optional_columns:
                                        hr(cls='vs-popup-separator')
                                    with button(
                                        type='button',
                                        cls=(
                                            'vs-tree-menu-action '
                                            'vs-popup-item-icon'),
                                        role='menuitem',
                                        disabled=(
                                            not tab.get('selected') or None),
                                        data_shortcut='Ctrl+C',
                                        aria_keyshortcuts='Control+C',
                                        data_copy_selected_records='true'):
                                        icon('copy')
                                        span(_('Copy Selected Records'))
                                    if expandable:
                                        title = (_('Collapse rows') if expanded_rows
                                            else _('Expand rows'))
                                        url = (X2ManyAction.url(
                                                tab=tab['id'], record=relation_origin['record'],
                                                field=relation_origin['field'], action='rows')
                                            if relation_origin else self.pool.get(
                                                'cassini.toggle.tree.rows').url(tab=tab['id']))
                                        with button(type='button', role='menuitemcheckbox',
                                                cls='vs-tree-menu-action vs-popup-item-icon vs-row-size',
                                                title=title, aria_label=title,
                                                aria_checked=str(expanded_rows).lower(),
                                                hx_post=url, hx_sync='body:queue all',
                                                hx_target=(tree_target if relation_origin
                                                    else 'closest .vs-table-wrap'),
                                                hx_swap='outerHTML'):
                                            icon('unfold-less' if expanded_rows else 'unfold-more')
                                            span(title)
                                    with button(
                                        type='button',
                                        cls=(
                                            'vs-tree-menu-action '
                                            'vs-popup-item-icon'),
                                        role='menuitem',
                                        data_reset_column_widths='true'):
                                        icon('refresh')
                                        span(_('Reset Column Widths'))
                                    order_labels = self.tree_order_labels(
                                        tab, view, columns)
                                    if order_labels:
                                        hr(cls='vs-popup-separator')
                                        with details(cls='vs-tree-order'):
                                            with summary(cls=(
                                                    'vs-tree-menu-action '
                                                    'vs-popup-item-icon')):
                                                sort_icon()
                                                span(_('View Sort Order'))
                                            with ol():
                                                for text in order_labels:
                                                    li(text)
                            with th(cls=select_column_class):
                                if (not relation_search_origin
                                        or relation_search_origin['multiple']):
                                    size = len(tab.get('record_order', []))
                                    if lazy_tree:
                                        size += (tab['tree_end_offset']
                                            - tab['tree_next_offset'])
                                    attrs = {}
                                    if relation_search_origin:
                                        attrs['data_relation_select_all'] = 'true'
                                    else:
                                        attrs.update(name='selected', value='true',
                                            hx_trigger='change', hx_include='this',
                                            hx_target=selection_target,
                                            hx_swap='outerHTML')
                                        if relation_origin:
                                            attrs.update(
                                                hx_post=X2ManyAction.url(
                                                    tab=tab['id'],
                                                    record=relation_origin['record'],
                                                    field=relation_origin['field'],
                                                    action='select'),
                                                hx_vals='{"mode":"all"}')
                                        else:
                                            attrs['hx_post'] = SelectAll.url(
                                                tab=tab['id'])
                                    input_(type='checkbox',
                                        checked=bool(size)
                                        and self.page_selection_count(tab) == size or None,
                                        disabled=not size or None,
                                        data_partial_selection=(
                                            'true' if embedded
                                            and 0 < len(selected_keys) < size
                                            else None),
                                        aria_label=_('Select all records'), **attrs)
                        for node in columns:
                            name = node.attrib['name']
                            is_field = node.tag == 'field'
                            definition = (view.get('fields', {}).get(name, {})
                                if is_field else {})
                            column_label = (
                                node.get('string') or definition.get('string')
                                or (name if is_field else _('Action')))
                            sortable = (
                                is_field and not relation_search_origin
                                and not sequence_field
                                and not view.get('field_childs')
                                and definition.get('sortable', True) is not False)
                            column_sort = (sort_direction
                                if sortable and name == sort_field else None)
                            column_aria_sort = {
                                'ASC': 'ascending',
                                'DESC': 'descending',
                                }.get(column_sort)
                            column_title = column_label
                            if definition.get('sortable') is False:
                                column_title += '\n' + _(
                                    'This calculated field cannot be sorted.')
                            with th(title=column_title, aria_sort=column_aria_sort,
                                    draggable='true' if fixed_rows is None else None,
                                    data_column_index=(str(layout['indexes'][node])
                                        if fixed_rows is None else None)):
                                if fixed_rows is not None:
                                    span(column_label, cls='vs-sort-label')
                                    continue
                                if not sortable:
                                    with span(cls='vs-column-label'):
                                        span(
                                            column_label,
                                            cls='vs-sort-label')
                                else:
                                    with button(
                                            type='button',
                                            cls='vs-sort-button',
                                            hx_post=(
                                                X2ManyAction.url(
                                                    tab=tab['id'],
                                                    record=relation_origin['record'],
                                                    field=relation_origin['field'],
                                                    action='sort')
                                                if relation_origin else
                                                SortRecords.url(
                                                    tab=tab['id'],
                                                    field=name)),
                                            hx_vals=(
                                                json.dumps({'item': name})
                                                if relation_origin else None),
                                            hx_target=tree_target,
                                            hx_swap='outerHTML'):
                                        span(
                                            column_label,
                                            cls='vs-sort-label')
                                        if column_sort:
                                            icon(
                                                'arrow-down'
                                                if column_sort == 'ASC'
                                                else 'arrow-up',
                                                cls='vs-icon vs-sort-indicator')
                                span(
                                    '', cls='vs-column-resizer',
                                    role='separator',
                                    tabindex='0',
                                    aria_label=_(
                                        'Resize %(column)s column') % {
                                        'column': column_label},
                                    aria_orientation='vertical',
                                    data_column_resizer='true')
            return tree_table

        with div(
                id='tree-' + tab['id'] if not embedded and fixed_rows is None else None,
                cls='vs-table-wrap',
                data_editable_tree='true' if editable else None,
                data_tree_reorder='true' if reorderable else None,
                data_tree_children=(
                    'true' if reorderable and view.get('field_childs')
                    else None)) \
                as wrapper:
            if reorderable and not partial_tree:
                button(
                    '', type='button', hidden=True,
                    data_tree_move_action='true',
                    data_tree_move_kind=(
                        'relation' if relation_origin else 'screen'),
                    hx_post=(
                        X2ManyAction.url(
                            tab=tab['id'],
                            record=relation_origin['record'],
                            field=relation_origin['field'],
                            action='move')
                        if relation_origin else
                        MoveTreeRecord.url(tab=tab['id'])),
                    hx_target=tree_target,
                    hx_swap='outerHTML')
            if editable and relation_origin and fixed_rows is None:
                button(
                    '', type='button', hidden=True,
                    data_editable_tree_new='true',
                    hx_post=X2ManyAction.url(
                        tab=tab['id'],
                        record=relation_origin['record'],
                        field=relation_origin['field'],
                        action='new'),
                    hx_target=tree_target,
                    hx_swap='outerHTML')
            # Lazy loads replace a single loader row with sibling rows.
            # Skip widths, sorting controls and the entire table header.
            with (container() if partial_tree else full_table()) as tree_table:
                # Scalar cells only need the formatted text and a fixed class.
                # Prepare the markup once per column, outside the row loop.
                scalar_cells = {}
                if fixed_rows is None and not editable and not view.get('field_childs'):
                    for node in columns:
                        if (node.tag != 'field' or len(node)
                                or node.get('icon') or node.get('visual')):
                            continue
                        definition = view['fields'].get(node.get('name'), {})
                        widget = node.get('widget') or definition.get('type', 'char')
                        if (node.get('symbol') or definition.get('symbol')
                                or node.get('help_field') or definition.get('help')
                                or node.get('height')):
                            continue
                        if WidgetRenderer.company_field(
                                self.pool.get(tab['model']), node.get('name')):
                            continue
                        if widget in WidgetRenderer.numeric_widgets:
                            cls = 'vs-value vs-numeric-value'
                        elif widget in WidgetRenderer.date_widgets:
                            cls = 'vs-value vs-temporal-value'
                        elif widget in {'char', 'boolean', 'selection',
                                'multiselection', 'timedelta'}:
                            cls = 'vs-value'
                        else:
                            continue
                        scalar_cells[node] = (
                            '<td><div class="vs-tree-content"><span class="'
                            + cls + '">')
                render_cache = WidgetRenderer.tree_cache(view, columns,
                    (tab['records'][key] for key, _, _ in rows), tab.get('context'),
                    expanded=expanded_rows)
                select_label = _('Select record')
                if not embedded:
                    # Only the path segment changes from one row to the next.
                    record_url = SelectRecord.url(
                        tab=tab['id'], record='__record__')
                    select_url = SelectRecord.url(
                        tab=tab['id'], record='__record__', row='true')
                    open_url = SelectRecord.url(
                        tab=tab['id'], record='__record__', row='true',
                        open='true')
                expanded = set(tab.get('expanded', []))
                with (nullcontext() if partial_tree else tbody()):
                    for key, depth, has_children in rows:
                        record = tab['records'][key]
                        segment = quote(key, safe='')
                        is_expanded = key in expanded
                        renderer = WidgetRenderer(
                            tab, record, view,
                            editable=(
                                editable and not record.get('deleted') and not record.get('descendant')),
                            endpoint=(
                                'x2many'
                                if relation_origin else 'record'),
                            root=root, format_context=format_context,
                            language=language, render_cache=render_cache)
                        focus_new_field = bool(
                            relation_origin
                            and key == tab.get('focus_record'))
                        row_visual = renderer.evaluate(
                            root.attrib.get('visual'))
                        row_visual = (
                            row_visual
                            if row_visual in {
                                'muted', 'success', 'warning', 'danger'}
                            else None)
                        selectable = not relation_search_origin and fixed_rows is None
                        if picker and record.get('deleted'):
                            row_open_url = None
                        elif picker:
                            row_open_url = self.pool.get('cassini.switch.view').url(
                                tab=picker, view='form', item=key)
                        elif not selectable or tab.get('document_tree'):
                            row_open_url = None
                        elif not relation_origin:
                            row_open_url = open_url.replace('__record__', segment)
                        elif record.get('id'):
                            row_open_url = OpenRelationRecord.url(
                                tab=tab['id'], model=tab['model'],
                                record=record['id'],
                                source_record=relation_origin['record'],
                                field=relation_origin['field'])
                        elif (relation_origin.get('type') == 'one2many'
                                and relation_origin.get('editable')
                                and access.get('create', True)):
                            row_open_url = OpenRelationNew.url(
                                tab=tab['id'], record=relation_origin['record'],
                                field=relation_origin['field'], item=key)
                        else:
                            row_open_url = None
                        with tr(
                                hx_swap_oob=(
                                    f'outerHTML:#tree-{tab["id"]} > table > tbody'
                                    f' > tr[data-record="{key}"]'
                                    if replace_rows else None),
                                cls='vs-row%s%s%s%s%s%s%s%s' % (
                                    ' vs-row-selected'
                                    if key in selected_keys else '',
                                    ' vs-row-current'
                                    if key == tab.get('current_record') else '',
                                    ' vs-row-dirty'
                                    if record.get('dirty') else '',
                                    ' vs-visual-' + row_visual
                                    if row_visual else '',
                                    ' vs-x2many-row'
                                    if relation_origin else '',
                                    ' vs-x2many-row-current'
                                    if relation_origin
                                    and key == tab.get('current_record')
                                    else '',
                                    ' vs-x2many-row-deleted'
                                    if record.get('deleted') else '',
                                    ' vs-relation-search-row'
                                    if relation_search_origin else '',
                                    ),
                                data_record=key,
                                data_rec_name=(
                                    renderer.values.get('rec_name') or (
                                        _('New record') if record.get('new')
                                        else key)
                                    ),
                                data_inline_new=(
                                    'true' if editable and relation_origin
                                    and record.get('new') else None),
                                data_x2many_record=(
                                    key if relation_origin else None),
                                data_relation_search_row=(
                                    'true'
                                    if relation_search_origin else None),
                                data_tree_depth=(
                                    depth if reorderable else None),
                                data_row_selection_kind=(
                                    None if not selectable else
                                    'relation' if relation_origin
                                    else 'screen'),
                                data_row_select_url=(
                                    None if not selectable else
                                    X2ManyAction.url(
                                        tab=tab['id'],
                                        record=relation_origin['record'],
                                        field=relation_origin['field'],
                                        action='select')
                                    if relation_origin else
                                    select_url.replace('__record__', segment)),
                                data_row_select_target=(
                                    tree_target if relation_origin else
                                    '#toolbar-heading-state-' + tab['id']),
                                data_row_select_swap=(
                                    'none' if relation_origin else
                                    'outerHTML'),
                                data_row_open_url=row_open_url,
                                data_row_open_target=(
                                    '#workspace' if relation_origin and not picker else
                                    tree_target),
                                **WidgetRenderer.pending_relation_attributes(
                                    record)):
                            if fixed_rows is None:
                                with td(cls='vs-drag-column'):
                                    if expanded_rows:
                                        span('', cls='vs-row-resizer', role='separator',
                                            tabindex='0', aria_orientation='horizontal',
                                            aria_label=_('Resize row'))
                                    if reorderable and not record.get('descendant'):
                                        with span(
                                                cls='vs-tree-drag-handle',
                                                draggable='true',
                                                tabindex='0',
                                                title=_('Reorder'),
                                                aria_label=_('Reorder'),
                                                data_tree_drag_handle='true'):
                                            icon('drag')
                                with td(cls=select_column_class):
                                    if relation_search_origin:
                                        input_(
                                            type=(
                                                'checkbox'
                                                if relation_search_origin[
                                                    'multiple'] else 'radio'),
                                            name='value', value=record['id'],
                                            checked=key in selected_keys or None,
                                            aria_label=_(
                                                'Select %(record)s') % {
                                                'record': (
                                                    renderer.values.get('rec_name')
                                                    or record['id'])})
                                    elif relation_origin:
                                        input_(
                                            type='checkbox', name='selected',
                                            value='true',
                                            checked=(
                                                key in selected_keys)
                                            or None,
                                            aria_label=select_label,
                                            hx_post=X2ManyAction.url(
                                                tab=tab['id'],
                                                record=relation_origin['record'],
                                                field=relation_origin['field'],
                                                action='select'),
                                            hx_vals=(
                                                '{"item":"%s",'
                                                '"mode":"toggle"}' % key),
                                            hx_trigger='change',
                                            hx_target=tree_target,
                                            hx_swap='outerHTML',
                                            hx_include='this')
                                    else:
                                        input_(
                                            type='checkbox', name='selected',
                                            value='true',
                                            checked=key in selected_keys
                                            or None,
                                            aria_label=select_label,
                                            hx_post=record_url.replace(
                                                '__record__', segment),
                                            hx_trigger='change',
                                            hx_target=selection_target,
                                            hx_swap='outerHTML',
                                            hx_include='this')
                            cells = []
                            for node in columns:
                                if (not editable and fixed_rows is None and node.tag == 'field'
                                        and not (node is first_field and view.get('field_childs'))
                                        and renderer.tree_hidden(node)):
                                    cells.append('<td></td>')
                                    continue
                                if node in scalar_cells:
                                    text = renderer.display(node.get('name'),
                                        node.attrib, text_only=True)
                                    cells.extend((scalar_cells[node], escape(text),
                                            '</span></div></td>'))
                                    continue
                                if cells:
                                    raw(''.join(cells))
                                    cells.clear()
                                cell_visual = renderer.evaluate(
                                    node.attrib.get('visual'))
                                cell_visual = (
                                    cell_visual
                                    if cell_visual in {
                                        'muted', 'success',
                                        'warning', 'danger'}
                                    else None)
                                # Avoid building three Dominate objects for
                                # every plain cell. Only the fixed wrappers
                                # are raw. The widget still escapes its value.
                                field = view['fields'].get(node.get('name'), {})
                                help_text = (renderer.values.get(node.get('help_field'))
                                    or field.get('help'))
                                height = node.get('height', '')
                                if (not help_text and not height
                                        and fixed_rows is None and not editable and not expanded_rows
                                        and not view.get('field_childs')
                                        and node.tag == 'field' and not len(node)
                                        and not cell_visual and not node.get('icon')
                                        and node.get('widget') not in {
                                            'callto', 'email', 'sip', 'url'}):
                                    raw('<td><div class="vs-tree-content">')
                                    renderer.display(node.get('name'), node.attrib)
                                    raw('</div></td>')
                                    continue
                                with td(title=help_text,
                                        style='height:%spx' % height if height.isdigit() else None,
                                        cls=(
                                        'vs-visual-' + cell_visual
                                        if cell_visual else None)):
                                    if node.tag == 'field':
                                        name = node.attrib['name']
                                        with div(cls='vs-tree-cell'):
                                            toggle = None
                                            if (node is first_field
                                                    and has_children):
                                                toggle = button(
                                                    type='button',
                                                    cls=(
                                                        'vs-hierarchy-toggle '
                                                        'vs-tree-toggle'),
                                                    aria_label=(
                                                        _(
                                                            'Collapse node')
                                                        if is_expanded else
                                                        _(
                                                            'Expand node')),
                                                    aria_expanded=str(
                                                        is_expanded).lower(),
                                                    hx_post=(
                                                        X2ManyAction.url(
                                                            tab=tab['id'],
                                                            record=(
                                                                relation_origin[
                                                                    'record']),
                                                            field=(
                                                                relation_origin[
                                                                    'field']),
                                                            action='toggle')
                                                        if relation_origin
                                                        else None
                                                        if relation_search_origin
                                                        else ToggleTreeNode.url(
                                                            tab=tab['id'],
                                                            record=key)),
                                                    hx_get=(
                                                        relation_search_origin[
                                                            'url']
                                                        if relation_search_origin
                                                        else None),
                                                    hx_vals=(
                                                        '{"item":"%s"}' % key
                                                        if embedded
                                                        else None),
                                                    hx_target=tree_target,
                                                    hx_swap='outerHTML')
                                                toggle.add(icon(
                                                        'arrow-down'
                                                        if is_expanded else
                                                        'arrow-right'))
                                            if fixed_rows is not None:
                                                div(fixed_rows[key][name], cls='vs-tree-content')
                                                continue
                                            content = renderer.tree_content(
                                                node, column_occurrences[node][1],
                                                editable=editable, expanded=expanded_rows,
                                                autofocus=focus_new_field)
                                            if focus_new_field and content.get(autofocus='autofocus'):
                                                focus_new_field = False
                                            if (node is first_field
                                                    and view.get(
                                                        'field_childs')):
                                                HierarchyWidget.row(
                                                    content, toggle, depth,
                                                    is_expanded,
                                                    extra_class=(
                                                        'vs-tree-hierarchy'))
                                    elif not embedded or (relation_origin and fixed_rows is None):
                                        attributes = dict(node.attrib)
                                        readonly, _required, invisible = (
                                            renderer.states({}, attributes))
                                        if not invisible:
                                            attributes['_state_readonly'] = (
                                                readonly)
                                            self.record_button(
                                                tab, record, attributes,
                                                renderer, origin=relation_origin)
                            if cells:
                                raw(''.join(cells))
                    if lazy_tree and not replace_rows:
                        LoadTreeRecords = self.pool.get(
                            'cassini.load.tree.records')
                        LoadTreeRecords(
                            tab=tab['id'], render=False).render_lazy(
                                hx_trigger='cassini-tree-visible once',
                                colspan=len(columns) + 2)
                if not replace_rows and (not partial_tree or not lazy_tree) and any(
                        node.tag == 'field'
                        and str(node.attrib.get('sum', '0')).lower()
                        in {'1', 'true', 'yes'}
                        for node in columns):
                    with (nullcontext() if partial_tree else tfoot()):
                        self.tree_total_row(
                            tab, view, columns, root=root,
                            out_of_band=partial_tree and not embedded)
            if partial_tree:
                return tree_table
            if not tab.get('record_order'):
                p(
                    tab.get('empty_message') or _('No records'),
                    cls='vs-empty')
            if multiple_buttons and (not embedded or (
                    relation_origin and relation_origin['type'] == 'one2many'
                    and fixed_rows is None)):
                self.tree_multiple_actions(tab, view, multiple_buttons, root,
                    origin=relation_origin)
        return wrapper

    def tree_multiple_actions(self, tab, view, multiple_buttons, root=None, *,
            origin=None):
        target = (origin['target'].lstrip('#') + '-multiple-actions' if origin
            else 'tree-multiple-actions-' + tab['id'])
        selected = [key for key in tab.get('selected', [])
            if key in tab['records']]
        if not selected:
            return div(id=target)
        if root is None:
            root = parse_architecture(view)
        editable = (
            root.get('editable') in {'top', 'bottom', '1'}
            and tab.get('access', {}).get('write', True)
            and not (self.interface and self.interface.is_locked(tab))
            and not decode_value(tab.get('context', {})).get('_datetime'))
        with div(
                id=target, cls='vs-tree-multiple-actions',
                role='toolbar',
                aria_label=_('Selected record actions')) as actions:
            for node in multiple_buttons:
                if origin and node.get('type') == 'instance':
                    continue
                attributes = dict(node.attrib)
                invisible = False
                readonly = False
                for key in selected:
                    selected_record = tab['records'][key]
                    if origin and (not selected_record.get('id')
                            or selected_record.get('dirty')
                            or selected_record.get('deleted')):
                        readonly = True
                    selected_renderer = WidgetRenderer(
                        tab, selected_record, view,
                        editable=editable, root=root)
                    state_readonly, _required, state_invisible = (
                        selected_renderer.states(
                            {}, attributes))
                    readonly = readonly or state_readonly
                    if state_invisible:
                        invisible = True
                        break
                if invisible:
                    continue
                attributes['_state_readonly'] = readonly
                attributes['_class'] = (
                    'vs-button vs-button-primary '
                    'vs-tree-multiple-button')
                self.record_button(
                    tab, tab['records'][selected[0]],
                    attributes, selected_renderer, origin=origin)
        return actions

    def tree_rows(self, tab, view):
        child_field = view.get('field_childs')
        order = tab.get('record_order', [])
        if not child_field:
            return [(key, 0, False) for key in order]
        children = {}
        branches = set()
        child_keys = set()
        positions = {
            key: index for index, key in enumerate(order)}
        for key in order:
            children_ids = decode_value(
                tab['records'][key].get('values', {}).get(child_field)) or []
            if children_ids:
                branches.add(key)
            keys = sorted([
                str(record_id)
                for record_id in children_ids
                if str(record_id) in tab['records']
                ], key=lambda child: positions.get(child, len(order)))
            children[key] = keys
            child_keys.update(keys)
        roots = [key for key in order if key not in child_keys]
        if not roots:
            roots = list(order)
        expanded = set(tab.get('expanded', []))
        rows = []
        visited = set()

        def add(key, depth):
            if key in visited:
                return
            visited.add(key)
            child_records = children.get(key, [])
            # Collapsed descendants need not be loaded to show an arrow.
            rows.append((key, depth, key in branches))
            if key in expanded:
                for child in child_records:
                    add(child, depth + 1)

        for key in roots:
            add(key, 0)
        return rows

    @staticmethod
    def form_columns(node, columns):
        """Return Sao's effective column count, including unlimited rows."""
        try:
            columns = int(columns)
        except (TypeError, ValueError):
            return 4
        if columns > 0:
            return columns
        row_columns = 0
        maximum = 0
        for child in node:
            if child.tag == 'newline':
                maximum = max(maximum, row_columns)
                row_columns = 0
                continue
            try:
                colspan = max(1, int(child.attrib.get(
                            'colspan',
                            4 if child.tag in {
                                'notebook', 'hpaned', 'vpaned'} else 1)))
            except (TypeError, ValueError):
                colspan = 1
            row_columns += colspan
        return max(1, maximum, row_columns)

    @staticmethod
    def form_layout_style(attributes, columns):
        """Translate Tryton's grid/alignment attributes to CSS grid rules."""
        rules = []
        grid_column = attributes.get('_grid_column')
        grid_row = attributes.get('_grid_row')
        try:
            rowspan = max(1, int(attributes.get('rowspan', 1)))
        except (TypeError, ValueError):
            rowspan = 1
        if grid_column:
            rules.append('grid-column:%s' % grid_column)
        else:
            try:
                colspan = max(1, int(attributes.get('colspan', 1)))
                rules.append(
                    'grid-column: span %d' % min(columns, colspan))
            except (TypeError, ValueError):
                pass
        if grid_row:
            try:
                row = int(str(grid_row).split('/', 1)[0])
                rules.append(
                    'grid-row:%d / %d' % (row, row + rowspan))
            except (TypeError, ValueError):
                rules.append('grid-row:%s' % grid_row)
        elif rowspan > 1:
            rules.append('grid-row: span %d' % rowspan)
        if str(attributes.get('width', '')).isdigit():
            rules.append('min-width: %spx' % attributes['width'])
        if str(attributes.get('height', '')).isdigit():
            rules.append('min-height: %spx' % attributes['height'])
        xexpand = str(attributes.get('xexpand', '1')).lower() not in {
            '0', 'false', 'no'}
        xfill = str(attributes.get('xfill', attributes.get('fill', '1'))).lower() not in {
            '0', 'false', 'no'}
        if xexpand and xfill:
            rules.append('width:100%')
        if attributes.get('yfill') == '1':
            rules.append('height:100%')
        if attributes.get('yexpand') == '1':
            rules.append('align-self:stretch')
        if 'xalign' in attributes:
            try:
                xalign = float(attributes.get('xalign', 0))
            except (TypeError, ValueError):
                xalign = 0
            alignment = (
                'end' if xalign >= .75
                else 'center' if xalign >= .25
                else 'start')
            rules.extend([
                    'justify-self:%s' % alignment,
                    'text-align:%s' % alignment,
                    ])
        if 'yalign' in attributes:
            try:
                yalign = float(attributes.get('yalign', .5))
            except (TypeError, ValueError):
                yalign = .5
            rules.append(
                'align-self: %s' % (
                    'end' if yalign >= .75
                    else 'center' if yalign >= .25
                    else 'start'))
        return ';'.join(rules) or None

    @staticmethod
    def is_button_group(node):
        # Hidden dependencies do not take space in a row of actions.
        actions = [item for item in node
            if item.tag != 'field' or item.get('invisible') != '1']
        return (bool(actions)
            and all(item.tag == 'button' and item.get('colspan', '1') == '1'
                for item in actions)
            and len(actions) <= ViewRenderer.form_columns(node, node.get('col', 4)))

    @staticmethod
    def form_grid_style(node, columns):
        """Build the flexible/min-content column tracks used by Sao forms."""
        columns = ViewRenderer.form_columns(node, columns)
        if node.get('homogeneous') == '1':
            return 'grid-template-columns:repeat(%d,minmax(0,1fr))' % columns
        expanded = set()
        action_columns = set()
        button_columns = set()
        expanded_spans = []
        column = 0
        for child in node:
            if child.tag == 'newline':
                column = 0
                continue
            attributes = child.attrib
            try:
                colspan = max(1, int(attributes.get(
                            'colspan',
                            4 if child.tag in {
                                'notebook', 'hpaned', 'vpaned'} else 1)))
            except (TypeError, ValueError):
                colspan = 1
            colspan = min(columns, colspan)
            if column + colspan > columns:
                column = 0
            default_expand = '0' if child.tag == 'label' else '1'
            xexpand = str(attributes.get(
                    'xexpand', default_expand)).lower() not in {
                        '0', 'false', 'no'}
            span_columns = list(range(column, column + colspan))
            if xexpand:
                if colspan == 1:
                    if child.tag == 'group' and ViewRenderer.is_button_group(child):
                        action_columns.add(column)
                    else:
                        expanded.add(column)
                        if child.tag == 'button':
                            button_columns.add(column)
                else:
                    expanded_spans.append(span_columns)
            column += colspan
        for span_columns in expanded_spans:
            if not expanded.intersection(span_columns):
                expanded.add(span_columns[(len(span_columns) - 1) // 2])
        # In a mixed row leave room for the action labels while allowing
        # the neighbouring fields to absorb the remaining space.
        if not expanded:
            expanded = action_columns
        tracks = [
            '1fr' if column in button_columns else
            'minmax(0, 1fr)' if column in expanded else
            'fit-content(45%)' if column in action_columns else 'min-content'
            for column in range(columns)
            ]
        return 'grid-template-columns:%s' % ' '.join(tracks)

    def form(self, tab, view, root=None):
        if root is None:
            root = parse_architecture(view)
        key = tab.get('current_record')
        if not key or key not in tab.get('records', {}):
            return p(_('No record selected'), cls='vs-empty')
        record = tab['records'][key]
        access = self.interface.window_access(tab)
        editable = (
            access.get('create', True) if record.get('new')
            else access.get('write', True))
        editable = editable and not decode_value(
            tab.get('context', {})).get('_datetime')
        renderer = WidgetRenderer(tab, record, view, editable=editable, root=root)
        # Load the metadata for window links together. Counts still use
        # the current record and are evaluated only for rendered links.
        link_ids = {int(node.get('id')) for node in root.iter('link')
            if (node.get('id') or '').isdigit()}
        renderer.link_actions = {}
        if len(link_ids) > 1:
            Action = self.pool.get('ir.action')
            windows = Action.search([
                    ('id', 'in', list(link_ids)),
                    ('type', '=', 'ir.action.act_window'),
                    ])
            if windows:
                renderer.link_actions = {
                    action['id']: action for action in Action.get_action_values(
                        'ir.action.act_window', [w.id for w in windows])}
        cursor = root.attrib.get('cursor')
        # Native autofocus runs before the client can check the viewport.
        # Leave focus on existing records to focusInitialForm.
        focus_nodes = (list(root.iter('field'))
            if record.get('new') or tab.get('relation_modal') else [])
        if cursor:
            focus_nodes.sort(
                key=lambda node: node.attrib.get('name') != cursor)
        for node in focus_nodes:
            definition = view.get(
                'fields', {}).get(node.attrib.get('name'), {})
            readonly, _required, invisible = renderer.states(
                definition, dict(node.attrib))
            if not readonly and not invisible and editable:
                node.attrib['autofocus'] = '1'
                break
        form_style = self.form_grid_style(root, root.attrib.get('col', 4))
        with div(
                cls='vs-form',
                data_record_key=key,
                data_new_record='true' if record.get('new') else None,
                data_form_cursor=cursor,
                style=form_style) as tag:
            if root.attrib.get('scan_code'):
                ScanCode = self.pool.get('cassini.scan.code')
                scan_states = {
                    'states': root.attrib.get('scan_code_states')}
                scan_readonly, _required, scan_invisible = renderer.states(
                    {}, scan_states)
                with form(
                        cls='vs-scan-code%s' % (
                            ' vs-hidden' if scan_invisible else ''),
                        hx_post=ScanCode.url(tab=tab['id'], record=record['key']),
                        hx_target='#screen-' + tab['id'], hx_swap='outerHTML',
                        style='grid-column:1/-1;grid-row:1'):
                    input_(
                        type='text', name='code', disabled=scan_readonly or not editable or None,
                        autofocus=root.get('scan_code') == 'loop' or None,
                        placeholder=_('Scan or enter a code'),
                        aria_label=_('Code'), cls='vs-input',
                        autocomplete='off')
                    with button(
                            type='submit',
                            cls='vs-icon-button vs-button-primary',
                            disabled=scan_readonly or not editable or None,
                            title=_('Scan'), aria_label=_('Scan')):
                        icon('barcode-scanner')
            self.form_children(
                tag, root, renderer, tab, record,
                columns=root.attrib.get('col', 4),
                row_start=2 if root.attrib.get('scan_code') else 1)
        return tag

    def notebook_page(self, tab, record_key, notebook, page_index):
        if not tab or tab.get('kind') not in {'window', 'wizard'}:
            raise ValueError(_('Unknown notebook page'))
        view = decode_value(tab.get('view', {}))
        if tab['kind'] == 'wizard':
            render_tab = {
                'id': tab['id'],
                'model': view.get('model'),
                'kind': 'wizard',
                'pages': tab.get('pages', {}),
                'screen_width': self.interface.data.get('screen_width'),
                }
            record = {
                'key': 'wizard',
                'id': None,
                'values': decode_value(tab.get('values', {})),
                'new': True,
                'x2many': tab.setdefault('x2many', {}),
                }
            renderer = WidgetRenderer(
                render_tab, record, view, editable=True, endpoint='wizard',
                root=parse_architecture(view))
        else:
            render_tab = tab
            record = next((
                        record
                        for key, record in tab.get('records', {}).items()
                        if str(key) == str(record_key)), None)
            if record is None:
                raise ValueError(_('Unknown notebook page'))
            access = self.interface.window_access(tab)
            editable = (
                access.get('create', True) if record.get('new')
                else access.get('write', True))
            editable = editable and not decode_value(
                tab.get('context', {})).get('_datetime')
            renderer = WidgetRenderer(
                render_tab, record, view, editable=editable,
                root=parse_architecture(view))

        return self.render_notebook_page(renderer, notebook, page_index)

    def render_notebook_page(self, renderer, notebook, page_index):
        render_tab, record = renderer.tab, renderer.record
        path = notebook.removeprefix('n-').split('-')
        if (
                not notebook.startswith('n-')
                or not path
                or any(not item.isdigit() for item in path)):
            raise ValueError(_('Unknown notebook page'))
        node = renderer.root
        inherited_readonly = (
            renderer.endpoint == 'x2many' and not renderer.editable)
        try:
            for item in path:
                index = int(item)
                if node.tag == 'notebook':
                    children = [
                        child for child in node
                        if child.tag == 'page'
                        and child.get('name') not in render_tab.get(
                            'exclude_fields', ())
                        and not renderer.states(
                            {}, dict(child.attrib))[2]
                        ]
                    node = children[index]
                else:
                    node = node[index]
                readonly, _required, _invisible = renderer.states(
                    {}, dict(node.attrib))
                inherited_readonly = inherited_readonly or readonly
        except (IndexError, TypeError):
            raise ValueError(_('Unknown notebook page')) from None
        if node.tag != 'notebook':
            raise ValueError(_('Unknown notebook page'))
        pages = [
            page for page in node
            if page.tag == 'page'
            and page.get('name') not in render_tab.get('exclude_fields', ())
            and not renderer.states({}, dict(page.attrib))[2]
            ]
        if page_index < 0 or page_index >= len(pages):
            raise ValueError(_('Unknown notebook page'))
        page = pages[page_index]
        with div(
                cls='vs-notebook-page-widget',
                style='display:contents') as widget:
            self.form_children(
                widget, page, renderer, render_tab, record,
                tuple(map(int, path)) + (page_index,),
                inherited_readonly, page.attrib.get('col', 4))
        return widget

    @staticmethod
    def form_grid(node, view, columns, row_start=1):
        """Share positions and shortcuts across full and partial renders."""
        mnemonics = {}
        for item in node:
            if item.tag != 'label' or not item.attrib.get('name'):
                continue
            definition = view.get(
                'fields', {}).get(item.attrib['name'], {})
            text = (
                item.attrib.get('string')
                or definition.get('string')
                or item.attrib['name'])
            mnemonics[item.attrib['name']] = form_accesskey(text)
        grid_column = 1
        grid_row = row_start
        occupied = {}
        for index, child in enumerate(node):
            attributes = dict(child.attrib)
            if child.tag == 'label':
                attributes.setdefault('xexpand', '0')
                attributes.setdefault('xalign', '1.0')
                attributes.setdefault('yalign', '0.5')
            if child.tag in {'notebook', 'hpaned', 'vpaned'}:
                attributes.setdefault('colspan', '4')
            if child.tag == 'newline':
                grid_column = 1
                grid_row += 1
                continue
            try:
                colspan = max(1, int(attributes.get('colspan', 1)))
            except (TypeError, ValueError):
                colspan = 1
            colspan = min(columns, colspan)
            # A row-spanning group reserves its columns on subsequent rows.
            while True:
                if grid_column + colspan > columns + 1:
                    grid_column = 1
                    grid_row += 1
                    if occupied:
                        available = min(max(occupied.get(c, 0)
                                for c in range(start, start + colspan))
                            for start in range(1, columns - colspan + 2))
                        grid_row = max(grid_row, available)
                blocked = [c for c in range(grid_column, grid_column + colspan)
                    if occupied.get(c, 0) > grid_row]
                if not blocked:
                    break
                grid_column = blocked[-1] + 1
            rowspan = attributes.get('rowspan', '1')
            if rowspan.isdigit() and int(rowspan) > 1:
                for c in range(grid_column, grid_column + colspan):
                    occupied[c] = grid_row + int(rowspan)
            attributes['_grid_column'] = '%d / %d' % (
                grid_column, grid_column + colspan)
            # A document and its hidden filename share a preview group.
            # Span even unused grid tracks so their gaps take no space.
            if (node.tag == 'group' and attributes.get('widget') == 'document'
                    and attributes.get('xexpand', '1') != '0'
                    and 'colspan' not in attributes
                    and all(item is child or item.get('invisible') == '1'
                        for item in node)):
                attributes['_grid_column'] = '1 / -1'
            attributes['_grid_row'] = '%d / %d' % (
                grid_row, grid_row + 1)
            grid_column += colspan
            if child.tag in {'field', 'label'}:
                attributes['_accesskey'] = mnemonics.get(
                    attributes.get('name'))
            yield index, child, attributes

    def form_children(
            self, parent, node, renderer, tab, record, path=(),
            inherited_readonly=False, columns=4, row_start=1,
            wrap_pairs=False):
        columns = self.form_columns(node, columns)
        group_parent = parent
        for index, child, attributes in self.form_grid(
                node, renderer.view, columns, row_start):
            child_path = path + (index,)
            if (
                    attributes.get('name') in tab.get('exclude_fields', ())
                    and child.tag in {
                        'field', 'label', 'separator', 'page', 'group'}):
                continue
            layout_style = self.form_layout_style(attributes, columns)
            state_readonly = inherited_readonly
            required = False
            if child.tag != 'field':
                definition = renderer.view.get(
                    'fields', {}).get(attributes.get('name'), {})
                readonly, required, invisible = renderer.states(
                    definition, attributes)
                if invisible and not (
                        child.tag == 'label'
                        and index + 1 < len(node)
                        and node[index + 1].tag == 'field'
                        and node[index + 1].attrib.get('name')
                        == attributes.get('name')):
                    continue
                state_readonly = state_readonly or readonly
            if wrap_pairs and child.tag == 'label':
                pair_class = 'vs-container vs-inline-pair'
                if node[index + 1].get('xexpand', '1') == '0':
                    pair_class += ' vs-inline-fixed'
                parent = div(cls=pair_class)
                group_parent.add(parent)
            if child.tag == 'field':
                if inherited_readonly:
                    attributes['readonly'] = '1'
                attributes['_columns'] = columns
                attributes['_layout_style'] = layout_style
                parent.add(renderer.render(attributes['name'], attributes))
            elif child.tag == 'label':
                name = attributes.get('name')
                parent.add(label(
                    attributes.get('string')
                    or definition.get('string')
                    or name or '',
                    html_for=(
                        dom_id(
                            'field', renderer.tab['id'],
                            renderer.record['key'], name) + '-input'
                        if name else None),
                    cls='vs-standalone-label%s' % (
                        ' vs-label-required' if required and renderer.editable
                        and not state_readonly else ''),
                    data_accesskey=attributes['_accesskey'],
                    title=attributes.get('help'),
                    style=layout_style))
            elif child.tag == 'button':
                attributes['_state_readonly'] = state_readonly
                attributes['_layout_style'] = layout_style
                parent.add(self.record_button(
                        tab, record, attributes, renderer,
                        origin=tab.get('relation_origin')
                        if renderer.endpoint == 'x2many' else None))
            elif child.tag == 'action' and tab.get('kind') == 'board':
                panel = tab['panels'].get(attributes['name'])
                if panel:
                    parent.add(self.board_panel(tab, attributes['name'], panel, layout_style))
            elif child.tag == 'link':
                if record.get('id') or (tab.get('kind') == 'board'
                        and attributes.get('id', '').isdigit()):
                    control = self.form_link(
                        tab, record, renderer, attributes, layout_style)
                    if control is not None:
                        parent.add(control)
            elif child.tag == 'image':
                name = attributes.get('name')
                value = renderer.values.get(name, name)
                image_class = (
                    'vs-form-image vs-image-'
                    + attributes.get('border', 'square'))
                if attributes.get('type') == 'url' and value:
                    parent.add(img(
                            src=image_url(value, attributes, attributes.get('size', 48)),
                            width=attributes.get('size', 48),
                            height=attributes.get('size', 48),
                            alt=attributes.get('string', ''),
                            cls=image_class,
                            title=attributes.get('help'),
                            style=layout_style))
                elif attributes.get('type') == 'color':
                    color = css_color(value)
                    parent.add(div(
                            cls=image_class + ' vs-form-color',
                            style='%s;%s' % (
                                layout_style or '',
                                'background-color: %s' % color
                                if color else ''),
                            title=attributes.get('help'),
                            aria_label=attributes.get('string', '')))
                elif value:
                    with span(
                            cls=image_class,
                            title=(
                                attributes.get('help')
                                or attributes.get('string', '')),
                            style=layout_style) as image:
                        icon(str(value).removeprefix('tryton-'))
                    parent.add(image)
            elif child.tag == 'group':
                group_columns = attributes.get('col', 4)
                if 'expandable' in attributes:
                    expanded = attributes['expandable'] == '1'
                    with details(
                            cls='vs-group vs-expandable',
                            style=layout_style, open=expanded or None) as group:
                        summary(
                            attributes.get('string')
                            or definition.get('string')
                            or _('Details'),
                            cls='vs-expandable-summary')
                        with div(
                                cls='vs-group-body',
                                style=self.form_grid_style(
                                    child, group_columns)) as body:
                            self.form_children(
                                body, child, renderer, tab, record,
                                child_path, state_readonly, group_columns)
                else:
                    group_style = ';'.join(filter(None, (
                                layout_style,
                                self.form_grid_style(
                                    child, group_columns))))
                    group_class = 'vs-group'
                    wrap_fields = (
                        group_columns == '-1' and len(child) >= 4
                        and len(child) % 2 == 0
                        and all(item.get('colspan', '1') == '1'
                            and item.get('rowspan', '1') == '1'
                            for item in child)
                        and all(title.tag == 'label' and field.tag == 'field'
                            and title.get('name') == field.get('name')
                            for title, field in zip(child[::2], child[1::2])))
                    if wrap_fields:
                        group_class += ' vs-inline-fields'
                    elif self.is_button_group(child):
                        group_class += ' vs-button-group'
                    elif (group_columns == '-1' and len(child)
                            and all(item.tag == 'link' for item in child)):
                        group_class += ' vs-link-group'
                    elif (group_columns == '2' and len(child) == 2
                            and child[0].tag == 'field'
                            and child[1].tag == 'group'
                            and not child[1].get('string')
                            and all(item.tag in {'field', 'label', 'newline'}
                                for item in child[1])
                            and all(item.get('colspan', '1') == '1'
                                and item.get('xexpand', '1') == '1'
                                for item in child)):
                        group_class += ' vs-field-pair'
                    with fieldset(
                            cls=group_class, style=group_style) as group:
                        if attributes.get('string'):
                            legend(attributes['string'])
                        self.form_children(
                            group, child, renderer, tab, record, child_path,
                            state_readonly, group_columns, wrap_pairs=wrap_fields)
                parent.add(group)
            elif child.tag == 'notebook':
                notebook_id = 'n-' + '-'.join(map(str, child_path))
                origin = (tab.get('relation_origin')
                    if renderer.endpoint == 'x2many' else None)
                if origin:
                    # The child architecture has its own paths starting at zero.
                    notebook_id = 'r-%s-%s' % (origin['field'], notebook_id)
                pages = [
                    page for page in child
                    if page.tag == 'page'
                    and page.get('name') not in tab.get('exclude_fields', ())
                    and not renderer.states({}, dict(page.attrib))[2]
                    ]
                active = int(tab.get('pages', {}).get(notebook_id, 0))
                active = min(active, max(0, len(pages) - 1))
                notebook_kind = tab.get('kind')
                stateful_notebook = notebook_kind in {
                    'window', 'wizard', 'preferences', 'board'}
                SwitchPage = self.pool.get('cassini.switch.page')
                SwitchPreferencePage = self.pool.get(
                    'cassini.switch.preference.page')
                NotebookPage = self.pool.get('cassini.notebook.page')
                with section(
                        cls='vs-notebook',
                        style=layout_style) as notebook:
                    if stateful_notebook:
                        with nav(
                                cls=(
                                    'vs-notebook-tabs vs-local-tabs '
                                    'vs-tab-strip'),
                                aria_label=attributes.get(
                                    'string',
                                    _('Notebook pages'))):
                            with ul(cls='vs-tab-list', role='tablist'):
                                for page_index, page in enumerate(pages):
                                    selected = page_index == active
                                    page_id = dom_id(
                                        'notebook-page', tab['id'],
                                        notebook_id, page_index)
                                    tab_id = dom_id(
                                        'notebook-tab', tab['id'],
                                        notebook_id, page_index)
                                    with li(
                                            role='presentation',
                                            cls='vs-local-tab%s' % (
                                                ' vs-local-tab-active'
                                                if selected else '')):
                                        with button(
                                                type='button',
                                                id=tab_id,
                                                role='tab',
                                                aria_controls=page_id,
                                                aria_selected=str(
                                                    selected).lower(),
                                                cls='vs-local-tab-title',
                                                hx_post=(
                                                    SwitchPreferencePage.url(
                                                        notebook=notebook_id,
                                                        page=page_index)
                                                    if notebook_kind
                                                    == 'preferences'
                                                    else None),
                                                hx_target=(
                                                    'this'
                                                    if notebook_kind
                                                    == 'preferences'
                                                    else None),
                                                hx_swap=(
                                                    'none'
                                                    if notebook_kind
                                                    == 'preferences'
                                                    else None),
                                                data_notebook=notebook_id,
                                                data_notebook_page=str(
                                                    page_index),
                                                data_notebook_switch_url=(
                                                    SwitchPage.url(
                                                        tab=tab['id'],
                                                        notebook=notebook_id,
                                                        page=page_index)
                                                    if notebook_kind in {
                                                        'window', 'wizard', 'board'}
                                                    else None),
                                                data_preference_notebook_tab=(
                                                    notebook_id
                                                    if notebook_kind
                                                    == 'preferences'
                                                    else None),
                                                data_preference_notebook_page=(
                                                    str(page_index)
                                                    if notebook_kind
                                                    == 'preferences'
                                                    else None)):
                                            if page.attrib.get('icon'):
                                                icon(page.attrib[
                                                        'icon'].removeprefix(
                                                            'tryton-'))
                                            angle = page.get('angle', '0')
                                            span(
                                                page.attrib.get('string')
                                                or page.attrib.get('name')
                                                or _('Page %(page)d') % {
                                                    'page': page_index + 1},
                                                style=('writing-mode:vertical-rl;'
                                                    'transform:rotate(180deg)'
                                                    if angle == '90' else
                                                    'writing-mode:vertical-rl'
                                                    if angle in {'270', '-90'} else None))
                    if pages and notebook_kind in {'window', 'wizard'}:
                        for page_index, page in enumerate(pages):
                            selected = page_index == active
                            page_id = dom_id(
                                'notebook-page', tab['id'],
                                notebook_id, page_index)
                            tab_id = dom_id(
                                'notebook-tab', tab['id'],
                                notebook_id, page_index)
                            with section(
                                    id=page_id,
                                    role='tabpanel',
                                    aria_labelledby=tab_id,
                                    cls='vs-page',
                                    hidden=None if selected else True,
                                    data_notebook=notebook_id,
                                    data_notebook_page=str(page_index),
                                    style=self.form_grid_style(
                                        page, page.attrib.get(
                                            'col', 4))) as page_container:
                                if selected:
                                    self.form_children(
                                        page_container, page, renderer,
                                        tab, record,
                                        child_path + (page_index,),
                                        state_readonly,
                                        page.attrib.get('col', 4))
                                else:
                                    page_container.add(NotebookPage(
                                            tab=tab['id'],
                                            record=(origin['record'] if origin
                                                else record['key']),
                                            item=(record['key']
                                                if origin else None),
                                            notebook=notebook_id,
                                            page=page_index,
                                            render=False).render_lazy(
                                                hx_trigger='intersect'))
                    elif pages and notebook_kind in {'preferences', 'board'}:
                        for page_index, page in enumerate(pages):
                            selected = page_index == active
                            page_id = dom_id(
                                'notebook-page', tab['id'],
                                notebook_id, page_index)
                            tab_id = dom_id(
                                'notebook-tab', tab['id'],
                                notebook_id, page_index)
                            with section(
                                    id=page_id,
                                    role='tabpanel',
                                    aria_labelledby=tab_id,
                                    cls='vs-page',
                                    hidden=None if selected else True,
                                    data_notebook=notebook_id,
                                    data_notebook_page=str(page_index),
                                    data_preference_notebook_tab=(
                                        notebook_id if notebook_kind == 'preferences' else None),
                                    data_preference_notebook_page=(
                                        str(page_index) if notebook_kind == 'preferences' else None),
                                    style=self.form_grid_style(
                                        page, page.attrib.get(
                                            'col', 4))) as page_container:
                                self.form_children(
                                    page_container, page, renderer,
                                    tab, record,
                                    child_path + (page_index,),
                                    state_readonly,
                                    page.attrib.get('col', 4))
                    else:
                        for page_index, page in enumerate(pages):
                            with section(
                                    cls='vs-page',
                                    aria_label=page.attrib.get('string'),
                                    style=self.form_grid_style(
                                        page, page.attrib.get(
                                            'col', 4))
                                    ) as page_container:
                                if page.attrib.get('string'):
                                    h3(page.attrib['string'])
                                self.form_children(
                                    page_container, page, renderer,
                                    tab, record,
                                    child_path + (page_index,),
                                    state_readonly,
                                    page.attrib.get('col', 4))
                parent.add(notebook)
            elif child.tag == 'page':
                page_style = ';'.join(filter(None, (
                            layout_style,
                            self.form_grid_style(
                                child, attributes.get('col', 4)))))
                with section(
                        cls='vs-page', style=page_style) as container:
                    if attributes.get('string'):
                        h3(attributes['string'])
                    self.form_children(
                        container, child, renderer, tab, record,
                        child_path, state_readonly,
                        attributes.get('col', 4))
                parent.add(container)
            elif child.tag in {'hpaned', 'vpaned'}:
                with div(
                        cls='vs-paned vs-' + child.tag,
                        style=layout_style,
                        data_pane=dom_id(tab['id'], tab['model'], attributes['id']),
                        data_position=attributes.get('position')) as paned:
                    self.form_children(
                        paned, child, renderer, tab, record, child_path,
                        state_readonly, columns)
                parent.add(paned)
            elif child.tag == 'child' and node.tag in {'hpaned', 'vpaned'}:
                if index == 1 and len(node) == 2:
                    parent.add(span(
                        cls='vs-pane-handle', role='separator', tabindex='0',
                        aria_label=_('Resize'), aria_valuemin=10, aria_valuemax=90,
                        aria_orientation=(
                            'vertical' if node.tag == 'hpaned' else 'horizontal')))
                child_columns = attributes.get('col', 4)
                with div(cls='vs-container vs-child',
                        style=self.form_grid_style(child, child_columns)) as pane:
                    self.form_children(
                        pane, child, renderer, tab, record, child_path,
                        state_readonly, child_columns)
                parent.add(pane)
            elif child.tag == 'separator':
                with div(
                        cls='vs-separator-block',
                        style=layout_style,
                        title=attributes.get('help')) as separator:
                    if attributes.get('string'):
                        div(
                            attributes['string'],
                            cls='vs-separator-label')
                    hr(cls='vs-separator')
                parent.add(separator)
            else:
                container_style = ';'.join(filter(None, (
                            layout_style,
                            self.form_grid_style(child, columns))))
                with div(
                        cls='vs-container vs-' + child.tag,
                        style=container_style) as container:
                    self.form_children(
                        container, child, renderer, tab, record, child_path,
                        state_readonly, columns)
                parent.add(container)

    def form_link(
            self, tab, record, renderer, attributes, layout_style):
        OpenAction = self.pool.get('cassini.open.action')
        action_id = attributes.get('id')
        title = attributes.get('string') or _('Open')
        counts = []
        domain_titles = []
        try:
            action = getattr(renderer, 'link_actions', {}).get(int(action_id))
            if action is None:
                action = self.pool.get('ir.action')(
                    int(action_id)).get_action_value()
        except (TypeError, ValueError):
            action = None
        if action:
            title = action.get('name') or title
            context = dict(Transaction().context)
            context.update(renderer.state_context)
            context.update({
                    'active_model': tab['model'] if record['id'] else None,
                    'active_id': record['id'],
                    'active_ids': [record['id']] if record['id'] else [],
                    })
            action_context = evaluate(
                action.get('pyson_context'), context, {}) or {}
            context.update(action_context)
            context['context'] = context
            domain = combine_domains(
                evaluate(action.get('pyson_domain'), context, []) or [],
                evaluate(
                    action.get('pyson_search_value'),
                    context, []) or [])
            try:
                Model = self.pool.get(action.get('res_model'))
            except (KeyError, TypeError):
                Model = None
            for name, tab_domain, count in action.get('domains', []):
                if not count:
                    continue
                domain_titles.append(name)
                if Model:
                    counts.append(Model.search_count(combine_domains(
                                domain,
                                evaluate(tab_domain, context, []) or []),
                            limit=100))
                else:
                    counts.append(0)
            if not domain_titles:
                counts = [
                    Model.search_count(domain, limit=100) if Model else 0]
        if (
                attributes.get('empty') == 'hide'
                and counts and not any(counts)):
            return None
        with button(
                type='button',
                cls='vs-link-button',
                title=attributes.get('help') or title,
                style=layout_style,
                hx_post=(OpenAction.url(action=action_id, model=tab['model'],
                        record=record['id'], origin=True)
                    if record['id'] else OpenAction.url(action=action_id)),
                hx_target='#workspace',
                hx_swap='outerHTML') as control:
            if attributes.get('icon'):
                icon(attributes['icon'].removeprefix('tryton-'))
            with span(cls='vs-link-label'):
                if domain_titles:
                    span(title, cls='vs-link-title')
                    for name, count in zip(domain_titles, counts):
                        with span(cls='vs-link-domain'):
                            span(name)
                            span(
                                '99+' if count > 99 else str(count),
                                cls='vs-link-count')
                else:
                    with span(cls='vs-link-domain vs-link-title'):
                        span(title)
                        if counts:
                            span(
                                '99+' if counts[0] > 99
                                else str(counts[0]),
                                cls='vs-link-count')
        return control

    def record_button(self, tab, record, attributes, renderer=None, *, origin=None):
        name = attributes.get('name', '')
        kind = attributes.get('type', 'class')
        if origin:
            url = self.pool.get('cassini.x2many.action').url(
                tab=tab['id'], record=origin['record'], field=origin['field'],
                action='button', item=record['key'], button=name)
            # Class buttons act on a saved row without editing the relation.
            enabled = origin['editable'] or (
                kind == 'class' and origin.get('class_buttons'))
            disabled = (not enabled or record.get('deleted')
                or (kind != 'instance' and (record.get('dirty') or not record.get('id')))
                or decode_value(tab.get('context', {})).get('_datetime'))
        else:
            url = self.pool.get('cassini.run.button').url(
                tab=tab['id'], button=name, kind=kind, record=record['key'])
            # Relation drafts are applied to the parent without creating a row.
            disabled = (tab.get('relation_draft') and record.get('new')
                and kind != 'instance')
        icon_name = attributes.get('icon')
        if renderer:
            state_values = renderer.evaluate(
                attributes.get('states'), {}) or {}
            if isinstance(state_values, dict):
                icon_name = state_values.get('icon', icon_name)
        classes = attributes.get('_class', 'vs-button')
        if 'vs-record-button' not in classes.split():
            classes += ' vs-record-button'
        with button(
                type='button',
                cls=classes,
                title=attributes.get('help'),
                style=attributes.get('_layout_style'),
                disabled=disabled or (self.interface and self.interface.is_locked(tab))
                or attributes.get('_state_readonly') or None,
                hx_confirm=attributes.get('confirm'),
                hx_post=url,
                hx_target=origin['target'] if origin else '#workspace',
                hx_swap='outerHTML') as control:
            if icon_name:
                icon(icon_name.removeprefix('tryton-'))
            span(
                attributes.get('string')
                or attributes.get('name', _('Action')))
            if attributes.get('rule') == '1' and record.get('id'):
                clicks = self.pool.get('ir.model.button.click').get_click(
                    tab['model'], name, record['id'])
                if clicks:
                    span(str(len(clicks)), cls='vs-badge', title=', '.join(clicks.values()))
        return control

    def list_form(self, tab, view, root=None):
        if root is None:
            root = parse_architecture(view)
        historical = decode_value(tab.get('context', {})).get('_datetime')
        columns = root.attrib.get('col', 4)
        style = self.form_grid_style(root, columns)
        with div(cls='vs-list-form') as tag:
            for key in tab.get('record_order', []):
                record = tab['records'][key]
                access = self.interface.window_access(tab)
                editable = (
                    access.get('create', True) if record.get('new')
                    else access.get('write', True))
                renderer = WidgetRenderer(
                    tab, record, view, editable=editable and not historical,
                    root=root)
                with article(
                        id=dom_id('card', tab['id'], key),
                        cls='vs-card',
                        style=style,
                        **WidgetRenderer.pending_relation_attributes(
                            record)) as card:
                    self.form_children(
                        card, root, renderer, tab, record, columns=columns)
                tag.add(card)
            if not tab.get('record_order'):
                p(_('No records'), cls='vs-empty')
        return tag

    def graph(self, tab, view, root, *, board=None, panel=None):
        x = root.find('x/field')
        series = root.findall('y/field')
        if x is None or not series or not tab.get('record_order'):
            return p(_('No record selected'), cls='vs-empty')
        labels = {}
        totals = [{} for node in series]
        for key in tab['record_order']:
            renderer = WidgetRenderer(tab, tab['records'][key], view,
                editable=False, root=root)
            label = renderer.display(x.get('name'), x.attrib, text_only=True)
            labels.setdefault(label, []).append(key)
            for node, amounts in zip(series, totals):
                if node.get('domain') and not renderer.evaluate(node.get('domain')):
                    continue
                name = node.get('name')
                value = 1 if name == '#' else renderer.values.get(name)
                if isinstance(value, timedelta):
                    value = value.total_seconds()
                if isinstance(value, (int, float, Decimal)) or value is None:
                    amounts[label] = amounts.get(label, 0) + (value or 0)
        kind = root.get('type', 'vbar')
        layout = {'showlegend': root.get('legend') != '0'}
        if background := css_color(root.get('background')):
            layout.update(plot_bgcolor=background, paper_bgcolor=background)
        # Use Sao's colour scheme for series, or for slices in a pie.
        base = root.get('color', '#267f82')
        base = {
            'red': '#cf1d1d', 'green': '#3fb41b', 'blue': '#224565',
            'grey': '#444444', 'black': '#000000', 'darkcyan': '#305755',
            }.get(base, base)
        palette = []
        if re.fullmatch(r'#[0-9a-fA-F]{6}', base):
            count = len(labels) if kind == 'pie' else len(series)
            hue, saturation, brightness = colorsys.rgb_to_hsv(
                *(channel / 255 for channel in bytes.fromhex(base[1:])))
            step = min(brightness, 1 - brightness) / count
            for index in range(count):
                rgb = colorsys.hsv_to_rgb((hue + index * 0.618033988749895) % 1,
                    saturation, brightness + index * step)
                palette.append('#%02x%02x%02x' % tuple(round(c * 255) for c in rgb))
        traces = []
        for node, amounts in zip(series, totals):
            name = node.get('name')
            definition = view['fields'].get(name, {})
            title = node.get('string') or definition.get('string') or name
            values = [float(amounts[label]) if label in amounts else None
                for label in labels]
            trace = {'name': title, 'legendgroup': node.get('key', name)}
            color = css_color(node.get('color')) or (
                palette[len(traces)] if palette else css_color(base))
            if 'timedelta' in node.attrib or definition.get('type') == 'timedelta':
                converter = node.get('timedelta') or definition.get('converter')
                context = decode_value(tab.get('search_context', {}))
                trace.update(text=[format_timedelta(value, {'converter': converter}, context)
                        for value in values], hoverinfo='name+text')
            if color and kind != 'pie':
                trace['marker'] = {'color': color}
            if kind == 'pie':
                trace.update(type='pie', labels=list(labels), values=values)
                if palette:
                    trace['marker'] = {'colors': palette}
            elif kind == 'hbar':
                trace.update(type='bar', x=values, y=list(labels), orientation='h')
            else:
                trace.update(type='bar', x=list(labels), y=values)
                if kind == 'line':
                    shape = {'constant-left': 'hv', 'constant-right': 'vh',
                        'constant-center': 'hvh'}.get(node.get('interpolation'), 'linear')
                    trace.update(type='scatter', mode='lines+markers',
                        line={'shape': shape})
                    if node.get('empty') == '0':
                        trace.update(y=[v or None for v in values], connectgaps=True)
                    if node.get('fill') == '1':
                        trace['fill'] = 'tozeroy'
            traces.append(trace)
            if kind == 'pie':
                break
        payload = json.dumps({'data': traces, 'layout': layout})
        origin = tab.get('relation_origin') if tab.get('_x2many_form_depth') else None
        if origin:
            Action = self.pool.get('cassini.x2many.action')
            actions = [{'url': Action.url(tab=tab['id'], record=origin['record'],
                        field=origin['field'], action='graph'), 'selection': keys}
                for keys in labels.values()]
        else:
            Select = self.pool.get('cassini.select.record')
            target = {'tab': board['id'], 'panel': panel} if board else {'tab': tab['id']}
            actions = [{'url': Select.url(record=keys[0], open='true', **target),
                    'selection': keys} for keys in labels.values()]
        return div(cls='vs-chart', data_cassini_chart='true', role='img',
            data_graph_actions=json.dumps(actions) if actions else None,
            aria_label=tab['title'], style='min-height:360px',
            data_chart_payload=base64.b64encode(payload.encode()).decode('ascii'))

    def calendar(self, tab, view, root=None):
        if root is None:
            root = parse_architecture(view)
        start_name = root.attrib.get('dtstart')
        end_name = root.attrib.get('dtend')
        field_nodes = [
            node for node in root if node.tag == 'field']
        title_node = field_nodes.pop(0) if field_nodes else None
        today = self.pool.get('ir.date').today()
        current = (date.fromisoformat(tab['calendar_date'])
            if tab.get('calendar_date') else today)
        mode = tab.get(
            'calendar_mode', root.attrib.get('mode', 'month'))
        Navigate = self.pool.get('cassini.navigate.calendar')
        SetCalendarMode = self.pool.get(
            'cassini.set.calendar.mode')
        NewCalendarRecord = self.pool.get(
            'cassini.new.calendar.record')
        MoveCalendarRecord = self.pool.get(
            'cassini.move.calendar.record')
        SelectRecord = self.pool.get('cassini.select.record')
        origin = tab.get('relation_origin') if tab.get('_x2many_form_depth') else None
        target = origin['target'] if origin else '#screen-' + tab['id']
        if origin:
            Action = self.pool.get('cassini.x2many.action')
            New = self.pool.get('cassini.open.relation.new')
            Open = self.pool.get('cassini.open.relation.record')
            args = dict(tab=tab['id'], record=origin['record'], field=origin['field'])

        def navigate(direction):
            if origin:
                return Action.url(**args, action='period', mode=direction)
            if direction in {'day', 'week', 'month'}:
                return SetCalendarMode.url(tab=tab['id'], mode=direction)
            return Navigate.url(tab=tab['id'], direction=direction)

        def create_event(day):
            if origin:
                return New.url(**args, day=day.isoformat())
            return NewCalendarRecord.url(tab=tab['id'], day=day.isoformat())

        def move_event(key, direction):
            if origin:
                return Action.url(**args, action='event', item=key, mode=direction)
            return MoveCalendarRecord.url(tab=tab['id'], record=key, direction=direction)

        def open_event(key):
            if not origin:
                return SelectRecord.url(tab=tab['id'], record=key, open='true')
            if not tab['records'][key]['id']:
                return New.url(**args, item=key)
            return Open.url(tab=tab['id'], record=key, model=tab['model'],
                source_record=origin['record'], field=origin['field'])

        creatable = (
            str(root.attrib.get('editable', '1')).lower()
            not in {'0', 'false', 'no'}
            and tab.get('access', {}).get('create', True)
            and not decode_value(
                tab.get('context', {})).get('_datetime'))
        editable = (root.get('editable') != '0'
            and (tab['access'] if origin else self.interface.window_access(tab)).get('write')
            and not decode_value(tab.get('context', {})).get('_datetime'))
        context = decode_value(tab.get('search_context', {}))
        current_record = tab.get('records', {}).get(tab.get('current_record'), {})
        days = calendar_days(current, mode)
        # Index only the visible span. A multi-day event shares its decoded
        # fields and renderer across all the days on which it appears.
        timed = (mode != 'month' and view['fields'][start_name]['type']
            in {'datetime', 'timestamp'})
        events = {day: [] for day in days}
        for key in tab.get('record_order', []):
            record = tab['records'][key]
            renderer = WidgetRenderer(tab, record, view, editable=False, root=root)
            start = renderer.values.get(start_name)
            end = renderer.values.get(end_name)
            if not start or (end and end < start):
                continue
            if isinstance(start, datetime):
                start = to_local_datetime(start, context)
                end = to_local_datetime(end, context) if end else start
                first, last = start.date(), end.date()
                if end > start and end.time() == time.min:
                    last -= timedelta(days=1)
            else:
                first, last = start, end or start
            for day in days:
                if first <= day <= last:
                    events[day].append((start, key, renderer, end, day == last))
        with div(
                cls='vs-calendar vs-calendar-' + mode,
                data_event_target=target, data_new_target='#workspace' if origin else target,
                style=';'.join(
                    'max-%s:%spx;overflow:auto' % (axis, root.get(axis))
                    for axis in ('width', 'height')
                    if root.get(axis, '').isdigit()) or None) as calendar:
            with header(cls='vs-calendar-header'):
                language = self.pool.get('ir.lang').get()
                if mode == 'day':
                    title = language.strftime(current, '%A, %d %B %Y')
                elif mode == 'week':
                    title = _('Week of %(date)s') % {
                        'date': language.strftime(current, '%d %B %Y')}
                else:
                    title = language.strftime(current, '%B %Y')
                with div(cls='vs-calendar-period'):
                    button(
                        icon('arrow-left'), _('Previous'),
                        type='button', cls='vs-button',
                        hx_post=navigate('previous'),
                        hx_target=target,
                        hx_swap='outerHTML')
                    h2(title)
                    button(
                        _('Next'), icon('arrow-right'),
                        type='button', cls='vs-button',
                        hx_post=navigate('next'),
                        hx_target=target,
                        hx_swap='outerHTML')
                with nav(
                        cls='vs-calendar-modes',
                        aria_label=_('Calendar mode')):
                    for candidate, title in (
                            ('day', _('Day')),
                            ('week', _('Week')),
                            ('month', _('Month'))):
                        button(
                            calendar_mode_icon(candidate), title,
                            type='button',
                            cls='vs-button%s' % (
                                ' vs-button-active'
                                if candidate == mode else ''),
                            aria_pressed=str(
                                candidate == mode).lower(),
                            hx_post=navigate(candidate),
                            hx_target=target,
                            hx_swap='outerHTML')
                button(
                    icon('date'), _('Today'), type='button', cls='vs-button',
                    hx_post=navigate('today'),
                    hx_target=target,
                    hx_swap='outerHTML')
            with div(cls='vs-calendar-grid'):
                if mode == 'month':
                    for day in days[:7]:
                        div(language.strftime(day, '%a'),
                            cls='vs-calendar-weekday')
                else:
                    for day in days:
                        div(
                            language.strftime(day, '%a %d'),
                            cls='vs-calendar-weekday')
                for day in days:
                    with section(
                            cls='vs-calendar-day%s' % (
                                ' vs-calendar-day-outside'
                                if mode == 'month'
                                and day.month != current.month else ''),
                            data_calendar_day=day.isoformat(),
                            data_timed='true' if timed else None,
                            data_new_slot=create_event(day) if timed and creatable
                                and not current_record.get('new') else None,
                            aria_current='date' if day == today else None,
                            aria_label=day.isoformat()):
                        h3(str(day.day))
                        if creatable and not current_record.get('new'):
                            button(
                                '+', type='button',
                                cls='vs-calendar-new',
                                title=_('New event'),
                                aria_label=_('New event on %(date)s') % {
                                    'date': day.isoformat()},
                                hx_post=create_event(day),
                                hx_target='#workspace' if origin else target,
                                hx_swap='outerHTML')
                        if timed:
                            for hour in range(24):
                                span(f'{hour:02}:00', cls='vs-calendar-hour',
                                    style=f'top:calc(2.5rem + {hour * 60}px)')
                        lanes = []
                        for start, key, renderer, end, last_day in sorted(events[day]):
                            values = renderer.values
                            can_move = (editable and not any(
                                renderer.states(view['fields'][name], {})[0]
                                for name in (start_name, end_name) if name and values.get(name)))
                            can_resize = (can_move and end_name and end_name != start_name
                                and last_day and not renderer.states(view['fields'][end_name], {})[0])
                            placement = None
                            if timed:
                                top = start.hour * 60 + start.minute if day == start.date() else 0
                                bottom = end.hour * 60 + end.minute if day == end.date() else 1440
                                lane = next((i for i, t in enumerate(lanes) if t <= top), len(lanes))
                                height = max(30, bottom - top)
                                lanes[lane:lane + 1] = [top + height]
                                placement = (f'top:calc(2.5rem + {top}px);height:{height}px;'
                                    f'left:calc(2.3rem + {lane * 12}px);z-index:{lane + 1}')
                            foreground = css_color(values.get(
                                root.attrib.get('color')))
                            background = css_color(values.get(
                                root.attrib.get('background_color')))
                            style = ';'.join(filter(None, [
                                    placement,
                                    'color: %s' % foreground
                                    if foreground else None,
                                    'background-color: %s' % background
                                    if background else None,
                                    ])) or None
                            with article(
                                    cls='vs-calendar-event',
                                    data_custom_background='true' if background else None,
                                    data_drop_url=move_event(key, 'drop') if can_move else None,
                                    data_resize_url=move_event(key, 'resize') if can_resize else None,
                                    style=style):
                                if can_resize:
                                    button('↔' if not timed else '↕', type='button',
                                        cls='vs-calendar-resize', title=_('Resize'),
                                        aria_label=_('Resize'))
                                if can_move:
                                    with div(
                                            cls='vs-calendar-move'):
                                        for direction, image in (
                                                ('previous', 'back'),
                                                ('next', 'forward')):
                                            label = (
                                                _('Move event previous')
                                                if direction == 'previous'
                                                else _('Move event next'))
                                            with button(
                                                    type='button',
                                                    cls=(
                                                        'vs-tree-toggle'),
                                                    title=label,
                                                    aria_label=label,
                                                    hx_post=move_event(key, direction),
                                                    hx_target=target,
                                                    hx_swap='outerHTML'):
                                                icon(image)
                                title = (renderer.display(
                                        title_node.attrib['name'],
                                        title_node.attrib, text_only=True)
                                    if title_node is not None else None)
                                button(
                                    title or values.get('rec_name') or key,
                                    type='button',
                                    cls='vs-link-button',
                                    hx_post=open_event(key),
                                    hx_target='#workspace' if origin else target,
                                    hx_swap='outerHTML')
                                if isinstance(
                                        values.get(start_name),
                                        datetime):
                                    p(
                                        start.strftime('%H:%M') + (
                                            end.strftime(' – %H:%M') if end != start else ''),
                                        cls='vs-calendar-start')
                                for node in field_nodes:
                                    name = node.attrib['name']
                                    if name not in {
                                            start_name, end_name}:
                                        with div(
                                                cls=(
                                                    'vs-calendar-'
                                                    'detail')):
                                            renderer.display(
                                                name, node.attrib)
            if not tab.get('record_order'):
                p(_('No events'), cls='vs-empty')
        return calendar

    def wizard(self, tab):
        WizardStep = self.pool.get('cassini.wizard.step')
        WizardHelp = self.pool.get('cassini.wizard.help')
        view = decode_value(tab.get('view', {}))
        values = decode_value(tab.get('values', {}))
        pseudo_tab = {
            'id': tab['id'],
            'model': view.get('model'),
            'kind': 'wizard',
            'context': tab.get('context', {}),
            'pages': tab.get('pages', {}),
            'screen_width': self.interface.data.get('screen_width'),
            }
        pseudo_record = {
            'key': 'wizard',
            'id': None,
            'values': values,
            'new': True,
            'x2many': tab.setdefault('x2many', {}),
            }
        root = parse_architecture(view)
        renderer = WidgetRenderer(
            pseudo_tab, pseudo_record, view,
            editable=True, endpoint='wizard', root=root)
        wizard = form(
            id='wizard-' + tab['id'],
            cls='vs-form vs-wizard%s' % (
                ' vs-wizard-help-open'
                if tab.get('wizard_help_open') else ''),
            hx_sync='body:queue all')
        with header(cls='vs-wizard-header') as wizard_header:
            try:
                self.pool.get('nantic.chat.conversation')
            except KeyError:
                pass
            else:
                with button(
                        type='button',
                        cls='vs-icon-button vs-wizard-help-toggle%s' % (
                            ' vs-button-active'
                            if tab.get('wizard_help_open') else ''),
                        title=_('Help'),
                        aria_label=_('Help'),
                        aria_pressed=str(bool(tab.get(
                                    'wizard_help_open'))).lower(),
                        hx_post=WizardHelp.url(
                            tab=tab['id'], action='toggle'),
                        hx_target='#workspace',
                        hx_swap='outerHTML'):
                    icon('question')
            h2(tab['title'], id='wizard-title-' + tab['id'])
        wizard.add(wizard_header)
        if root.tag == 'tree':
            preview_tab = dict(pseudo_tab)
            preview_tab.update({
                    'access': {
                        'create': False,
                        'delete': False,
                        'read': True,
                        'write': False,
                        },
                    'column_visibility': {},
                    'count': 1,
                    'current_record': 'wizard',
                    'expanded': [],
                    'offset': 0,
                    'record_order': ['wizard'],
                    'records': {'wizard': pseudo_record},
                    'selected': [],
                    'view': tab['view'],
                    'view_type': 'tree',
                    })
            content = div(cls='vs-wizard-content')
            content.add(self.tree(preview_tab, view, root=root))
        else:
            content = div(
                cls='vs-form vs-wizard-content',
                style=self.form_grid_style(
                    root, root.attrib.get('col', 4)))
            self.form_children(
                content, root, renderer, pseudo_tab, pseudo_record,
                columns=root.attrib.get('col', 4))
        if tab.get('wizard_help_open'):
            wizard.add(self.wizard_help(tab))
        wizard.add(content)
        with div(cls='vs-dialog-actions') as actions:
            if view.get('model') == 'nantic.minairo.pair.start' and values.get('code'):
                button(_('Download'), type='button', cls='vs-button',
                    data_minairo_download='true')
            for definition in decode_value(tab.get('buttons', [])):
                button(
                    definition['string'], type='button',
                    cls='vs-button%s' % (
                        ' vs-button-primary'
                        if definition.get('default') else ''),
                    data_modal_cancel=(
                        'true'
                        if definition['state'] == tab.get(
                            'wizard_end_state') else None),
                    hx_post=WizardStep.url(
                        tab=tab['id'], state=definition['state']),
                    hx_include='closest form',
                    hx_target='#workspace',
                    hx_swap='outerHTML')
        wizard.add(actions)
        return wizard

    def wizard_help(self, tab):
        WizardHelp = self.pool.get('cassini.wizard.help')
        key = 'wizard-help-' + tab['id']
        pages = [('updates', _('Updates')), ('documentation', _('Documentation'))]
        active = 'documentation' if tab.get('wizard_documentation') else 'updates'
        panel = aside(id=key, cls='vs-wizard-help')
        panel.add(self.remote_notebook(key, pages, active,
                self.wizard_help_content(tab), '#' + key,
                lambda action: WizardHelp.url(tab=tab['id'], action=action)))
        return panel

    def wizard_help_content(self, tab):
        WizardHelp = self.pool.get('cassini.wizard.help')
        filter_ = tab.get('wizard_help_filter') or 'unread'
        with div(cls='vs-wizard-help-body') as panel:
            if tab.get('wizard_documentation'):
                HelpPanel = self.pool.get('cassini.help.panel')
                HelpPanel.documentation_section(
                    {'documentation': tab.get('wizard_document')},
                    tab.get('model'), wizard=tab['id'])
                return panel
            notifications = help_updates(tab, filter_,
                wizard=tab['wizard_name'], update=tab.get('wizard_help_update'))
            selected = tab.get('wizard_help_update') and notifications
            with header(cls='vs-wizard-help-header'):
                h3(_('Updates'))
                with div(
                        cls='vs-wizard-help-actions',
                        role='group',
                        aria_label=_('Updates')):
                    for value, image, title in (
                            ('unread', 'notification',
                                _('Unread updates')),
                            ('all', 'history',
                                _('All updates'))):
                        with button(
                                type='button',
                                cls='vs-help-heading-button%s' % (
                                    ' vs-button-active'
                                    if filter_ == value else ''),
                                title=title, aria_label=title,
                                hx_post=WizardHelp.url(
                                    tab=tab['id'], action='filter',
                                    filter=value),
                                hx_target='#wizard-help-' + tab['id'],
                                hx_swap='outerHTML'):
                            icon(image)
            if selected:
                with button(
                        _('Back'), type='button',
                        cls='vs-help-document-back',
                        hx_post=WizardHelp.url(
                            tab=tab['id'], action='back'),
                        hx_target='#wizard-help-' + tab['id'], hx_swap='outerHTML'):
                    pass
                content = notifications[0].get_notification_html()
                div(raw(content.decode('utf-8')), cls='vs-help-update-content')
            elif notifications:
                with div(cls='vs-help-update-list'):
                    for notification in notifications:
                        with button(
                                type='button',
                                cls='vs-help-update%s' % (
                                    '' if notification.has_read
                                    else ' vs-help-update-unread'),
                                hx_post=WizardHelp.url(
                                    tab=tab['id'], action='update',
                                    update=notification.id),
                                hx_target='#wizard-help-' + tab['id'],
                                hx_swap='outerHTML'):
                            strong(
                                notification.subject
                                or _('Update'))
                            span(
                                str(notification.datetime or ''),
                                cls='vs-muted')
            else:
                p(_('No updates available.'), cls='vs-muted')
        return panel

    def url(self, tab):
        with div(cls='vs-url-tab') as tag:
            h2(tab['title'])
            p(_('This action opens an external address.'))
            a(
                _('Open link'), href=tab['url'], target='_blank',
                rel='noreferrer noopener', cls='vs-button vs-button-primary')
        return tag


class WorkspaceRenderer:
    def __init__(self, interface):
        self.interface = interface
        self.pool = Pool()

    @staticmethod
    def wizard_dialog_class(tab):
        view = decode_value(tab.get('view', {}))
        root = ElementTree.fromstring(view.get('arch') or '<form/>')
        expanded_widgets = {
            'chart', 'code', 'dict', 'document', 'html',
            'many2many', 'multiselection',
            'one2many', 'richtext', 'text',
            }
        expanded = root.tag != 'form' or tab.get('wizard_help_open')
        if not expanded:
            fields = view.get('fields', {})
            for node in root.iter('field'):
                definition = fields.get(node.attrib.get('name'), {})
                widget = (
                    node.attrib.get('widget')
                    or definition.get('type', 'char'))
                if widget in expanded_widgets:
                    expanded = True
                    break
        return 'vs-modal vs-wizard-dialog%s' % (
            ' vs-wizard-dialog-wide' if expanded else '')

    def render(self, include_tabs=False):
        view_renderer = ViewRenderer(self.interface)
        change = self.interface.data.get('assistant_change', {})
        Undo = Pool().get('cassini.undo.draft')
        with div(id='workspace', cls='vs-workspace',
                data_compact='true' if self.interface.data['components'].get(
                    'shell', {}).get('compact') else 'false',
                data_workspace=getattr(self.interface, 'workspace_id', None),
                data_draft_revision=change.get('revision', ''),
                data_interface_url=Undo.url(snapshot=0),
                data_assistant_field=change.get('field'),
                data_assistant_tab=change.get('tab'),
                data_assistant_action=change.get('action')) as workspace:
            tab = self.interface.active_tab
            if change.get('conversation') and not change.get('windows_only'):
                # Only the originating chat provides the submit button.
                form(id='assistant-undo', hidden=True,
                    data_conversation=change['conversation'],
                    hx_post=Undo.url(snapshot=change['id']),
                    hx_target='#workspace', hx_swap='outerHTML')
            modal_wizard = (
                tab if tab
                and tab.get('kind') == 'wizard'
                and not tab.get('window') else None)
            modal_relation = (
                tab if tab and tab.get('relation_modal') else None)
            if modal_wizard:
                tab = self.interface.get_tab(
                    modal_wizard.get('return_tab'))
            elif modal_relation:
                tab = self.interface.get_tab(
                    modal_relation.get('return_tab'))
            with div(
                    id='active-panel',
                    cls='vs-active-panel%s' % (
                        '' if tab else ' vs-active-panel-empty')):
                if not tab:
                    self.welcome()
                elif tab.get('kind') == 'window':
                    view_renderer.screen(tab)
                elif tab.get('kind') == 'wizard':
                    view_renderer.wizard(tab)
                elif tab.get('kind') in {'board', 'dashboard', 'document'}:
                    view_renderer.screen(tab)
                elif tab.get('kind') == 'url':
                    view_renderer.url(tab)
                else:
                    p(_('Unsupported tab type'), cls='vs-notice')
            if modal_wizard:
                with div(
                        cls=(
                            'vs-modal-host '
                            'vs-wizard-modal-host')):
                    with div(cls='vs-modal-backdrop'):
                        with section(
                                role='dialog',
                                aria_modal='true',
                                aria_labelledby=(
                                    'wizard-title-'
                                    + modal_wizard['id']),
                                cls=self.wizard_dialog_class(
                                    modal_wizard)):
                            view_renderer.wizard(modal_wizard)
            elif modal_relation:
                self.relation_dialog(modal_relation)
            if include_tabs:
                tabs = self.tabs()
                tabs['hx-swap-oob'] = 'outerHTML:#workspace-tabs'
                workspace.add(tabs)
        return workspace

    def relation_dialog(self, tab):
        with div(cls='vs-modal-host vs-relation-record-modal-host') as host:
            with div(cls='vs-modal-backdrop'):
                with section(
                        role='dialog', aria_modal='true',
                        aria_label=tab['title'],
                        cls='vs-modal vs-relation-record-dialog' + (
                            ' vs-log-dialog' if tab.get('log_info') else
                            ' vs-o2m-dialog' if tab.get('relation_draft') else '')):
                    ViewRenderer(self.interface).screen(tab)
        return host

    @staticmethod
    def render_favorites(favorites, *, popup=False):
        pool = Pool()
        Menu = pool.get('ir.ui.menu')
        OpenMenu = pool.get('cassini.open.menu')
        icon_ids = {name: id_ for id_, name in pool.get('ir.ui.icon').list_icons()}

        def alphabetical(item):
            name = item[1].casefold()
            letters = unicodedata.normalize('NFD', name)
            return ''.join(c for c in letters if not unicodedata.combining(c)), name

        allowed = {menu.id for menu in Menu.search([
                    ('id', 'in', [item[0] for item in favorites])])}
        for menu_id, name, icon_name in sorted(favorites, key=alphabetical):
            if menu_id not in allowed:
                continue
            action_url = menu_action_url(Menu(menu_id))
            if action_url:
                favorite = a(
                    href=action_url, target='_blank',
                    rel='noreferrer noopener')
            else:
                favorite = button(
                    type='button', hx_post=OpenMenu.url(menu=menu_id),
                    hx_target='#workspace', hx_swap='outerHTML')
            if popup:
                favorite['class'] = 'vs-popup-item'
                favorite['role'] = 'menuitem'
            else:
                favorite['class'] = 'vs-welcome-favorite'
            with favorite:
                if icon_name:
                    icon(icon_name.removeprefix('tryton-'), icon_ids=icon_ids)
                span(name)

    def welcome(self):
        try:
            self.pool.get('nantic.chat.conversation')
            assistant_available = True
        except KeyError:
            assistant_available = False
        Favorite = self.pool.get('ir.ui.menu.favorite')
        with div(cls='vs-welcome'):
            self.welcome_hints(assistant_available)
            with div(cls='vs-welcome-center'):
                h2(_('What do you want to do?'), cls='vs-welcome-title')
                with div(cls='vs-welcome-search-box'):
                    placeholder = search_placeholder(assistant_available)
                    input_(
                        type='text',
                        cls='vs-welcome-search',
                        placeholder=placeholder,
                        aria_label=placeholder,
                        autocomplete='off',
                        data_welcome_search='true')
                favorites = Favorite.get()
                if favorites:
                    with nav(
                            cls='vs-welcome-favorites',
                            aria_label=_('Favorites')):
                        self.render_favorites(favorites)

    def welcome_hints(self, assistant_available):
        panel = self.interface.component('shell', {}).get('panel', 'none')
        with div(id='welcome-hints', cls='vs-welcome-hints',
                aria_hidden='true') as hints:
            raw(
                '<svg width="0" height="0" aria-hidden="true">'
                '<filter id="vs-pencil">'
                '<feTurbulence type="fractalNoise" baseFrequency=".48" '
                'numOctaves="3" result="grain"/>'
                '<feDisplacementMap in="SourceGraphic" in2="grain" '
                'scale="3.5" xChannelSelector="R" yChannelSelector="G"/>'
                '</filter></svg>')
            if panel == 'none':
                self.welcome_hint(_('Menu'), 'vs-hint-menu')
                if assistant_available:
                    self.welcome_hint(_('Help and Updates'), 'vs-hint-help')
                self.welcome_hint(_('Favorites'), 'vs-hint-favorites')
            self.welcome_hint(
                _('Notifications\nPreferences\nLog out'),
                'vs-hint-profile')
            User = self.pool.get('res.user')
            if ('companies' in User._fields
                    and len(User(Transaction().user).companies) > 1):
                self.welcome_hint(_('Company'), 'vs-hint-company')
            if panel in {'menu', 'help'}:
                self.welcome_hint(_('Resize'), 'vs-hint-resize')
        return hints

    @staticmethod
    def welcome_hint(label_, class_):
        # A lighter second pass follows the pencil stroke loosely.
        if class_ == 'vs-hint-help':
            stroke = (
                'M38 94 Q15 60 25 12 '
                'M9 29 Q20 19 26 10 Q28 21 35 33')
            sketch = (
                'M43 97 Q13 58 26 12 '
                'M7 32 L25 11 Q30 28 37 35')
        elif class_ == 'vs-hint-menu':
            stroke = (
                'M38 94 C27 71 23 41 25 12 '
                'M9 29 Q20 19 26 10 Q28 21 35 33')
            sketch = (
                'M43 97 C32 75 21 42 26 12 '
                'M7 32 L25 11 Q30 28 37 35')
        elif class_ == 'vs-hint-profile':
            stroke = (
                'M22 94 C40 71 38 40 25 11 '
                'M20 34 Q24 19 24 10 Q30 15 43 24')
            sketch = (
                'M17 96 C36 75 43 46 25 13 '
                'M19 37 L25 11 L45 24')
        elif class_ == 'vs-hint-company':
            stroke = (
                'M22 94 C47 72 43 40 25 11 '
                'M20 34 Q24 19 24 10 Q30 15 43 24')
            sketch = (
                'M17 96 C43 76 49 47 25 13 '
                'M19 37 L25 11 L45 24')
        else:
            stroke = (
                'M39 94 Q14 58 25 11 '
                'M9 29 Q19 19 25 10 L34 32')
            sketch = (
                'M41 96 Q11 56 26 12 '
                'M7 32 L25 11 Q30 26 36 34')
        arrow = (
            '<svg class="vs-welcome-arrow" viewBox="0 0 60 100" '
            'aria-hidden="true" fill="none" stroke="currentColor" '
            'stroke-linecap="round" stroke-linejoin="round">'
            f'<path d="{stroke}" stroke-width="4.2"/>'
            f'<path d="{sketch}" stroke-width="1.9" opacity=".65"/>'
            '</svg>')
        with div(cls='vs-welcome-hint ' + class_):
            raw(arrow)
            span(label_, cls='vs-welcome-hint-label')

    def tabs(self):
        ActivateTab = self.pool.get('cassini.activate.tab')
        CloseTab = self.pool.get('cassini.close.tab')
        active = self.interface.active_tab
        active_tab = active['id'] if active else None
        if (active
                and active.get('kind') == 'wizard'
                and not active.get('window')):
            active_tab = active.get('return_tab')
        elif active and active.get('relation_modal'):
            active_tab = active.get('return_tab')
        with nav(
                id='workspace-tabs',
                data_move_url=self.pool.get('cassini.shell.control').url(
                    action='move-tab'),
                cls='vs-tabs vs-tab-strip',
                aria_label=_('Open tabs')) as tabs:
            with button(
                    type='button', cls='vs-tab-scroll', hidden=True,
                    aria_label=_('Previous tab'), title=_('Previous tab')):
                icon('back')
            with ul(cls='vs-tab-list', role='tablist'):
                for tab in self.interface.tabs:
                    if (tab.get('kind') == 'wizard'
                            and not tab.get('window')
                            or tab.get('relation_modal')):
                        continue
                    with li(
                            data_tab_id=tab['id'],
                            data_chat_window_id=tab.get('chat_window'),
                            cls='vs-tab%s' % (
                                ' vs-tab-active' if tab['id'] == active_tab
                                else '')):
                        if tab['id'] == active_tab and tab['kind'] == 'window':
                            with button(
                                    type='button', cls='vs-tab-actions',
                                    aria_label='%s: %s' % (
                                        _('Window actions'), tab['title']),
                                    aria_haspopup='menu', aria_expanded='false',
                                    aria_controls='window-menu-' + tab['id']):
                                span(cls='vs-window-title-caret')
                        tab_title = button(
                            type='button',
                            role='tab', title=tab['title'],
                            aria_selected=str(
                                tab['id'] == active_tab).lower(),
                            cls='vs-tab-title', draggable='true',
                            data_screen_owner=(
                                'screen-' + active_tab
                                if active_tab else None),
                            hx_post=ActivateTab.url(tab=tab['id']),
                            hx_target='#workspace',
                            hx_swap='outerHTML')
                        window_title(tab_title, tab['title'])
                        if tab.get('dirty'):
                            tab_title.add(' •')
                        button(
                            '×', type='button',
                            aria_label=_('Close %(tab)s') % {
                                'tab': tab['title']},
                            cls='vs-tab-close',
                            data_clean_tab=(
                                'true' if not tab.get('dirty')
                                and tab.get('kind') != 'wizard' else None),
                            data_screen_owner=(
                                'screen-' + active_tab
                                if active_tab else None),
                            hx_post=CloseTab.url(tab=tab['id']),
                            hx_target='#workspace',
                            hx_swap='outerHTML')
            with button(
                    type='button', cls='vs-tab-scroll', hidden=True,
                    aria_label=_('Next tab'), title=_('Next tab')):
                icon('forward')
        return tabs
