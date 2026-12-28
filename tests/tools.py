import os
import re
import unittest
from unittest.mock import patch

from proteus import Model, Wizard, config as pconfig
from trytond import __series__, backend
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.tests import test_tryton
from trytond.transaction import Transaction
from trytond.wsgi import SharedDataMiddlewareIndex

from trytond.modules.cassini.routes import PRIVATE_SAO_PATH, SAO_ICON_PATH

from trytond.modules.voyager.tests import tools as voyager
from trytond.modules.voyager.tests.tools import activate_modules


def _activate_modules(modules, database_name):
    # Voyager needs a named database shared with the HTTP server threads.
    # Cache the configured site before Voyager sets a random password
    # and before individual scenarios create their records.
    cache = backend.name == 'sqlite' and test_tryton.DB_CACHE
    if cache:
        key = f'cassini-site-{__series__}-' + '-'.join(sorted(modules))
        with patch.object(test_tryton, 'DB_NAME', database_name):
            if test_tryton.restore_db_cache(key):
                with patch.dict(os.environ):
                    return pconfig.set_trytond(database=database_name)

    # Build each combination from the same clean Cassini database.
    extra = set(modules) - {'cassini'}
    if cache and extra:
        config = _activate_modules(['cassini'], database_name)
        Module = Model.get('ir.module', config=config)
        records = Module.find([('name', 'in', sorted(extra))])
        assert len(records) == len(extra)
        pending = [m for m in records if m.state != 'activated']
        if not pending:
            return config
        Module.click(pending, 'activate')
        Wizard('ir.module.activate_upgrade', config=config).execute('upgrade')
    else:
        config = activate_modules(modules, database_name)

    with Transaction().start(database_name, 1) as transaction:
        pool = Pool()
        ConfigItem = pool.get('ir.module.config_wizard.item')
        Site = pool.get('www.site')
        open_items = ConfigItem.search([('state', '=', 'open')])
        if open_items:
            ConfigItem.write(open_items, {'state': 'done'})
        if not Site.search([('type', '=', 'cassini')]):
            Site.create([{
                        'name': 'Cassini',
                        'type': 'cassini',
                        'url': 'http://localhost/',
                        }])
        transaction.commit()

    if cache:
        with patch.object(test_tryton, 'DB_NAME', database_name):
            test_tryton.backup_db_cache(key)
    return config


class WebTestCase(voyager.WebTestCase):
    # Standalone module builds have Sao but no roots/private checkout.
    # Keep real image requests and layout checks in those builds.
    if not os.path.isdir(PRIVATE_SAO_PATH):
        app = SharedDataMiddlewareIndex(voyager.WebTestCase.app, {
                '/cassini-private-images': os.path.join(
                    SAO_ICON_PATH, 'tryton-star.svg'),
                '/cassini-help-icons': os.path.join(
                    SAO_ICON_PATH, 'tryton-info.svg'),
                })

    @classmethod
    def setUpClass(cls):
        with patch.object(voyager, 'activate_modules', _activate_modules):
            super().setUpClass()

    def setUp(self):
        if backend.name == 'sqlite':
            # Include users created by the scenario's setUpClass. Avatar.get
            # writes its cache in a separate transaction, which would block
            # once the first workspace write has locked the database.
            with Transaction().start(self.database, 1, readonly=True):
                User = Pool().get('res.user')
                User.search_read([], fields_names=['avatar'])
        super().setUp()

    def assert_pull_to_refresh_enabled(self, surface):
        # Headless Firefox has no mobile browser chrome. Check that the gesture
        # can reach the viewport from every scroll container on its path.
        blocker = surface.evaluate('''node => {
            for (; node; node = node.parentElement) {
                const style = getComputedStyle(node);
                if (style.overscrollBehaviorY !== 'auto' ||
                        (node === document.documentElement &&
                        style.overflowY === 'hidden')) {
                    return node.id || node.className || node.tagName;
                }
            }
        }''')
        self.assertIsNone(blocker)

    # Cold CI browsers can take longer than the default navigation timeout.
    navigation_timeout = 90000

    def wait_for_app(self, page):
        # The login response precedes location.replace(). Wait for deferred
        # scripts and for Cassini to finish claiming the browser window.
        page.wait_for_url(
            re.compile(r'/cassini/(?:w/[^/]+/)?app(?:[?#]|$)'),
            wait_until='domcontentloaded', timeout=self.navigation_timeout)
        page.locator('#cassini').wait_for(state='visible')

    def login(self, page, username=None):
        page.goto(
            f'{self.base_url}/{self.database}/cassini/',
            wait_until='domcontentloaded', timeout=self.navigation_timeout)
        # A cold browser can still move the button as the logo loads.
        # Submit each challenge from its own input, including after a DOM swap.
        for selector, value in (
                ('#username', username or self.user),
                ('#password', self.password)):
            field = page.locator(selector)
            field.fill(value)
            with page.expect_response('**/cassini/login-request') as response:
                field.press('Enter')
            self.assertTrue(response.value.ok, response.value.status)
        self.wait_for_app(page)


@unittest.skipUnless('nantic_connection' in get_modules(),
    'Chat scenarios require the optional nantic_connection module')
class ChatTestCase(WebTestCase):
    modules = ['cassini', 'nantic_connection']
