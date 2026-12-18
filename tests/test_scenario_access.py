from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.exceptions import UserWarning
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestAccess(WebTestCase):
    modules = ['cassini']

    @browser()
    def test(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            User = pool.get('res.user')
            Menu = pool.get('ir.ui.menu')
            group, = pool.get('res.group').create([{'name': 'Private group'}])
            user, = User.create([{
                        'name': 'Limited', 'login': 'limited',
                        'password': self.password, 'groups': [],
                        }])
            self.user = user.login
            currency, = pool.get('cassini.test.widget.currency').create([{
                        'name': 'Restricted currency', 'symbol': 'R'}])
            parent, = pool.get('cassini.test.widget').create([{
                        'char_value': 'Visible record',
                        'currency_value': currency.id,
                        'one2many_value': [('create', [{'name': 'Restricted child'}])],
                        'many2many_value': [('add', [group.id])],
                        }])
            child = parent.one2many_value[0]
            denied = ['cassini.test.widget.child', 'cassini.test.widget.currency',
                'cassini.test.widget-res.group']
            access = pool.get('ir.model.access').create([
                    {'model': model, 'perm_read': False} for model in denied])
            tree, view = pool.get('ir.ui.view').create([{
                        'model': 'cassini.test.widget', 'type': 'tree',
                        'data': '<tree><field name="char_value"/></tree>',
                        }, {
                        'model': 'cassini.test.widget', 'type': 'form',
                        'data': ('<form><field name="char_value"/>'
                            '<field name="currency_value"/>'
                            '<field name="many2many_value"/>'
                            '<field name="one2many_value"/></form>'),
                        }])
            allowed, restricted = pool.get('ir.action.act_window').create([{
                        'name': 'Allowed', 'res_model': 'cassini.test.widget',
                        'act_window_views': [('create', [
                                    {'view': tree.id, 'sequence': 1},
                                    {'view': view.id, 'sequence': 2},
                                    ])],
                        }, {
                        'name': 'Restricted action', 'res_model': denied[0],
                        }])
            root, = Menu.create([{'name': 'Example menus'}])
            private, hidden, visible = Menu.create([{
                        'name': 'Private menu', 'action': str(allowed),
                        'groups': [('add', [group.id])],
                        }, {
                        'name': 'Hidden child menu', 'parent': root.id,
                        'action': str(restricted),
                        }, {
                        'name': 'Visible menu', 'parent': root.id,
                        'action': str(allowed),
                        }])
            pool.get('ir.ui.menu.favorite').create([
                    {'user': user.id, 'menu': m.id} for m in (private, hidden, visible)])
            transaction.commit()

        self.login(page)
        expect(page.locator('.vs-welcome-favorite')).to_have_count(1)
        expect(page.locator('.vs-welcome-favorite')).to_contain_text('Visible menu')
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Expand Example menus').click()
        menu = page.locator('#menu-tree')
        expect(menu).to_contain_text('Visible menu')
        expect(menu).not_to_contain_text('Private menu')
        expect(menu).not_to_contain_text('Hidden child menu')
        menu.get_by_role('button', name='Visible menu', exact=True).click()
        # Both entry points render saved searches without administrative rights.
        bookmarks = page.locator('.vs-search-toolbar .vs-bookmark-popup')
        row = page.locator('.vs-row').get_by_text('Visible record', exact=True)
        expect(bookmarks).to_be_visible()
        row.dblclick()
        expect(page.locator('[data-field="char_value"] input')).to_have_value('Visible record')
        for field in ('currency_value', 'one2many_value', 'many2many_value'):
            expect(page.locator(f'[data-field="{field}"]')).to_have_count(0)
        base = f'{self.base_url}/{self.database}/cassini'
        for path in (f'open/menu/{private.id}', f'open/menu/{hidden.id}',
                f'open/{denied[0]}/{child.id}', f'open/action/{restricted.id}'):
            response = page.request.post(f'{base}/{path}', headers={'HX-Request': 'true'})
            self.assertEqual(response.headers.get('hx-reswap'), 'none', response.text()[:300])
            self.assertNotIn('Restricted child', response.text())

        # With read access to the child model, its record rules still apply.
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(page.locator('.vs-welcome')).to_be_visible()
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Access = pool.get('ir.model.access')
            Access.delete([Access(access[0].id)])
            pool.get(denied[0]).create([{
                        'widget': parent.id, 'name': 'Allowed child'}])
            pool.get('ir.rule.group').create([{
                        'name': 'Only allowed children', 'model': denied[0],
                        'rules': [('create', [{
                                    'domain': '[["name", "=", "Allowed child"]]',
                                    }])],
                        }])
            transaction.commit()
        page.locator('.vs-welcome-favorite').click()
        expect(bookmarks).to_be_visible()
        row.dblclick()
        children = page.locator('[data-field="one2many_value"]')
        expect(children).to_contain_text('Allowed child')
        self.assertNotIn('Restricted child', page.content())
        response = page.request.post(f'{base}/open/{denied[0]}/{child.id}',
            headers={'HX-Request': 'true'})
        self.assertEqual(response.headers.get('hx-reswap'), 'none')

        # A regular user can acknowledge a warning without user administration.
        Widget = pool.get('cassini.test.widget')
        Warning = pool.get('res.user.warning')
        write = Widget.write
        retries = []

        def warn_on_write(*args):
            if Warning.check('Confirm edit'):
                raise UserWarning('Confirm edit', 'Confirm edit')
            retries.append((Transaction().user, Transaction().check_access))
            return write(*args)

        with page.expect_response('**/field/char_value'):
            page.locator('[data-field="char_value"] input').fill('Visible record updated')
        with patch.object(Widget, 'write', side_effect=warn_on_write):
            page.get_by_role('button', name='Save', exact=True).click()
            dialog = page.get_by_role('alertdialog')
            expect(dialog).to_contain_text('Confirm edit')
            with page.expect_response('**/records/save'):
                dialog.get_by_role('button', name='Continue').click()
        self.assertEqual(retries, [(user.id, True)])
        with Transaction().start(self.database, user.id):
            self.assertEqual(Widget(parent.id).char_value, 'Visible record updated')
            self.assertTrue(Warning.check('Confirm edit'))

        # Changing access must invalidate data already stored in the workspace.
        with Transaction().start(self.database, 1) as transaction:
            Pool().get('ir.model.access').create([{
                        'model': 'cassini.test.widget', 'perm_read': False}, {
                        'model': denied[0], 'perm_read': False}])
            transaction.commit()
        page.reload()
        expect(page.locator('.vs-welcome')).to_be_visible()
        expect(page.locator('.vs-welcome-favorite')).to_have_count(0)
        self.assertNotIn('Visible record', page.content())
