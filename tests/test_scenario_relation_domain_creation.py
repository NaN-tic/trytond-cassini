from datetime import date
from decimal import Decimal
from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.account.tests.test_module import create_chart
from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.cassini.views import ViewRenderer, parse_architecture
from trytond.modules.cassini.widgets import WidgetRenderer
from trytond.modules.voyager.tests.tools import browser


class TestRelationDomainCreation(WebTestCase):
    modules = ['cassini', 'account_statement_enable_banking']
    timeout = 20000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1,
                _lock_tables=['account_configuration']) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Company = pool.get('company.company')
            Currency = pool.get('currency.currency')
            Menu = pool.get('ir.ui.menu')
            ModelData = pool.get('ir.model.data')
            Party = pool.get('party.party')
            PartyCategory = pool.get('party.category')
            User = pool.get('res.user')

            currency, = Currency.create([{
                        'name': 'Cassini Euro',
                        'symbol': '€',
                        'code': 'QAE',
                        'rounding': Decimal('0.01'),
                        'digits': 2,
                        }])
            dollar, = Currency.create([{
                        'name': 'Cassini Dollar', 'symbol': '$', 'code': 'QAD',
                        'rounding': Decimal('0.01'), 'digits': 2,
                        }])
            cls.dollar_id = dollar.id
            pool.get('currency.currency.rate').create([
                    {'currency': c.id, 'date': date.today(), 'rate': rate}
                    for c, rate in [(currency, Decimal('1')), (dollar, Decimal('1.1'))]
                    ])
            company_party, = Party.create([{
                        'name': 'Cassini Relation Company',
                        }])
            company, = Company.create([{
                        'party': company_party.id,
                        'currency': currency.id,
                        }])
            cls.company_id = company.id
            PartyCategory.create([{
                        'name': 'Cassini Party Category',
                        }])
            User.write([User(1)], {
                    'companies': [('add', [company.id])],
                    'company': company.id,
                    })

            fiscalyear_action = ActionWindow(ModelData.get_id(
                    'account', 'act_fiscalyear_form'))
            party_action = ActionWindow(ModelData.get_id(
                    'party', 'act_party_form'))
            Menu.create([{
                        'name': 'Cassini Fiscal Year Relations',
                        'action': str(fiscalyear_action),
                        }, {
                        'name': 'Cassini Party Relations',
                        'action': str(party_action),
                        }])
            with transaction.set_context(company=company.id):
                create_chart(company)
                Account = pool.get('account.account')
                account, = Account.search([
                        ('type', '!=', None), ('party_required', '=', False),
                        ('closed', '=', False)], limit=1)
                journal, = pool.get('account.journal').search([
                        ('type', '=', 'statement')], limit=1)
                sequence, = pool.get('ir.sequence').create([{
                            'name': 'Origin',
                            'sequence_type': ModelData.get_id(
                                'account_statement_common',
                                'sequence_type_account_statement_origin'),
                            }])
                bank, = pool.get('account.statement.journal').create([{
                            'name': 'Test bank', 'journal': journal.id,
                            'currency': currency.id, 'company': company.id,
                            'validation': 'amount', 'account': account.id,
                            'account_statement_origin_sequence': sequence.id,
                            }])
                statement, = pool.get('account.statement').create([{
                            'name': 'Test statement', 'journal': bank.id,
                            'company': company.id, 'date': date.today(),
                            'total_amount': Decimal('125.00'),
                            }])
                pool.get('account.statement.origin').create([{
                            'statement': statement.id, 'number': 'Test origin',
                            'second_currency': dollar.id,
                            'date': date.today(), 'amount': Decimal('125.00'),
                            }])
                action = ActionWindow(ModelData.get_id(
                        'account_statement_common', 'act_statement_origin_form'))
                Menu.create([{'name': 'Cassini Statement Origin',
                            'action': str(action)}])
            transaction.commit()

    def test_statement_lines(self):
        with Transaction().start(self.database, 1):
            Origin = Pool().get('account.statement.origin')
            Line = Pool().get('account.statement.line')
            view = Origin.fields_view_get(view_type='form')
            renderer = WidgetRenderer(
                {'model': Origin.__name__},
                {'values': {'statement': [42, 'Statement 42']}}, view)
            excluded = renderer.relation_excluded_fields(
                view['fields']['lines'], Origin._fields['lines'])
            self.assertCountEqual(excluded, ['origin', 'statement'])
            tree = Line.fields_view_get(view_type='tree')
            root = parse_architecture(tree)
            self.assertIsNotNone(root.find("field[@name='statement']"))
            _, columns, _ = ViewRenderer(None).tree_columns(
                {'exclude_fields': excluded}, root)
            names = [node.get('name') for node in columns]
            self.assertNotIn('statement', names)
            self.assertIn('party', names)
            self.assertIn('date', names)

    @browser()
    def test(self, page: Page):
        self.login(page)
        global_search = page.get_by_label('Global search')
        global_search.fill('Cassini Fiscal Year Relations')
        fiscalyear_result = page.locator(
            '[data-global-search-result]',
            has_text='Cassini Fiscal Year Relations')
        expect(fiscalyear_result).to_be_visible()
        fiscalyear_result.click()
        expect(page.locator(
            '#global-search-results .vs-search-results')).not_to_be_visible()
        page.get_by_role('button', name='New', exact=True).click()
        expect(page.locator(
            '[data-field="name"] input')).to_be_visible()
        sequences_page = page.locator(
            '.vs-local-tab-title', has_text='Sequences')
        sequences_page.click()
        expect(sequences_page).to_have_attribute('aria-selected', 'true')
        expect(page.locator('.vs-screen .htmx-request')).to_have_count(0)

        move_sequence = page.locator(
            '[data-field="move_sequence"] [data-relation-input]')
        expect(move_sequence).to_be_editable()
        move_sequence.focus()
        expect(move_sequence).to_be_focused()
        move_sequence.press('F3')
        sequence = page.locator('.vs-relation-record-dialog')
        expect(sequence.locator('.vs-form')).to_be_visible()
        expect(sequence).to_have_js_property('offsetTop', 32)
        expect(sequence.locator('.vs-tree')).to_have_count(0)
        expect(sequence.locator(
            '[data-field="sequence_type"] '
            'option:checked')).to_have_text('Account Move')
        expect(sequence.locator(
            '[data-field="company"] '
            '[data-relation-input]')).to_have_value(
                'Cassini Relation Company')
        page.keyboard.press('Escape')
        discard = page.get_by_role(
            'alertdialog', name='Unsaved changes')
        expect(discard).to_be_visible()
        expect(sequence).to_be_visible()
        discard.get_by_role(
            'button', name='Close without saving', exact=True).click()
        expect(sequence).not_to_be_visible()

        invoice_sequences = page.locator(
            '[data-field="invoice_sequences"]')
        invoice_sequences.get_by_role('button', name='Switch', exact=True).click()
        expect(invoice_sequences.locator('.vs-x2many-table')).to_be_visible()
        invoice_sequences.get_by_role(
            'button', name='New', exact=True).click()
        invoice_sequence = page.locator('.vs-relation-record-dialog')
        expect(invoice_sequence.locator('.vs-form')).to_be_visible()
        expect(invoice_sequence.locator('.vs-tree')).to_have_count(0)
        expect(invoice_sequence.locator(
            '[data-field="fiscalyear"]')).to_have_count(0)
        expect(invoice_sequence.locator('[data-field="company"]')).to_have_count(0)
        expect(invoice_sequence.get_by_text('Company', exact=True)).to_have_count(0)
        # Hiding a fixed relation must not drop its value from the draft.
        with Transaction().start(self.database, 1):
            Workspace = Pool().get('cassini.workspace')
            workspace, = Workspace.search([('user', '=', 1)])
            tab = workspace.interface().active_tab
            values = tab['records'][tab['current_record']]['values']
            self.assertEqual(values['company'], self.company_id)
        invoice_sequence.get_by_role(
            'button', name='Close', exact=True).click()

        page.locator('.vs-tab-active .vs-tab-close').click()
        page.get_by_role(
            'alertdialog', name='Unsaved changes').get_by_role(
                'button', name='Close without saving', exact=True).click()
        global_search = page.get_by_label('Global search')
        global_search.fill('Cassini Party Relations')
        party_result = page.locator(
            '[data-global-search-result]',
            has_text='Cassini Party Relations')
        expect(party_result).to_be_visible()
        party_result.click()
        page.get_by_role('button', name='New', exact=True).click()
        addresses = page.locator('[data-field="addresses"]')
        addresses.get_by_role('button', name='Switch', exact=True).click()
        expect(addresses.locator('.vs-x2many-table')).to_be_visible()
        addresses.get_by_role('button', name='New', exact=True).click()
        address = page.locator('.vs-relation-record-dialog')
        expect(address.locator('.vs-form')).to_be_visible()
        expect(address.locator('.vs-tree')).to_have_count(0)
        expect(address.locator('[data-field="party"]')).to_have_count(0)
        expect(address.locator('[data-field="street"]')).to_be_visible()
        address.get_by_role(
            'button', name='Close', exact=True).click()
        expect(address).not_to_be_visible()

        categories = page.locator('[data-field="categories"]')
        expect(categories.locator(
            '.vs-many2many-panel')).to_be_visible()
        category_input = categories.locator(
            '[data-many2many-input]')
        expect(category_input).to_be_editable()
        self.assertIn(
            '/field/categories/autocomplete',
            category_input.get_attribute('hx-post'))
        with page.expect_response(
                lambda response:
                '/field/categories/autocomplete' in response.url):
            category_input.fill('Cassini Party Category')
        category_option = categories.locator(
            '.vs-relation-option', has_text='Cassini Party Category')
        expect(category_option).to_be_visible()
        category_option.click()
        expect(page.locator(
            '[data-field="categories"]')).to_contain_text(
                'Cassini Party Category')

    @browser()
    def test_origin_line(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Cassini Statement Origin', exact=True).click()
        page.get_by_text('Test origin', exact=True).dblclick()
        lines = page.locator('[data-field="lines"]')
        new = lines.get_by_role('button', name='New', exact=True)
        new.click()
        row = lines.locator('.vs-x2many-row').last
        amount = row.locator('[data-field="amount"] [data-numeric-editor]')
        expect(amount).to_have_value('125.00')
        pending = page.locator('[data-field="pending_amount"] [data-numeric-display]')
        expect(pending).to_have_value('0.00')
        reference = row.locator('[data-field="related_to"] [data-reference-model]')
        with page.expect_response(lambda r: r.url.endswith('/field/related_to')):
            reference.select_option('account.invoice')
        with Transaction().start(self.database, 1):
            Invoice = Pool().get('account.invoice')
        dialog = page.locator('.vs-relation-search-dialog')
        with patch.object(Invoice, 'search', wraps=Invoice.search) as search:
            row.locator('[data-field="related_to"]').get_by_role(
                'button', name='Search a record').click()
            expect(dialog).to_be_visible()
            domain = search.call_args.args[0]
            self.assertIn(['currency', '=', self.dollar_id], domain)
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        for field in ('account', 'party'):
            cell = row.locator('[data-field="' + field + '"]')
            cell.get_by_role('button', name='Search a record').click()
            dialog = page.locator('.vs-relation-search-dialog')
            expect(dialog).to_be_visible()
            dialog.locator('[data-relation-search-row]').first.dblclick()
            expect(dialog).to_be_hidden()
            expect(cell.locator('[data-relation-input]')).not_to_have_value('')

        row.locator('[data-field="amount"] [data-numeric-display]').click()
        with page.expect_response(lambda r: r.url.endswith('/field/amount')):
            amount.fill('50')
            amount.blur()
        expect(pending).to_have_value('75.00')
        new.click()
        expect(lines.locator('.vs-x2many-row')).to_have_count(2)
        expect(amount).to_have_value('75.00')
        expect(pending).to_have_value('0.00')

        party = row.locator('[data-field="party"] [data-relation-input]')
        party.fill('Cassini Relation')
        with page.expect_response(lambda r: r.url.endswith('/field/party')):
            page.locator('.vs-relation-option',
                has_text='Cassini Relation Company').click()
        expect(party).to_have_value('Cassini Relation Company')
        party_cell = row.locator('[data-field="party"]')
        party_cell.get_by_role('button', name='Clear the field').click()
        party_cell.get_by_role('button', name='Search a record').click()
        dialog.get_by_role('button', name='Create', exact=True).click()
        create = page.locator('.vs-relation-record-dialog')
        create.locator('[data-field="name"] input').first.fill('New statement party')
        create.get_by_role('button', name='OK', exact=True).click()
        expect(create).to_be_hidden()
        expect(party).to_have_value('New statement party')
        with Transaction().start(self.database, 1):
            self.assertEqual(Pool().get('account.statement.line').search([]), [])
