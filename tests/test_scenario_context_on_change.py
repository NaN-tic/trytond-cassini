from playwright.sync_api import Page, expect
from trytond.modules.company.tests import create_company
from trytond.pool import Pool
from trytond.pyson import Date, Eval, If, PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestContextOnChange(WebTestCase):
    modules = ['cassini', 'stock']
    timeout = 20000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            Action = pool.get('ir.action.act_window')
            Menu = pool.get('ir.ui.menu')
            Site = pool.get('www.site')
            User = pool.get('res.user')
            company = create_company('Forecast Company')
            User.write([User(1)], {
                    'companies': [('add', [company.id])],
                    'company': company.id,
                    })
            if not Site.search([('type', '=', 'cassini')]):
                Site.create([{
                            'name': 'Cassini',
                            'type': 'cassini',
                            'url': 'http://localhost/',
                            }])
            # The stock form computes the hidden stock_date_end from the
            # date entered by the user. An empty date means no upper bound.
            forecast, = Action.create([{
                        'name': 'Forecast Context',
                        'res_model': 'company.company',
                        'context_model': 'stock.products_by_locations.context',
                        'context_domain': PYSONEncoder().encode([
                                ('id', '=', If(
                                        Eval('stock_date_end', Date())
                                        == Date(9999, 12, 31),
                                        company.id, -1))]),
                        }])
            margins = Action(pool.get('ir.model.data').get_id(
                    'stock', 'act_reporting_margin_main'))
            Menu.create([{
                        'name': 'Forecast Context', 'action': str(forecast),
                        }, {
                        'name': 'Margin Context', 'action': str(margins),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        page.goto(f'{self.base_url}/{self.database}/cassini/')
        page.locator('#username').fill(self.user)
        page.locator('#password').fill(self.password)
        page.get_by_role('button', name='Sign in').click()
        search = page.get_by_label('Global search')
        search.fill('Forecast Context')
        page.locator('[data-global-search-result]',
            has_text='Forecast Context').click()
        params = page.locator('.vs-context-form')
        date = params.locator('[data-field="forecast_date"] input[type="text"]')
        expect(date).to_be_visible()
        rows = page.locator('.vs-active-panel .vs-row')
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
