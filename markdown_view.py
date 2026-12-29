import hashlib
import json
import re
from urllib.parse import urlsplit

from dominate import tags
from dominate.util import text
from lxml import html
from markdown_it import MarkdownIt
from trytond.pool import Pool


PARSER = MarkdownIt('commonmark').enable(['table', 'strikethrough'])
ELEMENTS = {name: getattr(tags, name) for name in (
    'p br hr blockquote code pre em strong b i s article section header footer '
    'main aside figure figcaption caption tfoot dl dt dd mark kbd samp small u '
    'ins abbr ul ol li h1 h2 h3 h4 h5 h6 table thead tbody tr th td a details '
    'summary span div sup sub').split()}
ELEMENTS.update({'del': tags.del_, 'time': tags.time_})
MEDIA = {
    'image/svg+xml': tags.img, 'image/png': tags.img, 'image/jpeg': tags.img,
    'image/gif': tags.img, 'image/webp': tags.img, 'audio/mpeg': tags.audio,
    'audio/mp3': tags.audio, 'audio/wav': tags.audio, 'audio/x-wav': tags.audio,
    'audio/ogg': tags.audio, 'video/mp4': tags.video, 'video/webm': tags.video,
    'application/pdf': tags.iframe,
    }


def widget_key(kind, payload):
    return hashlib.sha256(json.dumps([kind, payload]).encode()).hexdigest()


def artifact(file, alt):
    _, name, mime, url, _token = file
    media = MEDIA.get(mime)
    if media:
        label = alt or name
        if media == tags.img:
            tags.img(src=url, cls='vs-chat-image', alt=label, loading='lazy')
            if mime != 'image/svg+xml':
                return
        elif media == tags.iframe:
            tags.iframe(src=url, cls='vs-chat-iframe', title=label, loading='lazy')
            tags.a(label, href=url, target='_blank', rel='noopener noreferrer')
            text(' · ')
        else:
            media(src=url, cls='vs-chat-' + media.__name__, aria_label=label,
                controls=True, preload='none')
    tags.a(name, href=url + '?download=1', download=name)


def markdown_div(content, *, source=None, files=(), container=tags.div,
        headings=None, **attributes):
    """Rebuild allowed elements only. Never copy raw HTML or HTMX attributes."""
    if attributes.get('data_chat_markdown'):
        attributes['data_markdown_key'] = hashlib.sha256(
            json.dumps([content, files, source]).encode()).hexdigest()

    def prose(value, node):
        if next(node.iterancestors('a', 'pre', 'code'), None) is not None or (
                node.tag in {'a', 'pre', 'code'}):
            text(value)
            return
        start = 0
        for match in re.finditer(r'\bhttps?://[^\s<>"]+', value, re.I):
            url = match[0].rstrip('.,;:!?')
            if url.endswith(')') and url.count(')') > url.count('('):
                url = url[:-1]
            text(value[start:match.start()])
            tags.a(url, href=url, target='_blank', rel='noopener noreferrer')
            start = match.start() + len(url)
        text(value[start:])

    def children(node, preview=False):
        if node.text:
            prose(node.text, node)
        for child in node:
            element(child, preview)
            if child.tail:
                prose(child.tail, node)

    screen_index = 0

    def element(node, preview):
        nonlocal screen_index
        name = node.tag
        src = node.get('src', '')
        if files and (name == 'img' or (name == 'em' and not len(node)
                and next(node.iterancestors('td'), None) is not None)):
            matches = [file for file in files if (
                (src == f'artifact:{file[0]}' or file[4] and src == f'artifact:{file[4]}')
                if name == 'img' else node.text == file[1])]
            if len(matches) == 1:
                artifact(matches[0], node.get('alt'))
                return
        if name == 'img' and 'vs-markdown-page' in attributes.get('cls', '').split():
            if re.match(r'^(https://|data:image/(png|jpeg|gif|webp);base64,)', src, re.I):
                tags.img(src=src, alt=node.get('alt', ''), loading='lazy',
                    referrerpolicy='no-referrer', style='max-width:100%')
            else:
                text(node.get('alt', ''))
            return
        if name not in ELEMENTS:
            return
        if name == 'table':
            with tags.div(cls='vs-chat-table', tabindex=0):
                with tags.table():
                    children(node, preview)
            return
        if name == 'pre' and source and not preview and len(node) == 1 and node[0].tag == 'code':
            kind = node[0].get('class', '').removeprefix('language-').lower()
            body = node[0].text_content()
            if kind == 'html' and body.strip():
                fragment = html.fragment_fromstring(body, create_parent=True)
                if next(fragment.iter('table', 'article', 'section',
                        'h1', 'h2', 'h3', 'p', 'div', 'ul', 'ol'), None) is not None:
                    children(fragment, True)
            if kind in {'chart', 'tabulator', 'mermaid', 'screen'}:
                if kind in {'chart', 'tabulator'} and 'sql' in body:
                    try:
                        payload = json.loads(body)
                    except ValueError:
                        payload = None
                    if isinstance(payload, dict) and 'sql' in payload:
                        loader = Pool().get('cassini.markdown.widget')(
                            **source, digest=widget_key(kind, payload),
                            render=False).render_lazy()
                        # Never hold the body-wide queue during a slow query.
                        loader['hx-sync'] = 'this:drop'
                        loader['hx-target'] = 'this'
                        loader['hx-swap'] = 'innerHTML'
                        loader['class'] = 'vs-markdown-loader'
                        return
                block = tags.pre(tags.code(body, cls='language-' + kind))
                if kind == 'screen' and 'tab' in source:
                    block['data-owner'] = source['tab']
                    block['data-slot'] = str(screen_index)
                    screen_index += 1
                return
        options = {}
        if headings is not None and name in {'h1', 'h2', 'h3'}:
            anchor = f"doc-{source['tab']}-{len(headings)}"
            options['id'] = anchor
            headings.append((anchor, name, node.text_content()))
        if name == 'a' and (href := node.get('href')):
            try:
                scheme = urlsplit(href).scheme
            except ValueError:
                scheme = None
            if scheme in ('', 'http', 'https', 'mailto'):
                options.update(href=href, target='_blank', rel='noopener noreferrer')
        with ELEMENTS[name](**options):
            children(node, preview)

    with container(**attributes) as result:
        markup = PARSER.renderInline(content) if container == tags.summary else PARSER.render(content)
        if markup:
            children(html.fragment_fromstring(markup, create_parent=True))
    return result
