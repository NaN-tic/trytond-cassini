from decimal import Decimal

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.company.tests import create_company, set_company
from trytond.modules.voyager.tests.tools import browser


class TestProductNavigation(WebTestCase):
    modules = ['cassini', 'product']

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            unit = pool.get('ir.model.data').get_id('product', 'uom_unit')
            with set_company(create_company()):
                pool.get('product.template').create([{
                            'name': name,
                            'default_uom': unit,
                            'type': 'goods',
                            'list_price': Decimal('45.50'),
                            'products': [('create', [
                                        {'cost_price': Decimal('12.50')}
                                        for _ in range(count)])],
                            } for name, count in [
                            ('Assorted sizes', 48), ('Basic item', 1),
                            ('Colour range', 3)]])
            view, = pool.get('ir.ui.view').create([{
                        'model': 'product.template',
                        'type': 'tree',
                        'data': (
                            '<tree><field name="name"/>'
                            '<field name="list_price" tree_invisible="1"/>'
                            '<field name="cost_price"/>'
                            '<field name="products" optional="1"/></tree>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Browse products',
                        'res_model': 'product.template',
                        'order': '[["name", "ASC"]]',
                        'act_window_views': [('create', [{
                                        'sequence': 1, 'view': view.id,
                                        }])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Browse products',
                        'action': str(action),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Browse products', exact=True).click()
        rows = page.locator('.vs-screen .vs-row')
        expect(rows).to_have_count(3)
        expect(rows.nth(0)).to_contain_text('Assorted sizes')
        expect(rows.nth(1)).to_contain_text('Basic item')
        expect(rows.nth(2)).to_contain_text('Colour range')
        expect(rows.nth(0).locator('.vs-numeric-value')).to_have_text('')
        expect(rows.nth(1)).to_contain_text('12.50')
        variants = page.locator('.vs-screen col[data-column-field="products"]')
        expect(variants).to_have_count(0)
        page.get_by_label('Columns', exact=True).click()
        page.locator('.vs-column-option', has_text='Variants').get_by_role(
            'checkbox').check()
        expect(variants).to_have_count(1)
        values = rows.locator('td:last-child')
        expected = ['(48)', 'Basic item',
            'Colour range, Colour range, Colour range']
        expect(values).to_have_text(expected)
        page.reload()
        expect(values).to_have_text(expected)
        expect(rows.nth(1)).to_contain_text('12.50')
