"""Optional bridge between Tryton notifications and Web Push."""
import base64
import json
import logging
from hashlib import sha256

from sql import Null
from dominate.tags import button, li, span
from werkzeug.wrappers import Response

import trytond.config as config
from trytond.exceptions import UserError
from trytond.model import fields
from trytond.modules.xgettext import _
from trytond.pool import Pool, PoolMeta
from trytond.transaction import Transaction, inactive_records, without_check_access


logger = logging.getLogger(__name__)


class User(metaclass=PoolMeta):
    __name__ = 'res.user'

    @classmethod
    def __register__(cls, module_name):
        super().__register__(module_name)
        handler = cls.__table_handler__(module_name)
        if not handler.column_exist('cassini_push_user'):
            return
        # notification_web_push has converted the old IDs to web.user
        # references. Only Cassini's own records follow the former link.
        pool = Pool()
        users = cls.__table__()
        apps = pool.get('notification.web.application').__table__()
        cursor = Transaction().connection.cursor()
        cursor.execute(*users.select(users.id, users.cassini_push_user,
                where=users.cassini_push_user != Null))
        links = cursor.fetchall()
        for name in ('preference', 'subscription', 'message'):
            table = pool.get('notification.web.' + name).__table__()
            for user, recipient in links:
                cursor.execute(*table.update([table.user], [f'res.user,{user}'],
                        where=(table.user == f'web.user,{recipient}')
                        & table.application.in_(apps.select(apps.id,
                                where=apps.code == 'cassini'))))
        handler.drop_constraint('cassini_push_user_unique')
        handler.drop_fk('cassini_push_user')
        handler.drop_column('cassini_push_user')


class Subscription(metaclass=PoolMeta):
    __name__ = 'notification.web.subscription'

    cassini_session = fields.Char('Cassini Session Digest', readonly=True)

    @classmethod
    @without_check_access
    def disconnect(cls, session_id):
        devices = cls.search([
                ('application.code', '=', 'cassini'),
                ('cassini_session', '=', sha256(session_id.encode()).hexdigest()),
                ])
        if devices:
            cls.write(devices, {'active': False, 'cassini_session': None})

    @classmethod
    @without_check_access
    def subscribe(cls, application, user, session_id, data, device):
        from trytond.modules.notification_web_push.notification import (
            validate_endpoint, validate_subscription_keys)

        endpoint = data['endpoint']
        public = data['keys']['p256dh']
        auth = data['keys']['auth']
        if not all(isinstance(v, str) and 0 < len(v) <= 4096
                for v in (endpoint, public, auth)):
            raise ValueError
        validate_endpoint(endpoint)
        validate_subscription_keys(public, auth)
        fingerprint = sha256(endpoint.encode()).hexdigest()
        with inactive_records():
            existing = cls.search([('endpoint_hash', '=', fingerprint)])
        values = {
            'active': True, 'device': device or 'Cassini',
            'p256dh': public, 'auth': auth,
            'cassini_session': sha256(session_id.encode()).hexdigest(),
            }
        if existing:
            subscription, = existing
            if (subscription.application != application
                    or subscription.user != user
                    or subscription.p256dh != public or subscription.auth != auth):
                return False
            cls.write(existing, values)
        else:
            cls.create([dict(values, application=application.id, user=str(user),
                    endpoint=endpoint, endpoint_hash=fingerprint)])
        return True


@without_check_access
def application():
    Application = Pool().get('notification.web.application')
    apps = Application.search([
            ('code', '=', 'cassini'), ('push_enabled', '=', True),
            ], limit=1)
    return apps[0] if apps else None


def setup_application(origin, prefix):
    """Provision once on the first authenticated, same-origin HTTPS launch."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    pool = Pool()
    Application = pool.get('notification.web.application')
    with inactive_records():
        if Application.search([('code', '=', 'cassini')], limit=1):
            # Never reactivate, rekey or reconfigure an existing application.
            return
    companies = pool.get('company.company').search([], limit=2)
    if len(companies) != 1:
        logger.warning('Configure the Cassini push application explicitly: '
            'cannot determine a unique company.')
        return
    try:
        Application.get_fernet()
    except UserError:
        logger.warning('Cassini push requires a valid [cryptography] fernet_key.')
        return
    # Tryton retries the transaction with the table locked, including the
    # check above, if two devices open the application concurrently.
    Application.lock()
    private = ec.generate_private_key(ec.SECP256R1())
    public = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    Application.create([{
                'code': 'cassini', 'name': 'Cassini', 'company': companies[0].id,
                'origin': origin, 'base_path': prefix + '/', 'subject': origin,
                'public_key': base64.urlsafe_b64encode(public).decode().rstrip('='),
                'private_key_file': private.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption()),
                'push_enabled': True,
                }])


class Notification(metaclass=PoolMeta):
    __name__ = 'res.notification'

    @classmethod
    def on_modification(cls, mode, notifications, field_names=None):
        super().on_modification(mode, notifications, field_names=field_names)
        if mode == 'create':
            cls._publish_push(notifications)

    @classmethod
    @without_check_access
    def _publish_push(cls, notifications):
        pool = Pool()
        Message = pool.get('notification.web.message')
        Subscription = pool.get('notification.web.subscription')
        Delivery = pool.get('notification.web.delivery')
        app = application()
        if not app:
            return
        recipients = {str(n.user) for n in notifications
            if n.unread and n.user.active}
        if not recipients:
            return
        subscribed = {s.user for s in Subscription.search([
                    ('application', '=', app.id),
                    ('user', 'in', list(recipients)),
                    ('cassini_session', '!=', None),
                    ])}
        messages = []
        for notification in notifications:
            recipient = notification.user
            if not notification.unread or recipient not in subscribed:
                continue
            # Keep internal notification text out of the web-user inbox.
            # The worker fetches it through the authenticated Tryton session.
            with Transaction().set_context(
                    language=notification.user.language.code
                    if notification.user.language else 'en'):
                message = Message.publish(app, recipient, 'Cassini',
                    _('You have a new Tryton notification.'),
                    cassini_notification=notification.id)
            if message:
                messages.append(message.id)
        if messages and config.getboolean('queue', 'worker', default=False):
            deliveries = Delivery.search([('message', 'in', messages)])
            # Preferences may have suppressed every delivery. Never pass
            # the HTTP request context to a background worker.
            if deliveries:
                with Transaction().reset_context():
                    Delivery.__queue__.send(deliveries)


class Message(metaclass=PoolMeta):
    __name__ = 'notification.web.message'

    cassini_notification = fields.Many2One(
        'res.notification', 'Tryton Notification', readonly=True,
        ondelete='CASCADE')

    def can_deliver(self):
        if not super().can_deliver():
            return False
        notification = self.cassini_notification
        return not notification or (
            notification.unread and notification.user.active
            and notification.user == self.user)


def device_options(user, session_id, prefix):
    app = application()
    if not app or app.base_path != prefix + '/':
        return
    with without_check_access():
        if not app.eligible_user(user):
            return
        Subscription = Pool().get('notification.web.subscription')
        digest = sha256(session_id.encode()).hexdigest()
        enabled = bool(Subscription.search([
                    ('application', '=', app.id),
                    ('user', '=', str(user)),
                    ('cassini_session', '=', digest),
                    ], limit=1))
    return {'pushScope': app.base_path, 'pushKey': app.public_key,
        'pushEnabled': str(enabled).lower(), 'pushUser': str(user.id)}


def render_control(session, prefix):
    options = device_options(session.system_user, session.session_id, prefix)
    if not options:
        return
    with li(cls='vs-notification-item', role='none'):
        with button(
                type='button', role='switch', aria_checked=options['pushEnabled'],
                data_push_scope=options['pushScope'], data_push_key=options['pushKey'],
                data_push_user=options['pushUser'], data_push_enabled=options['pushEnabled']):
            span(_('Notifications on this device'))
            span(cls='vs-switch-track', aria_hidden='true')


def device_request(request, user, session_id, prefix):
    app = application()
    if not app or app.base_path != prefix + '/':
        return Response(status=404)
    if (request.headers.get('Origin') != app.origin.rstrip('/')
            or request.headers.get('X-Cassini-Push') != '1'):
        return Response(status=403)
    Subscription = Pool().get('notification.web.subscription')
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return Response(status=400)
    if data.get('enabled') is False:
        Subscription.disconnect(session_id)
        return Response(status=204)
    with without_check_access():
        if not app.eligible_user(user):
            return Response(status=403)
        try:
            if not Subscription.subscribe(app, user, session_id, data,
                    request.headers.get('User-Agent', '')):
                return Response(status=409)
        except (KeyError, ValueError, TypeError, UserError):
            return Response(status=400)
    return Response(status=204)


@without_check_access
def notification_details(user, message_id):
    if user.active:
        Message = Pool().get('notification.web.message')
        messages = Message.search([
                ('application.code', '=', 'cassini'),
                ('application.push_enabled', '=', True),
                ('user', '=', str(user)),
                ('id', '=', message_id),
                ('cassini_notification.user', '=', user.id),
                ('cassini_notification.unread', '=', True),
                ], limit=1)
        if messages:
            notification = messages[0].cassini_notification
            return json.dumps({
                    'title': notification.label or 'Cassini',
                    'body': notification.description or '',
                    'id': notification.id,
                    })
    return None
