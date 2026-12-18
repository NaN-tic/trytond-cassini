from datetime import datetime, timezone

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestDateTime(WebTestCase):
    modules = ['cassini']

    @browser()
    def test(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Widget = pool.get('cassini.test.widget')
            record, = Widget.create([{
                        'char_value': 'Local clock',
                        'datetime_value': datetime(2026, 1, 14, 9),
                        }])
            tree, view = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__, 'type': 'tree',
                        'data': '<tree><field name="char_value"/><field name="datetime_value"/></tree>',
                        }, {
                        'model': Widget.__name__, 'type': 'form',
                        'data': '<form><field name="datetime_value"/></form>',
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Clock', 'res_model': Widget.__name__,
                        'act_window_views': [('create', [
                                    {'view': tree.id, 'sequence': 1},
                                    {'view': view.id, 'sequence': 2}])],
                        }])
            pool.get('ir.ui.menu').create([{'name': 'Clock', 'action': str(action)}])
            transaction.commit()

        page = page.context.browser.new_page(timezone_id='Europe/Madrid')
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Clock', exact=True).click()
        page.get_by_text('Local clock', exact=True).dblclick()
        entry = page.locator('[data-field="datetime_value"] [data-temporal-input]')
        expect(entry).to_have_attribute('data-temporal-value', '2026-01-14T10:00:00')
        for month, hour in ((1, 10), (7, 11)):
            now = datetime(2026, month, 15, 9, tzinfo=timezone.utc)
            page.clock.set_fixed_time(now)
            with page.expect_response('**/field/datetime_value'):
                entry.press('=')
            with page.expect_response('**/save'):
                page.get_by_role('button', name='Save', exact=True).click()
            page.reload()
            expect(entry).to_have_attribute(
                'data-temporal-value', f'2026-{month:02}-15T{hour}:00:00')
            with Transaction().start(self.database, 1):
                self.assertEqual(Widget(record.id).datetime_value, now.replace(tzinfo=None))
