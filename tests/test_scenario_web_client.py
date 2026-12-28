from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestWebClient(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Group = pool.get('res.group')
            Menu = pool.get('ir.ui.menu')
            Notification = pool.get('res.notification')

            action, = ActionWindow.create([{
                        'name': 'Cassini Groups',
                        'res_model': 'res.group',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            Menu.create([{
                        'name': 'Cassini Groups',
                        'action': str(action),
                        }, {
                        'name': (
                            'Cassini Groups With A Deliberately Long '
                            'Suggestion'),
                        'action': str(action),
                        }])
            Group.create([{'name': 'Persistent Existing Group'}])
            Notification.create([{
                        'user': 1,
                        'label': f'Older notification {i}',
                        'description': 'Earlier activity',
                        } for i in range(10)] + [{
                        'user': 1,
                        'label': 'Cassini notification',
                        'description': 'Persistent notification menu',
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        page.goto(
            f'{self.base_url}/{self.database}/cassini/',
            wait_until='domcontentloaded')
        expect(page.get_by_role(
                'textbox', name='Username')).to_be_visible()
        page.locator('#username').fill(self.user)
        page.get_by_role('button', name='Sign in').click()
        page.locator('#password').fill(self.password)
        sign_in = page.get_by_role('button', name='Sign in')
        sign_in.click()
        page.locator('[data-panel-option="menu"]').click()

        expect(page.locator('.vs-app')).to_be_visible()
        expect(page.locator('#main-menu .vs-menu-title')).to_have_count(0)
        page.get_by_role(
            'button', name='Cassini Groups', exact=True).click()
        expect(page.get_by_text('Persistent Existing Group')).to_be_visible()

        page.get_by_role('button', name='New', exact=True).click()
        name = page.locator('[data-field="name"] input')
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            name.press_sequentially('Unsaved Group Survives Reload')
        expect(page.get_by_text('Unsaved changes')).to_be_visible()

        # Writing res.user automatically regenerates a missing avatar.
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            user = pool.get('res.user')(1)
            if user.avatars:
                pool.get('ir.avatar').delete(list(user.avatars))
            transaction.commit()
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    'Unsaved Group Survives Reload')
        expect(page.locator('.vs-tab')).to_have_count(1)

        page.get_by_role('button', name='Save', exact=True).click()
        expect(page.get_by_text('Unsaved changes')).not_to_be_visible()

        global_search = page.get_by_label('Global search')
        trigger = page.get_by_role('button', name='User menu')
        expect(trigger.locator(
            '.vs-user-avatar > span:not(.vs-notification-badge)')).to_have_text('A')
        trigger.click()
        status = trigger.locator('.vs-user-name')
        expect(status).to_be_visible()
        expect(page.locator('.vs-notification-badge')).to_have_text('11')
        menu = page.locator('#user-menu-host > .vs-user-menu')
        items = menu.locator('.vs-notification-label:visible')
        expect(items.first).to_have_text('Cassini notification')
        expect(page.get_by_text(
                'Cassini notification', exact=True)).to_be_visible()
        with page.expect_response(
                lambda response: response.url.endswith(
                    '/shell/user-close')):
            global_search.click()
        expect(page.locator('.vs-user-menu')).to_have_count(0)
        expect(status).not_to_be_visible()
        expect(page.get_by_role(
            'button', name='User menu')).to_have_attribute(
                'aria-expanded', 'false')

        page.get_by_role('button', name='User menu').click()
        expect(page.get_by_text(
                'Cassini notification', exact=True)).to_be_visible()
        page.get_by_text(
            'Cassini notification', exact=True).click()
        expect(page.locator('.vs-user-menu')).to_have_count(0)
        page.get_by_role('button', name='User menu').click()
        expect(page.locator('.vs-notification-badge')).to_have_text('10')
        preferences = page.get_by_role(
            'menuitem', name='Preferences', exact=True)
        expect(preferences.locator("svg.vs-icon")).to_be_visible()
        preferences.click()
        close_tabs = page.get_by_role(
            'alertdialog', name='Close all tabs?')
        expect(close_tabs).to_be_visible()
        close_tabs.get_by_role(
            'button', name='Close tabs and continue', exact=True).click()
        expect(page.locator('#preferences-title')).to_be_visible()
        expect(page.locator('.vs-tab')).to_have_count(0)
        page.get_by_role('button', name='Cancel').click()

        global_search.evaluate(
            'element => { window.cassiniGlobalSearch = element; }')
        global_search.fill('Cassini')
        expect(page.locator('.vs-search-results')).to_be_visible()
        search_results = page.locator('[data-global-search-result]')
        self.assertGreaterEqual(search_results.count(), 2)
        global_search.press('ArrowUp')
        expect(search_results.last).to_be_focused()
        page.keyboard.press('ArrowDown')
        expect(global_search).to_be_focused()
        global_search.press('ArrowDown')
        expect(search_results.first).to_be_focused()
        page.keyboard.press('ArrowDown')
        expect(search_results.nth(1)).to_be_focused()
        page.keyboard.press('ArrowUp')
        expect(search_results.first).to_be_focused()
        page.keyboard.press('ArrowUp')
        expect(global_search).to_be_focused()
        page.get_by_role('img', name='NaN-tic').click()
        expect(page.locator('.vs-search-results')).to_have_count(0)
        global_search.fill('Cassini Gr')
        expect(page.locator('.vs-search-results')).to_be_visible()
        expect(global_search).to_be_focused()
        self.assertTrue(global_search.evaluate(
                'element => element === window.cassiniGlobalSearch'))
        with page.expect_response(
                lambda response: '/global-search' in response.url):
            page.keyboard.type('oups', delay=20)
        expect(global_search).to_have_value('Cassini Groups')
        expect(global_search).to_be_focused()
        self.assertTrue(global_search.evaluate(
                'element => element === window.cassiniGlobalSearch'))
        with page.expect_response(
                lambda response: '/open/menu/' in response.url):
            page.locator(
                '.vs-search-result',
                has_text='Cassini Groups').first.click()
        expect(page.locator('.vs-search-results')).to_have_count(0)
        expect(global_search).to_have_value('')

        page.get_by_role('button', name='User menu').click()
        logout = page.get_by_role('menuitem', name='Logout')
        expect(logout.locator(
            'img[src$="tryton-exit.svg"]')).to_be_visible()
        expect(logout).to_have_text('')
        logout.click()
        expect(page.get_by_role(
                'textbox', name='Username')).to_be_visible()
