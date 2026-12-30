from decimal import Decimal

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestTreeFeatures(WebTestCase):
    modules = ['cassini']
    timeout = 15000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Menu = pool.get('ir.ui.menu')
            Node = pool.get('cassini.test.tree.node')
            View = pool.get('ir.ui.view')

            pool.get('ir.ui.icon').create([{
                        'name': 'cassini-status',
                        'module': 'cassini',
                        'path': 'static/cassini-orbit.svg',
                        }])
            parent, _sibling = Node.create([
                    {
                        'name': 'Tree Parent',
                        'image_url': 'cassini-icons/tryton-open.svg?a=1&w=5#icon',
                        'sequence': 10,
                        'amount': Decimal('5'),
                        },
                    {
                        'name': 'Tree Sibling',
                        'sequence': 20,
                        'amount': Decimal('3'),
                        },
                    ])
            child, = Node.create([{
                        'name': 'Tree Child',
                        'sequence': 10,
                        'amount': Decimal('2'),
                        'parent': parent.id,
                        }])
            Node.create([{
                        'name': f'Grandchild {index}', 'sequence': index,
                        'amount': Decimal('0'), 'parent': child.id,
                        } for index in range(105)])
            view, flat_view = View.create([
                    {
                        'model': 'cassini.test.tree.node',
                        'type': 'tree',
                        'field_childs': 'children',
                        'data': (
                            '<tree editable="1" sequence="sequence" '
                            'tree_state="1" '
                            'visual="&quot;success&quot;">'
                            '<field name="name">'
                            '<prefix id="bullet" string="•"/>'
                            '</field>'
                            '<field name="amount" sum="1" icon="cassini-status">'
                            '<suffix name="amount" string=" €"/>'
                            '</field>'
                            '<field name="sequence" optional="1"/>'
                            '</tree>'),
                        }, {
                        'model': 'cassini.test.tree.node',
                        'type': 'tree',
                        'data': (
                            '<tree sequence="sequence">'
                            '<field name="name" expand="2" icon="cassini-status">'
                            '<prefix id="image" icon="image_url" icon_type="url" url_size="w"/>'
                            '</field>'
                            '<field name="sequence" optional="0" '
                            'string="Main sequence" icon="cassini-status"/>'
                            '<field name="sequence" optional="1" '
                            'string="Extra sequence"/>'
                            + ''.join(
                                f'<field name="amount" optional="1" string="Amount {i}"/>'
                                for i in range(10))
                            + '</tree>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Tree Features',
                        'res_model': 'cassini.test.tree.node',
                        'domain': '[["parent", "=", null]]',
                        'context': '{}',
                        'search_value': '[]',
                        'order': '[["sequence", "ASC"]]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': action.id,
                        }])
            flat_action, = ActionWindow.create([{
                        'name': 'Cassini Sequence List',
                        'res_model': 'cassini.test.tree.node',
                        'domain': '[["parent", "=", null]]',
                        'context': '{}',
                        'search_value': '[]',
                        'order': '[["sequence", "ASC"]]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': flat_view.id,
                        'act_window': flat_action.id,
                        }])
            root, = Menu.create([{'name': 'Tree Navigation'}])
            branch, = Menu.create([{'name': 'Tree Branch', 'parent': root.id}])
            Menu.create([
                    {
                        'name': 'Cassini Tree Features',
                        'action': str(action),
                        'parent': branch.id,
                        }, {
                        'name': 'Cassini Sequence List',
                        'action': str(flat_action),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        root = page.get_by_role('button', name='Expand Tree Navigation')
        branch = page.get_by_role('button', name='Expand Tree Branch')
        action = page.get_by_role('button', name='Cassini Tree Features', exact=True)
        root.click()
        branch.click()
        expect(action).to_be_visible()
        with page.expect_response('**/menu/*/toggle'):
            page.get_by_role('button', name='Collapse Tree Navigation').click()
        with page.expect_response('**/menu/*/toggle'):
            root.click()
        expect(branch).to_be_visible()
        expect(action).not_to_be_visible()
        page.reload()
        expect(branch).to_be_visible()
        branch.click()
        action.click()

        rows = page.locator('.vs-row')
        expect(rows).to_have_count(2)
        toolbar = page.locator('.vs-active-panel .vs-toolbar')
        expect(toolbar.locator('.vs-domain-tabs')).to_have_count(0)
        # Measure both edges in the same frame during the opening animation.
        expect(page.locator('.vs-row-current')).to_have_count(0)
        expect(page.locator(
            '.vs-select-column input[aria-label="Select record"]:checked'
            )).to_have_count(0)
        self.assertIn(
            'vs-visual-success',
            rows.first.get_attribute('class'))
        expect(page.locator(
                'input[value="Tree Child"]')).not_to_be_visible()
        parent = page.locator(
            '.vs-row', has=page.locator(
                'input[value="Tree Parent"]'))
        expect(parent.locator(
            '[data-field="amount"] + .vs-tree-affix')).to_have_text('€')
        parent_name = parent.locator('input[value="Tree Parent"]')
        with page.expect_response(
                lambda response: (
                    '/select?' in response.url
                    and 'row=true' in response.url)):
            parent_name.click()
        expect(parent.get_by_role(
                'checkbox', name='Select record')).to_be_checked()
        page.reload(wait_until='domcontentloaded')
        expect(parent.get_by_role(
                'checkbox', name='Select record')).to_be_checked()
        parent.get_by_role(
            'button', name='Expand node').click()
        expect(rows).to_have_count(3)
        child_name = page.locator('input[value="Tree Child"]')
        expect(child_name).to_be_visible()
        child_row = page.locator(
            '.vs-row', has=child_name)
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                'input[value="Tree Child"]')).to_be_visible()
        expect(page.locator(
                '.vs-tree-total-selected')).to_have_text('5')
        expect(page.locator('.vs-tree-total-page')).to_have_text('10')

        sibling_name = page.locator('input[value="Tree Sibling"]')
        with page.expect_response(
                lambda response: (
                    '/select?' in response.url
                    and 'row=true' in response.url)):
            sibling_name.click(modifiers=['Shift'])
        expect(page.locator(
            '.vs-select-column input[aria-label="Select record"]:checked'
            )).to_have_count(3)
        expect(page.locator('.vs-row-selected')).to_have_count(3)
        expect(page.locator(
            '.vs-record-navigation-position')).to_contain_text('#3')

        parent = page.locator(
            '.vs-row', has=page.locator(
                'input[value="Tree Parent"]'))
        sibling = page.locator(
            '.vs-row', has=page.locator(
                'input[value="Tree Sibling"]'))
        expect(page.get_by_role(
            'button', name='Move down')).to_have_count(0)
        expect(parent.locator(
            '[data-tree-drag-handle]')).to_be_visible()
        with page.expect_response(
                lambda response: response.url.endswith('/tree/move')):
            parent.locator('[data-tree-drag-handle]').drag_to(
                sibling, target_position={
                    'x': 20, 'y': sibling.bounding_box()['height'] - 2,
                    })
        expect(rows.nth(0).locator(
                'input[value="Tree Sibling"]')).to_be_visible()
        page.get_by_role('button', name='Save', exact=True).click()
        page.reload(wait_until='domcontentloaded')
        expect(rows.nth(0).locator(
                'input[value="Tree Sibling"]')).to_be_visible()

        with Transaction().start(self.database, 1):
            Node = Pool().get('cassini.test.tree.node')
            siblings = Node.search([('parent', '=', None)], order=[('sequence', 'ASC')])
            self.assertEqual([(r.name, r.sequence) for r in siblings],
                [('Tree Sibling', 20), ('Tree Parent', 21)])
        expect(child_row).to_be_visible()
        child_row.get_by_role('button', name='Expand node').click()
        last = page.locator('input[value="Grandchild 104"]')
        expect(last).to_be_visible()
        counter = page.locator('.vs-record-navigation-position')
        last.click()
        expect(counter).to_have_text('2,1,105/2')
        child_name.click()
        expect(counter).to_have_text('2,1/2')
        parent_name.click()
        expect(counter).to_have_text('2/2')
        page.reload(wait_until='domcontentloaded')
        expect(last).to_be_visible()

        global_search = page.get_by_label('Global search')
        # Reopening the window must restore expansion even after its tab is gone.
        page.get_by_role('button', name=(
            'Close Tree Navigation / Tree Branch / Cassini Tree Features'),
            exact=True).click()
        expect(last).to_have_count(0)
        global_search.fill('Cassini Tree Features')
        page.locator('[data-global-search-result]', has_text='Cassini Tree Features').click()
        expect(last).to_be_visible()
        parent.get_by_role('button', name='Collapse node').click()
        expect(child_row).to_have_count(0)
        parent.get_by_role('button', name='Expand node').click()
        expect(child_row.get_by_role('button', name='Expand node')).to_be_visible()
        expect(last).to_have_count(0)
        global_search.fill('Cassini Sequence List')
        page.locator(
            '[data-global-search-result]',
            has_text='Cassini Sequence List').click()
        flat_rows = page.locator(
            '.vs-active-panel > .vs-screen .vs-row')
        expect(flat_rows).to_have_count(2)
        expect(flat_rows.locator('img[src*="tryton-open.svg"]')).to_have_attribute(
            'src', '/cassini-icons/tryton-open.svg?a=1&w=20#icon')
        expect(flat_rows.first.locator('td').filter(
            has_text='Tree Sibling')).to_have_text('Tree Sibling')
        panel = page.locator('.vs-active-panel')
        headers = panel.locator('th[data-column-index]')
        expect(headers).to_have_count(2)
        with page.expect_response('**/shell/move-column'):
            headers.first.drag_to(headers.last)
        expect(headers.first).to_contain_text('Main sequence')
        expect(flat_rows.first.locator('td').last).to_contain_text('Tree Sibling')
        expect(panel.locator('col[data-column-field]').last).to_have_attribute(
            'data-column-field', 'name')
        page.reload()
        expect(headers.first).to_contain_text('Main sequence')
        expect(flat_rows.first.locator('td').last).to_contain_text('Tree Sibling')
        desktop = page.viewport_size
        page.set_viewport_size(dict(desktop, height=1000))
        panel.locator('[aria-label="Columns"]').click()
        popup = panel.locator('.vs-column-popup > .vs-popup-menu')
        expect(popup).to_be_visible()
        self.assertTrue(popup.evaluate(
            'el => el.scrollHeight <= el.clientHeight'))
        bottom = popup.evaluate('el => Math.ceil(el.getBoundingClientRect().bottom)')
        page.set_viewport_size(dict(desktop, height=bottom + 10))
        popup.locator('.vs-tree-order > summary').click()
        page.wait_for_function('''() => {
            const menu = document.querySelector('.vs-column-popup[open] > .vs-popup-menu');
            return menu && menu.scrollTop > 0
                && menu.scrollHeight - menu.scrollTop <= menu.clientHeight + 1
                && menu.getBoundingClientRect().bottom <= innerHeight;
        }''')
        page.set_viewport_size(desktop)
        expect(panel.locator('.vs-tree-order ol > li')).to_have_text(
            ['Main sequence (ascending)'])
        options = panel.locator('.vs-column-option')
        main = options.filter(has_text='Main sequence').get_by_role('checkbox')
        extra = options.filter(has_text='Extra sequence').get_by_role('checkbox')
        expect(main).to_be_checked()
        expect(extra).not_to_be_checked()
        extra.check()
        expect(panel.locator('col[data-column-occurrence="2"]')).to_have_count(1)
        main.uncheck()
        expect(panel.locator('col[data-column-occurrence="1"]')).to_have_count(1)
        expect(extra).to_be_checked()
        page.reload()
        expect(panel.locator('col[data-column-occurrence="2"]')).to_have_count(1)
        expect(panel.locator('col[data-column-occurrence="1"]')).to_have_count(1)
        extra_header = headers.filter(has_text='Extra sequence')
        resizer = extra_header.locator('[data-column-resizer]')
        old_width = extra_header.bounding_box()['width']
        with page.expect_response('**/tree/columns/width') as saved:
            resizer.press('ArrowLeft')
        self.assertEqual(saved.value.status, 204)
        width = extra_header.bounding_box()['width']
        self.assertLess(width, old_width - 10)
        page.reload()
        self.assertAlmostEqual(extra_header.bounding_box()['width'], width, delta=2)
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(panel).not_to_contain_text('Extra sequence')
        global_search.fill('Cassini Sequence List')
        page.locator(
            '[data-global-search-result]',
            has_text='Cassini Sequence List').click()
        expect(headers).to_have_count(2)
        expect(extra_header).to_have_count(1)
        panel.locator('[aria-label="Columns"]').click()
        expect(main).not_to_be_checked()
        expect(extra).to_be_checked()
        panel.locator('[aria-label="Columns"]').click()
        self.assertAlmostEqual(
            extra_header.bounding_box()['width'], width, delta=2)
        flat_sibling = flat_rows.filter(has_text='Tree Sibling')
        flat_parent = flat_rows.filter(has_text='Tree Parent')
        flat_parent_box = flat_parent.bounding_box()
        with page.expect_response(
                lambda response: response.url.endswith('/tree/move')):
            flat_sibling.locator('[data-tree-drag-handle]').drag_to(
                flat_parent,
                target_position={
                    'x': 20,
                    'y': flat_parent_box['height'] - 1,
                    })
        expect(flat_rows.nth(0)).to_contain_text('Tree Parent')
        page.get_by_role('button', name='Save', exact=True).click()
        page.reload(wait_until='domcontentloaded')
        expect(flat_rows.nth(0)).to_contain_text('Tree Parent')

        page.set_viewport_size({'width': 390, 'height': 780})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        page.get_by_role('button', name='Unlock', exact=True).click()
        handle = flat_parent.locator('[data-tree-drag-handle]')
        expect(handle).to_be_visible()
        origin = handle.bounding_box()
        target = flat_sibling.bounding_box()
        touch = {'pointerId': 7, 'pointerType': 'touch', 'isPrimary': True,
            'clientX': origin['x'] + 10, 'clientY': origin['y'] + 10}
        handle.dispatch_event('pointerdown', touch)
        touch['clientY'] = target['y'] + target['height'] - 3
        handle.dispatch_event('pointermove', touch)
        expect(panel.locator('.vs-row-drop-after')).to_have_count(1)
        with page.expect_response('**/tree/move'):
            handle.dispatch_event('pointerup', touch)
        expect(flat_rows.first.locator('.vs-rec-name')).to_have_text('Tree Sibling')

    @browser()
    def test_embedded_state(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Node = pool.get('cassini.test.tree.node')
            parent, = Node.search([('name', '=', 'Tree Parent')])
            tree, = pool.get('ir.ui.view').create([{
                        'model': Node.__name__, 'type': 'tree',
                        'field_childs': 'children',
                        'data': ('<tree tree_state="1" sequence="sequence">'
                            '<field name="name"/><field name="sequence"/></tree>'),
                        }])
            child_form, = pool.get('ir.ui.view').create([{
                        'model': Node.__name__, 'type': 'form',
                        'data': '<form><field name="name"/></form>',
                        }])
            form, = pool.get('ir.ui.view').create([{
                        'model': Node.__name__, 'type': 'form',
                        'data': ('<form><field name="children" mode="tree,form" '
                            f'view_ids="{tree.id},{child_form.id}" colspan="4"/></form>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Embedded nodes', 'res_model': Node.__name__,
                        'domain': '[["id","=",%d]]' % parent.id,
                        'act_window_views': [('create', [
                                    {'view': form.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Embedded nodes', 'action': str(action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        menu = page.get_by_role('button', name='Embedded nodes', exact=True)
        menu.click()
        rows = page.locator('[data-x2many="children"] .vs-row')
        expect(rows).to_have_count(1)
        rows.first.get_by_role('button', name='Expand node').click()
        expect(rows).to_have_count(106)
        row = rows.filter(has_text='Grandchild 104')
        with page.expect_response('**/x2many/select'):
            row.get_by_role('checkbox').check()
        badge = page.locator('[data-x2many="children"] .vs-x2many-badge')
        expect(badge).to_have_text('1,105 / 1')
        page.get_by_role('button', name='Close Embedded nodes').click()
        expect(rows).to_have_count(0)
        menu.click()
        expect(rows).to_have_count(106)
        expect(row.get_by_role('checkbox')).to_be_checked()

        page.locator('[data-x2many="children"]').get_by_role(
            'button', name='New', exact=True).click()
        dialog = page.locator('.vs-relation-record-dialog')
        name = dialog.locator('[data-field="name"] input').first
        name.fill('Next child')
        name.blur()
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(dialog).to_have_count(0)
        expect(rows.filter(has_text='Next child')).to_be_visible()
        with page.expect_response('**/records/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            child, = Node.search([('name', '=', 'Next child')])
            self.assertEqual(child.sequence, 11)
