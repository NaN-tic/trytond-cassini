import json
import unittest
from datetime import datetime, timezone

from playwright.sync_api import Page, expect
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


@unittest.skipUnless('timetracker' in get_modules(), 'Requires timetracker')
class TestTimeTracker(WebTestCase):
    modules = ['cassini', 'timetracker']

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
            work, = pool.get('timesheet.work').create([{
                        'name': 'Meeting', 'company': company.id}])
            view = pool.get('ir.model.data').get_id('timesheet', 'line_view_tree')
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Tracking', 'res_model': 'timesheet.line',
                        'context': json.dumps({
                                'date_format': '%d/%m/%Y',
                                'default_work': work.id,
                                }),
                        'act_window_views': [('create', [{'view': view}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Tracking', 'action': str(action)}])
            transaction.commit()

        page = page.context.browser.new_page(timezone_id='Europe/Madrid')
        self.login(page)
        page.clock.set_fixed_time(datetime(2026, 12, 10, 9, 23, 45, tzinfo=timezone.utc))
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Tracking', exact=True).click()
        page.get_by_role('button', name='New', exact=True).click()
        start = page.locator('.vs-row [data-field="start"]')
        end = page.locator('.vs-row [data-field="end"]')
        day = end.locator('[data-temporal-kind="date"]')
        clock = end.locator('[data-temporal-kind="time"]')
        with page.expect_response('**/field/start'):
            start.locator('[data-temporal-kind="date"]').press('=')
        expect(start.locator('[data-temporal-kind="date"]')).to_have_value('10/12/2026')
        expect(start.locator('[data-temporal-kind="time"]')).to_have_value('10:23:45')
        for value in ('12', '13/12/2026'):
            with page.expect_response('**/field/end'):
                day.fill(value)
                day.press('Tab')
            expect(day).to_have_value(value[:2] + '/12/2026')
            expect(clock).to_be_focused()
            expect(clock).to_have_value('00:00:00')
            self.assertTrue(clock.evaluate('''input =>
                input.selectionStart === 0 &&
                input.selectionEnd === input.value.length'''))
        with page.expect_response('**/field/end'):
            page.keyboard.type('13')
            clock.press('Tab')
        expect(day).to_have_value('13/12/2026')
        expect(clock).to_have_value('13:00:00')

        with page.expect_response('**/field/end'):
            day.fill('14')
            day.press('Tab')
            page.keyboard.type('14:15')
        expect(day).to_have_value('14/12/2026')
        expect(clock).to_have_value('14:15')
        with page.expect_response('**/field/end'):
            clock.press('Tab')
        expect(clock).to_have_value('14:15:00')
        # Totals must follow on_change even before the draft can be saved.
        with page.expect_response('**/field/end'):
            day.fill('10')
            day.press('Tab')
        with page.expect_response('**/field/end'):
            clock.fill('14:08:45')
            clock.press('Tab')
        totals = page.locator('.vs-tree-total')
        expect(totals.locator('.vs-tree-total-selected')).to_have_text('03:45')
        expect(totals.locator('.vs-tree-total-page')).to_have_text('03:45')
        with page.expect_response('**/field/end'):
            day.fill('14')
            day.press('Tab')
        with page.expect_response('**/field/end'):
            clock.fill('14:15:00')
            clock.press('Tab')
        expect(totals.locator('.vs-tree-total-page')).not_to_have_text('03:45')
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            line, = Pool().get('timesheet.line').search([])
            self.assertEqual(line.start, datetime(2026, 12, 10, 9, 23, 45))
            self.assertEqual(line.end, datetime(2026, 12, 14, 13, 15))
            self.assertEqual(line.duration, line.end - line.start)

        with Transaction().start(self.database, 1) as transaction:
            Line = Pool().get('timesheet.line')
            Line.create([{
                        'company': company.id, 'employee': employee.id,
                        'work': work.id, 'date': datetime(2026, 12, 10).date(),
                        'start': datetime(2026, 12, 10, 9),
                        'end': datetime(2026, 12, 10, 10),
                        }])
            transaction.commit()
        reload_button = page.get_by_role('button', name='Reload/Undo', exact=True)
        expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
        reload_button.click()
        expect(clock).to_have_count(2)
        other = clock.last.element_handle()
        original = clock.first.input_value()
        with page.expect_response('**/field/end'):
            clock.first.fill('18:30')
            clock.first.press('Tab')
        expect(clock.first).to_have_value('18:30:00')
        page.get_by_role('button', name='Discard changes', exact=True).click()
        discard = page.get_by_role('button', name='Discard', exact=True)
        expect(discard).to_be_visible()
        discard.click()
        expect(clock.first).to_have_value(original)
        expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
        self.assertTrue(other.evaluate('input => input.isConnected'))

        picker = end.locator('[data-temporal-picker-input]').first
        original_date = day.first.get_attribute('data-temporal-value')
        picker.hover()
        expect(picker).to_have_attribute('type', 'date')
        expect(picker).to_have_value(original_date)
        with page.expect_response('**/field/end'):
            picker.fill('2026-12-18')
        expect(day.first).to_have_value('18/12/2026')

        # A locked editable tree must switch all rows back to display mode.
        user_menu = page.get_by_role('button', name='User menu')
        user_menu.click()
        toggle = page.get_by_role('switch', name='Auto-Lock')
        toggle.click()
        expect(toggle).to_be_checked()
        user_menu.click()
        unlock = page.get_by_role('button', name='Unlock', exact=True)
        expect(unlock).to_be_visible()
        expect(clock).to_have_count(0)
        unlock.click()
        expect(day.first).to_have_value('18/12/2026')
        page.get_by_role('button', name='Discard changes', exact=True).click()
        discard.click()
        expect(unlock).to_be_visible()
        expect(clock).to_have_count(0)
        unlock.click()
        expect(clock).to_have_count(2)
        expect(day.first).not_to_have_value('18/12/2026')
