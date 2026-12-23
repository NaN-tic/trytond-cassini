from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.exceptions import UserError
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.cassini.widgets import WidgetRenderer, binary_filename
from trytond.modules.voyager.tests.tools import browser


class TestFieldRoundtrips(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Menu = pool.get('ir.ui.menu')

            action, = ActionWindow.create([{
                        'name': 'Cassini Field Roundtrips',
                        'res_model': 'res.group',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            Menu.create([{
                        'name': 'Cassini Field Roundtrips',
                        'action': str(action),
                        }])
            pool.get('res.group').create([{'name': 'Roundtrip record'}])
            transaction.commit()

    def test_binary_metadata(self):
        definition = {'type': 'binary', 'filename_ext': 'pdf'}
        with Transaction().start(self.database, 1), patch.object(
                WidgetRenderer, 'htmx', return_value={}), patch.object(
                WidgetRenderer, 'binary_href', return_value=None):
            renderer = WidgetRenderer(
                {'id': 'test', 'model': 'cassini.test.widget'},
                {'key': 'new'}, {'fields': {'binary_value': definition}})
            for widget, filters in [('binary', '.pdf'), ('image', 'image/png')]:
                control = renderer.render('binary_value', {
                        'widget': widget, 'filters': filters})
                self.assertIn(f'accept="{filters}"', control.render())
        name = binary_filename(definition, 'invoice.pdf')
        self.assertEqual(name, 'invoice')
        self.assertEqual(binary_filename(definition, name, 'record'),
            'invoice.pdf')
        self.assertEqual(binary_filename(definition, None, 'record'),
            'record.pdf')
        self.assertEqual(binary_filename(definition, 'invoice.pdf', 'record'),
            'invoice.pdf')

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role(
            'button', name='Cassini Field Roundtrips', exact=True).click()

        # Save a new group while its last field change is still pending.
        page.get_by_role('button', name='New').click()
        name = page.locator('[data-field="name"] input')
        expect(name).to_be_focused()
        expect(name).to_have_css('border-bottom-color', 'rgb(51, 122, 183)')
        name.fill('Saved Without Waiting')
        page.get_by_role('button', name='Save', exact=True).click()

        expect(page.locator('[data-field="name"] input')).to_have_value(
            'Saved Without Waiting')
        expect(page.locator('.vs-window-dirty-status')).to_have_count(0)
        with Transaction().start(self.database, 1):
            Group = Pool().get('res.group')
            self.assertEqual(Group.search([
                        ('name', '=', 'Saved Without Waiting'),
                        ], count=True), 1)

        page.get_by_label('Switch view').click()
        page.get_by_text('Roundtrip record', exact=True).dblclick()
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            name.fill('First edit')
        expect(page.get_by_text('Unsaved changes')).to_be_visible()
        expect(name).to_be_focused()
        expect(name).to_have_css('border-bottom-color', 'rgb(215, 156, 54)')
        name.blur()
        expect(name).to_have_css('border-bottom-color', 'rgb(215, 156, 54)')
        page.reload()
        expect(name).to_have_value('First edit')
        expect(name).to_have_css('border-bottom-color', 'rgb(215, 156, 54)')
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            name.fill('Roundtrip record')
        expect(name).to_have_css('border-bottom-color', 'rgb(51, 122, 183)')
        editor = name.element_handle()
        with page.expect_response(
                lambda response: '/field/name' in response.url) as edit:
            name.fill('Second edit')
        self.assertEqual(edit.value.status, 204)
        expect(page.locator('[data-pending-field-requests]')).to_have_count(0)
        page.get_by_role('button', name='User menu').click()
        page.get_by_role(
            'menuitem', name='Switch light/dark mode').click()
        expect(page.locator('html')).to_have_attribute('data-theme', 'dark')
        self.assertTrue(editor.evaluate('input => input.isConnected'))
        expect(name).to_have_value('Second edit')
        expect(name).to_have_css('border-bottom-color', 'rgb(242, 185, 83)')
        with patch.object(Group, 'write', side_effect=UserError(
                    'Cannot save this group', 'Choose another name.')):
            page.get_by_role('button', name='Save', exact=True).click()
            error = page.get_by_role('alertdialog', name='Error')
            expect(error).to_contain_text('Cannot save this group')
            expect(error).to_contain_text('Choose another name.')
            expect(error.get_by_role('button')).to_have_count(1)
            error.get_by_role('button', name='Close').click()
        expect(name).to_have_value('Second edit')
        expect(page.locator('.vs-window-dirty-status')).to_be_visible()
        page.get_by_role('button', name='Save', exact=True).click()
        expect(page.locator('.vs-field-modified')).to_have_count(0)
        name.focus()
        expect(name).to_have_css('border-bottom-color', 'rgb(128, 191, 242)')
        save = page.get_by_role('button', name='Save', exact=True)
        expect(save).to_be_disabled()
        name.fill('Immediate shortcut')
        with page.expect_response('**/records/save'):
            name.press('Control+s')
        expect(save).to_be_disabled()
        with Transaction().start(self.database, 1):
            self.assertEqual(Group.search([('name', '=', 'Immediate shortcut')], count=True), 1)
        name.fill('Last edit before closing')
        page.locator('.vs-tab-close').click()
        dialog = page.get_by_role('alertdialog', name='Unsaved changes')
        expect(dialog).to_be_visible()
        dialog.get_by_role('button', name='Save and close').click()
        expect(page.locator('.vs-tab')).to_have_count(0)
        page.get_by_role(
            'button', name='Cassini Field Roundtrips', exact=True).click()
        expect(page.get_by_text(
            'Last edit before closing', exact=True)).to_be_visible()

        page.route('**/close', lambda route: route.fulfill(status=503),
            times=1)
        with page.expect_response(
                lambda response: response.status == 503):
            page.locator('.vs-tab-close').click()
        expect(page.locator('.vs-tab')).to_be_visible()
        expect(page.get_by_text(
            'Last edit before closing', exact=True)).to_be_visible()
        page.locator('.vs-tab-close').click()
        expect(page.locator('.vs-tab')).to_have_count(0)
