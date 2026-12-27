from decimal import Decimal

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.account.tests.test_module import create_chart
from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.company.tests import create_company, set_company
from trytond.modules.voyager.tests.tools import browser


class TestPapyrusInvoice(WebTestCase):
    modules = ['cassini', 'account_common', 'papyrus_model']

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
                SequenceType = pool.get('ir.sequence.type')
                kind, = SequenceType.search([('name', '=', 'Papyrus Document')])
                sequence, = pool.get('ir.sequence').create([{
                            'name': 'Document Sequence', 'sequence_type': kind.id,
                            'company': company.id}])
                queue, = pool.get('papyrus.queue').create([{
                            'name': 'Invoice Queue', 'type': 'document',
                            'model_type': 'invoice', 'company': company.id,
                            'document_sequence': sequence.id, 'source_directory': '.',
                            'storage_directory': '.', 'scheduler': False}])
                document, = pool.get('papyrus.document').create([{
                            'queue': queue.id, 'model_type': 'invoice'}])
                Invoice.write([invoice], {'document': document.id})
                data = pool.get('ir.model.data')
                action, = pool.get('ir.action.act_window').create([{
                            'name': 'Test Papyrus', 'res_model': 'papyrus.document',
                            'domain': '[]', 'context': '{}', 'search_value': '[]'}])
                pool.get('ir.action.act_window.view').create([{
                            'sequence': 1, 'act_window': action.id,
                            'view': data.get_id('papyrus', 'papyrus_document_view_form')}])
                pool.get('ir.ui.menu').create([{
                            'name': 'Test Papyrus', 'action': str(action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Test Papyrus', exact=True).click()
        lines = page.locator('[data-field="invoice"] [data-x2many="lines"]')
        new = lines.get_by_role('button', name='New', exact=True)
        expect(new).to_be_enabled()
        new.click()
        dialog = page.locator('.vs-relation-record-dialog')
        expect(dialog.locator('.vs-screen')).to_have_attribute(
            'data-initial-focus', 'false')
        account = dialog.locator('[data-field="account"]')
        account.locator('[data-relation-input]').fill(code, timeout=5000)
        option = account.locator(f'[data-relation-choice="{expense.id}"]')
        expect(option).to_be_visible()
        option.press('Enter')
        expect(dialog.locator('[data-x2many="taxes"] .vs-row')).to_contain_text(
            '20% VAT')
        for name, value in [('unit_price', '10'), ('quantity', '2')]:
            cell = dialog.locator(f'[data-field="{name}"]')
            cell.locator('[data-numeric-display]').click(timeout=5000)
            editor = cell.locator('[data-numeric-editor]')
            with page.expect_response('**/field/' + name):
                editor.fill(value)
                editor.blur()
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(lines.locator('.vs-row')).to_have_count(2)
        with Transaction().start(self.database, 1):
            self.assertEqual(len(Invoice(invoice.id).lines), 1)
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            self.assertEqual(len(Invoice(invoice.id).lines), 2)
            saved, = Invoice(invoice.id).taxes
            self.assertEqual(saved.id, original.id)
            self.assertEqual(saved.amount, Decimal('6'))
