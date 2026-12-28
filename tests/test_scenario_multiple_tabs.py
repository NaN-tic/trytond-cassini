import re

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestMultipleTabs(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Menu = pool.get('ir.ui.menu')

            action, = ActionWindow.create([{
                        'name': 'Companies',
                        'res_model': 'res.group',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            Menu.create([{
                        'name': 'Companies',
                        'action': str(action),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        status = page.locator('.vs-connection-status')

        def lose_response(route):
            self.assertTrue(route.fetch().ok)
            route.abort()

        # The server already opened the panel. Retrying must leave it open.
        page.route('**/shell/menu', lose_response, times=1)
        page.locator('[data-panel-option="menu"]').click()
        expect(status).to_have_text('Trying to reconnect to the server…')
        expect(status).to_have_text('Connection restored.')
        expect(page.locator('#menu-tree')).to_be_visible()

        menu = page.get_by_role(
            'button', name='Companies', exact=True)
        # Permission errors are final.
        page.route('**/open/menu/*', lambda route: route.fulfill(
                status=403, body='Permission denied'), times=1)
        menu.click()
        expect(page.locator('.vs-notice-error')).to_have_text('Permission denied')
        expect(page.locator('.vs-reconnecting')).to_have_count(0)

        page.route('**/cassini/version', lambda route: route.fulfill(
                status=503), times=1)
        page.route('**/open/menu/*', lambda route: route.abort(), times=1)
        with page.expect_response('**/cassini/version') as first_probe:
            menu.click()
            expect(status).to_have_text('Trying to reconnect to the server…')
            expect(status).to_be_in_viewport()
        self.assertEqual(first_probe.value.status, 503)
        page.route('**/open/menu/*', lambda route: route.fulfill(
                status=502, body='<html>Gateway error</html>'), times=1)
        menu.click()
        expect(status).to_have_count(1)
        expect(status).to_have_text('Trying to reconnect to the server…')
        expect(status).to_have_text('Connection restored.')
        expect(page.locator('.vs-tab')).to_have_count(1)
        expect(page.get_by_text('Gateway error')).to_have_count(0)

        # A forced new tab cannot be replayed safely.
        page.route('**/open/menu/*', lose_response, times=1)
        menu.click(modifiers=['Control'])
        expect(status).to_have_text('Trying to reconnect to the server…')
        expect(status).to_contain_text('Check whether the action went through.')
        expect(page.locator('.vs-tab')).to_have_count(1)
        page.reload()
        expect(page.locator('.vs-tab')).to_have_count(2)
        page.locator('.vs-tab-close').last.click()
        expect(page.locator('.vs-tab')).to_have_count(1)
        opened = page.locator('#workspace-tabs .vs-tab')
        with page.expect_response('**/open/menu/*'):
            menu.click()
        expect(opened).to_have_count(1)
        menu.click(modifiers=['Control'])
        expect(opened).to_have_count(2)
        opened.first.locator('.vs-tab-title').click(modifiers=['Shift'])
        expect(opened).to_have_count(3)
        for count in (2, 1):
            opened.last.locator('.vs-tab-close').click()
            expect(opened).to_have_count(count)
        title = page.locator('.vs-window-title-text')
        expect(title).to_have_text('Companies')
        with page.expect_response(
                lambda response: '/record/new' in response.url):
            page.get_by_role('button', name='New', exact=True).click()
        first_name = page.locator('[data-field="name"] input')
        expect(first_name).to_be_visible()
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            first_name.press_sequentially('First unsaved tab')

        with page.expect_response(
                lambda response: '/open/menu/' in response.url):
            menu.click()
        expect(page.locator('.vs-tab')).to_have_count(2)
        with page.expect_response(
                lambda response: '/record/new' in response.url):
            page.get_by_role('button', name='New', exact=True).click()
        second_name = page.locator('[data-field="name"] input')
        expect(second_name).to_be_visible()
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            second_name.press_sequentially('Second unsaved tab')

        expect(page.locator('.vs-tab')).to_have_count(2)
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    'Second unsaved tab')

        titles = page.locator('#workspace-tabs .vs-tab-title')
        original = titles.first.get_attribute('hx-post')
        with page.expect_response('**/shell/move-tab'):
            titles.first.drag_to(titles.last)
        expect(titles.last).to_have_attribute('hx-post', original)
        expect(titles.first).to_have_attribute('aria-selected', 'true')
        page.reload(wait_until='domcontentloaded')
        expect(titles.last).to_have_attribute('hx-post', original)
        expect(second_name).to_have_value('Second unsaved tab')
        with page.expect_response('**/shell/move-tab'):
            titles.last.drag_to(titles.first)
        expect(titles.first).to_have_attribute('hx-post', original)
        first_tab = page.locator('.vs-tab-title').nth(0)
        first_url = first_tab.get_attribute('hx-post')
        first_location = re.compile(re.escape(first_url) + '#model=res.group$')
        with page.expect_response(
                lambda response: response.url.endswith(first_url)) as activation:
            first_tab.click()
        self.assertNotIn('#', activation.value.request.headers['hx-current-url'])
        expect(page).to_have_url(first_location)
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    'First unsaved tab')
        response = page.reload(wait_until='domcontentloaded')
        self.assertIn('no-store', response.headers['cache-control'])
        expect(page.locator('.vs-tab')).to_have_count(2)
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    'First unsaved tab')

        history_length = page.evaluate('history.length')
        with page.expect_response(
                lambda response: response.url.endswith(first_url)):
            first_tab.click()
        expect(first_name).to_have_value('First unsaved tab')
        self.assertEqual(page.evaluate('history.length'), history_length)

        page.locator('.vs-tab-title').nth(1).click(button='middle')
        dialog = page.get_by_role(
            'alertdialog', name='Unsaved changes')
        expect(dialog).to_be_visible()
        expect(dialog.get_by_text(
                'Second unsaved tab', exact=True)).to_be_visible()
        dialog.get_by_role(
            'button', name='Close without saving').click()
        expect(page.locator('.vs-tab')).to_have_count(1)

        # The previous history entry points to the discarded draft.
        # Passing it in either direction must keep the remaining draft.
        for navigate in (page.go_back, page.go_back, page.go_forward,
                page.go_forward):
            navigate()
            expect(page.locator('.vs-header')).to_be_visible()
            expect(page.locator('.vs-tab')).to_have_count(1)
            expect(first_name).to_have_value('First unsaved tab')
            expect(page).to_have_url(first_location)

        menu.click()
        expect(page.locator('.vs-tab')).to_have_count(2)
        page.locator('.vs-tab-title').first.click()
        expect(first_name).to_have_value('First unsaved tab')
        editor = first_name.element_handle()
        with page.expect_response(
                lambda response: response.url.endswith('/close')) as close:
            page.locator('.vs-tab-title').last.click(button='middle')
        self.assertEqual(close.value.status, 204)
        expect(page.locator('.vs-tab')).to_have_count(1)
        for panel in ('none', 'menu'):
            page.locator('[data-panel-option="menu"]').click()
            expect(page.locator('#cassini')).to_have_attribute(
                'data-panel', panel)
            self.assertTrue(editor.evaluate('input => input.isConnected'))
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('.vs-tab')).to_have_count(1)
        expect(first_name).to_have_value('First unsaved tab')

        # On small screens the menu replaces the workspace, preserving drafts.
        page.set_viewport_size({'width': 390, 'height': 844})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        panel_button = page.locator('[data-panel-option="menu"]')
        sidebar = page.locator('#main-menu')
        tabs = page.locator('#workspace-tabs')
        main = page.locator('.vs-main')
        expect(sidebar).to_be_hidden()
        expect(tabs).to_be_visible()
        expect(first_name).to_have_value('First unsaved tab')
        expect(title).to_be_hidden()
        trigger = tabs.locator('.vs-tab-active .vs-tab-actions')
        expect(trigger).to_be_visible()
        actions = page.locator('.vs-window-menu-list')
        trigger.click()
        expect(actions).to_be_visible()
        expect(trigger).to_have_attribute('aria-expanded', 'true')
        expect(actions.get_by_role('menuitem').first).to_have_text('Share tab')
        tabs.locator('.vs-tab-active .vs-tab-title').click()
        expect(actions).to_be_hidden()
        tabs.locator('.vs-tab-active .vs-tab-title').click()
        expect(actions).to_be_visible()
        page.keyboard.press('Escape')
        expect(trigger).to_be_focused()
        expect(actions).to_be_hidden()
        expect(first_name).to_have_value('First unsaved tab')
        panel_button.click()
        expect(panel_button).to_have_attribute('aria-pressed', 'true')
        expect(sidebar).to_be_visible()
        expect(tabs).to_be_hidden()
        expect(main).to_be_hidden()
        panel_button.click()
        expect(sidebar).to_be_hidden()
        expect(first_name).to_have_value('First unsaved tab')
        panel_button.click()
        menu.click()
        expect(sidebar).to_be_hidden()
        expect(main).to_be_visible()
        expect(tabs.locator('.vs-tab')).to_have_count(2)
        page.reload()
        expect(sidebar).to_be_hidden()
        expect(tabs).to_be_visible()
        page.locator('.vs-tab-active .vs-tab-title').click(button='middle')
        expect(first_name).to_have_value('First unsaved tab')
        page.locator('.vs-tab-close').click()
        page.get_by_role('button', name='Close without saving').click()
        expect(sidebar).to_be_visible()
        expect(main).to_be_hidden()
        expect(tabs).to_be_hidden()
