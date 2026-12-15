import os
from functools import lru_cache
from time import perf_counter

import trytond.config as config
from trytond.bus import Bus
from trytond.protocols.wrappers import (
    allow_null_origin, with_pool, with_transaction)
from trytond.transaction import Transaction
from trytond.wsgi import SharedDataMiddlewareIndex, app

from werkzeug.wrappers import Response

from . import state
from .state import CLIENT_VERSION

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
app.wsgi_app = SharedDataMiddlewareIndex(app.wsgi_app, {
        '/cassini-static': STATIC_PATH,
        '/cassini-icons': SAO_ICON_PATH,
        '/cassini-help-icons': HELP_ICON_PATH,
        '/cassini-private-images': PRIVATE_SAO_IMAGE_PATH,
        '/cassini-qz/qz-tray.js': os.path.join(
            PRIVATE_SAO_PATH, 'qz-tray.js'),
        '/cassini-qz/certificate.txt': os.path.join(
            PRIVATE_SAO_PATH, 'nan-tic-qz-digital-certificate.txt'),
        })


@lru_cache(maxsize=None)
def announce_start(database):
    # Publish once per database, inside the first web transaction. Clients
    # also check the HTTP headers if they missed the broadcast during downtime.
    Bus.publish(state.SERVER_CHANNEL, {
            'type': 'started', 'started': state.SERVER_STARTED,
            })


@app.route('/<database_name>/cassini/version', methods=['GET'])
def version(request, database_name):
    # No workspace transaction for idle pages without a record to refresh.
    return Response(status=204, headers={
            'X-Cassini-Version': CLIENT_VERSION,
            'X-Cassini-Started': str(state.SERVER_STARTED),
            'Cache-Control': 'no-store',
            })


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
    response = Site.dispatch(
        'cassini', None, request, 1,
        f'/{Transaction().database.name}/cassini')
    duration = (perf_counter() - started) * 1000
    response.headers['X-Cassini-Version'] = CLIENT_VERSION
    response.headers['X-Cassini-Started'] = str(state.SERVER_STARTED)
    if (config.getboolean('bus', 'allow_subscribe')
            and Transaction().database.has_channel()):
        announce_start(Transaction().database.name)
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
