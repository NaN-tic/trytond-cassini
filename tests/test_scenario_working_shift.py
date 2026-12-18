import unittest
from datetime import timedelta

from playwright.sync_api import Page, expect
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


@unittest.skipUnless('working_shift' in get_modules(), 'Requires working_shift')
class TestWorkingShift(WebTestCase):
    modules = ['cassini', 'working_shift']

    @browser()
    def test(self, page: Page):
        from trytond.modules.company.tests import create_company, create_employee

        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            company = create_company()
            employee = create_employee(company)
            User = pool.get('res.user')
            User.write([User(1)], {
                    'companies': [('add', [company.id])], 'company': company.id,
                    'employees': [('add', [employee.id])], 'employee': employee.id,
                    })
            Shift = pool.get('working_shift')
            transaction.commit()

        page.set_viewport_size({'width': 390, 'height': 780})
        self.login(page)
        wizard = page.locator('.vs-wizard')
        done = wizard.get_by_role('button', name='Done', exact=True)
        expect(wizard.locator('[name="end"]')).to_have_value('')
        done.click()
        expect(wizard).to_have_count(0)
        with Transaction().start(self.database, 1):
            shift, = Shift.search([('employee', '=', employee.id)])
            self.assertIsNone(shift.end)
            self.assertEqual(shift.state, 'confirmed')
            start = shift.start

        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Expand Working Shifts').click()
        start_end = page.get_by_role('button', name='Start/End', exact=True)
        expect(start_end).to_be_visible()
        page.get_by_role('button', name='Working Shifts', exact=True).last.click()
        expect(page.locator('.vs-tab-active')).to_be_visible()
        page.locator('[data-panel-option="menu"]').click()
        start_end.click()
        expect(wizard).to_be_visible()
        # The menu may still be selected when HTMX inserts the workspace.
        page.locator('#cassini').evaluate('''app => {
            app.classList.replace('vs-panel-none', 'vs-panel-menu');
            app.dataset.panel = 'menu';
        }''')
        expect(wizard).to_be_visible()
        expect(page.locator('#main-menu')).to_be_hidden()
        end = wizard.locator('[name="end"]')
        expect(end).not_to_have_value('')
        # A rejected step must leave the wizard open for correction.
        format_ = end.get_attribute('data-temporal-format')
        with page.expect_response('**/wizard/field/end'):
            end.fill((start - timedelta(hours=1)).strftime(format_))
            end.press('Tab')
        done.click()
        alert = page.get_by_role('alertdialog', name='Error')
        expect(alert).to_contain_text('Working Shift')
        alert.get_by_role('button', name='Close').click()
        expect(wizard).to_be_visible()
        finish = start + timedelta(hours=1)
        with page.expect_response('**/wizard/field/end'):
            end.fill(finish.strftime(format_))
            end.press('Tab')
        done.click()
        expect(wizard).to_have_count(0)
        with Transaction().start(self.database, 1):
            saved, = Shift.search([('employee', '=', employee.id)])
            self.assertEqual(saved.id, shift.id)
            self.assertEqual(saved.start, start)
            self.assertEqual(saved.end, finish)
