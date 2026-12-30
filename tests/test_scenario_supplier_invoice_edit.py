from decimal import Decimal

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.account.tests.test_module import create_chart
from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.company.tests import create_company, set_company
from trytond.modules.voyager.tests.tools import browser


class TestSupplierInvoiceEdit(WebTestCase):
    modules = ['cassini', 'account_common']

    @browser()
    def test(self, page: Page):
        with Transaction().start(self.database, 1,
                _lock_tables=['account_configuration']) as transaction:
            pool = Pool()
            Invoice = pool.get('account.invoice')
            company = create_company()
            with set_company(company):
                create_chart(company, tax=True)
                party, = pool.get('party.party').create([{
                            'name': 'Electricity supplier',
                            'addresses': [('create', [{}])],
                            }])
                expense, = pool.get('account.account').search([
                        ('type.expense', '=', True),
                        ('closed', '=', False)], limit=1)
                tax, = pool.get('account.tax').search([('name', '=', '20% VAT')])
                expense.taxes = [tax]
                expense.save()
                code = expense.code
                invoice, = Invoice.create([{
                            'type': 'in', 'party': party.id,
                            'invoice_address': party.addresses[0].id,
                            'account': party.account_payable_used.id,
                            'reference': 'Power bill',
                            'lines': [('create', [{
                                        'account': expense.id, 'quantity': 1,
                                        'unit_price': Decimal('10'),
                                        'description': 'Electricity',
                                        'taxes': [('add', [tax.id])],
                                        }])],
                            }])
                Invoice.update_taxes([invoice])
                original, = invoice.taxes
                action = pool.get('ir.model.data').get_id(
                    'account_invoice', 'act_invoice_in_form')
                pool.get('ir.ui.menu').create([{
                            'name': 'Edit supplier bills',
                            'action': 'ir.action.act_window,%s' % action,
                            }])
            transaction.commit()

        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Edit supplier bills', exact=True).click()
        page.get_by_text('Power bill', exact=True).dblclick(timeout=8000)
        taxes = page.locator('[data-field="taxes"] .vs-x2many-row').filter(
            has_text='20% VAT')
        expect(taxes).to_be_visible()
        lines = page.locator('[data-field="lines"]')
        lines.locator('[data-x2many-action="open"]').click()
        dialog = page.locator('.vs-o2m-dialog')
        product = dialog.locator('[data-field="product"]')
        entry = product.locator('[data-relation-input]')
        entry.focus(timeout=5000)
        product.get_by_role('button', name='Search a record').click()
        picker = page.locator('.vs-relation-search-dialog')
        search = picker.locator('.vs-search-input')
        expect(search).to_be_focused()
        expect(search).to_be_in_viewport()
        results = picker.locator('.vs-relation-selection-form > .vs-table-wrap')
        self.assertLess(search.bounding_box()['y'], results.bounding_box()['y'])
        expect(picker.get_by_role('button', name='Cancel')).to_be_in_viewport()
        # The last delayed form focus runs one second after the click.
        page.wait_for_timeout(1100)
        page.keyboard.type('lamp')
        expect(search).to_have_value('lamp')
        expect(entry).to_have_value('')
        picker.get_by_role('button', name='Cancel').click()
        expect(picker).to_be_hidden()
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(dialog).to_be_hidden()

        lines.get_by_role('button', name='New', exact=True).click()
        rows = lines.locator('.vs-x2many-row')
        expect(rows).to_have_count(2)
        row = rows.last
        account = row.locator('[data-field="account"] [data-relation-input]')
        account.fill(code)
        with page.expect_response('**/field/account'):
            page.locator('.vs-relation-option', has_text=code).first.click(timeout=5000)
        for name, value in [('unit_price', '10'), ('quantity', '2'), ('quantity', '3')]:
            cell = row.locator(f'[data-field="{name}"]')
            cell.locator('[data-numeric-display]').click(timeout=5000)
            editor = cell.locator('[data-numeric-editor]')
            with page.expect_response('**/field/' + name):
                editor.fill(value)
                editor.blur()
            expect(taxes).to_be_visible()
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        expect(page.get_by_text('Unsaved changes')).to_have_count(0)
        with Transaction().start(self.database, 1):
            saved, = Invoice(invoice.id).taxes
            self.assertEqual(saved.id, original.id)
            self.assertEqual(saved.amount, Decimal('8'))
