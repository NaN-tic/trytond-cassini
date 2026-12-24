import unittest

from playwright.sync_api import Page, expect
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


@unittest.skipUnless('account_financial_statement' in get_modules(),
    'Requires account_financial_statement')
class TestFinancialStatement(WebTestCase):
    modules = ['cassini', 'account_financial_statement']

    @browser()
    def test(self, page: Page):
        from trytond.modules.account.tests.test_module import create_chart, get_fiscalyear
        from trytond.modules.company.tests import create_company

        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            User = pool.get('res.user')
            company = create_company('Statement company')
            User.write([User(1)], {
                    'companies': [('add', [company.id])],
                    'company': company.id,
                    })
            with transaction.set_context(company=company.id):
                year = get_fiscalyear(company)
                year.save()
                pool.get('account.fiscalyear').create_period([year])
                first, *_, last = sorted(year.periods, key=lambda p: p.start_date)
                choices = [('fiscalyear', year.name), ('start_period', first.name),
                    ('end_period', last.name)]
                template, = pool.get('account.financial.statement.template').create([
                        {'name': 'Balance'}])
                Report = pool.get('account.financial.statement.report')
                report, = Report.create([{'name': 'Draft balance', 'template': template.id}])
            action = pool.get('ir.model.data').get_id(
                'account_financial_statement', 'act_account_financial_statement')
            pool.get('ir.ui.menu').create([{'name': 'Balances',
                        'action': 'ir.action.act_window,%s' % action}])
            transaction.commit()

        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Balances', exact=True).click()
        page.get_by_text('Draft balance', exact=True).dblclick()
        periods = page.locator('[data-field="comparison_periods"]')
        periods.get_by_role('button', name='New', exact=True).click()
        fields = periods.locator('.vs-row [data-relation-input]')
        expect(fields).to_have_count(3)
        for field in fields.all():
            expect(field).to_be_editable()
        for index, (name, value) in enumerate(choices):
            fields.nth(index).fill(value)
            with page.expect_response('**/field/' + name):
                page.locator('.vs-relation-option').filter(has_text=value).first.click()
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            period, = Report(report.id).comparison_periods
            self.assertEqual(period.fiscalyear.id, year.id)
            self.assertEqual(period.start_period.id, first.id)
            self.assertEqual(period.end_period.id, last.id)

        periods.locator('[data-x2many-action="open"]').click()
        dialog = page.locator('.vs-relation-record-dialog')
        expect(dialog.locator('[data-field="fiscalyear"] [data-relation-input]')
            ).to_be_editable()
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(dialog).to_have_count(0)
        page.get_by_role('button', name='Calculate', exact=True).click()
        expect(periods.locator('[data-x2many-action="new"]')).to_be_disabled()
        expect(periods.locator('.vs-row [data-relation-input]:enabled')).to_have_count(0)

        with Transaction().start(self.database, 1, context={
                    'company': company.id, 'companies': [company.id]},
                _lock_tables=['account_configuration']) as transaction:
            create_chart(pool.get('company.company')(company.id))
            account, = pool.get('account.account').search([
                    ('company', '=', company.id), ('type.receivable', '=', True)],
                limit=1)
            Line = pool.get('account.financial.statement.report.line.period')
            Line.create([{
                        'report_period': period.id, 'name': 'Accounts', 'code': 'A',
                        'line_accounts': [('create', [{'account': account.id}])],
                        }])
            transaction.commit()
        page.set_viewport_size({'width': 390, 'height': 780})
        expect(page.locator('#workspace')).to_have_attribute(
            'data-compact', 'true')
        page.locator('.vs-mobile-tools').click()
        page.locator('[data-action-category="print"] > summary').click()
        page.get_by_role('menuitem', name='Account Financial Statement').click()
        wizard = page.locator('.vs-wizard-dialog')
        output = wizard.locator('[data-field="output_format"] select')
        expect(output).to_be_in_viewport(ratio=1)
        self.assertGreater(output.bounding_box()['width'], 120)
        output.select_option('xlsx')
        expect(output).to_have_value('xlsx')
        self.assertTrue(wizard.evaluate('el => el.scrollWidth <= el.clientWidth'))
        wizard.get_by_role('button', name='Cancel', exact=True).click()
        expect(wizard).to_have_count(0)
        periods.locator('[data-x2many-action="open"]').click()
        lines = dialog.locator('[data-field="lines"]')
        lines.locator('.vs-rec-name').first.dblclick()
        accounts = dialog.locator('[data-field="line_accounts"]')
        row = accounts.locator('.vs-row').first
        name = row.locator('.vs-rec-name')
        expect(name).to_be_visible()
        check = row.locator('.vs-select-column input').bounding_box()
        gap = name.bounding_box()['x'] - check['x'] - check['width']
        self.assertGreaterEqual(gap, 0)
        self.assertLessEqual(gap, 14)
