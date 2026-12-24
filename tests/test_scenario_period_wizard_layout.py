from datetime import date
from decimal import Decimal

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestPeriodWizardLayout(WebTestCase):
    modules = ['cassini', 'account']
    timeout = 20000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Company = pool.get('company.company')
            Currency = pool.get('currency.currency')
            FiscalYear = pool.get('account.fiscalyear')
            Menu = pool.get('ir.ui.menu')
            ModelData = pool.get('ir.model.data')
            Party = pool.get('party.party')
            Sequence = pool.get('ir.sequence.strict')
            User = pool.get('res.user')

            currency, = Currency.create([{
                        'name': 'Cassini Period Euro',
                        'symbol': '€',
                        'code': 'QPE',
                        'rounding': Decimal('0.01'),
                        'digits': 2,
                        }])
            company_party, = Party.create([{
                        'name': 'Cassini Period Company',
                        }])
            company, = Company.create([{
                        'party': company_party.id,
                        'currency': currency.id,
                        }])
            User.write([User(1)], {
                    'companies': [('add', [company.id])],
                    'company': company.id,
                    })
            sequence, = Sequence.create([{
                        'name': 'Cassini Account Moves',
                        'sequence_type': ModelData.get_id(
                            'account', 'sequence_type_account_move'),
                        'company': company.id,
                        }])
            year = date.today().year
            fiscalyear, = FiscalYear.create([{
                        'name': 'Cassini Fiscal Year',
                        'start_date': date(year, 1, 1),
                        'end_date': date(year, 12, 31),
                        'move_sequence': sequence.id,
                        'company': company.id,
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Period Layout',
                        'res_model': 'account.fiscalyear',
                        'domain': '[["id", "=", %d]]' % fiscalyear.id,
                        'context': '{}',
                        'search_value': '[]',
                        }])
            Menu.create([{
                        'name': 'Cassini Period Layout',
                        'action': str(action),
                        }])
            template, = pool.get('account.move.template').create([{
                        'name': 'Cassini Payroll',
                        'company': company.id,
                        'journal': ModelData.get_id('account', 'journal_miscellaneous'),
                        'description': '{Concept}: {TotalBrut} - {Employee}',
                        'keywords': [('create', [
                                    {'name': 'TotalBrut', 'string': 'Total Gross',
                                        'type_': 'numeric', 'digits': 2, 'required': True},
                                    {'name': 'Employee', 'string': 'Employee',
                                        'type_': 'party', 'required': True},
                                    {'name': 'Concept', 'string': 'Concept',
                                        'type_': 'char', 'required': True},
                                    ])],
                        }])
            cls.template_id = template.id
            transaction.commit()

    @browser()
    def test(self, page: Page):
        with Transaction().start(self.database, 1):
            Pool().get('res.user').read([1], ['avatar'])
        self.login(page)

        search = page.get_by_label('Global search')
        search.fill('Cassini Period Layout')
        page.locator(
            '[data-global-search-result]',
            has_text='Cassini Period Layout').click()
        row = page.get_by_role('row').filter(
            has_text='Cassini Fiscal Year')
        expect(row).to_be_visible()
        row.dblclick()
        page.get_by_role(
            'button', name='Create Periods', exact=True).click()

        wizard = page.locator('.vs-wizard-dialog')
        expect(wizard).to_be_visible()
        end_day_label = wizard.locator(
            'label', has_text='End Day')
        end_day_field = wizard.locator('[data-field="end_day"]')
        expect(end_day_label).to_be_visible()
        expect(end_day_field).to_be_visible()
        label_box = end_day_label.bounding_box()
        field_box = end_day_field.bounding_box()
        self.assertIsNotNone(label_box)
        self.assertIsNotNone(field_box)
        self.assertLess(
            abs(
                label_box['y'] + label_box['height'] / 2
                - field_box['y'] - field_box['height'] / 2),
            3)

        page.keyboard.press('Escape')
        expect(wizard).not_to_be_visible()
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    'Cassini Fiscal Year')

        page.get_by_role(
            'button', name='Create Periods', exact=True).click()
        expect(wizard).to_be_visible()
        wizard.get_by_role(
            'button', name='Create', exact=True).click()
        expect(wizard).not_to_be_visible()
        expect(page.locator(
            '[data-field="periods"] .vs-x2many-row')).to_have_count(12)

        search.fill('Create Move from Template')
        page.locator('[data-global-search-result]',
            has_text='Create Move from Template').first.click()
        with page.expect_response(
                lambda response: response.url.endswith('/wizard/field/template')):
            wizard.locator('[data-field="template"] select').select_option(
                str(self.template_id))
        wizard.get_by_role('button', name='Next', exact=True).click()
        gross = wizard.locator('[data-field="TotalBrut"] input:visible')
        gross.fill('123.45')
        with page.expect_response(
                lambda response: response.url.endswith('/wizard/field/TotalBrut')):
            gross.press('Tab')
        expect(page.get_by_role('alertdialog')).not_to_be_visible()
        party = wizard.locator('[data-field="Employee"]')
        party.locator('[data-relation-input]').fill('Cassini Period')
        with page.expect_response(
                lambda response: response.url.endswith('/wizard/field/Employee')):
            party.locator('.vs-relation-option',
                has_text='Cassini Period Company').click()
        wizard.locator('[data-field="Concept"] input:visible').fill('Payroll')
        wizard.get_by_role('button', name='Create', exact=True).click()
        expect(wizard).not_to_be_visible()
        with Transaction().start(self.database, 1):
            move, = Pool().get('account.move').search([])
            self.assertEqual(move.description,
                'Payroll: 123.45 - Cassini Period Company')
