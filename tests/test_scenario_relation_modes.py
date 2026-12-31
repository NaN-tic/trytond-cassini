from datetime import datetime, time, timedelta

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestRelationModes(WebTestCase):
    modules = ['cassini']

    @browser()
    def test_schedule(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Widget = pool.get('cassini.test.widget')
            View = pool.get('ir.ui.view')
            today = pool.get('ir.date').today()
            start = datetime.combine(today - timedelta(days=today.weekday()), time(10))
            record, = Widget.create([{'char_value': 'Schedule',
                        'one2many_value': [('create', [
                                    {'name': 'Morning', 'start': start},
                                    {'name': 'Evening', 'start': start + timedelta(hours=8)},
                                    ])]}])
            modes = {
                'list-form': ('<form><field name="name"/><field name="start"/>'
                    '<button name="review" string="Review"/>'
                    '<button name="rename_line" string="Rename" type="instance"/></form>'),
                'calendar': '<calendar dtstart="start" mode="week"><field name="name"/></calendar>',
                'graph': '<graph><x><field name="name"/></x><y><field name="#"/></y></graph>',
                'form': ('<form><field name="name"/><field name="start"/>'
                    '<button name="rename_line" icon="tryton-edit" type="instance"/></form>'),
                'tree': ('<tree><field name="name"/>'
                    '<button name="review" string="Review"/>'
                    '<button name="reopen" string="Reopen" multiple="1"/>'
                    '<button name="rename_line" string="Rename" type="instance"/></tree>'),
                }
            views = View.create([{'model': 'cassini.test.widget.child',
                        'type': mode, 'data': arch} for mode, arch in modes.items()])
            ids = ','.join(str(view.id) for view in views)
            view, = View.create([{'model': Widget.__name__, 'type': 'form',
                        'data': ('<form><field name="one2many_value" colspan="4" '
                            f'mode="{",".join(modes)}" view_ids="{ids}"/></form>')}])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Schedule modes', 'res_model': Widget.__name__,
                        'domain': f'[["id","=",{record.id}]]',
                        'act_window_views': [('create', [{'view': view.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{'name': 'Schedule modes', 'action': str(action)}])
            readonly, = View.create([{'model': Widget.__name__, 'type': 'form',
                        'data': ('<form><field name="one2many_value" readonly="1" '
                            f'mode="tree" view_ids="{views[-1].id}"/></form>')}])
            review_action, = pool.get('ir.action.act_window').create([{
                        'name': 'Schedule review', 'res_model': Widget.__name__,
                        'domain': action.domain,
                        'act_window_views': [('create', [{'view': readonly.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Schedule review', 'action': str(review_action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Schedule modes', exact=True).click()
        lines = page.locator('[data-x2many="one2many_value"]')
        switch = lines.get_by_role('button', name='Switch', exact=True)
        forms = lines.locator('.vs-list-form > .vs-card')
        expect(forms).to_have_count(2)
        first = forms.first.bounding_box()
        second = forms.last.bounding_box()
        self.assertGreaterEqual(second['y'], first['y'] + first['height'])
        review = lines.get_by_role('button', name='Review', exact=True)
        review.first.click()
        expect(review).to_have_count(1)
        name = lines.locator('input[value="Morning"]')
        with page.expect_response('**/field/name'):
            name.fill('Breakfast')
            name.blur()
        lines.get_by_role('button', name='Rename').first.click()
        expect(lines.locator('input[value="Breakfast!"]')).to_be_visible()
        switch.click()
        card = lines.locator('.vs-calendar-event', has_text='Breakfast!')
        expect(card).to_be_visible()
        card.hover(position={'x': 10, 'y': 8})
        box = card.bounding_box()
        days = lines.locator('[data-calendar-day]')
        width = days.first.bounding_box()['width']
        page.mouse.down()
        page.mouse.move(box['x'] + width + 10, box['y'] + 8, steps=6)
        with page.expect_response(lambda response: 'mode=drop' in response.url):
            page.mouse.up()
        expect(days.nth(1).locator('.vs-calendar-event')).to_contain_text('Breakfast!')
        expect(page.locator('.htmx-settling')).to_have_count(0)
        expect(page.locator('.vs-relation-record-dialog')).to_have_count(0)
        card.locator('.vs-link-button').click(position={'x': 6, 'y': 6})
        dialog = page.locator('.vs-relation-record-dialog')
        expect(dialog.locator('[data-field="name"] input')).to_have_value('Breakfast!')
        rename = dialog.locator('.vs-record-button')
        expect(rename).to_have_text('')
        expect(rename.locator('.vs-icon')).to_be_visible()
        rename.click()
        expect(dialog.locator('[data-field="name"] input')).to_have_value('Breakfast!!')
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(dialog).to_have_count(0)
        expect(card).to_be_visible()
        with Transaction().start(self.database, 1):
            self.assertIn('Morning', [line.name for line in Widget(record.id).one2many_value])
        switch.click()
        expect(lines.locator('.vs-chart')).to_be_visible()
        switch.click()
        expect(lines.locator('.vs-x2many-form')).to_be_visible()
        switch.click()
        expect(lines.locator('.vs-x2many-row')).to_have_count(2)
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            values = {line.name: line.start for line in Widget(record.id).one2many_value}
            self.assertEqual(values['Breakfast!!'], start + timedelta(days=1))

        page.get_by_role('button', name='Schedule review', exact=True).click()
        pending = lines.locator('tr.vs-row').filter(has_text='Evening')
        expect(pending.get_by_role('button', name='Rename')).to_be_disabled()
        pending.get_by_role('button', name='Review', exact=True).click()
        expect(review).to_have_count(0)
        reopen = lines.get_by_role('button', name='Reopen', exact=True)
        expect(reopen).to_be_visible()
        with Transaction().start(self.database, 1):
            self.assertTrue(all(line.reviewed for line in Widget(record.id).one2many_value))

        # A multiple action acts on the selection, not just the current row.
        first = lines.get_by_text('Breakfast!!', exact=True)
        evening = pending.get_by_text('Evening', exact=True)
        with page.expect_response('**/x2many/select'):
            evening.click()
        with page.expect_response('**/x2many/select'):
            first.click(modifiers=['Control'])
        expect(lines.locator('tr.vs-row-selected')).to_have_count(2)
        reopen.click()
        expect(review).to_have_count(2)
        with Transaction().start(self.database, 1):
            self.assertFalse(any(line.reviewed for line in Widget(record.id).one2many_value))

        pending.get_by_role('button', name='Review', exact=True).click()
        expect(review).to_have_count(1)
        with page.expect_response('**/x2many/select'):
            evening.click()
        expect(reopen).to_be_visible()
        with page.expect_response('**/x2many/select'):
            first.click(modifiers=['Control'])
        expect(reopen).to_have_count(0)
        with page.expect_response('**/x2many/select'):
            evening.click()
        expect(reopen).to_be_visible()
        with Transaction().start(self.database, 1):
            reviewed = {line.name for line in Widget(record.id).one2many_value
                if line.reviewed}
            self.assertEqual(reviewed, {'Evening'})

        # A double tap on an empty time slot starts a related draft.
        page.get_by_role('tab', name='Schedule modes', exact=True).click()
        expect(lines.locator('.vs-x2many-row')).to_have_count(2)
        switch.click()
        expect(lines.locator('.vs-list-form')).to_be_visible()
        switch.click()
        slot = days.nth(2).locator('.vs-calendar-hour').nth(12)
        slot.scroll_into_view_if_needed()
        slot.evaluate("""hour => {
            const rect = hour.getBoundingClientRect();
            for (let i = 0; i < 2; i++) {
                const tap = new Event('touchend', {bubbles: true, cancelable: true});
                tap.touches = [];
                tap.changedTouches = [{clientX: rect.left + 2, clientY: rect.top + 2}];
                hour.dispatchEvent(tap);
            }
        }""")
        expect(dialog.locator('[data-field="start"] input[data-temporal-input]')).to_have_attribute(
            'data-temporal-value', (start + timedelta(days=2, hours=2)).isoformat())
