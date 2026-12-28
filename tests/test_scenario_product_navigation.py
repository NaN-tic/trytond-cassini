import json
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
            Lang = pool.get('ir.lang')
            ca, = Lang.search([('code', '=', 'ca')])
            Lang.write([ca], {'translatable': True})
            cls.catalan = ca.id
            unit = pool.get('ir.model.data').get_id('product', 'uom_unit')
            category, = pool.get('product.category').create([{'name': 'Footwear'}])
            with set_company(create_company()):
                pool.get('product.template').create([{
                            'name': name,
                            'default_uom': unit,
                            'categories': [('add', [category.id])],
                            'type': 'goods',
                            'list_price': Decimal('45.50'),
                            'products': [('create', [
                                        {'cost_price': Decimal('12.50'),
                                            'description': 'First line\nSecond line'}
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
                                        }, {
                                        'sequence': 2,
                                        'view': pool.get('ir.model.data').get_id(
                                            'product', 'template_view_form'),
                                        }])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Browse products',
                        'action': str(action),
                        }, {
                        'name': 'Browse categories',
                        'action': 'ir.action.act_window,%s' % pool.get(
                            'ir.model.data').get_id('product', 'act_category_tree'),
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

        # Translate the existing variant in the template's embedded form.
        rows.nth(1).dblclick()
        variants = page.locator('[data-field="products"]')
        description = variants.locator('[data-field="description"]')
        expect(description.locator('textarea')).to_have_value('First line\nSecond line')
        translate = description.locator('.vs-translate')
        translate.click()
        dialog = page.get_by_role('dialog', name='Translate', exact=True)
        expect(dialog).to_have_js_property('offsetTop', 32)
        key = f'translation-{self.catalan}'
        entry = dialog.locator(f'textarea#{key}')
        expect(entry).to_be_disabled()
        dialog.locator(f'[data-edit-translation="{key}"]').check()
        translated = '\nPrimera línia\n\n  Segona línia & <text>\n'
        entry.fill(translated)
        dialog.get_by_role('button', name='OK').click()
        expect(dialog).to_have_count(0)
        with Transaction().start(self.database, 1, context={'language': 'ca'}):
            Product = Pool().get('product.product')
            variant, = Product.search([('template.name', '=', 'Basic item')])
            self.assertEqual(variant.description, 'First line\nSecond line')
        page.reload()
        translate.click()
        expect(entry).to_have_value(translated)
        dialog.get_by_role('button', name='Cancel').click()
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1, context={'language': 'ca'}):
            self.assertEqual(Product(variant.id).description, translated)
        page.clock.install()
        page.reload()
        expect(description.locator('textarea')).to_have_value('First line\nSecond line')
        translate.click()
        expect(entry).to_have_value(translated)
        dialog.get_by_role('button', name='Cancel').click()

        variants.get_by_role('button', name='Open', exact=True).first.click()
        popup = page.locator('.vs-relation-record-dialog')
        # Let the variant form finish taking focus before editing its translation.
        expect(popup.locator('.vs-screen')).to_have_attribute(
            'data-initial-focus', 'false')
        popup.locator('[data-field="description"] .vs-translate').click()
        expect(entry).to_have_value(translated)
        dialog.locator(f'[data-edit-translation="{key}"]').check()
        # Run the pending form focus retries while translating.
        page.clock.fast_forward(1000)
        expect(entry).to_be_focused()
        entry.fill('Discard this translation')
        expect(entry).to_have_value('Discard this translation')
        dialog.get_by_role('button', name='OK').click()
        expect(dialog).to_have_count(0)
        popup.get_by_role('button', name='Close', exact=True).click()
        expect(popup).to_have_count(0)
        translate.click()
        expect(entry).to_have_value('Discard this translation')
        dialog.get_by_role('button', name='Cancel').click()
        save = page.get_by_role('button', name='Save', exact=True)
        expect(save).to_be_enabled()
        page.get_by_role('button', name='Discard changes', exact=True).click()
        page.get_by_role('button', name='Discard', exact=True).click()
        # Wait until the clean form replaces the edited one.
        expect(save).to_be_disabled()
        translate.click()
        expect(entry).to_have_value(translated)
        dialog.get_by_role('button', name='Cancel').click()

        # A category opens a different tree of the same model. Simulate
        # widths saved with less horizontal space on the same display.
        page.get_by_role('button', name='Browse categories', exact=True).click()
        # The previous product form also has a single Footwear row.
        # Wait for the menu to replace it before updating the workspace.
        category_table = page.locator(
            '.vs-screen[data-view="tree"] table[data-column-model="product.category"]')
        expect(category_table.locator('.vs-row')).to_have_count(1)
        widths = {name: [80] for name in (
            'code', 'name', 'list_price', 'cost_price', 'default_uom',
            'type', 'products')}
        url = category_table.get_attribute('data-column-resize-url')
        response = page.request.post(self.base_url + url, form={
                'model': 'product.template', 'widths': json.dumps(widths),
                'screen_width': str(page.evaluate('screen.width'))},
            headers={'HX-Request': 'true'})
        self.assertEqual(response.status, 204)
        category_table.get_by_text('Footwear', exact=True).dblclick()
        expect(rows).to_have_count(3)
        table = page.locator('.vs-screen .vs-table-wrap > table').first
        expect(table).to_have_attribute('data-column-model', 'product.template')
        expect(table.locator('col[data-column-field="name"]')).to_have_attribute(
            'style', 'width:80px')
        self.assertTrue(table.evaluate('''table =>
            table.offsetWidth >= table.closest('.vs-active-panel').clientWidth - 2
        '''))

        # A price is readonly without a company but editable in each
        # individual company context. The template and variant share a model.
        with Transaction().start(self.database, 1) as transaction:
            User = Pool().get('res.user')
            company_id = User(1).company.id
            User.write([User(1)], {'company_filter': 'all'})
            transaction.commit()
        page.reload()
        trigger = page.get_by_role('button', name='Switch company')
        trigger.click()
        page.get_by_role('menuitemradio', name='All companies').click()
        warning = page.get_by_role('alertdialog', name='Confirm action')
        warning.get_by_role('button', name='Continue').click()
        expect(trigger).to_have_attribute('title', 'All companies')
        categories = page.get_by_role('button', name='Browse categories', exact=True)
        if not categories.is_visible():
            page.locator('[data-panel-option="menu"]').click()
        categories.click()
        category_table.get_by_text('Footwear', exact=True).dblclick()
        product = rows.filter(has_text='Basic item')
        expect(product).to_contain_text('(multiple values)')
        values = product.locator('.vs-company-values').first
        expect(values).to_have_css('white-space', 'nowrap')
        values.click()
        dialog = page.get_by_role('dialog', name='Company values')
        expect(dialog.locator('tbody tr')).to_have_count(1)
        dialog.locator('[data-numeric-display]').click()
        editor = dialog.locator('[data-numeric-editor]')
        self.assertEqual(Decimal(editor.input_value()), Decimal('45.50'))
        editor.fill('58.75')
        editor.press('Tab')
        dialog.get_by_role('button', name='OK').click()
        expect(dialog).to_have_count(0)
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1, context={'company': company_id}):
            template, = Pool().get('product.template').search([('name', '=', 'Basic item')])
            self.assertEqual(template.list_price, Decimal('58.75'))
