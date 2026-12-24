import json
from time import time_ns
from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.exceptions import LoginException
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestLoginChallenge(WebTestCase):
    modules = ['cassini']

    @browser()
    def test(self, page: Page):
        with Transaction().start(self.database, 0) as transaction:
            User = Pool().get('res.user')
            public, = User.create([{'login': 'cassini-public', 'name': 'Public'}])
            transaction.commit()
        # The context for the login page is independent of the user signing in.
        with patch('trytond.modules.cassini.routes.config') as config:
            config.getint.return_value = public.id
            config.getboolean.return_value = False
            with patch.object(User, '_get_preferences',
                    wraps=User._get_preferences) as preferences:
                page.goto(
                    f'{self.base_url}/{self.database}/cassini/',
                    wait_until='domcontentloaded',
                    timeout=self.navigation_timeout)
                self.assertIn(public.id, [
                        call.args[0].id for call in preferences.call_args_list])
        page.route('**/webauthn/desktop/status?*',
            lambda route: route.fulfill(json={'status': 'expired'}))
        page.route('**/webauthn/desktop/cancel',
            lambda route: route.fulfill(json={'status': 'cancelled'}))
        expect(page.locator('input[type="password"]')).to_have_count(0)
        page.locator('#username').fill(self.user)
        code = LoginException('otp', 'Verification code', type='char')
        with patch.object(User, 'get_login', side_effect=code) as login:
            page.get_by_role('button', name='Sign in').click()
            expect(page.get_by_label('Verification code')).to_be_visible()
            login.assert_called_once_with(self.user, {})
            expect(page.locator('input[type="password"]')).to_have_count(0)
        change_user = page.get_by_role('link', name='Change username')
        change_user.click()
        page.locator('#username').fill(self.user)
        page.get_by_role('button', name='Sign in').click()
        password = page.locator('#password')
        password.fill('incorrect-password')
        page.get_by_role('button', name='Sign in').click()
        expect(page.get_by_role('alert')).to_have_text(
            'The user or password is incorrect.')
        expect(password).to_have_value('')
        expect(password).to_be_focused()
        expect(page.locator('[name="username"]')).to_have_value(self.user)
        change_user.click()
        expect(page.locator('#username')).to_be_visible()
        expect(password).to_have_count(0)
        page.locator('#username').fill(self.user)
        page.get_by_role('button', name='Sign in').click()
        password.fill(self.password)
        challenge = LoginException('webauthn', json.dumps({
                    'prompt': 'Register your authenticator',
                    'qr_url': ('data:image/svg+xml,'
                        '<svg xmlns="http://www.w3.org/2000/svg" '
                        'viewBox="0 0 260 260"/>'),
                    'desktop_token': 'test-token',
                    }), type='webauthn_registration')
        with patch.object(User, 'get_login', side_effect=challenge):
            page.get_by_role('button', name='Sign in').click()
            prompt = page.get_by_text('Register your authenticator')
            expect(prompt).to_be_visible()
            expect(page.get_by_role('alert')).to_be_visible()
            expect(page.locator('[name="password"]')).to_have_count(0)
            expect(page.get_by_role(
                'button', name='Use this browser')).to_be_disabled()
            qr = page.get_by_role('img', name='WebAuthn QR code')
            expect(qr).to_be_visible()
            page.emulate_media(color_scheme='dark')
            expect(qr).to_have_css('background-color', 'rgb(255, 255, 255)')
            page.emulate_media(color_scheme='light')
            viewport = page.viewport_size
            for width in (1280, 360):
                page.set_viewport_size({'width': width, 'height': 800})
                expect(prompt).to_have_css('text-align', 'center')
                box = qr.bounding_box()
                self.assertAlmostEqual(
                    box['x'] + box['width'] / 2, width / 2, delta=1)
            page.set_viewport_size(viewport)
            page.get_by_role('link', name='Cancel').click()
        page.locator('#username').fill(self.user)
        page.get_by_role('button', name='Sign in').click()
        page.locator('#password').fill(self.password)
        page.get_by_role('button', name='Sign in').click()
        self.wait_for_app(page)
        page.emulate_media(color_scheme='dark')
        expect(page.locator('html')).to_have_attribute('data-theme', 'dark')
        page.emulate_media(color_scheme='light')
        expect(page.locator('html')).to_have_attribute('data-theme', 'light')
        page.get_by_role('button', name='User menu').click()
        expect(page.locator('.vs-switch-dark')).to_be_visible()
        expect(page.locator('.vs-switch-light')).to_be_hidden()
        page.get_by_role(
            'menuitem', name='Switch light/dark mode').click()
        expect(page.locator('html')).to_have_attribute('data-theme', 'dark')
        expect(page.locator('.htmx-request')).to_have_count(0)
        page.evaluate('document.activeElement.blur()')
        loaded = page.locator('meta[name="cassini-loaded"]')
        before = loaded.get_attribute('content')
        page.evaluate('window.originalDocument = document')
        with patch('trytond.modules.cassini.state.SERVER_STARTED',
                time_ns() // 1_000_000):
            with page.expect_response('**/cassini/app'):
                page.evaluate(
                    "document.dispatchEvent(new Event('visibilitychange'))")
            expect(loaded).not_to_have_attribute('content', before)
        self.assertTrue(page.evaluate('window.originalDocument === document'))
        expect(page.locator('#cassini')).to_be_visible()
        expect(page.locator('html')).to_have_attribute('data-theme', 'dark')
