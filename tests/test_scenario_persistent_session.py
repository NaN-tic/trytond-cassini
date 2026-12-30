from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import ServerThread, browser


class TestPersistentSession(WebTestCase):
    modules = ['cassini']
    timeout = 20000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Group = pool.get('res.group')
            Menu = pool.get('ir.ui.menu')
            pool.get('res.user').create([{
                        'name': 'Other Cassini User',
                        'login': 'other-cassini-user',
                        'password': cls.password,
                        }])

            group, = Group.create([{
                        'name': 'Persistent Session Group',
                        }])
            action, = ActionWindow.create([{
                        'name': 'Persistent Session',
                        'res_model': 'res.group',
                        'domain': '[["id", "=", %d]]' % group.id,
                        'context': '{}',
                        'search_value': '[]',
                        }])
            Menu.create([{
                        'name': 'Persistent Session',
                        'action': str(action),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        start = f'{self.base_url}/{self.database}/cassini/'
        guest = page.request.get(start).text()
        self.login(page)
        expect(page.locator('#workspace')).to_be_attached()

        cookies = {
            cookie['name']: cookie
            for cookie in page.context.cookies()
            }
        self.assertNotIn('session_id', cookies.keys())
        marker = cookies['cassini_workspace']
        self.assertEqual(marker['path'], f'/{self.database}/cassini')
        self.assertTrue(marker['httpOnly'])
        self.assertTrue(marker['secure'])
        self.assertEqual(marker['sameSite'], 'Strict')
        session = cookies['tryton_session']
        self.assertEqual(session['path'], '/' + self.database)
        self.assertTrue(session['httpOnly'])
        self.assertTrue(session['secure'])
        self.assertEqual(session['sameSite'], 'Strict')

        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role(
            'button', name='Persistent Session', exact=True).click()
        expect(page.get_by_text(
                'Persistent Session Group', exact=True)).to_be_visible()
        expect(page.locator('.vs-tab')).to_have_count(1)

        # Simulate the OS launching the installed app without sending the
        # Strict cookie on the first navigation only.
        page.goto('about:blank')
        app = page.context.new_page()
        app.add_init_script("Object.defineProperty(navigator, 'standalone', {value: true})")
        app.route(start, lambda route: route.fulfill(
                content_type='text/html', body=guest), times=1)
        app.goto(start, wait_until='commit')
        app.wait_for_url(start + 'app')
        expect(app.get_by_text('Persistent Session Group', exact=True)).to_be_visible()
        app.close()

        self.server.stop()
        self.server = ServerThread(self.app)
        self.server.start()
        page.goto(
            f'{self.base_url}/{self.database}/cassini/app',
            wait_until='domcontentloaded')

        expect(page.locator('.vs-app')).to_be_visible()
        expect(page.locator('.vs-login-page')).to_have_count(0)
        expect(page.locator('.vs-tab')).to_have_count(1)
        expect(page.get_by_text(
                'Persistent Session Group', exact=True)).to_be_visible()

        page.get_by_text('Persistent Session Group', exact=True).dblclick()
        name = page.locator('[data-field="name"] input')
        with page.expect_response('**/field/name'):
            name.fill('Unsaved group')
            name.blur()

        other = page.context.browser.new_context(locale='en-US')
        try:
            device = other.new_page()
            self.login(device)
            expect(device.locator('#workspace')).to_be_attached()
            expect(device.locator('.vs-tab')).to_have_count(0)

            device.set_viewport_size({'width': 360, 'height': 780})
            expect(device.locator('#workspace')).to_have_attribute('data-compact', 'true')
            device.get_by_role('button', name='User menu').click()
            device.get_by_role('menuitem', name='Sessions').click()
            dialog = device.get_by_role('dialog', name='Sessions')
            expect(dialog).to_contain_text('Persistent Session')
            expect(dialog).to_contain_text('Firefox')
            dialog.get_by_role('button', name='Restore tabs').click()
            copy = device.locator('[data-field="name"] input')
            expect(copy).to_have_value('Unsaved group')
            device.get_by_role('button', name='Unlock', exact=True).click()
            expect(copy).to_be_editable()
            with device.expect_response('**/field/name'):
                copy.fill('Independent copy')
                copy.blur()
            device.reload()
            expect(copy).to_have_value('Independent copy')

            # A second restore adds only new tabs and keeps local edits.
            page.get_by_role('button', name='User menu').click()
            page.get_by_role('menuitem', name='All notifications').click()
            expect(page.locator('.vs-tab')).to_have_count(2)
            device.get_by_role('button', name='User menu').click()
            device.get_by_role('menuitem', name='Sessions').click()
            expect(dialog).to_contain_text('Notifications')
            expect(dialog).not_to_contain_text('Persistent Session')
            dialog.get_by_role('button', name='Restore tabs').click()
            expect(device.locator('.vs-tab')).to_have_count(2)
            device.locator('.vs-tab-active .vs-tab-close').click()
            expect(copy).to_have_value('Independent copy')
            page.locator('.vs-tab-active .vs-tab-close').click()
            expect(name).to_have_value('Unsaved group')

            # A different account cannot claim the original workspace,
            # even if this browser still has the original signed marker.
            other.clear_cookies()
            other.add_cookies([marker])
            self.login(device, username='other-cassini-user')
            expect(device.locator('#workspace')).to_be_attached()
            expect(device.locator('.vs-tab')).to_have_count(0)
            response = device.request.post(
                f'{self.base_url}/{self.database}/cassini/shell/transfer-tab', form={
                    'workspace': page.locator('#workspace').get_attribute('data-workspace'),
                    'destination': device.locator('#workspace').get_attribute('data-workspace'),
                    'tab': page.locator('.vs-tab').get_attribute('data-tab-id'),
                    })
            self.assertEqual(response.status, 403)
            device.get_by_role('button', name='User menu').click()
            device.get_by_role('menuitem', name='Sessions').click()
            expect(dialog).to_contain_text(
                'No other sessions have tabs to restore.')
            expect(dialog.get_by_role(
                'button', name='Restore tabs')).to_have_count(0)
        finally:
            other.close()

        # Duplicate a working URL in the same authenticated browser. The
        # draft is copied once and subsequent edits must stay independent.
        duplicate = page.context.new_page()
        duplicate.goto(page.locator('.vs-tab-active .vs-tab-title').evaluate(
            "button => new URL(button.getAttribute('hx-post'), location.href).href"))
        duplicate.wait_for_url('**/cassini/w/*/app')
        duplicate_name = duplicate.locator('[data-field="name"] input')
        expect(duplicate_name).to_have_value('Unsaved group')
        with duplicate.expect_response('**/field/name'):
            duplicate_name.fill('Separate draft')
            duplicate_name.blur()
        duplicate.reload()
        expect(duplicate_name).to_have_value('Separate draft')
        page.reload()
        expect(name).to_have_value('Unsaved group')
        # Playwright cannot drag across pages. Carry the browser drag data
        # between the two documents and exercise both real event handlers.
        payload = duplicate.locator('.vs-tab-title').evaluate("""title => {
            const dataTransfer = new DataTransfer();
            title.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer}));
            return dataTransfer.getData('application/x-cassini-tab');
        }""")
        self.assertTrue(payload)
        target = page.locator('#workspace-tabs .vs-tab')
        drag = """(tab, [payload, type, side]) => {
            const dataTransfer = new DataTransfer();
            dataTransfer.setData('application/x-cassini-tab', payload);
            const rect = tab.getBoundingClientRect();
            tab.dispatchEvent(new DragEvent(type, {
                clientX: rect.left + rect.width * side,
                bubbles: true, cancelable: true, dataTransfer}));
        }"""
        target.evaluate(drag, [payload, 'dragover', .75])
        expect(page.locator('.vs-tab.vs-insert-right')).to_be_visible()
        target.evaluate(drag, [payload, 'dragleave', .75])
        expect(page.locator('.vs-tab.vs-insert-right')).to_have_count(0)
        target.evaluate(drag, [payload, 'dragover', .25])
        expect(page.locator('.vs-tab.vs-insert-left')).to_be_visible()
        pending = []
        page.route('**/shell/transfer-tab', pending.append, times=1)
        with page.expect_request('**/shell/transfer-tab'):
            target.evaluate(drag, [payload, 'drop', .25])
        progress = page.get_by_role('status').filter(has_text='Moving tab…')
        sending = duplicate.get_by_role('status').filter(has_text='Moving tab…')
        expect(progress).to_be_visible()
        expect(sending).to_be_visible()
        pending.pop().fulfill(status=409)
        expect(progress).to_have_count(0)
        expect(sending).to_have_count(0)
        expect(duplicate_name).to_have_value('Separate draft')
        with page.expect_response('**/shell/transfer-tab') as moved:
            target.evaluate(drag, [payload, 'drop', .25])
        self.assertEqual(moved.value.status, 200)
        expect(duplicate.locator('.vs-tab')).to_have_count(0)
        expect(page.locator('.vs-tab')).to_have_count(2)
        expect(target.first.locator('.vs-tab-title')).to_have_attribute(
            'aria-selected', 'true')
        expect(page.locator('.vs-tab-drop')).to_have_count(0)
        expect(progress).to_have_count(0)
        expect(sending).to_have_count(0)
        expect(name).to_have_value('Separate draft')
        duplicate.reload()
        expect(duplicate.locator('.vs-tab')).to_have_count(0)
        page.reload()
        expect(name).to_have_value('Separate draft')
        # The browser tab bar opens the URI advertised by dragstart.
        # Follow it in a fresh page without an opener or session storage.
        link = page.locator('.vs-tab-active .vs-tab-title').evaluate("""title => {
            const dataTransfer = new DataTransfer();
            title.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer}));
            title.dispatchEvent(new DragEvent('dragend', {bubbles: true, dataTransfer}));
            return dataTransfer.getData('text/uri-list');
        }""")
        self.assertRegex(link, r'/cassini/app#detach-tab-[0-9a-f]{32}$')
        detached = page.context.new_page()
        detached.route('**/shell/blank', pending.append, times=1)
        with detached.expect_request('**/shell/blank'):
            detached.goto(link)
        opening = detached.get_by_role('status').filter(has_text='Moving tab…')
        expect(opening).to_be_visible()
        with detached.expect_response('**/shell/transfer-tab') as transfer:
            pending.pop().continue_()
        self.assertEqual(transfer.value.status, 200)
        expect(detached.locator('.vs-tab')).to_have_count(1)
        expect(opening).to_have_count(0)
        detached_name = detached.locator('[data-field="name"] input')
        expect(detached_name).to_have_value('Separate draft')
        expect(page.locator('.vs-tab')).to_have_count(1)
        expect(name).to_have_value('Unsaved group')
        detached.reload()
        expect(detached_name).to_have_value('Separate draft')
        detached.locator('.vs-tab-close').click()
        detached.get_by_role('button', name='Close without saving', exact=True).click()
        expect(detached.locator('.vs-tab')).to_have_count(0)
        detached.close()
        duplicate.close()

        cookie = next(
            cookie for cookie in page.context.cookies()
            if cookie['name'] == 'tryton_session')
        token = cookie['value'].rsplit(':', 2)[-1]
        with Transaction().start(self.database, 1) as transaction:
            Session = Pool().get('ir.session')
            Session.write(Session.search([('key', '=', token)]), {
                    'ip_address': '192.0.2.1',
                    })
            transaction.commit()

        page.locator('[data-panel-option="menu"]').click()
        expect(page).to_have_url(
            f'{self.base_url}/{self.database}/cassini/login')
        expect(page.get_by_role(
                'textbox', name='Username')).to_be_visible()
        expect(page.locator('.vs-app')).to_have_count(0)
        expect(page.locator('.vs-tab')).to_have_count(0)

        self.login(page)
        expect(page.locator('.vs-tab')).to_have_count(1)
        expect(name).to_have_value('Unsaved group')
        cookies = {c['name']: c for c in page.context.cookies()}
        self.assertNotEqual(
            cookies['cassini_workspace']['value'], marker['value'])
        with Transaction().start(self.database, 1) as transaction:
            Pool().get('ir.session').remove(
                cookies['tryton_session']['value'].rsplit(':', 2)[-1])
            sao_token = Pool().get('ir.session').new({
                    'ip_address': '127.0.0.1',
                    })
            transaction.commit()
        page.context.add_cookies([{
                    'name': 'tryton_session',
                    'value': '%s:1:%s' % (self.user, sao_token),
                    'domain': 'localhost',
                    'path': '/' + self.database,
                    'httpOnly': True,
                    'secure': True,
                    'sameSite': 'Strict',
                    }])
        page.goto(
            f'{self.base_url}/{self.database}/cassini/app',
            wait_until='domcontentloaded')
        expect(page.locator('.vs-app')).to_be_visible()
        expect(page.locator('.vs-login-page')).to_have_count(0)
        self.assertNotIn(
            'session_id', {
                cookie['name'] for cookie in page.context.cookies()})

        expect(name).to_have_value('Unsaved group')
        page.get_by_role('button', name='User menu').click()
        page.get_by_role('menuitem', name='Logout').click()
        expect(page.get_by_role(
            'textbox', name='Username')).to_be_visible()
        page.add_init_script("Object.defineProperty(navigator, 'standalone', {value: true})")
        page.goto(f'{self.base_url}/{self.database}/cassini/', wait_until='commit')
        page.wait_for_url('**/cassini/login')
        expect(page.locator('#username')).to_be_visible()
        self.assertNotIn('cassini_workspace', {
                cookie['name'] for cookie in page.context.cookies()})
        self.assertNotIn('tryton_session', {
                cookie['name'] for cookie in page.context.cookies()})
        with Transaction().start(self.database, 1):
            Session = Pool().get('ir.session')
            self.assertEqual(Session.search_count([('key', '=', sao_token)]), 0)
