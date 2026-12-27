import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from playwright.sync_api import Page, expect
from trytond.modules import get_modules
from trytond.modules.cassini.tests.tools import ChatTestCase
from trytond.modules.voyager.tests.tools import browser
from trytond.pool import Pool
from trytond.transaction import Transaction


@unittest.skipUnless({'office', 'wopi'} <= set(get_modules()),
    'Requires Office and WOPI')
class TestArtifactOffice(ChatTestCase):
    modules = ChatTestCase.modules + ['office', 'wopi']

    @browser()
    def test(self, page: Page):
        from trytond.modules.wopi import editor, routes, wopi_token

        with Transaction().start(self.database, 1) as transaction:
            conversation, = Pool().get('nantic.chat.conversation').create([
                    {'identifier': 'office', 'title': 'Office'}])
            conversation.add_message({'content': 'Reports'}, 'assistant')
            _, report = Pool().get('nantic.chat.artifact').create([
                    {'name': name, 'conversation': conversation.id, 'data': b'test'}
                    for name in ('example.txt', 'example.xlsx')])
            attachment_id = report.attachment.id
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="help"]').click()
        expect(page.locator('#assistant-chat')).to_be_visible()
        page.evaluate("""() => window.htmx.ajax("POST",
            document.documentElement.dataset.cassiniPath + "/help/chat/select",
            {values: {conversation: "office"}, target: "#help-panel",
                swap: "outerHTML"})""")
        office = 'https://office.invalid'
        discovery = ElementTree.fromstring(
            f'<discovery><action name="edit" ext="xlsx" urlsrc="{office}/edit?"/></discovery>')
        page.context.route(office + '/**', lambda route: route.fulfill(
                body='Opened', content_type='text/html'))
        with (patch.object(editor, 'get_office_url', return_value=office),
                patch.object(editor, 'get_office_discovery', return_value=discovery),
                patch.object(editor, 'get_wopi_url', return_value=self.base_url),
                patch.object(routes, 'get_office_url', return_value=office),
                patch.object(routes, 'get_office_discovery', return_value=discovery),
                patch.object(routes, 'get_wopi_url', return_value=self.base_url),
                patch.object(wopi_token, '_secret', return_value=b'X' * 32)):
            page.locator('[data-chat-artifacts]').dispatch_event('click')
            rows = page.locator('#active-panel .vs-row')
            expect(rows).to_have_count(2)
            buttons = rows.get_by_role('button', name='Open', exact=True)
            expect(buttons).to_have_count(1)
            with page.context.expect_page() as popup:
                buttons.click()
            opened = popup.value
            expect(opened.frame_locator('iframe').locator('body')).to_have_text('Opened')
            self.assertIn(f'/wopi/open/ir.attachment/{attachment_id}/data', opened.url)
