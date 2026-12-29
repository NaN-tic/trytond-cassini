"""Document view for a hierarchy of references to Office attachments."""
import re
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from dominate.tags import (
    a, article, aside, button, div, header, iframe, img, input_, label, nav, p, section,
    strong, textarea)
from trytond.modules.xgettext import _
from trytond.pool import Pool
from trytond.transaction import Transaction, check_access

from .markdown_view import markdown_div
from .state import current_request, decode_value


def library_rows(tab):
    root = ElementTree.fromstring(decode_value(tab['view'])['arch'])
    title, reference, parent = (root.get(k) for k in (
            'title', 'reference', 'hierarchy'))
    expanded = set(tab.get('folders', []))
    Model = Pool().get(tab['model'])
    domain = decode_value(tab['domain'])
    rows, seen = {}, set()
    while True:
        children = []
        for row in Model.search_read(domain, 0, None, [(title, 'ASC')],
                [title, reference, parent]):
            if row['id'] in seen:
                continue
            seen.add(row['id'])
            model, key = row[reference].split(',')
            attachment = int(key) if model == 'ir.attachment' else None
            rows.setdefault(row[parent], []).append((
                    row['id'], row[title], attachment))
            if not attachment and row['id'] in expanded:
                children.append(row['id'])
        if not children:
            break
        domain = [(parent, 'in', children)]
    documents = {row: (parent, key) for parent, group in rows.items()
        for row, _, key in group if key}
    if tab.get('library_row') not in documents:
        tab['library_row'] = next(iter(documents), None)
    tab['library_folder'], tab['library_document'] = documents.get(
        tab['library_row'], (None, None))

    return root, rows


def library_screen(tab):
    with check_access(), Transaction().set_context(decode_value(tab['context'])):
        root, rows = library_rows(tab)
        return render_library(tab, root, rows)


def library_navigation(tab, rows, query=''):
    endpoint = Pool().get('cassini.library')
    expanded = tab.get('folders', [])
    query = query.strip().casefold()

    def branch(parent):
        for row, name, key in rows.get(parent, []):
            if key:
                if query not in name.removesuffix('.md').casefold():
                    continue
                button(name.removesuffix('.md'), type='button',
                    aria_current='true' if row == tab['library_row'] else 'false',
                    hx_post=endpoint.url(tab=tab['id'], operation='select', item=row))
            else:
                button(('▾ ' if row in expanded else '▸ ') + name,
                    type='button', aria_expanded=str(row in expanded).lower(),
                    hx_post=endpoint.url(tab=tab['id'], operation='folder', item=row))
                if row in expanded:
                    with div():
                        branch(row)

    with nav(id='folders-' + tab['id']) as tree:
        if rows:
            branch(next(iter(rows)))
    return tree


def library_links(page, tab, headings):
    # Rewrite only sanitized links in this Office preview.
    request = current_request()
    origin = urlsplit(request.url_root) if request is not None else None
    database = Transaction().database.name
    anchors = {}
    for anchor, _level, title in headings:
        slug = re.sub(r'[^\w -]', '', title.lower()).strip().replace(' ', '-')
        anchors.setdefault(slug, anchor)
    for link in page.get(a):
        attrs = link.attributes
        href = attrs.get('href', '')
        if href.startswith('#') and unquote(href[1:]) in anchors:
            attrs['href'] = '#' + anchors[unquote(href[1:])]
            attrs.pop('target', None)
            continue
        url = urlsplit(href)
        if (url.scheme or url.netloc) and (not origin or
                (url.scheme, url.netloc) != (origin.scheme, origin.netloc)):
            continue
        match = re.fullmatch(r'([^/]+)/model/([a-z][a-z0-9_.-]*)/([1-9][0-9]{0,9})(?:;.*)?',
            url.fragment)
        if not match or unquote(match[1]) != database:
            continue
        model, key = match[2], int(match[3])
        attrs.pop('target', None)
        if model == 'ir.attachment':
            attrs['hx-post'] = Pool().get('cassini.library').url(
                tab=tab['id'], operation='follow', item=key)
        else:
            attrs['hx-post'] = Pool().get('cassini.open.resource').url(
                model=model, record=key)
            attrs['hx-target'] = '#workspace'


def library_preview(tab, root, content):
    headings = []
    with div(cls='vs-library-preview', id='preview-' + tab['id']) as preview:
        with article():
            page = markdown_div(content, source={'tab': tab['id']}, headings=headings,
                cls='vs-chat-content vs-markdown-page',
                data_document_markdown='true')
            library_links(page, tab, headings)
        if headings and root.get('toc') == '1':
            with nav(cls='vs-library-index', aria_label=_('Contents')):
                for anchor, level, title in headings:
                    a(title, href='#' + anchor, cls='vs-index-' + level)
    return preview


def render_library(tab, root, rows):
    pool = Pool()
    endpoint = pool.get('cassini.library')
    target = '#screen-' + tab['id']
    selected = tab.get('library_document')

    def url(op, key):
        return endpoint.url(tab=tab['id'], operation=op, item=key)

    with section(id=target[1:], cls='vs-screen vs-library',
            data_discard=_('Discard unsaved changes?'),
            data_tab=tab['id'], data_view='document',
            hx_sync='this:queue all', hx_target=target, hx_swap='outerHTML') as screen:
        with aside():
            strong(tab['title'])
            input_(type='search', name='query', placeholder=_('Search'),
                aria_label=_('Search'), hx_post=url('search', 0),
                hx_trigger='input changed delay:200ms',
                hx_target='#folders-' + tab['id'], hx_sync='this:replace')
            library_navigation(tab, rows)
        with div(cls='vs-library-main'):
            doc = {}
            if selected:
                Attachment = pool.get('ir.attachment')
                doc, = Attachment.read([selected], [
                        'name', 'document_mimetype', '_write', '_timestamp'])
            mime = doc.get('document_mimetype')
            text = mime == 'text/markdown'
            edit = text and doc['_write'] and root.get('editable') == '1'
            with header():
                with label(title=_('Folders')):
                    input_(type='checkbox', cls='vs-folders-toggle',
                        aria_label=_('Folders'))
                    strong('☰')
                if tab.get('library_back'):
                    button(_('Back'), type='button', hx_post=url('back', 0))
                if 'tree' in tab['view_types']:
                    button(_('List'), type='button', hx_post=pool.get(
                            'cassini.switch.view').url(tab=tab['id'], view='tree'))
                if edit:
                    for mode, caption in [('read', _('Read')), ('edit', _('Edit')),
                            ('split', _('Split'))]:
                        with label():
                            input_(type='radio', name='mode-' + tab['id'],
                                value=mode, checked=mode == 'read' or None)
                            strong(caption)
                    button(_('Save'), type='button', data_library_save='true',
                        hx_include='closest section', hx_post=url('save', selected),
                        hx_disabled_elt='this')
                if text and root.get('history') == '1':
                    button(_('History'), type='button', hx_post=url('history', selected),
                        hx_target='#workspace')
                if selected:
                    button(_('Properties'), type='button', hx_post=pool.get(
                            'cassini.open.resource').url(
                            model='ir.attachment', record=selected),
                        hx_target='#workspace')
                if text and root.get('toc') == '1':
                    with label():
                        input_(type='checkbox', cls='vs-index-toggle')
                        strong(_('Contents'))
            with div(cls='vs-library-body'):
                if text:
                    with Transaction().set_context(office_folder=tab['library_folder']):
                        value, = Attachment.read(
                            [selected], ['content', 'document_css'])
                    content = value['content'] or ''
                    if edit:
                        input_(type='hidden', name='version', value=doc['_timestamp'])
                        textarea(content, name='markdown', aria_label='Markdown',
                            hx_trigger='input changed delay:350ms',
                            hx_post=url('preview', selected),
                            hx_target='#preview-' + tab['id'], hx_swap='innerHTML',
                            hx_sync='this:replace')
                    with div(cls='vs-library-paper', style=value['document_css'] or None):
                        library_preview(tab, root, content)
                elif mime:
                    src = pool.get('cassini.attachment.data').url(
                        tab=tab['id'], attachment=selected)
                    if mime == 'application/pdf':
                        iframe(src=src, title=doc['name'])
                    else:
                        img(src=src, alt=doc['name'])
                else:
                    p(doc.get('name') or _('Select a document'))
    return screen
