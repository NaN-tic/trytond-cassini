from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestEditableTree(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Group = pool.get('res.group')
            Menu = pool.get('ir.ui.menu')
            View = pool.get('ir.ui.view')

            view, = View.create([{
                        'model': 'res.group',
                        'type': 'tree',
                        'data': (
                            '<tree editable="1">'
                            '<field name="name"/>'
                            '<field name="active"/>'
                            '<field name="users"/>'
                            '</tree>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Editable Groups',
                        'res_model': 'res.group',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': action.id,
                        }])
            Menu.create([{
                        'name': 'Editable Groups',
                        'action': str(action),
                        }])
            Group.create([
                    {'name': 'Editable Alpha'},
                    {'name': 'Editable Beta'},
                    {'name': 'Group with an unusually wide editable name'},
                    ])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        with page.expect_response(
                lambda response: '/open/menu/' in response.url):
            page.get_by_role(
                'button', name='Editable Groups', exact=True).click()

        name_sort = page.get_by_role('button', name='Name', exact=True)
        name_header = page.locator(
            '.vs-table th', has=page.get_by_role(
                'button', name='Name', exact=True))
        expect(name_header).to_have_attribute('title', 'Name')
        expect(name_header).not_to_have_attribute('aria-sort', 'ascending')
        expect(page.get_by_role(
            'button', name='Users', exact=True)).to_have_count(0)
        expect(page.locator(
            '.vs-column-label .vs-sort-label',
            has_text='Users')).to_be_visible()
        expect(page.locator('.vs-table th', has_text='Users')).to_have_attribute(
            'title', 'Users\nThis calculated field cannot be sorted.')
        menu = page.locator('.vs-column-popup > summary')
        menu.click()
        summary = page.locator('.vs-tree-order > summary')
        order = page.locator('.vs-tree-order ol > li')
        expect(summary).to_have_text('View Sort Order')
        expect(order.first).to_be_hidden()
        summary.click()
        expect(order.first).to_be_visible()
        expect(order.first).to_have_css('list-style-type', 'decimal')
        expect(order).to_have_text(['Name (ascending)', 'ID (ascending)'])
        menu.click()
        expect(summary).to_be_hidden()
        menu.click()
        expect(summary).to_be_visible()
        expect(order.first).to_be_hidden()
        menu.click()
        names = page.locator('.vs-row [data-field="name"] input')
        self.assertEqual([
                value for value in names.evaluate_all(
                    'elements => elements.map(element => element.value)')
                if value.startswith('Editable ')
                ], ['Editable Alpha', 'Editable Beta'])

        with page.expect_response(
                lambda response: response.url.endswith('/sort/name')):
            name_sort.click()
        expect(name_header).to_have_attribute('aria-sort', 'ascending')
        self.assertEqual([
                value for value in names.evaluate_all(
                    'elements => elements.map(element => element.value)')
                if value.startswith('Editable ')
                ], ['Editable Alpha', 'Editable Beta'])

        with page.expect_response(
                lambda response: response.url.endswith('/sort/name')):
            name_sort.click()
        expect(name_header).to_have_attribute('aria-sort', 'descending')
        expect(order).to_have_text(['Name (descending)'])
        self.assertEqual([
                value for value in names.evaluate_all(
                    'elements => elements.map(element => element.value)')
                if value.startswith('Editable ')
                ], ['Editable Beta', 'Editable Alpha'])

        with page.expect_response(
                lambda response: response.url.endswith('/sort/name')):
            name_sort.click()
        expect(name_header).not_to_have_attribute('aria-sort', 'ascending')
        self.assertEqual([
                value for value in names.evaluate_all(
                    'elements => elements.map(element => element.value)')
                if value.startswith('Editable ')
                ], ['Editable Alpha', 'Editable Beta'])

        expect(order).to_have_text(['Name (ascending)', 'ID (ascending)'])
        with page.expect_response('**/tree/columns/width'):
            name_header.locator('[data-column-resizer]').dblclick()
        long_name = page.locator('input[value^="Group with an unusually"]')
        self.assertTrue(long_name.evaluate(
            'input => input.scrollWidth <= input.clientWidth'))
        expect(name_header).not_to_have_attribute('aria-sort', 'ascending')

        alpha = page.locator(
            '.vs-row', has=page.locator(
                'input[value="Editable Alpha"]'))
        beta = page.locator(
            '.vs-row', has=page.locator(
                'input[value="Editable Beta"]'))
        dialog = page.locator('.vs-relation-search-dialog')
        for action in ('add', 'remove'):
            alpha.locator(f'[data-tree-relation-action="{action}"]').click()
            expect(dialog).to_be_visible()
            dialog.locator('[data-relation-search-row]').first.click()
            dialog.locator('[data-relation-search-confirm]').click()
            expect(dialog).to_be_hidden()
        expect(alpha.locator('[data-tree-relation-action="remove"]')).to_have_count(0)
        alpha_name = alpha.locator('[data-field="name"] input')
        alpha_name.press('Control+A')
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            alpha_name.press_sequentially('Editable Alpha Changed')
        expect(page.get_by_role(
                'button', name='Save', exact=True)).to_be_enabled()
        expect(beta.locator('.vs-field-modified')).to_have_count(0)
        beta_name = beta.locator('[data-field="name"] input')
        alpha_name.press('ArrowDown')
        expect(beta_name).to_be_focused()
        expect(beta.locator('input[name="selected"]')).to_be_checked()
        beta_name.press('ArrowUp')
        expect(alpha_name).to_be_focused()
        alpha_name.press('ArrowDown')
        expect(beta_name).to_be_focused()
        beta_name.press('Control+A')
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            beta_name.press_sequentially('Editable Beta Changed')

        rows = page.locator('.vs-table tbody .vs-row')
        row_count = rows.count()
        beta_name.press('Enter')
        expect(rows).to_have_count(row_count + 1)
        new_name = rows.first.locator('[data-field="name"] input')
        expect(new_name).to_be_editable()
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            new_name.press_sequentially('Editable Created with Enter')
        expect(rows.first.locator('.vs-field-modified')).to_have_count(0)

        new_name.press('Enter')
        expect(rows).to_have_count(row_count + 2)
        expect(new_name).to_have_value('')
        page.get_by_role('button', name='New', exact=True).click()
        expect(page.locator('.vs-save-error')).to_be_visible()
        expect(rows).to_have_count(row_count + 2)
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            new_name.fill('Editable Second Draft')
            new_name.blur()

        page.locator('.vs-tab-close').click()
        dialog = page.get_by_role('alertdialog', name='Unsaved changes')
        dialog.locator('summary').click()
        changes = dialog.locator('details')
        for group in ('Editable Alpha Changed', 'Editable Second Draft'):
            expect(changes.get_by_text(group, exact=True)).to_be_visible()
        expect(changes.get_by_text('Name', exact=True)).to_have_count(2)
        dialog.get_by_role('button', name='Cancel').click()
        expect(page.locator('.vs-unsaved-dialog')).to_have_count(0)

        page.get_by_role('button', name='Save', exact=True).click()
        expect(page.get_by_text('Unsaved changes')).not_to_be_visible()
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                'input[value="Editable Alpha Changed"]')).to_be_visible()
        expect(page.locator(
                'input[value="Editable Beta Changed"]')).to_be_visible()
        expect(page.locator(
                'input[value="Editable Created with Enter"]')).to_be_visible()
