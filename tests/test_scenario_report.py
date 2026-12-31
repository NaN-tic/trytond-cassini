import base64
import os
from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.exceptions import UserError, UserWarning
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.routes import PRIVATE_SAO_PATH
from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestReport(WebTestCase):
    modules = ['cassini']
    timeout = 15000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            cls.ModelGraph = Pool().get('ir.model.graph', type='report')
            transaction.commit()

    @browser()
    def test(self, page: Page):
        qz_stub = '''
            (() => {
                let active = false;
                window.qz = {
                    security: {
                        setCertificatePromise(load) {
                            this.certificate = new Promise(load);
                        },
                        setSignatureAlgorithm() {},
                        setSignaturePromise() {},
                    },
                    websocket: {
                        isActive() { return active; },
                        async connect() {
                            const certificate = await window.qz.security.certificate;
                            active = /certificate/i.test(certificate);
                            if (!active) throw new Error('Invalid certificate');
                        },
                        disconnect() { active = false; return Promise.resolve(); },
                    },
                    printers: {
                        find(name) { return Promise.resolve(name); },
                    },
                    configs: {
                        create(printer) { return {printer}; },
                    },
                    print(configuration, data) {
                        window.cassiniQZPrint = {configuration, data};
                        return Promise.resolve();
                    },
                };
            })();
        '''
        # Exercise the lazy script loader and certificate request even
        # without the separately distributed QZ files.
        page.route('**/cassini-qz/qz-tray.js', lambda route: route.fulfill(
                content_type='application/javascript', body=qz_stub))
        if os.path.isdir(PRIVATE_SAO_PATH):
            script = page.request.get(
                f'{self.base_url}/cassini-qz/qz-tray.js')
            self.assertTrue(script.ok)
            self.assertIn('qz', script.text().lower())
        else:
            page.route('**/cassini-qz/certificate.txt',
                lambda route: route.fulfill(body='Test certificate'))
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role(
            'button', name='Expand Administration').click()
        page.get_by_role('button', name='Expand Models').click()
        page.locator(
            'button.vs-menu-action[title="Models"]').click()

        expect(page.locator('.vs-screen')).to_be_visible()
        print_menu = page.locator(
            'details.vs-action-popup', has_text='Graph')
        graph = print_menu.get_by_role(
            'menuitem', name='Graph', exact=True, include_hidden=True)
        expect(graph).to_be_disabled()
        selected = page.locator('.vs-row input[name="selected"]').first
        selected.check()
        expect(graph).to_be_enabled()
        action_url = graph.get_attribute('hx-post')
        selected.uncheck()
        expect(graph).to_be_disabled()
        response = page.request.post(self.base_url + action_url,
            headers={'HX-Request': 'true'})
        self.assertIn('Select a record first', response.text())
        expect(page.locator('.vs-wizard')).to_have_count(0)
        selected.check()
        expect(graph).to_be_enabled()
        print_menu.locator('summary').click()
        expect(print_menu).to_have_attribute('open', '')
        page.locator('.vs-active-panel').click(
            position={'x': 2, 'y': 2})
        expect(print_menu).not_to_have_attribute('open', '')
        print_menu.locator('summary').click()
        print_menu.get_by_role(
            'menuitem', name='Graph', exact=True).click()
        expect(print_menu).not_to_have_attribute('open', '')
        expect(page.get_by_role(
            'dialog', name='Graph')).to_be_visible()
        expect(page.locator('.vs-wizard')).to_be_visible()
        expect(page.locator(
                '[data-field="level"] [data-numeric-display]')).to_have_value('1')

        # Exercise both delivery paths without requiring pydot or Graphviz.
        image = (
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAA'
            'AAAEAAH2FzhVAAAAAElFTkSuQmCC')
        content = base64.b64decode(image)
        with patch.object(self.ModelGraph, 'execute',
                return_value=('png', content, False, 'Graph')), \
                page.expect_download(timeout=30000) as download_info:
            page.get_by_role('button', name='Print', exact=True).click()
        download = download_info.value
        self.assertEqual(download.suggested_filename, 'Graph.png')
        self.assertEqual(download.path().read_bytes(), content)
        expect(page.locator('.vs-wizard')).not_to_be_visible()

        page.reload(wait_until='domcontentloaded')
        expect(page.locator('.vs-wizard')).not_to_be_visible()
        print_menu = page.locator(
            'details.vs-action-popup', has_text='Graph')
        print_menu.locator('summary').click()
        expect(print_menu.get_by_role(
                'menuitem', name='Graph', exact=True)).to_be_visible()

        downloads = []
        page.on('download', downloads.append)
        with patch.object(self.ModelGraph, 'execute',
                side_effect=UserError('Cannot export order', 'Check the supplier.')):
            graph.click()
            page.get_by_role('button', name='Print', exact=True).click()
            error = page.get_by_role('alertdialog', name='Error')
            expect(error).to_contain_text('Cannot export order')
            expect(error).to_contain_text('Check the supplier.')
            error.get_by_role('button', name='Close').click()
        self.assertEqual(downloads, [])

        # A successful HTTP response can still be a login or error page.
        page.route('**/report/*', lambda route: route.fulfill(
                content_type='text/html', body='<p>Sign in</p>'), times=1)
        print_menu.locator('summary').click()
        graph.click()
        page.get_by_role('button', name='Print', exact=True).click()
        expect(error).to_contain_text('The server could not complete this action.')
        error.get_by_role('button', name='Close').click()
        self.assertEqual(downloads, [])

        print_menu.locator('summary').click()
        with patch.object(self.ModelGraph, 'execute', side_effect=[
                UserWarning('graph', 'Print this graph?'),
                ('png', content, True, 'Graph')]):
            print_menu.get_by_role(
                'menuitem', name='Graph', exact=True).click()
            expect(page.get_by_role(
                'dialog', name='Graph')).to_be_visible()
            page.get_by_role('button', name='Print', exact=True).click()
            warning = page.get_by_role('alertdialog')
            expect(warning).to_contain_text('Print this graph?')
            with page.expect_request('**/report/*') as retry:
                warning.get_by_role('button', name='Continue').click()
            self.assertEqual(retry.value.headers['x-cassini-warnings'], 'graph')
            page.wait_for_function('window.cassiniQZPrint !== undefined')
        self.assertEqual(downloads, [])
        qz_print = page.evaluate('window.cassiniQZPrint')
        self.assertEqual(qz_print['configuration']['printer'], 'Graph')
        self.assertEqual(qz_print['data'][0]['type'], 'pixel')
        self.assertEqual(qz_print['data'][0]['data'], image)
