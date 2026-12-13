from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestRecordChat(WebTestCase):
    modules = ['cassini', 'office']

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            Chat = pool.get('office.chat')
            Action = pool.get('ir.action.act_window')
            Menu = pool.get('ir.ui.menu')
            action, = Action.search([('res_model', '=', 'office.chat')])
            Menu.create([{'name': 'Team chats', 'action': str(action)}])
            chat, = Chat.create([{
                        'name': 'Planning',
                        'users': [('add', [1])],
                        }])
            cls.resource = str(chat)
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Team chats', exact=True).click()
        page.get_by_text('Planning', exact=True).dblclick()
        chat = page.get_by_role('complementary', name='Chat')
        chat.get_by_label('Message').fill('Review the plan')
        with page.expect_response(
                lambda response: response.url.endswith('/post')) as post:
            chat.get_by_role('button', name='Send').click()
        self.assertEqual(post.value.status, 200, post.value.text())
        self.assertIn('Review the plan', post.value.text())
        expect(chat.get_by_role('log')).to_contain_text('Review the plan')
        page.reload(wait_until='domcontentloaded')
        expect(chat.get_by_role('log')).to_contain_text('Review the plan')
        chat.get_by_role('button', name='Close').click()
        expect(chat).not_to_be_visible()
        with Transaction().start(self.database, 1):
            messages = Pool().get('ir.chat.channel').get(self.resource)
            self.assertEqual(messages[-1]['audience'], 'internal')
            self.assertEqual(messages[-1]['content'], 'Review the plan')
