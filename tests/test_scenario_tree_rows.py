from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestTreeRows(WebTestCase):
    modules = ['cassini']

    @browser()
    def test(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            View = pool.get('ir.ui.view')
            group, = pool.get('res.group').create([{'name': 'Linked group'}])
            pool.get('cassini.test.widget').create([{
                        'char_value': 'Parent', 'text_value': 'First\nLast',
                        'many2many_value': [('add', [group.id])],
                        'one2many_value': [('create', [{'name': 'Child'}])],
                        }])
            child, groups = View.create([{
                        'model': 'cassini.test.widget.child', 'type': 'tree',
                        'data': '<tree><field name="name" widget="text"/></tree>',
                        }, {
                        'model': 'res.group', 'type': 'tree',
                        'data': '<tree><field name="name"/><field name="users"/></tree>',
                        }])
            tree, = View.create([{
                        'model': 'cassini.test.widget', 'type': 'tree',
                        'data': (
                            '<tree><field name="char_value"/><field name="text_value"/>'
                            f'<field name="one2many_value" view_ids="{child.id}"/>'
                            f'<field name="many2many_value" view_ids="{groups.id}"/>'
                            '</tree>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Row sizes', 'res_model': tree.model,
                        'act_window_views': [('create', [
                                    {'view': tree.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{'name': 'Row sizes', 'action': str(action)}])
            other, = View.create([{
                        'model': tree.model, 'type': 'tree',
                        'data': ('<tree editable="1"><field name="char_value"/>'
                            '<field name="text_value" optional="1"/></tree>'),
                        }])
            edit, = pool.get('ir.action.act_window').create([{
                        'name': 'Edit rows', 'res_model': tree.model,
                        'act_window_views': [('create', [
                                    {'view': other.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{'name': 'Edit rows', 'action': str(edit)}])
            user, = pool.get('res.user').create([{
                        'name': 'Other', 'login': 'other', 'groups': []}])
            transaction.commit()

        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Row sizes', exact=True).click()
        table = page.locator('.vs-screen > .vs-table-wrap > table')
        menu = table.locator(':scope > thead .vs-column-popup > summary')
        toggle = table.locator(':scope > thead .vs-row-size')
        expect(toggle).to_have_attribute('aria-checked', 'false')
        expect(table.locator('.vs-x2many-panel')).to_have_count(0)
        handle = table.locator(':scope > tbody > tr > td > .vs-row-resizer')
        expect(handle).to_have_count(0)
        expect(table.locator('.vs-tree-text')).to_have_text('First Last')
        menu.click()
        toggle.click()
        expect(toggle).to_have_attribute('aria-checked', 'true')
        expect(table.locator('textarea')).to_have_value('First\nLast')
        expect(table.get_by_text('Parent', exact=True).locator('xpath=ancestor::td')).to_have_css(
            'vertical-align', 'top')
        children = table.locator('[data-field="one2many_value"]')
        groups = table.locator('[data-field="many2many_value"]')
        expect(children.get_by_text('Child', exact=True)).to_be_visible()
        expect(groups.get_by_text('Linked group', exact=True)).to_be_visible()
        text = table.locator('textarea')
        initial = text.bounding_box()['height']
        panel = groups.locator('.vs-x2many-panel')
        panel_height = panel.bounding_box()['height']
        handle.scroll_into_view_if_needed()
        box = handle.bounding_box()
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 100, steps=4)
        page.mouse.up()
        self.assertGreater(text.bounding_box()['height'], initial + 90)
        self.assertGreater(panel.bounding_box()['height'], panel_height + 90)
        menu.click()
        toggle.click()
        expect(handle).to_have_count(0)
        menu.click()
        toggle.click()
        expect(handle).to_be_visible()
        self.assertGreater(text.bounding_box()['height'], initial + 90)
        handle.dblclick()
        self.assertEqual(text.bounding_box()['height'], initial)
        children.locator('.vs-column-popup > summary').click()
        children.get_by_role('menuitemcheckbox', name='Expand rows').click()
        expect(children.locator('textarea')).to_have_value('Child')
        child_text = children.locator('textarea')
        child_height = child_text.bounding_box()['height']
        children.locator('.vs-row-resizer').press('ArrowDown')
        self.assertGreater(child_text.bounding_box()['height'], child_height)
        groups.locator('.vs-column-popup > summary').click()
        groups.get_by_role('menuitemcheckbox', name='Expand rows').click()
        expect(groups.locator('[data-field="users"] .vs-x2many-panel')).to_be_visible()
        with Transaction().start(self.database, user.id):
            preference = Pool().get('cassini.expanded.tree')
            self.assertFalse(preference.is_expanded({'view_id': tree.id}))
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(page.locator('.vs-welcome')).to_be_visible()
        page.get_by_role('button', name='Row sizes', exact=True).click()
        expect(children.locator('textarea')).to_have_value('Child')
        menu.click()
        toggle.click()
        expect(table.locator('.vs-x2many-panel')).to_have_count(0)
        expect(table).to_contain_text('Linked group')

        page.get_by_role('button', name='Edit rows', exact=True).click()
        expect(table.locator('[data-field="char_value"]')).to_be_visible()
        expect(toggle).to_have_count(0)
        menu.click()
        table.get_by_role('checkbox', name='Text', exact=True).check()
        expect(toggle).to_have_attribute('aria-checked', 'false')
        entry = table.locator('textarea')
        expect(entry).to_have_value('First\nLast')
        short = entry.bounding_box()['height']
        if not toggle.is_visible():
            menu.click()
        toggle.click()
        expect(toggle).to_have_attribute('aria-checked', 'true')
        self.assertGreater(entry.bounding_box()['height'], short)
        with page.expect_response('**/field/text_value'):
            entry.fill('Edited\nDraft')
            entry.blur()
        menu.click()
        toggle.click()
        expect(toggle).to_have_attribute('aria-checked', 'false')
        expect(entry).to_have_value('Edited\nDraft')
        with page.expect_response('**/field/text_value'):
            entry.fill('One line')
            entry.blur()
        page.reload()
        expect(table.locator('[data-field="text_value"] input')).to_have_value('One line')
