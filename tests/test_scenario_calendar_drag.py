from datetime import datetime, time, timedelta

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestCalendarDrag(WebTestCase):
    modules = ['cassini']

    @browser()
    def test_move_resize(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Widget = pool.get('cassini.test.widget')
            today = pool.get('ir.date').today()
            start = datetime.combine(today - timedelta(days=today.weekday()), time(10))
            event, = Widget.create([{
                        'char_value': 'Appointment',
                        'datetime_value': start,
                        'timestamp_value': start + timedelta(hours=2),
                        }])
            view, = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__,
                        'type': 'calendar',
                        'data': ('<calendar dtstart="datetime_value" '
                            'dtend="timestamp_value" mode="week">'
                            '<field name="char_value"/></calendar>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Weekly schedule', 'res_model': Widget.__name__,
                        'act_window_views': [('create', [
                                    {'view': view.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Weekly schedule', 'action': str(action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Weekly schedule', exact=True).click()
        card = page.locator('.vs-calendar-event')
        expect(card).to_have_count(1)
        card.hover(position={'x': 10, 'y': 48})
        box = card.bounding_box()
        x, y = box['x'] + 10, box['y'] + 48
        width = page.locator('[data-calendar-day]').first.bounding_box()['width']
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + width, y + 60, steps=8)
        with page.expect_response('**/move/drop'):
            page.mouse.up()
        expect(page.locator('[data-calendar-day]').nth(1).locator(
                '.vs-calendar-event')).to_have_count(1)
        with Transaction().start(self.database, 1):
            saved = Widget(event.id)
            self.assertEqual(saved.datetime_value, start + timedelta(hours=25))
            self.assertEqual(saved.timestamp_value, start + timedelta(hours=27))
        handle = card.get_by_role('button', name='Resize')
        # Wait for the replacement screen to be visible and stable after
        # the automatic save before starting the second pointer gesture.
        handle.hover(position={'x': 8, 'y': 4})
        box = handle.bounding_box()
        x, y = box['x'] + 8, box['y'] + 4
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 30, steps=6)
        with page.expect_response('**/move/resize'):
            page.mouse.up()
        with Transaction().start(self.database, 1):
            saved = Widget(event.id)
            self.assertEqual(saved.datetime_value, start + timedelta(hours=25))
            self.assertEqual(saved.timestamp_value, start + timedelta(hours=27, minutes=30))
