from playwright.sync_api import Page, expect
from trytond.modules.company.tests import create_company
from trytond.pool import Pool
from trytond.pyson import Date, Eval, If, PYSONEncoder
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
            # The stock form computes the hidden stock_date_end from the
            # date entered by the user. An empty date means no upper bound.
            forecast, = ActionWindow.create([{
                        'name': 'Forecast Context',
                        'res_model': 'company.company',
                        'context_model': 'stock.products_by_locations.context',
                        'context_domain': PYSONEncoder().encode([
                                ('id', '=', If(
                                        Eval('stock_date_end', Date())
                                        == Date(9999, 12, 31),
                                        company.id, -1))]),
                        }])
            margins = ActionWindow(ModelData.get_id(
                    'stock', 'act_reporting_margin_main'))
            for name, action in [
                    ('Context Inventory', inventory),
                    ('Context Turnover', turnover),
                    ('Context Locations', by_location),
                    ('Forecast Context', forecast),
                    ('Margin Context', margins)]:
                Menu.create([{'name': name, 'action': str(action)}])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        search = page.get_by_label('Global search')
        search.fill('Context Inventory')
        page.locator('[data-global-search-result]',
            has_text='Context Inventory').click()
        params = page.locator('.vs-context-form')
        expect(params).to_have_attribute(
            'data-context-model', 'stock.reporting.inventory.context')
        search_bar = page.locator('.vs-toolbar > .vs-search-toolbar')
        for theme, color in [('light', 'rgb(255, 255, 255)'),
                ('dark', 'rgb(32, 32, 32)')]:
            if theme == 'dark':
                page.get_by_role('button', name='User menu').click()
                page.get_by_role(
                    'menuitem', name='Switch light/dark mode').click()
            expect(params).to_have_css('background-color', color)
            expect(search_bar).to_have_css('background-color', color)
            expect(page.locator('.vs-toolbar')).not_to_have_css(
                'background-color', color)
            # Read both rectangles in the same frame during the window
            # opening animation. Separate calls can observe different offsets.
            box, bar = params.evaluate("""form => {
                const search = form.parentElement.querySelector('.vs-search-toolbar');
                return [form.getBoundingClientRect().toJSON(),
                        search.getBoundingClientRect().toJSON()];
            }""")
            self.assertAlmostEqual(box['left'], bar['left'], delta=1)
            self.assertAlmostEqual(box['right'], bar['right'], delta=1)
            self.assertAlmostEqual(box['bottom'], bar['top'], delta=1)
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

        search.fill('Forecast Context')
        page.locator('[data-global-search-result]',
            has_text='Forecast Context').click()
        date = params.locator('[data-field="forecast_date"] input[type="text"]')
        expect(date).to_be_visible()
        expect(rows).to_have_count(0)
        date.fill('')
        date.press('Tab')
        expect(rows).to_have_count(1)
        page.reload()
        expect(date).to_have_value('')
        expect(rows).to_have_count(1)

        search.fill('Margin Context')
        page.locator('[data-global-search-result]',
            has_text='Margin Context').click()
        period = params.locator('[data-field="period"] select')
        expect(period).to_have_value('month')
        with page.expect_response(
                lambda r: '/record/context/field/period' in r.url):
            period.select_option('year')
        lost = params.locator('[data-field="include_lost"] input')
        with page.expect_response(
                lambda r: '/record/context/field/include_lost' in r.url):
            lost.check()
        page.reload()
        expect(lost).to_be_checked()
        expect(period).to_have_value('year')
        page.set_viewport_size({'width': 390, 'height': 844})
        expect(params).to_be_visible()
        self.assertTrue(params.evaluate(
            'form => form.scrollWidth <= form.clientWidth'))
