import unittest

from playwright.sync_api import Page, expect
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


@unittest.skipUnless('marketing_email_template' in get_modules(),
    'Requires marketing_email_template')
class TestMarketingPreview(WebTestCase):
    modules = ['cassini', 'marketing_email_template']

    @browser()
    def test(self, page: Page):
        paragraphs = '\n>\n> Paragraph' * 40
        body = paragraphs + '\n>\n> ## Middle' + paragraphs
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            mailing_list, = pool.get('marketing.email.list').create([{
                        'name': 'Newsletter',
                        }])
            pool.get('marketing.email.message').create([{
                        'list_': mailing_list.id,
                        'title': 'Newsletter',
                        'markdown': '> # Original' + body,
                        }])
            view = pool.get('ir.model.data').get_id(
                'marketing_email', 'email_message_view_form')
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Preview newsletter',
                        'res_model': 'marketing.email.message',
                        'act_window_views': [('create', [
                                    {'view': view, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Preview newsletter', 'action': str(action)}])
            transaction.commit()

        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Preview newsletter', exact=True).click()
        editor = page.locator('[data-field="markdown"] textarea')
        frames = page.locator('[data-field="preview"] iframe')
        preview = page.frame_locator('[data-field="preview"] iframe:visible')
        expect(preview.locator('h1')).to_have_text('Original')

        # Keep the rendered message visible while its replacement downloads.
        pending = []
        page.route('**/binary/preview*', lambda route: pending.append(route), times=2)
        with page.expect_request('**/binary/preview*'):
            editor.fill('> # Revised' + body)
        expect(frames).to_have_count(2)
        expect(preview.locator('h1')).to_have_text('Original')
        middle = preview.locator('h2')
        middle.scroll_into_view_if_needed()
        position = middle.bounding_box()['y']
        pending.pop().continue_()
        expect(preview.locator('h1')).to_have_text('Revised')
        self.assertAlmostEqual(middle.bounding_box()['y'], position, delta=1)

        # Another edit supersedes an unfinished download.
        with page.expect_request('**/binary/preview*'):
            editor.fill('> # Intermediate' + body)
        expect(frames).to_have_count(2)
        expect(preview.locator('h1')).to_have_text('Revised')
        editor.fill('> # Final' + body)
        expect(preview.locator('h1')).to_have_text('Final')
        self.assertAlmostEqual(middle.bounding_box()['y'], position, delta=1)
        expect(frames).to_have_count(1)
        expect(frames).to_have_attribute('sandbox', 'allow-same-origin')
        expect(editor).to_be_focused()
        page.reload()
        expect(preview.locator('h1')).to_have_text('Final')
        self.assertAlmostEqual(middle.bounding_box()['y'], position, delta=1)
