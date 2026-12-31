from time import time_ns
from unittest.mock import patch

import trytond.config as config
from trytond.modules.cassini import state
from trytond.modules.cassini.engine import CassiniEngine
from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestFormSwitchLoading(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Export = pool.get('ir.export')
            Group = pool.get('res.group')
            Menu = pool.get('ir.ui.menu')

            first, second = Group.create([
                    {'name': 'Cassini Form Loading A'},
                    {'name': 'Cassini Form Loading B'},
                    ])
            Export.set({
                    'name': 'Cassini Toolbar Export',
                    'resource': 'res.group',
                    'export_fields': [{'name': 'name'}],
                    })
            action, = ActionWindow.create([{
                        'name': 'Cassini Form Loading',
                        'res_model': 'res.group',
                        'domain': '[["id", "in", [%d, %d]]]' % (
                            first.id, second.id),
                        'context': '{}',
                        'search_value': '[]',
                        }])
            Menu.create([{
                        'name': 'Cassini Form Loading',
                        'action': str(action),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role(
            'button', name='Cassini Form Loading', exact=True).click()

        with page.expect_response(
                lambda response: '/select?row=true' in response.url) \
                as response_info:
            page.get_by_text('Cassini Form Loading A', exact=True).click()
        response_markup = response_info.value.text()
        self.assertNotIn('vs-search-toolbar', response_markup)
        self.assertIn(
            'hx-swap-oob="outerHTML:#toolbar-actions-state-',
            response_markup)
        print_menu = page.locator(
            'details.vs-action-popup[data-action-category="print"]')
        for category in ('action', 'relate', 'print'):
            control = page.locator(
                f'.vs-toolbar-secondary [data-action-category="{category}"] > summary')
            control.hover()
            expect(control).to_have_css('border-left-width', '1px')
            self.assertTrue(control.evaluate('''button => {
                const style = getComputedStyle(button);
                const rect = button.getBoundingClientRect();
                return style.borderLeftColor === style.borderRightColor &&
                    [rect.left + .5, rect.right - .5].every(x =>
                        button.contains(document.elementFromPoint(
                            x, rect.top + rect.height / 2)));
            }'''))
        print_button = print_menu.locator('summary')
        hover_color = print_button.evaluate('el => getComputedStyle(el).borderLeftColor')
        print_button.press('Shift+Tab')
        related = page.locator('[data-action-category="relate"] > summary')
        expect(related).to_be_focused()
        expect(related).to_have_css('border-left-color', hover_color)
        print_button.click()
        expect(print_menu.get_by_role(
                'menuitem', name='Cassini Toolbar Export')).to_be_visible()
        window_menu = page.locator('details.vs-window-menu')
        window_menu.locator('.vs-window-title').click()
        expect(window_menu.get_by_role(
                'menuitem', name='Cassini Toolbar Export')).to_have_count(0)
        tabs = page.locator('#workspace-tabs').element_handle()
        page.get_by_label('Switch view').click()
        expect(page.get_by_text(
            'Cassini Form Loading A', exact=True)).to_be_visible()
        name = page.locator('[data-field="name"] input')
        name.focus()
        with page.expect_response(
                lambda response: response.url.endswith('/record/next')):
            name.press('Control+ArrowDown')
        expect(page.locator('[data-field="name"] input')).to_have_value(
            'Cassini Form Loading B')

        self.assertTrue(tabs.evaluate('element => element.isConnected'))
        with Transaction().start(self.database, 1) as transaction:
            Group = Pool().get('res.group')
            group, = Group.search([('name', '=', 'Cassini Form Loading B')])
            Group.write([group], {'name': 'Changed in another session'})
            transaction.commit()
        expect(page.locator('.htmx-request')).to_have_count(0)
        expect(page.locator('#active-panel > .vs-screen')).to_have_attribute(
            'data-initial-focus', 'false')
        with page.expect_response(
                lambda response: response.url.endswith('/reload')) as refresh:
            page.evaluate('''() => {
                document.activeElement.blur();
                document.dispatchEvent(new Event("visibilitychange"));
            }''')
        self.assertEqual(refresh.value.status, 200)
        expect(name).to_have_value('Changed in another session')
        expect(page.locator('.htmx-request')).to_have_count(0)
        expect(page.locator('#active-panel > .vs-screen')).to_have_attribute(
            'data-initial-focus', 'false')
        with page.expect_response(
                lambda response: response.url.endswith('/reload')) as refresh:
            page.evaluate('''() => {
                document.activeElement.blur();
                document.dispatchEvent(new Event("visibilitychange"));
            }''')
        self.assertEqual(refresh.value.status, 204)

        # Saving and refreshing a single form must keep its neighbours.
        previous = page.get_by_role('button', name='Previous record', exact=True)
        following = page.get_by_role('button', name='Next record', exact=True)
        previous.click()
        expect(name).to_have_value('Cassini Form Loading A')
        user_menu = page.get_by_role('button', name='User menu')
        auto_lock = page.get_by_role('switch', name='Auto-Lock')
        unlock = page.get_by_role('button', name='Unlock', exact=True)
        lock = page.get_by_role('button', name='Lock', exact=True)
        user_menu.click()
        expect(auto_lock).not_to_be_checked()
        auto_lock.click()
        expect(auto_lock).to_be_checked()
        user_menu.click()
        expect(name).to_be_disabled()
        expect(page.get_by_role('button', name='New', exact=True)).to_be_enabled()
        unlock.click()
        expect(name).to_be_editable()
        name.press('Control+A')
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            name.press_sequentially('Edited group')
        lock.click()
        expect(name).to_be_disabled()
        expect(name).to_have_value('Edited group')
        unlock.click()
        page.get_by_role('button', name='Save', exact=True).click()
        expect(name).to_be_disabled()
        expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
        expect(following).to_be_enabled()
        following.click()
        expect(name).to_have_value('Changed in another session')
        with page.expect_response(
                lambda response: response.url.endswith('/reload')):
            page.get_by_role('button', name='Reload/Undo', exact=True).click()
        expect(name).to_have_value('Changed in another session')
        previous.click()
        expect(name).to_have_value('Edited group')
        following.click()
        expect(name).to_have_value('Changed in another session')

        expect(unlock).to_be_visible()
        new = page.get_by_role('button', name='New', exact=True)
        new.click()
        expect(new).to_be_disabled()
        expect(lock).to_be_visible()
        expect(name).to_be_editable()
        expect(name).to_have_value('')
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            name.press_sequentially('Discard me')
        page.get_by_role('button', name='Discard changes', exact=True).click()
        page.get_by_role('button', name='Discard', exact=True).click()
        expect(name).to_have_value('Changed in another session')
        expect(name).to_be_disabled()
        expect(new).to_be_enabled()
        user_menu.click()
        auto_lock.click()
        expect(auto_lock).not_to_be_checked()
        user_menu.click()
        expect(unlock).to_have_count(0)
        expect(name).to_be_editable()
        previous.click()
        expect(name).to_have_value('Edited group')

        desktop = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 844})
        expect(name).to_be_disabled()
        expect(unlock).to_be_visible()
        page.set_viewport_size(desktop)
        expect(name).to_be_editable()
        expect(unlock).to_have_count(0)

        # No conversation is open. Losing the bus alone must not reload.
        self.addCleanup(config.set, 'bus', 'allow_subscribe',
            config.get('bus', 'allow_subscribe'))
        config.set('bus', 'allow_subscribe', 'True')
        subscriptions = []
        page.route('**/bus', lambda route: subscriptions.append(route))
        with page.expect_request('**/bus'):
            page.reload(wait_until='domcontentloaded')
        expect(name).to_have_value('Edited group')
        loaded = page.locator('meta[name="cassini-loaded"]')
        before = loaded.get_attribute('content')
        with page.expect_request('**/bus'), page.expect_response(
                '**/cassini/version'):
            subscriptions.pop().abort()
        expect(loaded).to_have_attribute('content', before)
        with page.expect_response('**/cassini/version'):
            subscriptions.pop().fulfill(json={'channel': None, 'message': None})
        expect(loaded).to_have_attribute('content', before)
        subscription = subscriptions.pop()
        client = 'client:' + page.locator('#cassini').get_attribute('data-bus-client')
        self.assertEqual(subscription.request.post_data_json['channels'],
            ['notification:1', client])
        badge = page.locator('.vs-notification-badge')
        for channel, message in [
                ('notification:1', {'type': 'user-notification', 'count': 2,
                        'content': ['New assignment']}),
                ('user:1', {'type': 'notification', 'title': 'Task', 'body': 'Done'}),
                (client, {'type': 'notification', 'title': 'Import complete'}),
                ('notification:1', {'type': 'user-notification', 'count': 0,
                        'content': []})]:
            with page.expect_request('**/bus'):
                subscription.fulfill(json={'channel': channel,
                        'message': dict(message, message_id=channel + str(message.get('count')))})
            if message.get('count') == 0:
                expect(badge).to_have_count(0)
            else:
                expect(badge).to_have_text('2')
                expect(page.locator('#notifications')).to_contain_text(
                    message.get('title', 'New assignment'))
            subscription = subscriptions.pop()

        # No interaction and no response from the new long poll. The web
        # worker is still unavailable on the first reconnect attempt.
        page.route('**/cassini/version', lambda route: route.abort(), times=1)
        with patch.object(state, 'SERVER_STARTED', time_ns() // 1_000_000):
            with page.expect_request('**/bus'):
                subscription.abort()
            expect(loaded).not_to_have_attribute('content', before, timeout=10000)
            expect(name).to_have_value('Edited group')
            before = loaded.get_attribute('content')
            subscription = subscriptions.pop()

        original = CassiniEngine._form_view

        def updated_view(engine, Model, view_id):
            view = dict(original(engine, Model, view_id))
            view['arch'] = view['arch'].replace('</form>',
                '<label string="Updated view"/></form>')
            return view

        with patch.object(state, 'SERVER_STARTED', time_ns() // 1_000_000), patch.object(
                CassiniEngine, '_form_view', updated_view):
            name.fill('Unfinished draft')
            page.evaluate('window.originalDocument = document')
            # The old screen stays interactive while the request is in
            # flight. A stale response must not erase the next keystrokes.
            def continue_editing(route):
                stale = route.fetch()
                name.fill('Unfinished draft continued')
                name.evaluate('field => field.setSelectionRange(2, 6)')
                route.fulfill(response=stale)

            page.route('**/cassini/app', continue_editing, times=1)
            # A normal empty long poll must also carry the startup time.
            with patch('trytond.bus.Bus.subscribe',
                    return_value={'channel': None, 'message': None}):
                response = subscription.fetch()
            self.assertEqual(response.status, 200)
            self.assertEqual(int(response.headers['x-cassini-started']), state.SERVER_STARTED)
            subscription.fulfill(response=response)
            expect(page.get_by_text('Updated view')).to_be_visible()
            self.assertEqual(name.evaluate(
                'field => [field.selectionStart, field.selectionEnd]'), [2, 6])
            self.assertTrue(page.evaluate('window.originalDocument === document'))
            expect(loaded).not_to_have_attribute('content', before)
            expect(name).to_have_value('Unfinished draft continued')
            expect(name).to_be_focused()
            expect(page.get_by_role(
                'button', name='Save', exact=True)).to_be_enabled()
            with Transaction().start(self.database, 1):
                Group = Pool().get('res.group')
                self.assertEqual(Group.search([
                    ('name', 'like', 'Unfinished draft%')]), [])

        # A field request may hit the downtime. Recover the draft even
        # when only the HTTP probe sees the next startup.
        page.route('**/field/name', lambda route: route.abort(), times=2)
        with page.expect_event('requestfailed',
                lambda request: request.url.endswith('/field/name')):
            name.fill('Edited while offline')
        with patch.object(state, 'SERVER_STARTED', time_ns() // 1_000_000):
            # Simulate a deployment with a new client asset version too.
            # A previous in-place upgrade left absolute stylesheet URLs.
            page.evaluate('''() => {
                window.originalStyle = document.querySelector(
                    'link[href*="/cassini-static/tailwind-output.css"]');
                for (const link of document.querySelectorAll(
                        'link[rel="stylesheet"][href^="/cassini-static/"]')) {
                    link.href = link.href;
                }
            }''')

            def new_client(route):
                response = route.fetch()
                route.fulfill(response=response, body=response.text().replace(
                    state.CLIENT_VERSION, 'test-upgrade').replace(
                        state.ASSET_VERSIONS['app.js'], 'test-script').replace(
                        state.ASSET_VERSIONS['app.css'], 'test-style'))

            page.route('**/app.css?v=test-style', lambda route: route.fulfill(
                    content_type='text/css', body=state.ASSETS['app.css']
                    + b'\n#cassini { outline-offset: 7px; }'))
            page.route('**/cassini/app', new_client, times=1)
            with page.expect_response('**/app.js?v=test-script'):
                page.evaluate('window.dispatchEvent(new Event("online"))')
            expect(page.locator('meta[name="cassini-version"]')).to_have_attribute(
                'content', 'test-upgrade')
            self.assertTrue(page.evaluate('window.originalDocument === document'))
            self.assertTrue(page.evaluate('window.originalStyle.isConnected'))
            expect(page.locator('#cassini')).to_have_css('outline-offset', '7px')
            expect(page.locator(
                    'link[href*="/cassini-static/app.css"]')).to_have_count(1)
            expect(page.locator('#vs-icon-blue')).to_have_count(1)
            expect(name).to_have_value('Edited while offline')
            expect(name).to_be_focused()
            expect(page.get_by_text('Updated view')).to_have_count(0)

            # The replacement client still processes edits and updates.
            with page.expect_response('**/field/name'):
                name.fill('Editing after the upgrade')
            expect(name).to_have_value('Editing after the upgrade')
            self.assertEqual(page.locator(
                'script[src*="/cassini-static/app.js"]').count(), 1)
