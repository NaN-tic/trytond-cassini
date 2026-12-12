from playwright.sync_api import Page, expect
from trytond.modules.company.tests import create_company
from trytond.pool import Pool
from trytond.pyson import Eval, PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestContextForm(WebTestCase):
    modules = ['cassini', 'stock']
    timeout = 20000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Location = pool.get('stock.location')
            Menu = pool.get('ir.ui.menu')
            ModelData = pool.get('ir.model.data')
            Site = pool.get('www.site')
            User = pool.get('res.user')

            company = create_company('Cassini Stock Company')
            storage, = Location.create([{
                        'name': 'Cassini Storage',
                        'type': 'storage',
                        }])
            warehouse, = Location.create([{
                        'name': 'Cassini Warehouse',
                        'type': 'warehouse',
                        'input_location': storage.id,
                        'output_location': storage.id,
                        'storage_location': storage.id,
                        }])
            User.write([User(1)], {
                    'companies': [('add', [company.id])],
                    'company': company.id,
                    })
            inventory = ActionWindow(ModelData.get_id(
                    'stock', 'act_reporting_inventory'))
            turnover = ActionWindow(ModelData.get_id(
                    'stock', 'act_reporting_inventory_turnover'))
            by_location, = ActionWindow.create([{
                        'name': 'Context Locations',
                        'res_model': 'stock.location',
                        'context_model': 'stock.reporting.inventory.context',
                        'context': PYSONEncoder().encode({
                                'location': warehouse.id}),
                        'context_domain': PYSONEncoder().encode([
                                ('id', '=', Eval('location', -1))]),
                        }])
            for name, action in [
                    ('Context Inventory', inventory),
                    ('Context Turnover', turnover),
                    ('Context Locations', by_location)]:
                Menu.create([{'name': name, 'action': str(action)}])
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
        search = page.get_by_label('Global search')
        search.fill('Context Inventory')
        page.locator('[data-global-search-result]',
            has_text='Context Inventory').click()
        params = page.locator('.vs-context-form')
        expect(params).to_have_attribute(
            'data-context-model', 'stock.reporting.inventory.context')
        search_bar = page.locator('.vs-toolbar > .vs-search-toolbar')
        for theme, color in [('light', 'rgb(255, 255, 255)'),
                ('dark', 'rgb(23, 33, 31)')]:
            if theme == 'dark':
                page.get_by_role('button', name='User menu').click()
                page.get_by_role(
                    'menuitem', name='Switch light/dark mode').click()
            expect(params).to_have_css('background-color', color)
            expect(search_bar).to_have_css('background-color', color)
            expect(page.locator('.vs-toolbar')).not_to_have_css(
                'background-color', color)
            box = params.bounding_box()
            bar = search_bar.bounding_box()
            self.assertAlmostEqual(box['x'], bar['x'], delta=1)
            self.assertAlmostEqual(box['width'], bar['width'], delta=1)
            self.assertAlmostEqual(box['y'] + box['height'], bar['y'], delta=1)
        company = params.locator('[data-field="company"] [data-relation-input]')
        expect(company).to_have_value('Cassini Stock Company')
        product_type = params.locator('[data-field="product_type"] select')
        expect(product_type).to_have_value('product.template')
        with page.expect_response(
                lambda r: '/record/context/field/product_type' in r.url):
            product_type.select_option('product.product')
        page.reload()
        expect(product_type).to_have_value('product.product')
        expect(page.locator('.vs-window-dirty')).to_have_count(0)

        search.fill('Context Turnover')
        page.locator('[data-global-search-result]',
            has_text='Context Turnover').click()
        expect(params).to_have_attribute(
            'data-context-model', 'stock.reporting.inventory.turnover.context')
        start = params.locator('[data-field="from_date"] input[type="text"]')
        end = params.locator('[data-field="to_date"] input[type="text"]')
        self.assertTrue(start.input_value())
        self.assertTrue(end.input_value())
        with page.expect_response(
                lambda r: '/record/context/field/from_date' in r.url):
            start.fill('')
            start.press('Tab')
        expect(start).to_have_attribute('aria-invalid', 'true')

        search.fill('Context Locations')
        page.locator('[data-global-search-result]',
            has_text='Context Locations').click()
        rows = page.locator('.vs-active-panel .vs-row')
        expect(rows).to_have_count(1)
        expect(rows.first).to_contain_text('Cassini Warehouse')
        location = params.locator('[data-field="location"]')
        entry = location.locator('[data-relation-input]')
        entry.fill('Cassini Storage')
        location.locator('.vs-relation-option',
            has_text='Cassini Storage').click()
        expect(rows.first).to_contain_text('Cassini Storage')
        page.reload()
        expect(entry).to_have_value('Cassini Storage')
        expect(rows.first).to_contain_text('Cassini Storage')
        expect(page.locator('.vs-window-dirty')).to_have_count(0)
