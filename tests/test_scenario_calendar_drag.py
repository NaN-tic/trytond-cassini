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
            Widget.create([{'char_value': 'Outside',
                        'datetime_value': start - timedelta(days=i + 8)}
                    for i in range(125)])
            Widget.create([{'char_value': 'Ends at midnight',
                        'datetime_value': start - timedelta(days=1),
                        'timestamp_value': start.replace(hour=0)},
                    {'char_value': 'Next week', 'datetime_value': start + timedelta(days=7)}])
            event, = Widget.create([{
                        'char_value': 'Appointment',
                        'datetime_value': start,
                        'timestamp_value': start + timedelta(hours=2),
                        }])
            Widget.create([{'char_value': 'Overnight',
                        'datetime_value': start - timedelta(days=1),
                        'timestamp_value': start.replace(hour=1)}])
            view, = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__,
                        'type': 'calendar',
                        'data': ('<calendar dtstart="datetime_value" '
                            'dtend="timestamp_value" mode="week">'
                            '<field name="char_value"/></calendar>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Weekly schedule', 'res_model': Widget.__name__, 'limit': 1,
                        'act_window_views': [('create', [
                                    {'view': view.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Weekly schedule', 'action': str(action)}])
            form, = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__, 'type': 'form',
                        'data': '<form><field name="char_value"/></form>',
                        }])
            appointments, = pool.get('ir.action.act_window').create([{
                        'name': 'Appointments', 'res_model': Widget.__name__,
                        'act_window_views': [('create', [
                                    {'view': view.id, 'sequence': 1},
                                    {'view': form.id, 'sequence': 2}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Appointments', 'action': str(appointments)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Weekly schedule', exact=True).click()
        card = page.locator('.vs-calendar-event')
        expect(card).to_have_count(1)
        expect(card.locator('.vs-tree-toggle')).to_have_count(0)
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
        # The saved event replaces the calendar. Start the next gesture on
        # the settled day, using the handle's current viewport coordinates.
        expect(page.locator('.htmx-settling')).to_have_count(0)
        handle = page.locator('[data-calendar-day]').nth(1).get_by_role(
            'button', name='Resize')
        handle.hover(position={'x': 8, 'y': 4})
        expect(handle).to_be_in_viewport()
        x, y = handle.evaluate('''element => {
            const rect = element.getBoundingClientRect();
            return [rect.left + 8, rect.top + 4];
        }''')
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 30, steps=6)
        with page.expect_response('**/move/resize'):
            page.mouse.up()
        with Transaction().start(self.database, 1):
            saved = Widget(event.id)
            self.assertEqual(saved.datetime_value, start + timedelta(hours=25))
            self.assertEqual(saved.timestamp_value, start + timedelta(hours=27, minutes=30))

        header = page.locator('.vs-calendar-header')
        next_page = page.get_by_role('button', name='Next page', exact=True)
        next_page.click()
        expect(card).to_contain_text('Overnight')
        expect(next_page).to_be_disabled()
        header.get_by_role('button', name='Next', exact=True).click()
        expect(card).to_contain_text('Next week')
        header.get_by_role('button', name='Next', exact=True).click()
        empty = header.get_by_text('No events', exact=True)
        desktop = page.viewport_size
        day_button = header.get_by_role('button', name='Day', exact=True)
        menu = header.locator('summary')
        for viewport, control in [
                (desktop, day_button), ({'width': 360, 'height': 720}, menu)]:
            page.set_viewport_size(viewport)
            expect(control).to_be_visible()
            expect(empty).to_be_visible()
            left = header.get_by_role('button', name='Next', exact=True).bounding_box()
            previous = header.get_by_role(
                'button', name='Previous', exact=True).bounding_box()
            title = header.locator('h2').bounding_box()
            self.assertAlmostEqual(title['x'] + title['width'] / 2,
                (previous['x'] + previous['width'] + left['x']) / 2, delta=1)
            right = control.bounding_box()
            label = empty.evaluate("""element => {
                const range = document.createRange();
                range.selectNodeContents(element);
                const rect = range.getBoundingClientRect();
                return rect.left + rect.width / 2;
            }""")
            self.assertAlmostEqual(label,
                (left['x'] + left['width'] + right['x']) / 2, delta=1)
        header.get_by_role('button', name='Previous', exact=True).click()
        expect(card).to_contain_text('Next week')
        expect(empty).to_be_hidden()
        for mode, view in [('Day', 'day'), ('Today', 'day'),
                ('Month', 'month'), ('Week', 'week')]:
            action = header.get_by_role('button', name=mode, exact=True)
            expect(action).to_be_hidden()
            menu.click()
            self.assertEqual(action.evaluate(
                'item => getComputedStyle(item).borderTopWidth'), '0px')
            action.click()
            if mode == 'Today':
                expect(page.locator('[data-calendar-day][aria-current="date"]')).to_be_visible()
            expect(header.locator('details[open]')).to_have_count(0)
            grid = page.locator(f'.vs-calendar-{view} > .vs-calendar-grid')
            expect(grid).to_be_visible()
            box = grid.bounding_box()
            self.assertGreaterEqual(box['x'], 0)
            self.assertLessEqual(box['x'] + box['width'], 360)
            self.assertLessEqual(grid.evaluate(
                'grid => grid.scrollWidth - grid.clientWidth'), 1)
        expect(card).to_contain_text('Appointment')
        page.set_viewport_size(desktop)
        expect(day_button).to_be_visible()
        day = page.locator('[data-calendar-day]').nth(2)
        expect(day.locator('.vs-calendar-new')).to_have_count(0)
        day.locator('.vs-calendar-hour').nth(10).click()
        with page.expect_response('**/new'):
            day.locator('.vs-calendar-hour').nth(12).dblclick()
        expect(day.locator('.vs-calendar-start')).to_have_text('12:00')

        page.get_by_role('button', name='Appointments', exact=True).click()
        expect(page.locator('.vs-tab-active')).to_contain_text('Appointments')
        expect(card).to_have_count(2)
        page.set_viewport_size({'width': 390, 'height': 720})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        heading = page.locator('.vs-window-heading')
        current = heading.get_attribute('data-current-record')
        other = card.last if card.first.get_attribute('data-record') == current else card.first
        title = other.locator('.vs-link-button')
        name = title.text_content()
        title.hover()
        page.mouse.down()
        popup = page.locator('.vs-row-tools')
        held = page.locator('.vs-calendar-held')
        expect(held).to_be_visible()
        expect(popup).to_be_hidden()
        page.mouse.up()
        expect(popup).to_be_visible()
        expect(heading).to_have_attribute('data-current-record',
            other.get_attribute('data-record'))
        expect(popup.locator('[data-action-category=action]')).to_be_visible()
        popup.get_by_role('button', name='Switch view').click()
        expect(page.locator('[data-field=char_value] input')).to_have_value(name)

        page.locator('.vs-toolbar-actions [data-shortcut-action=switch]').click()
        expect(card).to_have_count(2)
        page.get_by_role('button', name='Unlock', exact=True).click()
        appointment = page.locator('.vs-calendar-event[data-drop-url]', has_text='Appointment')
        expect(appointment).to_be_visible()
        expect(page.locator('.htmx-settling')).to_have_count(0)
        appointment.hover(position={'x': 10, 'y': 45})
        box = appointment.bounding_box()
        x, y = box['x'] + 10, box['y'] + 45
        width = page.locator('[data-calendar-day]').first.bounding_box()['width']

        # Moving immediately leaves the gesture to native scrolling.
        self.assertIn('pan-y', appointment.evaluate('el => getComputedStyle(el).touchAction'))
        touch = {'pointerType': 'touch', 'isPrimary': True, 'button': 0}
        appointment.dispatch_event('pointerdown', touch)
        touch_move = '''node => node.dispatchEvent(new Event('touchmove',
            {bubbles: true, cancelable: true}))'''
        self.assertTrue(appointment.evaluate(touch_move))
        expect(held).to_be_visible()
        self.assertFalse(appointment.evaluate(touch_move))
        appointment.dispatch_event('pointercancel', touch)
        expect(popup).to_be_hidden()

        page.mouse.down()
        page.mouse.move(x, y + 30, steps=3)
        expect(page.locator('.vs-calendar-ghost')).to_have_count(0)
        page.mouse.up()
        expect(popup).to_be_hidden()

        page.mouse.move(x, y)
        page.mouse.down()
        expect(held).to_be_visible()
        page.mouse.move(x + width, y + 60, steps=8)
        expect(page.locator('.vs-calendar-ghost')).to_be_visible()
        with page.expect_response('**/move/drop'):
            page.mouse.up()
        expect(page.locator('[data-calendar-day]').nth(2).locator(
                '.vs-calendar-event')).to_contain_text('Appointment')
        expect(popup).to_be_hidden()
        with Transaction().start(self.database, 1):
            self.assertEqual(Widget(event.id).datetime_value, start + timedelta(hours=50))

        expect(page.get_by_role('button', name='Unlock', exact=True)).to_be_visible()
        card.filter(has_text='Appointment').click(position={'x': 8, 'y': 120})
        expect(page.locator('[data-field=char_value] input')).to_have_value('Appointment')
