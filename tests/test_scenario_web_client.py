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
        expect(page.get_by_role('heading')).to_have_count(0)
        logo = page.get_by_role('img', name='NaN-tic')
        expect(logo).to_be_visible()
        box = logo.bounding_box()
        self.assertAlmostEqual(box['x'] + box['width'] / 2,
            page.viewport_size['width'] / 2, delta=1)
        page.locator('#username').fill(self.user)
        page.get_by_role('button', name='Sign in').click()
        page.locator('#password').fill(self.password)
        sign_in = page.get_by_role('button', name='Sign in')
        sign_in.hover()
        sign_in_colors = sign_in.evaluate(
            '''element => ({
                background: getComputedStyle(element).backgroundColor,
                foreground: getComputedStyle(element).color,
            })''')
        self.assertNotEqual(
            sign_in_colors['foreground'], sign_in_colors['background'])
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
        global_search_width = global_search.evaluate(
            'input => input.getBoundingClientRect().width')
        global_search.focus()
        page.wait_for_function(
            '''width => document.querySelector(
                '[data-global-search-input]').getBoundingClientRect().width
                > width + 10''', arg=global_search_width)
        expect(global_search).to_be_focused()
        self.assertGreater(
            global_search.bounding_box()['width'], global_search_width + 5)
        trigger = page.get_by_role('button', name='User menu')
        expect(trigger.locator(
            '.vs-user-avatar > span:not(.vs-notification-badge)')).to_have_text('A')
        trigger.click()
        status = trigger.locator('.vs-user-name')
        expect(status).to_be_visible()
        expect(page.locator('.vs-notification-badge')).to_have_text('11')
        menu = page.locator('#user-menu-host > .vs-user-menu')
        items = menu.locator('.vs-notification-label:visible')
        desktop = page.viewport_size
        page.set_viewport_size({'width': 1280, 'height': 900})
        expect(items).to_have_count(10)
        page.set_viewport_size({'width': 1280, 'height': 400})
        expect(items.nth(9)).to_be_hidden()
        self.assertTrue(menu.evaluate(
            'menu => menu.scrollHeight <= menu.clientHeight'))
        expect(menu.get_by_role(
            'menuitem', name='Preferences')).to_be_in_viewport()
        expect(items.first).to_have_text('Cassini notification')
        page.set_viewport_size(desktop)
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
        expect(page.locator('.vs-preferences-dialog')).to_have_js_property(
            'offsetTop', 32)
        expect(page.locator('.vs-tab')).to_have_count(0)
        page.get_by_role('button', name='Cancel').click()

        global_search.evaluate(
            'element => { window.cassiniGlobalSearch = element; }')
        global_search.fill('Cassini')
        expect(page.locator('.vs-search-results')).to_be_visible()
        search_input_box = global_search.bounding_box()
        search_popup_box = page.locator(
            '.vs-search-results').bounding_box()
        self.assertAlmostEqual(
            search_popup_box['x'], search_input_box['x'], delta=1)
        long_result = page.locator(
            '.vs-search-result',
            has_text=(
                'Cassini Groups With A Deliberately Long Suggestion'))
        expect(long_result).to_be_visible()
        result_icon = long_result.locator('.vs-search-result-icon')
        expect(result_icon).to_be_visible()
        self.assertLess(
            result_icon.bounding_box()['x'],
            long_result.locator('.vs-search-result-name').bounding_box()['x'])
        expect(page.locator('.vs-search-result-model')).to_have_count(0)
        self.assertEqual(
            long_result.evaluate(
                'element => getComputedStyle(element).whiteSpace'),
            'nowrap')
        self.assertGreater(
            page.locator('.vs-search-results').bounding_box()['width'],
            global_search.bounding_box()['width'])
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
