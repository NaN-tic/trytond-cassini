"""Optional bridge between Tryton notifications and Web Push."""
import json
from hashlib import sha256

from dominate.tags import button, li
from werkzeug.wrappers import Response

import trytond.config as config
from trytond.exceptions import UserError
from trytond.model import Unique, fields
from trytond.modules.xgettext import _
from trytond.pool import Pool, PoolMeta
from trytond.transaction import Transaction, inactive_records, without_check_access


class User(metaclass=PoolMeta):
    __name__ = 'res.user'

    cassini_push_user = fields.Many2One(
        'web.user', 'Cassini Push Recipient', ondelete='SET NULL')

    @classmethod
    def __setup__(cls):
        super().__setup__()
        table = cls.__table__()
        cls._sql_constraints.append((
                'cassini_push_user_unique', Unique(table, table.cassini_push_user),
                'cassini.msg_push_recipient_unique'))

    @classmethod
    def copy(cls, users, default=None):
        return super().copy(users, dict(default or {}, cassini_push_user=None))

    @classmethod
    def write(cls, *args):
        # A reassigned recipient must never inherit the previous user's devices.
        previous = {}
        for users, values in zip(args[::2], args[1::2]):
            if 'cassini_push_user' in values:
                previous.update((u.id, u.cassini_push_user) for u in users)
        super().write(*args)
        if previous:
            Subscription = Pool().get('notification.web.subscription')
            with without_check_access():
                for user in cls.browse(list(previous)):
                    old = previous[user.id]
                    if old and user.cassini_push_user != old:
                        devices = Subscription.search([
                                ('application.code', '=', 'cassini'),
                                ('user', '=', old.id),
                                ])
                        if devices:
                            Subscription.write(devices, {'active': False})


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
            cls.create([dict(values, application=application.id, user=user.id,
                    endpoint=endpoint, endpoint_hash=fingerprint)])
        return True


@without_check_access
def application():
    Application = Pool().get('notification.web.application')
    apps = Application.search([
            ('code', '=', 'cassini'), ('push_enabled', '=', True),
            ], limit=1)
    return apps[0] if apps else None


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
        recipients = {n.user.cassini_push_user.id for n in notifications
            if n.unread and n.user.active and n.user.cassini_push_user}
        if not recipients:
            return
        subscribed = {s.user.id for s in Subscription.search([
                    ('application', '=', app.id),
                    ('user', 'in', list(recipients)),
                    ('cassini_session', '!=', None),
                    ])}
        messages = []
        for notification in notifications:
            recipient = notification.user.cassini_push_user
            if not (notification.unread and recipient and recipient.id in subscribed):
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
            and notification.user.cassini_push_user == self.user)


def device_options(user, session_id, prefix):
    app = application()
    if not app or app.base_path != prefix + '/':
        return
    with without_check_access():
        recipient = user.cassini_push_user
        if not recipient or not app.eligible_user(recipient):
            return
        Subscription = Pool().get('notification.web.subscription')
        digest = sha256(session_id.encode()).hexdigest()
        enabled = bool(Subscription.search([
                    ('application', '=', app.id),
                    ('user', '=', recipient.id),
                    ('cassini_session', '=', digest),
                    ], limit=1))
    return {'pushScope': app.base_path, 'pushKey': app.public_key,
        'pushEnabled': str(enabled).lower(), 'pushUser': str(user.id)}


def render_control(session, prefix):
    options = device_options(session.system_user, session.session_id, prefix)
    if not options:
        return
    with li(cls='vs-notification-item', role='none'):
        button(
            _('Disable notifications on this device')
            if options['pushEnabled'] == 'true'
            else _('Enable notifications on this device'),
            type='button', role='menuitem', data_push_scope=options['pushScope'],
            data_push_key=options['pushKey'], data_push_user=options['pushUser'],
            data_push_enabled=options['pushEnabled'])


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
        recipient = user.cassini_push_user
        if not recipient or not app.eligible_user(recipient):
            return Response(status=403)
        try:
            if not Subscription.subscribe(app, recipient, session_id, data,
                    request.headers.get('User-Agent', '')):
                return Response(status=409)
        except (KeyError, ValueError, TypeError, UserError):
            return Response(status=400)
    return Response(status=204)


@without_check_access
def notification_details(user, message_id):
    recipient = user.cassini_push_user
    if recipient and recipient.active:
        Message = Pool().get('notification.web.message')
        messages = Message.search([
                ('application.code', '=', 'cassini'),
                ('application.push_enabled', '=', True),
                ('user', '=', recipient.id),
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
