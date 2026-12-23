import json
import os
from functools import lru_cache
from time import perf_counter

import trytond.config as config
from trytond.protocols.wrappers import (
    allow_null_origin, with_pool, with_transaction)
from trytond.transaction import Transaction
from trytond.wsgi import SharedDataMiddlewareIndex, app

from werkzeug.wrappers import Response

from . import push, state
from .state import CLIENT_VERSION
from .website import cassini_session_id, cassini_user_id

MODULE_PATH = os.path.dirname(os.path.realpath(__file__))
STATIC_PATH = os.path.join(MODULE_PATH, 'static')
SAO_ICON_PATH = os.path.abspath(os.path.join(
        MODULE_PATH, '..', '..', '..', '..', 'sao', 'images'))
# Development keeps these assets in roots/private. Docker overlays them
# on the installed Sao client, which may also be the configured web root.
SAO_PATH = os.path.dirname(SAO_ICON_PATH)
PRIVATE_SAO_PATH = os.path.abspath(os.path.join(
        SAO_PATH, '..', '..', 'roots', 'private', 'sao'))
for directory in (PRIVATE_SAO_PATH, SAO_PATH, config.get('web', 'root')):
    if directory and os.path.isfile(os.path.join(directory, 'images', 'logo.png')):
        PRIVATE_SAO_PATH = directory
        break
HELP_ICON_PATH = os.path.join(PRIVATE_SAO_PATH, 'help_popup', 'img')
PRIVATE_SAO_IMAGE_PATH = os.path.join(PRIVATE_SAO_PATH, 'images')


class CassiniStatic(SharedDataMiddlewareIndex):
    """Serve the versioned client bundle once per worker."""

    assets = {
        '/cassini-static/' + name: name
        for name in ('app.js', 'htmx.min.js', 'login.js', 'webauthn.js',
            'app.css', 'tailwind-output.css', 'showdown.min.js',
            'tabulator.min.js', 'tabulator.min.css', 'plotly.min.js')
        }

    @staticmethod
    @lru_cache(maxsize=len(assets))
    def asset(name):
        with open(os.path.join(STATIC_PATH, name), 'rb') as source:
            return source.read()

    def __call__(self, environ, start_response):
        path = environ.get('PATH_INFO', '')
        if (path.endswith('/bus') and path.count('/') == 2
                and environ['REQUEST_METHOD'] == 'POST'):
            # Include empty long-poll responses, even on a separate bus host.
            def bus_start(status, headers, exc_info=None):
                headers.append(('X-Cassini-Started', str(state.SERVER_STARTED)))
                headers.append(('Access-Control-Expose-Headers', 'X-Cassini-Started'))
                return start_response(status, headers, exc_info)
            return super().__call__(environ, bus_start)
        name = self.assets.get(path)
        if (not name or environ['REQUEST_METHOD'] not in {'GET', 'HEAD'}
                or environ.get('QUERY_STRING') != 'v=' + CLIENT_VERSION):
            return super().__call__(environ, start_response)
        response = Response(self.asset(name),
            mimetype='text/css' if name.endswith('.css') else 'text/javascript')
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        response.set_etag(f'{CLIENT_VERSION}-{name}')
        response.make_conditional(environ)
        return response(environ, start_response)


app.wsgi_app = CassiniStatic(app.wsgi_app, {
        '/cassini-static': STATIC_PATH,
        '/cassini-icons': SAO_ICON_PATH,
        '/cassini-help-icons': HELP_ICON_PATH,
        '/cassini-private-images': PRIVATE_SAO_IMAGE_PATH,
        '/cassini-qz/qz-tray.js': os.path.join(
            PRIVATE_SAO_PATH, 'qz-tray.js'),
        '/cassini-qz/certificate.txt': os.path.join(
            PRIVATE_SAO_PATH, 'nan-tic-qz-digital-certificate.txt'),
        })


@app.route('/<database_name>/cassini/push-worker.js', methods=['GET'])
def push_worker(request, database_name):
    with open(os.path.join(STATIC_PATH, 'push-worker.js'), 'rb') as worker:
        return Response(worker.read(), mimetype='text/javascript',
            headers={'Cache-Control': 'no-cache'})


@app.route('/<database_name>/cassini/push/device', methods=['GET', 'POST'])
@app.route('/<database_name>/cassini/notifications/<int:message>', methods=['GET'])
@with_pool
@with_transaction(readonly=False)
def web_push(request, pool, message=None):
    try:
        pool.get('notification.web.subscription')
    except KeyError:
        return Response(status=404)
    user_id = cassini_user_id(request)
    if not user_id:
        return Response(status=401)
    user = pool.get('res.user')(user_id)
    if not user.active:
        return Response(status=403)
    if message is not None:
        data = push.notification_details(user, message)
        return Response(data, status=200 if data else 404,
            content_type='application/json', headers={'Cache-Control': 'no-store'})
    database = Transaction().database.name
    session_id = cassini_session_id(database, request.session.token)
    prefix = f'/{database}/cassini'
    setup = request.method == 'POST' and request.headers.get('X-Cassini-Push') == 'setup'
    if setup:
        origin = request.headers.get('Origin')
        if origin != 'https://' + request.host:
            return Response(status=403)
        push.setup_application(origin, prefix)
    if setup or request.method == 'GET':
        return Response(json.dumps(push.device_options(user, session_id, prefix)),
            content_type='application/json', headers={'Cache-Control': 'no-store'})
    return push.device_request(request, user, session_id, prefix)


@app.route('/<database_name>/cassini/version', methods=['GET'])
def version(request, database_name):
    # No workspace transaction for idle pages without a record to refresh.
    return Response(status=204, headers={
            'X-Cassini-Version': CLIENT_VERSION,
            'X-Cassini-Started': str(state.SERVER_STARTED),
            'Cache-Control': 'no-store',
            })


def login_user_id(pool):
    # Voyager needs a preferences context even before Tryton authentication.
    # This user is never bound to the browser's session.
    User = pool.get('res.user')
    configured = config.getint('voyager', 'user_id')
    if configured and User.search([
                ('id', '=', configured), ('active', '=', True)], limit=1):
        return configured
    if 'administrator' not in User._fields:
        return pool.get('ir.model.data').get_id('res', 'user_admin')
    # Since Tryton 8.2 administrators are ordinary records without an XML ID.
    users = User.search([
            ('administrator', '=', True), ('active', '=', True), ('id', '>', 0),
            ], order=[('id', 'ASC')], limit=1)
    return users[0].id if users else None


@app.route(
    '/<database_name>/cassini/',
    defaults={'path': None}, methods=['GET', 'POST'])
@app.route(
    '/<database_name>/cassini/<path:path>',
    methods=['GET', 'POST'])
@allow_null_origin
@with_pool
@with_transaction(readonly=False)
def web(request, pool, path):
    Site = pool.get('www.site')
    started = perf_counter()
    user_id = cassini_user_id(request) or login_user_id(pool)
    if not user_id:
        return Response(status=503)
    prefix = f'/{Transaction().database.name}/cassini'
    if path and path.startswith('w/'):
        window, _, path = path[2:].partition('/')
        if len(window) != 32 or any(c not in '0123456789abcdef' for c in window):
            return Response(status=404)
        request.environ['cassini.window'] = window
        request.path = prefix + '/' + path
    response = Site.dispatch('cassini', None, request, user_id, prefix)
    duration = (perf_counter() - started) * 1000
    response.headers['X-Cassini-Version'] = CLIENT_VERSION
    response.headers['X-Cassini-Started'] = str(state.SERVER_STARTED)
    response.headers['Server-Timing'] = (
        'cassini;dur=%.3f' % duration)
    response.headers['X-Cassini-Ms'] = '%.3f' % duration
    if (path and path.startswith('menu/icon/')
            and response.mimetype == 'image/svg+xml'):
        return response
    response.headers['Cache-Control'] = (
        'no-store, no-cache, must-revalidate, private, max-age=0')
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response
