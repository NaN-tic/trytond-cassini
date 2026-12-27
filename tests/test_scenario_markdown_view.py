import unittest

from lxml import html

from trytond.modules.cassini.markdown_view import markdown_div


class TestMarkdownView(unittest.TestCase):
    def test_server_markup(self):
        content = (
            '# Report\n\nSee https://example.org/report.\n\n'
            '[Manual](https://example.org/manual)\n\n'
            '<a href="javascript:alert(1)" hx-get="/private">Unsafe</a>\n\n'
            '<div hx-post="/private" onclick="alert(1)">**Text**</div>\n\n'
            '```text\nhttps://example.org/code\n```')
        markup = markdown_div(content, data_chat_markdown='true').render(pretty=False)
        node = html.fragment_fromstring(markup)
        self.assertEqual(node.findtext('h1'), 'Report')
        self.assertEqual(node.xpath('.//a/@href'), [
            'https://example.org/report', 'https://example.org/manual'])
        self.assertFalse(node.xpath('.//*[@hx-get or @hx-post or @onclick]'))
        self.assertEqual(node.findtext('pre/code').strip(), 'https://example.org/code')
        self.assertEqual(node.get('data-markdown-key'), markdown_div(
                content, data_chat_markdown='true')['data-markdown-key'])
        self.assertNotEqual(node.get('data-markdown-key'), markdown_div(
                content + '!', data_chat_markdown='true')['data-markdown-key'])
