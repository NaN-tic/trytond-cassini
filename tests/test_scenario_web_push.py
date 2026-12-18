import base64
import json
import unittest
from unittest.mock import patch

from playwright.sync_api import Page, expect
import trytond.config as config
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


@unittest.skipUnless('notification_web_push' in get_modules(),
    'Requires notification_web_push')
class TestWebPush(WebTestCase):
    modules = ['cassini', 'notification_web_push']

    @browser()
    def test(self, page: Page):
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from trytond.modules.company.tests.test_module import create_company

        if not config.has_section('cryptography'):
            config.add_section('cryptography')
        previous = config.get('cryptography', 'fernet_key')
        self.addCleanup(config.set, 'cryptography', 'fernet_key', previous or '')
        config.set('cryptography', 'fernet_key', Fernet.generate_key().decode())
        private = ec.generate_private_key(ec.SECP256R1())
        key = base64.urlsafe_b64encode(private.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint)).decode().rstrip('=')
        origin = self.base_url.replace('http:', 'https:')
        scope = f'/{self.database}/cassini/'
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Application = pool.get('notification.web.application')
            User = pool.get('res.user')
            WebUser = pool.get('web.user')
            Notification = pool.get('res.notification')
            Subscription = pool.get('notification.web.subscription')
            Delivery = pool.get('notification.web.delivery')
            Queue = pool.get('ir.queue')
            company = create_company()
            Application.create([{
                        'code': 'cassini', 'name': 'Cassini',
                        'origin': origin, 'base_path': scope,
                        'company': company.id, 'public_key': key,
                        'push_enabled': True, 'subject': 'mailto:test@example.com',
                        'private_key_file': private.private_bytes(
                            serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()),
                        }])
            recipient, = WebUser.create([{'email': 'cassini@example.com'}])
            User.write([User(1)], {'cassini_push_user': recipient.id})
            other, = User.create([{'name': 'Other', 'login': 'other'}])
            other_id = other.id
            transaction.commit()

        endpoint = self.base_url + scope + 'push/device'
        device = {
            'endpoint': 'https://fcm.googleapis.com/fcm/send/cassini',
            'keys': {'p256dh': key,
                'auth': base64.urlsafe_b64encode(b'a' * 16).decode()},
            }
        headers = {'Origin': origin, 'X-Cassini-Push': '1'}
        self.assertEqual(page.request.post(
                endpoint, data=device, headers=headers).status, 401)
        self.login(page)
        offer = page.locator('.vs-push-offer')
        expect(offer).to_contain_text('Do you want to receive Tryton notifications')
        offer.get_by_role('button', name='Not now').click()
        expect(offer).to_have_count(0)
        page.evaluate("""() => {
            Object.defineProperty(Notification, 'permission', {value: 'denied'});
            window.dispatchEvent(new Event('appinstalled'));
        }""")
        expect(offer).to_contain_text('browser or device settings')
        expect(offer.get_by_role('button')).to_have_count(1)
        offer.get_by_role('button', name='Close').click()
        menu = page.get_by_role('button', name='User menu')
        menu.click()
        toggle = page.locator('[data-push-scope]')
        expect(toggle).to_have_text('Enable notifications on this device')
        expect(toggle).to_have_attribute('data-push-key', key)
        self.assertEqual(page.request.post(
                endpoint, data=device, headers={'Origin': origin}).status, 403)
        self.assertEqual(page.request.post(endpoint, headers=headers,
                data=dict(device, endpoint='https://example.com/')).status, 400)
        # The local test server uses HTTP. Forward the browser's real
        # request with the HTTPS origin required by the configured app.
        def forward(route):
            request = route.request
            if request.method == 'GET':
                route.continue_()
                return
            response = page.request.post(endpoint, data=request.post_data_json,
                headers={'Origin': origin,
                    'X-Cassini-Push': request.headers['x-cassini-push']})
            route.fulfill(response=response)

        page.route(endpoint, forward)
        # Keep the actual service worker. Stub only browser permission
        # and the external push provider so the test never contacts it.
        menu.click()
        page.reload()
        expect(offer).to_be_visible()
        page.evaluate("""device => {
            Notification.requestPermission = async () => {
                if (!navigator.userActivation.isActive) throw Error("No gesture");
                return "granted";
            };
            PushManager.prototype.getSubscription = async () => null;
            PushManager.prototype.subscribe = async options => {
                if (!options.userVisibleOnly || options.applicationServerKey.length !== 65)
                    throw new Error("Missing VAPID key");
                return device;
            };
        }""", device)
        with page.expect_response(lambda r: r.url == endpoint and
                r.request.method == 'POST'):
            offer.get_by_text('Enable notifications on this device').click()
        expect(offer).to_have_count(0)
        menu.click()
        expect(toggle).to_have_text('Disable notifications on this device')
        self.assertEqual(page.evaluate(
                'async () => (await navigator.serviceWorker.ready).scope'),
            self.base_url + scope)
        # A mobile browser may drop its subscription while the server
        # still remembers it. Repair without asking permission a second time.
        page.evaluate('''() => {
            Object.defineProperty(Notification, 'permission', {value: 'granted'});
            Notification.requestPermission = () => { throw Error('unexpected prompt'); };
        }''')
        with page.expect_response(lambda r: r.url == endpoint and
                r.request.method == 'POST') as repaired:
            page.evaluate("window.dispatchEvent(new Event('appinstalled'))")
        self.assertEqual(repaired.value.status, 204)
        expect(offer).to_have_count(0)
        with Transaction().start(self.database, 1,
                _lock_tables=['notification_web_delivery']) as transaction:
            self.assertEqual(Subscription.search_count([]), 1)
            note, _, _ = Notification.create([
                    {'user': 1, 'label': 'Attention', 'description': 'Private'},
                    {'user': other_id, 'label': 'Another account'},
                    {'user': 1, 'label': 'Read already', 'unread': False},
                    ])
            delivery, = Delivery.search([])
            self.assertEqual(delivery.message.cassini_notification, note)
            self.assertNotIn('Private', delivery.message.body)
            with patch('pywebpush.webpush') as send:
                send.return_value.status_code = 201
                Delivery.send([delivery])
                payload = json.loads(send.call_args.kwargs['data'])
            self.assertEqual(delivery.state, 'accepted')
            transaction.commit()
        url = payload['url'].replace(origin, self.base_url)
        details = page.request.get(url).json()
        self.assertEqual(details, {
                'id': note.id, 'title': 'Attention', 'body': 'Private'})
        # On the next launch the browser still has the subscription.
        page.add_init_script("""
            Object.defineProperty(Notification, 'permission', {value: 'granted'});
            PushManager.prototype.getSubscription = async () => ({});
        """)
        page.goto('about:blank')
        with page.expect_response(
                lambda r: r.url.endswith(f'/notification/{note.id}/open')) as opened:
            page.goto(self.base_url + scope + 'app#notification-' + str(note.id))
        self.assertEqual(opened.value.status, 200)
        expect(page.locator('.vs-notification-badge')).to_have_count(0)
        self.assertEqual(page.request.get(url).status, 404)
        menu.click()
        expect(toggle).to_have_text('Disable notifications on this device')
        page.evaluate('PushManager.prototype.getSubscription = async () => null')
        toggle.click()
        expect(toggle).to_have_text('Enable notifications on this device')
        with Transaction().start(self.database, 1):
            self.assertEqual(Subscription.search_count([]), 0)

        self.assertEqual(page.request.post(
                endpoint, data=device, headers=headers).status, 204)
        # A queued notification may already have been read on another device.
        worker = config.get('queue', 'worker', default='false')
        self.addCleanup(config.set, 'queue', 'worker', worker)
        config.set('queue', 'worker', 'true')
        with Transaction().start(self.database, 1, _lock_tables=[
                    'notification_web_delivery', 'ir_queue']) as transaction:
            pending, = Notification.create([{'user': 1, 'label': 'Pending'}])
            Notification.mark_read([pending])
            task, = [q for q in Queue.search([])
                if q.data['model'] == 'notification.web.delivery']
            with patch('pywebpush.webpush') as send:
                task.run()
                send.assert_not_called()
            self.assertEqual(Delivery.search_count([('state', '=', 'cancelled')]), 1)
            transaction.commit()
        with Transaction().start(self.database, 1) as transaction:
            User.write([User(1)], {'cassini_push_user': None})
            self.assertEqual(Subscription.search_count([]), 0)
            transaction.rollback()
        with Transaction().start(self.database, 1):
            self.assertEqual(Subscription.search_count([]), 1)
        page.get_by_role('menuitem', name='Logout').click()
        expect(page.locator('#username')).to_be_visible()
        with Transaction().start(self.database, 1):
            self.assertEqual(Subscription.search_count([]), 0)
