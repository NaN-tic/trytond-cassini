import re
from urllib.parse import urljoin

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestDocumentWidget(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Menu = pool.get('ir.ui.menu')
            View = pool.get('ir.ui.view')
            Widget = pool.get('cassini.test.widget')

            Widget.create([{
                        'binary_value': b'%PDF-1.4\n%%EOF',
                        'binary_filename': 'preview.pdf',
                        'char_value': 'Comandes web',
                        'email_value': 'equip@example.org',
                        'one2many_value': [('create', [
                                {'name': 'Revisar els requisits'},
                                {'name': 'Preparar les dades de prova'},
                                {'name': 'Validar el circuit de vendes'},
                                {'name': 'Formar els usuaris'},
                                ])],
                        'text_value': 'Centralitzar les comandes de les botigues al Tryton.\n\n'
                            'Cada comanda ha de conservar la referència original i el canal '
                            'de venda per facilitar el seguiment dels enviaments.',
                        'html_value': '17 de desembre\n'
                            'Hem validat el primer lot de comandes.\n\n'
                            '16 de desembre\n'
                            'S’ha acordat el format de les referències amb l’equip de vendes.',
                        'boolean_value': True,
                        'document_value': (
                            b'<html><body>Cassini document preview</body>'
                            b'</html>'),
                        'document_filename': 'preview.html',
                        }])
            view, = View.create([{
                        'model': 'cassini.test.widget',
                        'type': 'form',
                        'data': (
                            '<form>'
                            '<group id="header" col="4" colspan="4">'
                            '<label name="char_value"/>'
                            '<field name="char_value" readonly="1" '
                            'xexpand="0" xfill="0"/>'
                            '<label name="binary_filename"/>'
                            '<field name="binary_filename"/>'
                            '</group>'
                            '<field name="text_value" height="400" colspan="3"/>'
                            '<group id="relations" col="1">'
                            '<button name="mark" string="Refresh"/>'
                            '<field name="many2many_value" height="200"/>'
                            '<field name="one2many_value" height="200"/>'
                            '</group>'
                            '<group id="actions" col="-1" colspan="4">'
                            '<button name="mark" string="Mark"/>'
                            '<button name="open_dashboard" string="Dashboard"/>'
                            '<button name="change_character" type="instance" '
                            'string="Change the character value"/>'
                            '<field name="boolean_value" invisible="1"/>'
                            '</group>'
                            '<group id="status" col="8" colspan="4">'
                            '<button name="mark" string="Open" icon="tryton-open"/>'
                            '<field name="selection_value"/>'
                            '<button name="mark" string="Next"/>'
                            '<label name="currency_value"/>'
                            '<field name="currency_value"/>'
                            '<group id="flags" col="-1" xexpand="0">'
                            '<label name="boolean_value"/>'
                            '<field name="boolean_value" xexpand="0"/>'
                            '</group>'
                            '<group id="billing" col="-1">'
                            '<button name="mark" string="Invoice"/>'
                            '<button name="change_character" type="instance" '
                            'string="Canvis de tasques de prova"/>'
                            '</group>'
                            '</group>'
                            '<group id="preview" colspan="2" yexpand="1" yfill="1">'
                            '<field name="document_value" '
                            'widget="document" '
                            'filename="document_filename" height="320"/>'
                            '<field name="document_filename" invisible="1"/>'
                            '</group>'
                            '<field name="binary_value" '
                            'widget="document" '
                            'filename="binary_filename" height="240"/>'
                            '</form>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Document Widget',
                        'res_model': 'cassini.test.widget',
                        'domain': '[]',
                        'context': '{"default_char_value": "New document"}',
                        'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': action.id,
                        }])
            Menu.create([{
                        'name': 'Cassini Document Widget',
                        'action': str(action),
                        }])
            split, = View.create([{
                        'model': 'cassini.test.widget', 'type': 'form',
                        'data': (
                            '<form>'
                            '<hpaned id="project" position="480">'
                            '<child id="overview">'
                            '<separator string="Projecte" id="project_title" colspan="4"/>'
                            '<label name="char_value" string="Nom"/>'
                            '<field name="char_value" colspan="3"/>'
                            '<label name="email_value" string="Contacte"/>'
                            '<field name="email_value" colspan="3"/>'
                            '<separator string="Tasques" id="tasks" colspan="4"/>'
                            '<field name="one2many_value" string="Planificació" '
                            'readonly="1" colspan="4"/>'
                            '</child>'
                            '<child id="detail">'
                            '<vpaned id="notes">'
                            '<child id="description">'
                            '<separator string="Descripció" id="description_title" colspan="4"/>'
                            '<field name="text_value" colspan="4"/>'
                            '</child>'
                            '<child id="log">'
                            '<separator string="Notes de seguiment" id="log_title" colspan="4"/>'
                            '<field name="html_value" colspan="4"/>'
                            '</child>'
                            '</vpaned>'
                            '</child>'
                            '</hpaned>'
                            '</form>'),
                        }])
            layout, = ActionWindow.create([{
                        'name': 'Projectes', 'res_model': 'cassini.test.widget',
                        'act_window_views': [('create', [{'sequence': 1, 'view': split.id}])],
                        }])
            Menu.create([{'name': 'Projectes', 'action': str(layout)}])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        with page.expect_response(
                lambda response: '/open/menu/' in response.url):
            page.get_by_role(
                'button', name='Cassini Document Widget', exact=True).click()

        number = page.locator('[data-field="char_value"] input')
        expect(number).to_have_value('Comandes web')
        width, content = number.evaluate(
            'input => [input.clientWidth, input.scrollWidth]')
        self.assertGreater(width, 0)
        self.assertGreaterEqual(width, content)

        text = page.locator('[data-field="text_value"] textarea')
        expect(text).to_have_css('height', '400px')
        relations = page.locator('.vs-group', has_text='Refresh')
        refresh = relations.get_by_role('button', name='Refresh', exact=True)
        self.assertLess(refresh.bounding_box()['height'], 60)
        self.assertLess(text.bounding_box()['x'], relations.bounding_box()['x'])
        menus = relations.locator('.vs-x2many-menu')
        expect(menus).to_have_count(2)
        for menu in menus.all():
            self.assertLess(menu.bounding_box()['height'], 125)
        actions = page.locator('.vs-group', has_text='Change')
        buttons = actions.locator('.vs-record-button')
        expect(buttons).to_have_count(2)
        first, last = (button.bounding_box() for button in buttons.all())
        self.assertAlmostEqual(first['x'], actions.bounding_box()['x'], delta=1)
        self.assertAlmostEqual(first['y'], last['y'], delta=1)
        self.assertLess(first['x'] + first['width'], last['x'])
        self.assertAlmostEqual(first['width'], last['width'], delta=1)
        self.assertAlmostEqual(last['x'] + last['width'],
            actions.bounding_box()['x'] + actions.bounding_box()['width'],
            delta=1)

        page.set_viewport_size({'width': 1280, 'height': 900})
        page.locator('[data-panel-option="menu"]').click()
        expect(page.locator('#cassini')).to_have_class(
            re.compile(r'\bvs-panel-none\b'))
        opener = page.locator('.vs-record-button', has_text='Open')
        left_gap, right_gap = opener.evaluate('''button => {
            const box = button.getBoundingClientRect();
            return [button.firstElementChild.getBoundingClientRect().left - box.left,
                box.right - button.lastElementChild.getBoundingClientRect().right];
        }''')
        self.assertGreaterEqual(min(left_gap, right_gap), 13)
        invoice = page.get_by_role('button', name='Invoice', exact=True)
        changes = page.get_by_role('button', name='Canvis de tasques de prova')
        expect(changes).to_be_visible()
        self.assertAlmostEqual(invoice.bounding_box()['y'],
            changes.bounding_box()['y'], delta=1)
        self.assertEqual(changes.locator('span').last.evaluate(
            '''label => {
                const range = document.createRange();
                range.selectNodeContents(label);
                return range.getClientRects().length;
            }'''), 1)
        self.assertGreater(changes.bounding_box()['width'],
            invoice.bounding_box()['width'])

        html_document = page.locator('[data-field="document_value"]')
        html_frame = html_document.locator('iframe.vs-document-content')
        expect(html_frame).to_have_css('height', '320px')
        preview = page.locator('.vs-group', has=html_document)
        self.assertAlmostEqual(html_frame.bounding_box()['width'],
            preview.bounding_box()['width'], delta=1)
        expect(html_frame).to_have_attribute('sandbox', '')
        expect(html_frame).to_have_attribute('style', 'height:320px')
        expect(html_document.locator('.vs-binary-widget')).to_have_count(0)
        expect(page.frame_locator(
            '[data-field="document_value"] iframe').get_by_text(
                'Cassini document preview')).to_be_visible()

        html_url = urljoin(page.url, html_frame.get_attribute('src'))
        html_response = page.context.request.get(html_url)
        self.assertTrue(html_response.ok)
        self.assertEqual(
            html_response.headers['content-type'], 'text/html')
        self.assertEqual(
            html_response.headers['content-disposition'],
            'inline; filename="preview.html"')
        self.assertIn('no-store', html_response.headers['cache-control'])

        pdf_document = page.locator('[data-field="binary_value"]')
        pdf_object = pdf_document.locator('object.vs-document-content')
        expect(pdf_object).to_have_attribute('type', 'application/pdf')
        expect(pdf_object).to_have_attribute('style', 'height:240px')
        expect(pdf_document.locator('.vs-binary-widget')).to_have_count(0)

        pdf_url = urljoin(page.url, pdf_object.get_attribute('data'))
        pdf_response = page.context.request.get(pdf_url)
        self.assertTrue(pdf_response.ok)
        self.assertEqual(
            pdf_response.headers['content-type'], 'application/pdf')
        self.assertEqual(
            pdf_response.headers['content-disposition'],
            'inline; filename="preview.pdf"')

        with page.expect_response('**/shell/compact') as response:
            page.set_viewport_size({'width': 390, 'height': 844})
        self.assertTrue(response.value.ok, response.value.status)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        for control in (invoice, changes, html_frame):
            expect(control).to_be_visible()
            box = control.bounding_box()
            self.assertGreaterEqual(box['x'], 0)
            self.assertLessEqual(box['x'] + box['width'], 390)

        with page.expect_response('**/shell/desktop') as response:
            page.set_viewport_size({'width': 1230, 'height': 820})
        self.assertTrue(response.value.ok, response.value.status)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        page.emulate_media(reduced_motion='reduce')
        page.get_by_role('button', name='New', exact=True).first.click()
        expect(text).to_have_value('')
        mark = page.get_by_role('button', name='Mark', exact=True)
        expect(mark).to_be_enabled()
        text.fill('Save before marking')
        with page.expect_response(lambda r: '/button/mark' in r.url):
            mark.click()
        expect(page.locator('[data-field="selection_value"] select')).to_have_value(
            'marked')
        with Transaction().start(self.database, 1, readonly=True):
            Widget = Pool().get('cassini.test.widget')
            saved, = Widget.search([('text_value', '=', 'Save before marking')])
            self.assertEqual(saved.selection_value, 'marked')

        menu = page.locator('[data-panel-option="menu"]')
        menu.click()
        page.get_by_role('button', name='Projectes', exact=True).click()
        horizontal = page.locator('.vs-hpaned > .vs-pane-handle')
        vertical = page.locator('.vs-vpaned > .vs-pane-handle')
        expect(horizontal).to_have_css('cursor', 'ew-resize')
        expect(vertical).to_have_css('cursor', 'ns-resize')
        left = page.locator('.vs-hpaned > .vs-child').first
        top = page.locator('.vs-vpaned > .vs-child').first
        self.assertAlmostEqual(left.bounding_box()['width'], 480, delta=5)
        menu.click()
        expect(menu).to_have_attribute('aria-pressed', 'false')
        width = left.bounding_box()['width']
        height = top.bounding_box()['height']
        editor = top.locator('textarea')
        editor_height = editor.bounding_box()['height']
        expect(vertical).to_have_css('color', 'rgb(133, 133, 133)')
        horizontal.hover()
        expect(horizontal).to_have_css('color', 'rgb(51, 122, 183)')
        for handle, dx, dy in ((horizontal, 110, 0), (vertical, 0, -55)):
            handle.hover()
            x, y = handle.evaluate('''node => {
                const r = node.getBoundingClientRect();
                return [r.x + r.width / 2, r.y + r.height / 2];
            }''')
            page.mouse.down()
            page.mouse.move(x + dx, y + dy, steps=6)
            page.mouse.up()
        self.assertAlmostEqual(left.bounding_box()['width'], width + 110, delta=2)
        self.assertAlmostEqual(top.bounding_box()['height'], height - 55, delta=2)
        self.assertAlmostEqual(editor.bounding_box()['height'], editor_height - 55, delta=2)
        page.reload(wait_until='domcontentloaded')
        expect(vertical).to_be_visible()
        self.assertAlmostEqual(left.bounding_box()['width'], width + 110, delta=2)
        self.assertAlmostEqual(top.bounding_box()['height'], height - 55, delta=2)
        page.get_by_role('button', name='User menu').click()
        page.get_by_role('menuitem', name='Switch light/dark mode').click()
        expect(page.locator('html')).to_have_attribute('data-theme', 'dark')
        vertical.hover()
        expect(horizontal).to_have_css('color', 'rgb(133, 133, 133)')
        expect(vertical).to_have_css('color', 'rgb(128, 191, 242)')
        vertical.press('ArrowDown')
        self.assertGreater(top.bounding_box()['height'], height - 55)
        horizontal.dblclick()
        expect(horizontal).to_have_attribute('aria-valuenow', '50')
        with page.expect_response('**/shell/compact') as response:
            page.set_viewport_size({'width': 390, 'height': 820})
        self.assertTrue(response.value.ok, response.value.status)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        expect(horizontal).to_be_in_viewport()
        expect(vertical).to_be_in_viewport()
        self.assertLess(horizontal.bounding_box()['x'] + horizontal.bounding_box()['width'],
            vertical.bounding_box()['x'] + 1)
