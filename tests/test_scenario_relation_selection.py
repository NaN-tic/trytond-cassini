from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestRelationSelection(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Menu = pool.get('ir.ui.menu')
            View = pool.get('ir.ui.view')
            Widget = pool.get('cassini.test.widget')


            Group = pool.get('res.group')
            groups = Group.create([
                    {'name': f'Selection group {i:02}'} for i in range(20)])
            Widget.create([{
                        'char_value': 'Selection',
                        'binary_value': b'',
                        'many2one_value': groups[0].id,
                        'one2many_value': [('create', [
                                    {'name': 'First child'},
                                    {'name': 'Second child'}])],
                        'many2many_value': [('add', [g.id for g in groups])],
                        }])
            view, = View.create([{
                        'model': 'cassini.test.widget',
                        'type': 'form',
                        'data': (
                            '<form col="1">'
                            '<field name="binary_value"/>'
                            '<field name="many2one_value" readonly="1"/>'
                            '<field name="one2many_value"/>'
                            '<field name="many2many_value"/>'
                            '</form>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Relation Selection',
                        'res_model': 'cassini.test.widget',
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
                        'name': 'Cassini Relation Selection',
                        'action': str(action),
                        }])
            transaction.commit()

    @browser()
    def test_embedded_many2many(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Menu = pool.get('ir.ui.menu')
            Group = pool.get('res.group')
            first, second = Group.search([
                    ('name', 'in', ['Selection group 00', 'Selection group 01'])],
                order=[('name', 'ASC')])
            User = pool.get('res.user')
            User.write([User(1)], {'groups': [('add', [first.id, second.id])]})
            Lang = pool.get('ir.lang')
            ca, = Lang.search([('code', '=', 'ca')])
            Lang.write([ca], {'translatable': True})
            root, = Menu.create([{'name': 'Parent', 'childs': [('create', [
                            {'name': 'Line', 'groups': [('add', [first.id])],
                                'childs': [('create', [{'name': 'Detail'}])]}])]}])
            line = root.childs[0].id
            detail = root.childs[0].childs[0].id
            View = pool.get('ir.ui.view')
            tree, = View.create([{
                        'model': Menu.__name__, 'type': 'tree',
                        'data': '<tree editable="1"><field name="name"/>'
                            '<field name="groups"/></tree>'}])
            detail_form, = View.create([{
                        'model': Menu.__name__, 'type': 'form',
                        'data': '<form><field name="name"/></form>'}])
            line_form, = View.create([{
                        'model': Menu.__name__, 'type': 'form',
                        'data': '<form><field name="name"/>'
                            '<field name="childs" mode="form" view_ids="%s"/>'
                            '</form>' % detail_form.id}])
            form, = View.create([{
                        'model': Menu.__name__, 'type': 'form',
                        'data': '<form><field name="childs" view_ids="%s,%s"/>'
                            '</form>' % (tree.id, line_form.id)}])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Line groups', 'res_model': Menu.__name__,
                        'domain': '[["id","=",%s]]' % root.id, 'context': '{}',
                        'search_value': '[]'}])
            pool.get('ir.action.act_window.view').create([{
                        'sequence': 1, 'view': form.id, 'act_window': action.id}])
            Menu.create([{'name': 'Line groups', 'action': str(action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Line groups', exact=True).click()
        row = page.locator('[data-x2many="childs"] .vs-row').first
        dialog = page.locator('.vs-relation-search-dialog')
        expect(row).to_contain_text('Selection group 00')
        for action, group in [('add', 'Selection group 01'),
                ('remove', 'Selection group 00')]:
            row.locator(f'[data-tree-relation-action="{action}"]').click()
            expect(dialog).to_be_visible()
            dialog.evaluate('el => Promise.all(el.getAnimations().map(a => a.finished))')
            box = dialog.bounding_box()
            margin = box['y']
            self.assertGreater(margin, 0)
            self.assertEqual(box['x'], margin)
            self.assertEqual(box['width'], page.viewport_size['width'] - 2 * margin)
            self.assertEqual(box['height'], page.viewport_size['height'] - 2 * margin)
            if action == 'add':
                x = box['x'] + box['width'] - 8
                y = box['y'] + box['height'] - 8
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x - 120, y - 80, steps=8)
                page.mouse.up()
                resized = dialog.bounding_box()
                self.assertEqual(resized['x'], box['x'])
                self.assertEqual(resized['y'], box['y'])
                self.assertLess(resized['width'], box['width'])
                self.assertLess(resized['height'], box['height'])
                x, y = resized['x'] + 8, resized['y'] + 8
                page.mouse.move(x, y)
                page.mouse.down()
                page.mouse.move(x + resized['width'] - 100, y + resized['height'] - 100, steps=8)
                page.mouse.up()
                inset = dialog.bounding_box()
                self.assertEqual(inset['width'], 700)
                self.assertEqual(inset['height'], 300)
                self.assertEqual(inset['x'] + inset['width'], resized['x'] + resized['width'])
                self.assertEqual(inset['y'] + inset['height'], resized['y'] + resized['height'])
            search = dialog.locator('.vs-search-input').bounding_box()
            results = dialog.locator('.vs-relation-selection-form > .vs-table-wrap').bounding_box()
            confirm = dialog.locator('[data-relation-search-confirm]').bounding_box()
            self.assertLessEqual(search['y'] + search['height'], results['y'])
            self.assertLessEqual(results['y'] + results['height'], confirm['y'])
            self.assertEqual(dialog.evaluate('el => el.scrollTop'), 0)
            expect(dialog.locator('[data-relation-search-confirm]')).to_be_in_viewport(ratio=1)
            dialog.locator('[data-relation-search-row]', has_text=group).click()
            dialog.locator('[data-relation-search-confirm]').click()
            expect(dialog).to_be_hidden()
            expect(row).to_contain_text('Selection group 01')
        expect(row).not_to_contain_text('Selection group 00')
        with page.expect_response('**/field/name'):
            row.locator('[data-field="name"] input').fill('Edited line')
        with Transaction().start(self.database, 1):
            self.assertEqual([g.id for g in Menu(line).groups], [first.id])
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            self.assertEqual(Menu(line).name, 'Edited line')
            self.assertEqual([g.id for g in Menu(line).groups], [second.id])

        # Translate the detail embedded in the line dialog. Closing the
        # line must keep the translation pending until the parent is saved.
        opener = page.locator('[data-x2many="childs"] [data-x2many-action="open"]').first
        popup = page.locator('.vs-relation-record-dialog')
        translate = popup.locator('.vs-x2many-form [data-field="name"] .vs-translate')
        translations = page.get_by_role('dialog', name='Translate', exact=True)
        key = f'translation-{ca.id}'
        entry = translations.locator(f'input#{key}')
        for value in ('Discarded', 'Detall'):
            opener.click()
            translate.click()
            expect(entry).not_to_have_value('Discarded')
            translations.locator(f'[data-edit-translation="{key}"]').check()
            entry.fill(value)
            translations.get_by_role('button', name='OK').click()
            expect(translations).to_be_hidden()
            popup.get_by_role('button', name='Close', exact=True).click()
            expect(popup).to_be_hidden()
            with Transaction().start(self.database, 1, context={'language': 'ca'}):
                self.assertEqual(Menu(detail).name, 'Detail')
            if value == 'Discarded':
                page.get_by_role('button', name='Discard changes', exact=True).click()
                page.get_by_role('button', name='Discard', exact=True).click()
                expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
        opener.click()
        translate.click()
        expect(entry).to_have_value('Detall')
        translations.get_by_role('button', name='Cancel').click()
        popup.get_by_role('button', name='Close', exact=True).click()
        expect(popup).to_be_hidden()
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
        with Transaction().start(self.database, 1, context={'language': 'ca'}):
            self.assertEqual(Menu(detail).name, 'Detall')
            self.assertEqual(Menu(line).name, 'Edited line')

    @browser()
    def test_embedded_line_dialog(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Node = pool.get('cassini.test.tree.node')
            root, = Node.create([{'name': 'Root', 'children': [('create', [
                            {'name': 'Embedded', 'children': [('create', [
                                        {'name': 'Original'}])]}])]}])
            embedded = root.children[0].id
            line = root.children[0].children[0].id
            inner, outer, _tree = pool.get('ir.ui.view').create([
                    {'model': Node.__name__, 'type': kind, 'data': data}
                    for kind, data in [
                        ('form', '<form><field name="name"/><field name="children"/></form>'),
                        ('form', '<form><field name="children" mode="form"/></form>'),
                        ('tree', '<tree><field name="name"/></tree>')]])
            outer.data = ('<form><field name="children" mode="form" '
                'view_ids="%s"/></form>' % inner.id)
            outer.save()
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Embedded lines', 'res_model': Node.__name__,
                        'domain': '[["id","=",%s]]' % root.id, 'context': '{}',
                        'search_value': '[]'}])
            pool.get('ir.action.act_window.view').create([{
                        'sequence': 1, 'view': outer.id, 'act_window': action.id}])
            pool.get('ir.ui.menu').create([{
                        'name': 'Embedded lines', 'action': str(action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Embedded lines', exact=True).click()
        row = page.locator('.vs-x2many-form .vs-row').first
        expect(row).to_contain_text('Original')
        row.dblclick()
        dialog = page.locator('.vs-relation-record-dialog')
        expect(dialog).to_be_visible()
        dialog.evaluate('el => Promise.all(el.getAnimations().map(a => a.finished))')
        box = dialog.bounding_box()
        close = dialog.get_by_role('button', name='Close', exact=True).bounding_box()
        self.assertAlmostEqual(close['y'] + close['height'], box['y'] + box['height'], delta=24)
        with page.expect_response('**/field/name'):
            dialog.locator('[data-field="name"] input').fill('Edited')
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(row).to_contain_text('Edited')
        panel = page.locator('.vs-x2many-form [data-x2many="children"]')
        panel.get_by_role('button', name='New', exact=True).click(timeout=5000)
        expect(dialog).to_be_visible()
        expect(page.locator('.htmx-settling')).to_have_count(0)
        with page.expect_response('**/field/name'):
            dialog.locator('[data-field="name"] input').fill('Added')
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(panel.locator('.vs-row')).to_have_count(2)
        expect(panel).to_contain_text('Added')
        with Transaction().start(self.database, 1):
            self.assertEqual(Node(line).name, 'Original')
            self.assertEqual(len(Node(line).parent.children), 1)
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            self.assertCountEqual([child.name for child in Node(line).parent.children],
                ['Edited', 'Added'])

        # The outer form owns the action even with a line selected inside it.
        panel.get_by_text('Edited', exact=True).click()
        expect(panel.locator('.vs-row-selected')).to_contain_text(['Edited'])
        outer_menu = page.locator(
            '[data-x2many="children"] > .vs-x2many-menu').first
        outer_form = page.locator('.vs-x2many-form').first
        outer_menu.get_by_role('button', name='Delete', exact=True).click()
        expect(outer_form).to_have_attribute('data-pending-relation', 'delete')
        outer_menu.get_by_role('button', name='Undelete', exact=True).click()
        expect(outer_form).not_to_have_attribute('data-pending-relation', 'delete')
        expect(panel.locator('.vs-row')).to_have_count(2)
        outer_menu.get_by_role('button', name='Delete', exact=True).click()
        expect(outer_form).to_have_attribute('data-pending-relation', 'delete')
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            self.assertFalse(Node.search([('id', '=', embedded)]))

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        with page.expect_response(
                lambda response: '/open/menu/' in response.url):
            page.get_by_role(
                'button', name='Cassini Relation Selection', exact=True).click()


        binary = page.locator('[data-field="binary_value"]')
        expect(binary.locator('[data-binary-size]')).to_have_value('0B')
        with page.expect_download() as download:
            binary.get_by_role('link', name='Save as').click()
        self.assertEqual(download.value.suggested_filename, 'Selection')
        self.assertEqual(download.value.path().read_bytes(), b'')

        group = page.locator('[data-field="many2one_value"]')
        entry = group.locator('.vs-relation-entry')
        opener = group.locator('[data-relation-open]')
        expect(entry).to_be_disabled()
        expect(opener).to_be_enabled()

        children = page.locator('[data-field="one2many_value"]')
        groups = page.locator('[data-field="many2many_value"]')
        for widget, first, last in (
                (children, 'First child', 'Second child'),
                (groups, 'Selection group 00', 'Selection group 19')):
            sort = widget.get_by_role('button', name='Name', exact=True)
            header = widget.locator('th', has=page.get_by_role(
                'button', name='Name', exact=True))
            rows = widget.locator('tbody .vs-row')
            sort.click()
            expect(header).to_have_attribute('aria-sort', 'ascending')
            expect(rows.first).to_contain_text(first)
            sort.click()
            expect(header).to_have_attribute('aria-sort', 'descending')
            expect(rows.first).to_contain_text(last)
            expect(rows.last).to_contain_text(first)
            expect(widget.locator('.vs-row-selected')).to_contain_text(first)
            if widget is children:
                page.reload(wait_until='domcontentloaded')
                expect(rows.first).to_contain_text(last)
                previous = widget.locator('[data-x2many-action="previous"]')
                previous.click()
                expect(widget.locator('.vs-row-selected')).to_contain_text(last)
                widget.locator('[data-x2many-action="next"]').click()
                expect(widget.locator('.vs-row-selected')).to_contain_text(first)
            sort.click()
            expect(widget.locator('th[aria-sort]')).to_have_count(0)
            expect(rows.first).to_contain_text(first)
            expect(page.locator('.vs-window-dirty-status')).to_have_count(0)
        desktop = page.viewport_size
        page.set_viewport_size({'width': 320, 'height': 740})
        page.get_by_role('button', name='Unlock', exact=True).click()
        expect(page.get_by_role('button', name='Lock', exact=True)).to_be_visible()
        for widget, first in (
                (children, 'First child'), (groups, 'Selection group 00')):
            toolbar = widget.locator('.vs-x2many-toolbar')
            layout = toolbar.get_by_role('combobox', name='List layout')
            expect(layout).to_have_value('name')
            expect(widget.locator('.vs-rec-name').first).to_have_text(first)
            expect(widget.locator('.vs-rec-name').first).to_be_visible()
            expect(toolbar.locator('.vs-x2many-badge')).to_be_hidden()
            self.assertTrue(toolbar.evaluate(
                'bar => bar.scrollWidth <= bar.clientWidth'))
            layout.select_option('table')
            expect(widget.locator('.vs-rec-name')).to_have_count(0)
            expect(widget.locator('.vs-sort-label').first).to_be_visible()
            layout.select_option('cards')
            expect(widget.locator('td[data-title]').first).to_be_visible()
            layout.select_option('name')
            tools = toolbar.get_by_role('button', name='Tools', exact=True)
            remove = toolbar.get_by_role('button', name='Remove', exact=True)
            if widget is groups:
                expect(tools).to_be_hidden()
                expect(remove).to_be_visible()
            else:
                # This one2many supports both unlinking and deleting.
                expect(remove).to_be_hidden()
                tools.click()
                expect(remove).to_be_visible()
                expect(toolbar.get_by_role(
                    'button', name='Delete', exact=True)).to_be_visible()
                page.keyboard.press('Escape')
                expect(remove).to_be_hidden()
        children.get_by_role('button', name='Switch', exact=True).click()
        child_form = children.locator('.vs-x2many-form')
        child_name = child_form.locator('[data-field="name"] input')
        expect(child_name).to_have_value('First child')
        expect(children.locator('.vs-list-layout')).to_have_count(0)
        expect(children.locator('[data-x2many-action="next"]')).to_be_hidden()
        for delta, expected in ((120, 'Second child'), (-120, 'First child')):
            child_form.locator('label[for$="name-input"]').first.hover()
            page.mouse.wheel(delta, 0)
            expect(child_name).to_have_value(expected)
        children.get_by_role('button', name='Switch', exact=True).click()
        expect(children.locator('.vs-rec-name').first).to_be_visible()
        search = groups.locator('.vs-relation-search')
        search.click()
        expect(groups.locator('[data-x2many-add-input]')).to_be_focused()
        expect(groups.locator('[data-x2many-add]')).to_be_visible()
        expect(groups.locator('.vs-x2many-badge')).to_be_visible()
        search.click()
        expect(groups.locator('[data-x2many-add-input]')).to_be_hidden()
        children.locator('.vs-column-popup > summary').click()
        children.get_by_role('menuitemradio', name='Cards', exact=True).click()
        expect(children.locator('.vs-list-layout select')).to_have_value('cards')
        expect(groups.locator('.vs-list-layout select')).to_have_value('name')
        page.reload(wait_until='domcontentloaded')
        expect(children.locator('.vs-list-layout select')).to_have_value('cards')
        expect(groups.locator('.vs-list-layout select')).to_have_value('name')
        children.locator('.vs-list-layout select').select_option('name')
        page.evaluate('''Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async text => { window.copied = text; }}
        })''')
        for widget, count, first, last in (
                (children, 2, 'First child', 'Second child'),
                (groups, 20, 'Selection group 00', 'Selection group 19')):
            all_rows = widget.get_by_role('checkbox', name='Select all records')
            selected = widget.locator('.vs-row-selected')
            expect(selected).to_have_count(1)
            self.assertTrue(all_rows.evaluate('input => input.indeterminate'))
            with page.expect_response(
                    lambda response: response.url.endswith('/x2many/select')):
                all_rows.check()
            expect(selected).to_have_count(count)
            widget.locator('.vs-column-popup > summary').click()
            copy = widget.get_by_role('menuitem', name='Copy Selected Records')
            copy.click()
            expect(page.locator('#notifications .vs-notice-success').last
                ).to_have_text(f'Copied {count} records to the clipboard.')
            copied = page.evaluate('window.copied').splitlines()
            self.assertEqual(len(copied), count)
            self.assertIn(first, copied[0])
            self.assertIn(last, copied[-1])
            with page.expect_response(
                    lambda response: response.url.endswith('/x2many/select')):
                widget.locator('tbody .vs-select-column input').first.uncheck()
            expect(selected).to_have_count(count - 1)
            self.assertTrue(all_rows.evaluate('input => input.indeterminate'))
            widget.locator('.vs-column-popup > summary').click()
            copy.click()
            copied = page.evaluate('window.copied')
            self.assertNotIn(first, copied)
            self.assertIn(last, copied)
            with page.expect_response(
                    lambda response: response.url.endswith('/x2many/select')):
                all_rows.check()
            with page.expect_response(
                    lambda response: response.url.endswith('/x2many/select')):
                all_rows.uncheck()
            expect(selected).to_have_count(0)
            expect(widget.locator('[data-copy-selected-records]')).to_be_disabled()

        page.set_viewport_size(desktop)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        expect(page.locator('.htmx-settling')).to_have_count(0)
        expect(children.locator('.vs-list-layout')).to_be_hidden()
        expect(groups.locator('.vs-list-layout')).to_be_hidden()
        children.get_by_text('First child', exact=True).dblclick()
        dialog = page.locator('.vs-relation-record-dialog')
        dialog.get_by_role('button', name='Switch view', exact=True).click()
        rows = dialog.locator('.vs-row')
        select_all = dialog.get_by_role('checkbox', name='Select all records')
        select_all.check()
        expect(dialog.locator('.vs-row-selected')).to_have_count(2)
        dialog.locator('.vs-column-popup > summary').click()
        dialog.get_by_role('menuitem', name='Copy Selected Records').click()
        copied = page.evaluate('window.copied').splitlines()
        self.assertEqual(len(copied), 2)
        self.assertIn('First child', copied[0])
        self.assertIn('Second child', copied[1])
        dialog.get_by_role('button', name='Delete', exact=True).click()
        expect(dialog.locator('.vs-x2many-row-deleted')).to_have_count(2)
        rows.get_by_text('First child', exact=True).click()
        dialog.get_by_role('button', name='Undelete', exact=True).click()
        expect(dialog.locator('.vs-x2many-row-deleted')).to_have_count(1)
        rows.get_by_text('First child', exact=True).dblclick()
        expect(dialog.locator('.vs-relation-navigation-position')).to_have_text('1 / 1')
        dialog.get_by_role('button', name='Delete', exact=True).click()
        expect(dialog.locator('.vs-x2many-row-deleted')).to_have_count(2)
        rows.get_by_text('First child', exact=True).click()
        dialog.get_by_role('button', name='Undelete', exact=True).click()
        expect(dialog.locator('.vs-x2many-row-deleted')).to_have_count(1)
        dialog.get_by_role('button', name='Close', exact=True).click()
        expect(dialog).to_have_count(0)
        chooser = page.locator('.vs-relation-search-dialog')
        expect(chooser).to_have_count(0)
        expect(children.locator('.vs-x2many-row-deleted')).to_contain_text(
            ['Second child'])

        deleted = children.locator('[data-pending-relation="delete"]')
        expect(deleted).to_have_attribute(
            'title', 'This record will be deleted when you save.')

        children.get_by_text('First child', exact=True).click()
        children.get_by_role('button', name='Remove', exact=True).click()
        unlinked = children.locator('[data-pending-relation="remove"]')
        expect(unlinked).to_contain_text('First child')
        expect(deleted).to_contain_text('Second child')
        children.get_by_role('button', name='Switch', exact=True).click()
        expect(child_form).to_have_attribute('data-pending-relation', 'delete')
        expect(child_form).to_have_attribute(
            'title', 'This record will be deleted when you save.')
        children.get_by_role('button', name='Next', exact=True).click()
        expect(child_form).to_have_attribute('data-pending-relation', 'remove')
        expect(child_form).to_have_attribute(
            'title', 'This record will be unlinked when you save.')
        children.get_by_role('button', name='Undelete', exact=True).click()
        expect(child_form).not_to_have_attribute('data-pending-relation', 'remove')
        expect(child_name).to_have_value('First child')

        groups = page.locator('[data-field="many2many_value"]')
        groups.get_by_text('Selection group 00', exact=True).click()
        expect(groups.locator('.vs-row-selected')).to_have_count(1)
        with page.expect_response('**/x2many/select'):
            groups.get_by_text('Selection group 19', exact=True).click(
                modifiers=['Shift'])
        expect(groups.locator('.vs-row-selected')).to_have_count(20)
        page.set_viewport_size({'width': 390, 'height': 740})
        page.get_by_role('button', name='Unlock', exact=True).click()
        expect(page.get_by_role('button', name='Lock', exact=True)).to_be_visible()
        expect(groups.locator('.vs-mobile-tools')).to_be_hidden()
        groups.get_by_role('button', name='Remove', exact=True).click()
        expect(chooser.locator('input[name="value"]:checked')).to_have_count(20)
        expect(chooser).to_have_css('resize', 'none')
        self.assertEqual(chooser.evaluate(
                "el => getComputedStyle(el, '::before').content"), 'none')
        expect(chooser.locator('.vs-search-input')).to_be_in_viewport()
        expect(chooser.locator('[data-relation-search-row]').first).to_be_in_viewport()
        expect(chooser.locator('[data-relation-search-confirm]')).to_be_in_viewport()
        picker = chooser.get_by_role('combobox', name='List layout')
        expect(picker).to_have_value('name')
        expect(chooser.locator('.vs-rec-name').first).to_be_visible()
        picker.select_option('cards')
        expect(chooser.locator('td[data-title]').first).to_be_visible()
        picker.select_option('table')
        expect(chooser.locator('.vs-sort-label').first).to_be_visible()
        query = chooser.locator('input[name="query"]')
        chooser.locator('[data-relation-select-all]').uncheck()
        results = chooser.locator('[data-relation-search-row]')
        results.nth(6).click()
        results.nth(2).click(modifiers=['Shift'])
        expect(chooser.locator('input[name="value"]:checked')).to_have_count(5)
        expect(results.nth(4).locator('input[name="value"]')).to_be_checked()
        self.assertEqual(page.evaluate('window.getSelection().toString()'), '')
        chooser.locator('.vs-filter-popup > summary').click()
        filters = chooser.get_by_role('dialog', name='Filters')
        filters.locator('[name="filter__name__value"]').fill('Selection group 1')
        self.assertTrue(filters.evaluate('el => el.scrollWidth <= el.clientWidth'))
        chooser.get_by_role('button', name='Find', exact=True).click()
        expect(results).to_have_count(10)
        expect(query).to_have_value('Name: Selection group 1')
        query.fill('Created at: >=010124')
        suggestion = chooser.get_by_role(
            'option', name='"Created at": >=01/01/2024', exact=True)
        expect(suggestion).to_be_visible()
        query.press('ArrowDown')
        expect(suggestion).to_be_focused()
        query.fill('Nam')
        chooser.get_by_role('option', name='Name:', exact=True).click()
        expect(query).to_have_value('Name: ')
        query.fill('Name: "Selection group 17"')
        query.press('Enter')
        expect(results).to_have_count(1)
        expect(results).to_contain_text('Selection group 17')
        query.fill('Selection group 19')
        query.press('Enter')
        expect(results).to_contain_text('Selection group 19')
        chooser.get_by_role('button', name='Remove', exact=True).click()
        expect(chooser).to_have_count(0)
        expect(groups.locator('.vs-x2many-row-deleted')).to_contain_text(
            ['Selection group 19'])
        removed = groups.locator('[data-pending-relation="remove"]')
        expect(removed).to_have_attribute(
            'title', 'This record will be unlinked when you save.')
        # Removing a link makes Undelete available alongside Remove.
        expect(groups.locator('.vs-mobile-tools')).to_have_count(0)
        expect(groups.locator('[data-many2many-add]')).to_be_visible()
        expect(groups.get_by_role(
            'button', name='Undelete', exact=True)).to_be_visible()
