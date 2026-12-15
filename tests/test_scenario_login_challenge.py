import json
from time import time_ns
from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.exceptions import LoginException
from trytond.pool import Pool

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestLoginChallenge(WebTestCase):
    modules = ['cassini']

    @browser()
    def test(self, page: Page):
        page.goto(
            f'{self.base_url}/{self.database}/cassini/',
            wait_until='domcontentloaded')
        page.route('**/webauthn/desktop/status?*',
            lambda route: route.fulfill(json={'status': 'expired'}))
        page.route('**/webauthn/desktop/cancel',
            lambda route: route.fulfill(json={'status': 'cancelled'}))
        User = Pool(self.database).get('res.user')
        expect(page.locator('input[type="password"]')).to_have_count(0)
        page.locator('#username').fill(self.user)
        code = LoginException('otp', 'Verification code', type='char')
        with patch.object(User, 'get_login', side_effect=code) as login:
            page.get_by_role('button', name='Sign in').click()
            expect(page.get_by_label('Verification code')).to_be_visible()
            login.assert_called_once_with(self.user, {})
            expect(page.locator('input[type="password"]')).to_have_count(0)
        page.reload(wait_until='domcontentloaded')
        page.locator('#username').fill(self.user)
        page.get_by_role('button', name='Sign in').click()
        page.locator('#password').fill(self.password)
        challenge = LoginException('webauthn', json.dumps({
                    'prompt': 'Register your authenticator',
                    'qr_url': 'data:image/svg+xml,<svg/>',
                    'desktop_token': 'test-token',
                    }), type='webauthn_registration')
        with patch.object(User, 'get_login', side_effect=challenge):
            page.get_by_role('button', name='Sign in').click()
            expect(page.get_by_text(
                'Register your authenticator')).to_be_visible()
            expect(page.get_by_role('alert')).to_be_visible()
            expect(page.locator('[name="password"]')).to_have_count(0)
            expect(page.get_by_role(
                'button', name='Use this browser')).to_be_disabled()
            page.get_by_role('link', name='Cancel').click()
        page.locator('#username').fill(self.user)
        page.get_by_role('button', name='Sign in').click()
        page.locator('#password').fill(self.password)
        page.get_by_role('button', name='Sign in').click()
        expect(page.locator('#cassini')).to_be_visible()
        page.get_by_role('button', name='User menu').click()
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
