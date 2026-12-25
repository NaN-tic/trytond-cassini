from datetime import datetime, timezone
from unittest.mock import patch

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
            Child = pool.get('cassini.test.widget.child')
            record, = Widget.create([{
                        'char_value': 'Local clock',
                        'datetime_value': datetime(2026, 1, 14, 9),
                        }])
            children, = pool.get('ir.ui.view').create([{
                        'model': 'cassini.test.widget.child', 'type': 'tree',
                        'data': ('<tree editable="1"><field name="name"/>'
                            '<field name="start" widget="date"/>'
                            '<field name="start" widget="time"/></tree>'),
                        }])
            tree, view = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__, 'type': 'tree',
                        'data': '<tree><field name="char_value"/><field name="datetime_value"/></tree>',
                        }, {
                        'model': Widget.__name__, 'type': 'form',
                        'data': ('<form><field name="datetime_value"/>'
                            f'<field name="one2many_value" view_ids="{children.id}" '
                            'pre_validate="1" colspan="4"/></form>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Clock', 'res_model': Widget.__name__,
                        'act_window_views': [('create', [
                                    {'view': tree.id, 'sequence': 1},
                                    {'view': view.id, 'sequence': 2}])],
                        }])
            pool.get('ir.ui.menu').create([{'name': 'Clock', 'action': str(action)}])
            split, split_form = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__, 'type': 'tree',
                        'data': ('<tree editable="1">'
                            '<field name="datetime_value" widget="date"/>'
                            '<field name="datetime_value" widget="time"/></tree>'),
                        }, {
                        'model': Widget.__name__, 'type': 'form',
                        'data': ('<form><group id="timestamp">'
                            '<field name="datetime_value" widget="date"/>'
                            '<field name="datetime_value" widget="time"/>'
                            '</group></form>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Split clock', 'res_model': Widget.__name__,
                        'act_window_views': [('create', [
                                    {'view': split.id, 'sequence': 1},
                                    {'view': split_form.id, 'sequence': 2}])],
                        }])
            pool.get('ir.ui.menu').create([{'name': 'Split clock', 'action': str(action)}])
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

        children = page.locator('[data-field="one2many_value"]')
        children.get_by_role('button', name='New', exact=True).click()
        with page.expect_response('**/field/name'):
            name = children.locator('[data-field="name"] input')
            name.fill('Meeting')
            name.blur()
        child_day = children.locator('[data-temporal-kind="date"]')
        child_time = children.locator('[data-temporal-kind="time"]')
        with page.expect_response('**/field/start'):
            child_day.fill('07/20/2026')
            child_day.blur()
        expect(child_time).to_have_value('00:00:00')
        with page.expect_response('**/field/start'):
            child_time.fill('15:45:00')
            child_time.blur()
        validated = []

        def validate(line):
            validated.append((line.widget.id, line.name, line.start))

        with patch.object(Child, 'pre_validate', validate):
            with page.expect_response('**/x2many/switch*'):
                children.get_by_role('button', name='Switch', exact=True).click()
            expect(children.locator('[data-field="name"] input')).to_have_value('Meeting')
        self.assertEqual(validated, [(record.id, 'Meeting', datetime(2026, 7, 20, 13, 45))])
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            child, = Widget(record.id).one2many_value
            self.assertEqual(child.start, datetime(2026, 7, 20, 13, 45))

        page.get_by_role('button', name='Split clock', exact=True).click()
        day = page.locator('.vs-row [data-temporal-kind="date"]')
        clock = page.locator('.vs-row [data-temporal-kind="time"]')
        expect(day).to_have_value('07/15/2026')
        expect(clock).to_have_value('11:00:00')
        for field, value in [(clock, '14:30:00'), (day, '01/20/2026')]:
            with page.expect_response('**/field/datetime_value'):
                field.fill(value)
                field.blur()
            expect(page.locator('.vs-notice-error')).to_have_count(0)
            expect(clock).to_have_value('14:30:00')
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        page.reload()
        expect(day).to_have_attribute('data-temporal-value', '2026-01-20')
        expect(clock).to_have_attribute('data-temporal-value', '14:30:00')
        with Transaction().start(self.database, 1):
            self.assertEqual(Widget(record.id).datetime_value, datetime(2026, 1, 20, 13, 30))
        with page.expect_response('**/field/datetime_value'):
            day.fill('')
            day.blur()
        expect(clock).to_have_value('')

        page.get_by_role('button', name='Discard changes', exact=True).click()
        page.get_by_role('button', name='Discard', exact=True).click()
        expect(clock).to_have_value('14:30:00')
        page.get_by_role('button', name='Switch view', exact=True).click()
        page.set_viewport_size({'width': 390, 'height': 780})
        page.get_by_role("button", name="Unlock", exact=True).click()
        form = page.locator('.vs-screen[data-view="form"]')
        day = form.locator('[data-temporal-kind="date"]')
        clock = form.locator('[data-temporal-kind="time"]')
        expect(clock).to_have_value('14:30:00')
        with page.expect_response('**/field/datetime_value'):
            form.locator('[data-temporal-picker-input="date"]').fill('2026-01-21')
        expect(day).to_be_visible()
        expect(clock).to_be_visible()
        expect(day).to_have_value('01/21/2026')
        expect(clock).to_have_value('14:30:00')
        self.assertNotEqual(day.get_attribute('id'), clock.get_attribute('id'))
