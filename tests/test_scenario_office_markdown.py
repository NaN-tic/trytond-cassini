import base64
import io
import unittest

from playwright.sync_api import Page, expect
import trytond.config as config
from trytond import backend
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


@unittest.skipUnless('office' in get_modules(), 'Requires office')
class TestOfficeMarkdown(WebTestCase):
    modules = ['cassini', 'office']

    @browser()
    def test(self, page: Page):
        from pypdf import PdfWriter

        sql = backend.name == 'postgresql' and 'nantic_connection' in self.modules
        extra = ''
        if sql:
            from trytond.modules.company.tests.tools import create_company
            create_company(config=self.config)
            widget_requests = []

            def intercept_widget(route):
                widget_requests.append(route)
                if len(widget_requests) > 1:
                    route.continue_()

            page.route('**/document/widget/**', intercept_widget)
            extra = (
                '\n\n```chart\n{"sql":"SELECT $1::integer AS total","parameters":[77]}\n```'
                '\n\n```tabulator\n{"sql":"SELECT $1::text AS label",'
                '"parameters":["Live data"]}\n```')
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            report, = pool.get('ir.action.document').create([{
                        'name': 'Direct Markdown', 'markdown': (
                            '# Direct report\n\n```screen\n'
                            '{"model":"ir.attachment","title":"Documents",'
                            '"arch":"<tree><field name=\'name\'/>'
                            '<field name=\'type\' optional=\'1\'/></tree>",'
                            '"domain":[["name","in",["Markdown sample","Pixel.png"]]]}\n```'
                            '\n\n```screen\n{"model":"ir.attachment","limit":1,'
                            '"arch":"<tree><field name=\'name\'/></tree>",'
                            '"domain":[["name","in",["Markdown sample","Pixel.png"]]]}\n```'
                            '\n\n```screen\n{"model":"ir.attachment","view":"form",'
                            '"arch":"<form><label name=\'name\'/><field name=\'name\'/></form>",'
                            '"domain":[["name","=","Pixel.png"]]}\n```')}])
            pool.get('ir.ui.menu').create([{'name': 'Direct Markdown',
                        'action': str(report)}])
            action = pool.get('ir.model.data').get_id('office', 'action_attachment')
            pool.get('ir.ui.menu').create([{'name': 'Markdown documents',
                        'action': 'ir.action.act_window,%s' % action}])
            attachment, = pool.get('ir.attachment').create([{
                        'name': 'Markdown sample',
                        'type': 'text', 'unlinked': True,
                        'content': (
                            '# Report\n\n## Section\n\n### Detail\n\nParagraph\n\n'
                            '```chart\n{"data":[{"type":"value","value":42}]}\n```'
                            '\n\n```tabulator\n{"columns":[{"title":"Party","field":"party"}],'
                            '"data":[{"party":"Sample"}]}\n```'
                            '\n\n```mermaid\nflowchart LR\nA --> B\n```'
                            '\n\n<script>alert(1)</script>' + extra),
                        }])
            image, = pool.get('ir.attachment').create([{
                        'name': 'Pixel.png', 'type': 'data', 'unlinked': True,
                        'data': base64.b64decode(
                            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAA'
                            'C0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='),
                        }])
            self.assertEqual(image.document_mimetype, 'image/png')
            picture, = pool.get('ir.action.document').create([{
                        'name': 'Picture', 'attachment': image.id}])
            pool.get('ir.ui.menu').create([{'name': 'Picture', 'action': str(picture)}])
            buffer = io.BytesIO()
            pdf = PdfWriter()
            pdf.add_blank_page(width=200, height=200)
            pdf.write(buffer)
            file, = pool.get('ir.attachment').create([{
                        'name': 'Sample.pdf', 'type': 'data', 'unlinked': True,
                        'data': buffer.getvalue()}])
            pdf_action, = pool.get('ir.action.document').create([{
                        'name': 'Sample PDF', 'attachment': file.id}])
            pool.get('ir.ui.menu').create([{
                        'name': 'Sample PDF', 'action': str(pdf_action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        with page.expect_response('**/attachment/%s/data' % file.id) as download:
            page.get_by_role('button', name='Sample PDF', exact=True).click()
        self.assertEqual(download.value.headers['content-type'], 'application/pdf')
        directives = download.value.headers['cache-control'].split(', ')
        self.assertIn('private', directives)
        self.assertIn('no-store', directives)
        expect(page.locator('[data-view="document"] iframe')).to_be_visible()
        page.get_by_role('button', name='Picture', exact=True).click()
        expect(page.locator('[data-view="document"] img')).to_have_js_property(
            'naturalWidth', 1)
        page.get_by_role('button', name='Direct Markdown', exact=True).click()
        report_page = page.locator('[data-view="document"]')
        expect(report_page.locator('h1')).to_have_text('Direct report')
        screens = report_page.locator('.vs-document-screen')
        expect(screens).to_have_count(3)
        expect(screens.first.locator('col[data-column-field]')).to_have_count(1)
        expect(screens.first.locator('tbody').first).to_contain_text('Markdown sample')
        expect(screens.last.locator('[data-field="name"] input')).to_have_value('Pixel.png')
        expect(page.locator('.vs-tab')).to_have_count(3)
        tree = screens.first
        rows = tree.locator('tbody .vs-row')
        expect(rows).to_have_count(2)
        search = tree.locator('.vs-search-input')
        search.fill('Pixel')
        search.press('Enter')
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text('Pixel.png')
        search.fill('')
        search.press('Enter')
        expect(rows).to_have_count(2)
        menu = tree.locator('.vs-column-popup > summary')
        menu.click()
        tree.locator('.vs-column-option input').check()
        expect(tree.locator('col[data-column-field]')).to_have_count(2)
        tree.get_by_role('checkbox', name='Select all records').check()
        checked = tree.locator('tbody .vs-select-column input:checked')
        expect(checked).to_have_count(2)
        rows.filter(has_text='Pixel.png').get_by_role('checkbox').uncheck()
        expect(checked).to_have_count(1)
        page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async text => {window.copied = text;}}
        })""")
        menu.click()
        tree.get_by_role('menuitem', name='Copy Selected Records').click()
        page.wait_for_function('() => Boolean(window.copied)')
        copied = page.evaluate('window.copied')
        self.assertIn('Markdown sample', copied)
        self.assertNotIn('Pixel.png', copied)
        menu.click()
        tree.locator('.vs-column-option input').uncheck()
        expect(tree.locator('col[data-column-field]')).to_have_count(1)
        expect(checked).to_have_count(1)
        paged = screens.nth(1)
        expect(paged.locator('tbody .vs-row')).to_have_count(1)
        paged.get_by_role('checkbox', name='Select all records').check()
        paged.get_by_role('button', name='Select all 2 records').click()
        expect(paged.locator('[data-selected-count]')).to_have_attribute(
            'data-selected-count', '2')
        page.evaluate('window.copied = null')
        paged.locator('.vs-column-popup > summary').click()
        paged.get_by_role('menuitem', name='Copy Selected Records').click()
        page.wait_for_function('() => Boolean(window.copied)')
        self.assertCountEqual(page.evaluate('window.copied').splitlines(),
            ['"Markdown sample"', '"Pixel.png"'])
        expect(checked).to_have_count(1)
        screens.first.get_by_role('button', name='Open tab').click()
        expect(page.locator('.vs-tab')).to_have_count(4)
        expect(page.locator('#active-panel col[data-column-field]')).to_have_count(1)
        expect(page.get_by_role('cell', name='Markdown sample', exact=True)).to_be_visible()
        page.get_by_role('button', name='Markdown documents', exact=True).click()
        expect(page.locator('.vs-tab')).to_have_count(5)
        page.get_by_text('Markdown sample', exact=True).dblclick()
        if 'nantic_connection' in self.modules:
            preview = page.locator('[data-document-markdown]')
            if sql:
                expect(preview.locator('h1')).to_have_text('Report')
                # One query can finish while the other is still pending.
                expect(preview.locator('[role=status]')).to_have_count(1)
                expect(preview.locator('[role=status]')).to_be_visible()
                expect(preview.locator('.tabulator-cell').first).to_have_text('Sample')
                self.assertEqual(len(widget_requests), 2)
                for route in widget_requests:
                    self.assertNotIn('SELECT', route.request.url)
                widget_requests[0].continue_()
                page.unroute('**/document/widget/**')
            expect(preview.locator('.vs-chart-value')).to_have_text(
                ['42', '77'] if sql else ['42'])
            expect(preview.locator('.tabulator-cell')).to_have_text(
                ['Sample', 'Live data'] if sql else ['Sample'])
            expect(preview.locator('.vs-chat-diagram')).to_be_visible(timeout=20000)
        else:
            preview = page.frame_locator('[data-field="content_preview"] iframe')
        expect(preview.locator('h1').first).to_have_text('Report')
        sizes = [preview.locator(tag).first.evaluate(
                'node => parseFloat(getComputedStyle(node).fontSize)')
            for tag in ('h1', 'h2', 'h3', 'p')]
        self.assertTrue(all(a > b for a, b in zip(sizes, sizes[1:])), sizes)
        expect(preview.locator('script')).to_have_count(0)
        page.get_by_role('button', name='Open', exact=True).first.click()
        expect(report_page.locator('h1')).to_have_text('Report')
        expect(report_page.locator('script')).to_have_count(0)
        expect(report_page.locator('.vs-chart-value')).to_have_text(
            ['42', '77'] if sql else ['42'])
        page.locator('.vs-tabs [role=tab]').nth(-2).click()
        page.get_by_role('tab', name='Content', exact=True).click()
        content = page.locator('[data-field="content"] textarea')
        if sql:
            self.assertIn('SELECT $1::integer', content.input_value())
        with page.expect_response('**/field/content'):
            content.fill('## Edited')
            content.blur()
        page.get_by_role('tab', name='Data', exact=True).click()
        expect(preview.locator('h2')).to_have_text('Edited')

        if 'nantic_connection' not in self.modules:
            return
        self.addCleanup(config.set, 'queue', 'worker', config.get('queue', 'worker'))
        config.set('queue', 'worker', 'True')
        search = page.get_by_label('Global search')
        search.fill('Edit this document')
        expect(page.locator('[data-global-search-assistant-tip]')).to_be_visible()
        with page.expect_response('**/help/chat'):
            search.press('Enter')
        identifier = page.locator('#assistant-chat').get_attribute('data-conversation')
        with Transaction().start(self.database, 1) as transaction:
            conversation, = pool.get('nantic.chat.conversation').search([
                ('identifier', '=', identifier)])
            interface = conversation.get_tools()['interface']
            for field in ('data', 'content_preview'):
                result = interface.execute(conversation, [
                    {'action': 'set', 'values': {field: 'Overwrite'}}])
                self.assertTrue(result[3], result)
            result = interface.execute(conversation, [
                {'action': 'set', 'values': {'content': '## Revised'}}])
            self.assertFalse(result[3], result)
            if sql:
                pool.get('nantic.chat.message').create([{
                    'conversation': conversation.id,
                    'type': 'assistant',
                    'content': extra + '\n\n```chart\n{"sql":"SELECT missing"}\n```',
                    }])
            transaction.commit()
        page.reload()
        if sql:
            chat = page.locator('#assistant-chat')
            expect(chat.locator('.vs-chart-value')).to_have_text('77')
            expect(chat.locator('.tabulator-cell')).to_have_text('Live data')
            expect(chat).to_contain_text('Could not load chart or table data.')
            expect(chat).not_to_contain_text('SELECT')
        expect(preview.locator('h2')).to_have_text('Revised')
        expect(page.locator('#assistant-undo button')).to_have_count(0)
        undo = page.locator('#assistant-undo')
        expect(undo).to_have_count(1)
        tabs = page.locator('.vs-tabs [role=tab]')
        tabs.last.click()
        expect(report_page.locator('h1')).to_have_text('Report')
        expect(page.locator('#assistant-undo button')).to_have_count(0)
        tabs.nth(-2).click()
        expect(preview.locator('h2')).to_have_text('Revised')
        expect(undo).to_have_count(1)
        with Transaction().start(self.database, 1):
            self.assertTrue(pool.get('ir.attachment')(attachment.id).content.startswith(
                    '# Report'))
        page.get_by_role('button', name='Save', exact=True).click()
        expect(undo).to_have_count(0)
        page.reload()
        expect(preview.locator('h2')).to_have_text('Revised')
        expect(undo).to_have_count(0)


@unittest.skipUnless('nantic_connection' in get_modules(), 'Requires nantic_connection')
class TestOfficeAssistantMarkdown(TestOfficeMarkdown):
    modules = TestOfficeMarkdown.modules + ['nantic_connection']
    if 'wopi' in get_modules():
        modules.append('wopi')
