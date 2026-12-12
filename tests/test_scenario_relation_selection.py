from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestRelationSelection(WebTestCase):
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
            Site = pool.get('www.site')
            View = pool.get('ir.ui.view')
            Widget = pool.get('cassini.test.widget')


            Group = pool.get('res.group')
            groups = Group.create([
                    {'name': f'Selection group {i:02}'} for i in range(20)])
            Widget.create([{
                        'char_value': 'Selection',
                        'binary_value': b'',
                        'one2many_value': [('create', [
                                    {'name': 'First child'},
                                    {'name': 'Second child'}])],
                        'many2many_value': [('add', [g.id for g in groups])],
                        }])
            view, = View.create([{
                        'model': 'cassini.test.widget',
                        'type': 'form',
                        'data': (
                            '<form col="1">'
                            '<field name="binary_value"/>'
                            '<field name="one2many_value"/>'
                            '<field name="many2many_value"/>'
                            '</form>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Relation Selection',
                        'res_model': 'cassini.test.widget',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': action.id,
                        }])
            Menu.create([{
                        'name': 'Cassini Relation Selection',
                        'action': str(action),
                        }])
            if not Site.search([('type', '=', 'cassini')]):
                Site.create([{
                            'name': 'Cassini',
                            'type': 'cassini',
                            'url': 'http://localhost/',
                            }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        page.goto(
            f'{self.base_url}/{self.database}/cassini/',
            wait_until='domcontentloaded')
        page.locator('#username').fill(self.user)
        page.locator('#password').fill(self.password)
        page.get_by_role('button', name='Sign in').click()
        page.locator('[data-panel-option="menu"]').click()
        with page.expect_response(
                lambda response: '/open/menu/' in response.url):
            page.get_by_role(
                'button', name='Cassini Relation Selection', exact=True).click()


        binary = page.locator('[data-field="binary_value"]')
        expect(binary.locator('[data-binary-size]')).to_have_value('0B')
        with page.expect_download() as download:
            binary.get_by_role('link', name='Save as').click()
        self.assertEqual(download.value.suggested_filename, 'Selection')
        self.assertEqual(download.value.path().read_bytes(), b'')

        children = page.locator('[data-field="one2many_value"]')
        children.get_by_text('First child', exact=True).click()
        expect(children.locator('.vs-row-selected')).to_have_count(1)
        children.get_by_text('Second child', exact=True).click(
            modifiers=['Control'])
        expect(children.locator('.vs-row-selected')).to_have_count(2)
        children.get_by_role('button', name='Delete', exact=True).click()
        chooser = page.locator('.vs-relation-search-dialog')
        expect(chooser.locator('input[name="value"]:checked')).to_have_count(2)
        chooser.get_by_text('First child', exact=True).click()
        chooser.get_by_role('button', name='Delete', exact=True).click()
        expect(chooser).to_have_count(0)
        expect(children.locator('.vs-x2many-row-deleted')).to_contain_text(
            ['Second child'])

        groups = page.locator('[data-field="many2many_value"]')
        groups.get_by_text('Selection group 00', exact=True).click()
        expect(groups.locator('.vs-row-selected')).to_have_count(1)
        groups.get_by_text('Selection group 19', exact=True).click(
            modifiers=['Shift'])
        expect(groups.locator('.vs-row-selected')).to_have_count(20)
        groups.get_by_role('button', name='Remove', exact=True).click()
        expect(chooser.locator('input[name="value"]:checked')).to_have_count(20)
        query = chooser.locator('input[name="query"]')
        query.fill('Selection group 19')
        query.press('Enter')
        expect(chooser.locator('input[name="value"]')).to_have_count(1)
        chooser.get_by_role('button', name='Remove', exact=True).click()
        expect(chooser).to_have_count(0)
        expect(groups.locator('.vs-x2many-row-deleted')).to_contain_text(
            ['Selection group 19'])
