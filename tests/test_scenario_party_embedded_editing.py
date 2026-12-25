from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.pyson import PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestPartyEmbeddedEditing(WebTestCase):
    modules = ['cassini', 'party']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Category = pool.get('party.category')
            Menu = pool.get('ir.ui.menu')
            ModelData = pool.get('ir.model.data')
            Party = pool.get('party.party')
            View = pool.get('ir.ui.view')

            country, = pool.get('country.country').create([{'name': 'Test Country'}])
            pool.get('country.postal_code').create([
                    {'country': country.id, 'postal_code': code, 'city': city}
                    for code, city in [('08201', 'Sabadell'), ('08221', 'Terrassa')]])
            categories = Category.create([
                    {'name': 'Cassini Category Assigned'},
                    {'name': 'Cassini Category Keyboard One'},
                    {'name': 'Cassini Category Keyboard Two'},
                    ])
            party, = Party.create([{
                        'name': 'Cassini Editable Party',
                        'addresses': [('create', [{
                                            'party_name': 'Embedded Address',
                                            }])],
                        'categories': [('add', [categories[0].id])],
                        'contact_mechanisms': [('create', [{
                                            'type': 'email',
                                            'value': 'party@example.test',
                                            }])],
                        }])
            view = View(ModelData.get_id('party', 'party_view_form'))
            action, = ActionWindow.create([{
                        'name': 'Cassini Party Embedded Editing',
                        'res_model': 'party.party',
                        'domain': PYSONEncoder().encode([
                                ('id', '=', party.id)]),
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': action.id,
                        }])
            Menu.create([{
                        'name': 'Cassini Party Embedded Editing',
                        'action': str(action),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role(
            'button', name='Cassini Party Embedded Editing',
            exact=True).click()

        addresses = page.locator('[data-field="addresses"]')
        address_name = addresses.locator(
            '.vs-x2many-form [data-field="party_name"] input')
        expect(address_name).to_be_editable()
        postal = addresses.locator('[data-field="postal_code"] input')
        cities = addresses.locator('[data-field="city"] datalist option')
        expect(cities).to_have_count(2)
        with page.expect_response('**/field/postal_code'):
            postal.fill('08201')
            postal.blur()
        expect(cities).to_have_count(1)
        expect(cities).to_have_attribute('value', 'Sabadell')
        with page.expect_response('**/field/postal_code'):
            postal.fill('')
            postal.blur()
        expect(cities).to_have_count(2)
        desktop = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 760})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        user = page.get_by_role('button', name='User menu')
        user.click()
        auto_lock = page.get_by_role('switch', name='Auto-Lock')
        expect(auto_lock).to_be_checked()
        auto_lock.click()
        expect(auto_lock).not_to_be_checked()
        user.click()
        toolbar = addresses.locator('.vs-x2many-toolbar').first
        expect(toolbar.locator('.vs-mobile-tools')).to_be_hidden()
        expect(toolbar.get_by_role(
            'button', name='Delete', exact=True)).to_be_visible()
        content = addresses.locator('.vs-x2many-content').first
        expect(content).to_have_css('max-height', 'none')
        self.assertGreater(address_name.bounding_box()['width'], 160)
        with page.expect_response(
                lambda response: '/x2many/' in response.url
                and response.url.endswith('/field/party_name')):
            address_name.fill('Edited Embedded Address')
        expect(address_name).to_have_value('Edited Embedded Address')

        street_name = addresses.locator(
            '.vs-x2many-form [data-field="street_name"]')
        expect(street_name).to_be_visible()
        building_name = addresses.locator(
            '.vs-x2many-form [data-field="building_name"]')
        with page.expect_response(
                lambda response: '/x2many/' in response.url
                and response.url.endswith('/field/building_name')):
            building_name.locator('input').fill('Main Building')
            building_name.locator('input').blur()
        street = addresses.locator(
            '.vs-x2many-form [data-field="street"] textarea')
        with page.expect_response(
                lambda response: '/x2many/' in response.url
                and response.url.endswith('/field/street')):
            street.fill('Main Street')
            street.blur()
        expect(street_name).to_be_hidden()
        expect(building_name).to_be_visible()
        with page.expect_response(
                lambda response: '/x2many/' in response.url
                and response.url.endswith('/field/building_name')):
            building_name.locator('input').fill('')
            building_name.locator('input').blur()
        expect(building_name).to_be_hidden()
        page.set_viewport_size(desktop)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        self.assertGreater(street.evaluate('''input =>
            input.offsetWidth / input.closest('.vs-group').clientWidth'''), .95)
        expect(content).not_to_have_css('max-height', 'none')

        contacts = page.locator('[data-field="contact_mechanisms"]')
        expect(contacts.locator(
            'col[data-column-field="party"]')).to_have_count(0)
        expect(contacts.get_by_role(
            'columnheader', name='Party', exact=True)).to_have_count(0)
        self.assertEqual(
            contacts.locator('.vs-table-wrap').get_attribute(
                'data-editable-tree'),
            'true', contacts.locator('.vs-x2many-table').evaluate(
                'table => table.outerHTML.slice(0, 500)'))
        contact_rows = contacts.locator('.vs-x2many-row')
        expect(contact_rows).to_have_count(1)
        headers = contacts.locator('thead th[data-column-index]')
        first = headers.first.get_attribute('data-column-index')
        with page.expect_response('**/shell/move-column'):
            headers.first.drag_to(headers.nth(1))
        expect(headers.nth(1)).to_have_attribute('data-column-index', first)
        with page.expect_response('**/shell/move-column'):
            headers.nth(1).drag_to(headers.first)
        expect(headers.first).to_have_attribute('data-column-index', first)
        contact_value = contact_rows.first.locator(
            '[data-field="value"] input')
        expect(contact_value).to_be_editable()
        url_icon = contact_rows.first.locator(
            'a.vs-tree-affix[href^="mailto:"]')
        expect(url_icon).to_have_count(1)
        expect(url_icon.locator('img.vs-icon')).to_have_count(1)
        expect(url_icon).not_to_contain_text('party@example.test')
        address = contact_rows.first.locator('[data-field="address"]')
        entry = address.locator('[data-relation-input]')
        group = address.locator('.vs-relation-input-group')
        expect(entry).to_be_editable()
        cell = contact_rows.first.locator('td:has([data-field="address"])')

        def check_address_width():
            self.assertAlmostEqual(group.bounding_box()['width'],
                cell.bounding_box()['width'], delta=1)

        check_address_width()
        entry.fill('Cassini Editable')
        option = address.locator('[data-relation-choice]').first
        expect(option).to_be_in_viewport()
        entry.press('ArrowDown')
        expect(option).to_be_focused()
        title = option.inner_text()
        page.keyboard.press('Enter')
        expect(address.locator('[data-relation-open]')).to_be_visible()
        expect(entry).to_have_value(title)
        check_address_width()
        width = cell.bounding_box()['width']
        index = cell.evaluate('td => td.cellIndex')
        handle = contacts.locator('thead th').nth(index).locator('[data-column-resizer]')
        handle.press('ArrowRight')
        self.assertGreater(cell.bounding_box()['width'], width)
        check_address_width()
        contact_value.fill('edited@example.test')
        contact_value.blur()
        page.set_viewport_size({'width': 390, 'height': 760})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        expect(contacts.locator('.vs-rec-name').first).to_be_visible()
        contacts.get_by_role(
            'button', name='New', exact=True).click()
        expect(page.locator('.vs-relation-record-dialog')).to_have_count(0)
        contacts = page.locator('[data-field="contact_mechanisms"]')
        expect(contacts.locator('.vs-x2many-row')).to_have_count(2)
        inline_contact = contacts.locator('.vs-x2many-row').last
        expect(inline_contact.locator(
            '[data-field="type"] select')).to_be_editable()
        expect(inline_contact.locator(
            '[data-field="type"] select')).to_be_focused()
        expect(inline_contact.locator(
            '[data-field="value"] input')).to_be_editable()
        with page.expect_response(
                lambda response: response.url.endswith('/field/type')):
            inline_contact.locator(
                '[data-field="type"] select').select_option('email')
        expect(inline_contact.locator(
            'a.vs-tree-affix[href^="mailto:"]')).to_have_count(1)
        second = inline_contact.locator('[data-field="value"] input')
        second.fill('second@example.test')
        expect(second).to_have_attribute(
            'data-server-value', 'second@example.test')

        page.evaluate('''Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async text => { window.copied = text; }}
        })''')
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            contacts.get_by_role('checkbox', name='Select all records').check()
        expect(inline_contact).to_have_attribute(
            'data-rec-name', 'second@example.test')
        page.keyboard.press('Control+c')
        names = contacts.locator('.vs-x2many-row').evaluate_all(
            'rows => rows.map(row => row.dataset.recName)')
        self.assertEqual(page.evaluate('window.copied'), '\n'.join(names))
        contacts.locator('.vs-list-layout select').select_option('table')
        contacts.locator('.vs-column-popup > summary').click()
        contacts.get_by_role('menuitem', name='Copy Selected Records').click()
        copied = page.evaluate('window.copied').splitlines()
        self.assertEqual(len(copied), 2)
        self.assertIn('edited@example.test', copied[0])
        self.assertIn('second@example.test', copied[1])
        page.evaluate('window.copied = null')
        editor = inline_contact.locator('[data-field="value"] input')
        editor.select_text()
        editor.press('Control+c')
        self.assertIsNone(page.evaluate('window.copied'))
        page.set_viewport_size(desktop)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')

        types = contacts.locator('.vs-x2many-row [data-field="type"] select')
        types.last.press('ArrowUp')
        expect(types.first).to_be_focused()
        expect(types.last).to_have_value('email')
        types.first.press('ArrowUp')
        expect(types.first).to_be_focused()
        types.first.press('ArrowDown')
        expect(types.last).to_be_focused()
        expect(types.first).to_have_value('email')

        contacts = page.locator('[data-field="contact_mechanisms"]')
        inline_contact = contacts.locator('.vs-x2many-row').last
        with page.expect_response(
                lambda response: response.url.endswith(
                    '/x2many/new')):
            inline_contact.locator(
                '[data-field="value"] input').press('Enter')
        expect(contacts.locator('.vs-x2many-row')).to_have_count(3)

        contacts = page.locator('[data-field="contact_mechanisms"]')
        new_contact = contacts.locator('.vs-x2many-row').last
        expect(new_contact.locator(
            '[data-field="type"] select')).to_be_focused()
        with page.expect_response(
                lambda response: response.url.endswith('/field/type')):
            new_contact.locator(
                '[data-field="type"] select').select_option('email')
        expect(new_contact.locator(
            'a.vs-tree-affix[href^="mailto:"]')).to_have_count(1)
        third = new_contact.locator('[data-field="value"] input')
        third.fill('third@example.test')
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            third.press('ArrowUp')
        expect(contacts.locator('.vs-x2many-badge')).to_have_text('2 / 3')
        expect(contacts.locator(
            '.vs-x2many-row-current [data-field="value"] input')).to_be_focused()
        expect(contacts.locator(
            '.vs-x2many-row [data-field="value"] input').nth(1)).to_be_focused()

        contacts = page.locator('[data-field="contact_mechanisms"]')
        contact_rows = contacts.locator('.vs-x2many-row')
        expect(contact_rows.locator(
            '[data-tree-drag-handle]')).to_have_count(3)
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            contact_rows.first.locator(
                '[data-field="value"]').click()
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            contact_rows.nth(1).locator(
                '[data-field="value"]').click(modifiers=['Control'])
        expect(contacts.locator(
            '.vs-select-column input[aria-label="Select record"]:checked'
            )).to_have_count(2)
        expect(contacts.locator('.vs-row-selected')).to_have_count(2)
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            contact_rows.nth(2).locator(
                '[data-field="value"]').click(modifiers=['Shift'])
        expect(contacts.locator(
            '.vs-select-column input[aria-label="Select record"]:checked'
            )).to_have_count(2)
        expect(contact_rows.first.locator(
            '.vs-select-column input[aria-label="Select record"]'
            )).not_to_be_checked()
        third_contact = contact_rows.last
        first_contact = contact_rows.first
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/move')):
            third_contact.locator('[data-tree-drag-handle]').drag_to(
                first_contact,
                target_position={'x': 20, 'y': 1})
        contacts = page.locator('[data-field="contact_mechanisms"]')
        expect(contacts.locator(
            '.vs-x2many-row [data-field="value"] input').first
            ).to_have_value('third@example.test')

        # The first row is now a new, unsaved contact. Its address domain
        # must still resolve the parent party.
        entry.fill('Cassini Editable')
        expect(option).to_be_in_viewport()
        option.click()
        expect(address.locator('[data-relation-open]')).to_be_visible()

        categories = page.locator('[data-field="categories"]')
        category_input = categories.locator('[data-x2many-add-input]')
        expect(category_input).to_have_css('background-color', 'rgb(255, 255, 255)')
        category_input.fill('Cassini Category Keyboard')
        options = categories.locator('.vs-relation-option')
        expect(options).to_have_count(2)
        category_input.press('ArrowDown')
        expect(options.first).to_be_focused()
        page.keyboard.press('ArrowDown')
        expect(options.nth(1)).to_be_focused()

        with page.expect_response(
                lambda response: response.url.endswith('/save')):
            page.get_by_role('button', name='Save', exact=True).click()
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
            '[data-field="addresses"] [data-field="party_name"] input'
            )).to_have_value('Edited Embedded Address')
        contact_values = page.locator(
            '[data-field="contact_mechanisms"] [data-field="value"] input')
        expect(contact_values).to_have_count(3)
        expect(contact_values.nth(0)).to_have_value('third@example.test')
        expect(contact_values.nth(1)).to_have_value('edited@example.test')
        expect(contact_values.nth(2)).to_have_value('second@example.test')

        expect(contact_rows.locator('[data-field="address"] [data-relation-open]')
            ).to_have_count(2)

        # Opening a contact should leave the party form mounted.
        contact = contact_values.nth(1).element_handle()
        contact_values.nth(1).dblclick()
        dialog = page.locator('.vs-relation-record-dialog')
        email = dialog.locator('[data-field="email"] input')
        expect(email).to_be_editable()
        expect(email).to_have_value('edited@example.test')
        self.assertTrue(contact.evaluate('el => el.isConnected'))
        expect(dialog.locator(
            '.vs-relation-navigation-position')).to_have_text('2 / 3')
        next_button = dialog.get_by_role('button', name='Next', exact=True)
        dialog.evaluate('node => Promise.all(node.getAnimations().map(a => a.finished))')
        self.assertAlmostEqual(dialog.bounding_box()['y'], 30, delta=4)
        before = next_button.bounding_box()
        next_button.click()
        expect(email).to_have_value('second@example.test')
        after = next_button.bounding_box()
        for axis in ('x', 'y'):
            self.assertAlmostEqual(before[axis], after[axis], delta=1)
        self.assertAlmostEqual(dialog.locator(
            '.vs-relation-navigation-position').bounding_box()['height'],
            after['height'], delta=1)

        # On iOS the browser controls and keyboard can shrink and pan
        # the visible area without resizing the layout viewport.
        desktop = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 844})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        close = dialog.get_by_role('button', name='Close', exact=True)
        for top, height in ((0, 670), (70, 315), (0, 650)):
            page.evaluate('''([top, height]) => {
                Object.defineProperties(visualViewport, {
                    offsetTop: {value: top, configurable: true},
                    height: {value: height, configurable: true},
                });
                visualViewport.dispatchEvent(new Event('resize'));
            }''', [top, height])
            dialog.evaluate('node => node.scrollTop = node.scrollHeight')
            self.assertGreaterEqual(dialog.bounding_box()['y'], top)
            box = close.bounding_box()
            self.assertGreaterEqual(box['y'], top)
            self.assertLessEqual(box['y'] + box['height'], top + height)
        close.click()
        page.evaluate('''() => {
            delete visualViewport.offsetTop;
            delete visualViewport.height;
            visualViewport.dispatchEvent(new Event('resize'));
        }''')
        expect(dialog).to_have_count(0)
        page.set_viewport_size(desktop)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        expect(contact_values).to_have_count(3)

        # Close updates the party draft. A separate transaction must still
        # see the old address until the party itself is saved.
        with Transaction().start(self.database, 1):
            Contact = Pool().get('party.contact_mechanism')
            original, = Contact.search([('value', '=', 'edited@example.test')])
            contact_id = original.id
        # Focus the email as soon as the dialog opens, before the scheduled
        # initial focus has a chance to move to the first editable field.
        page.evaluate('''() => {
            document.addEventListener('htmx:load', function focusEmail(event) {
                const email = event.target.querySelector(
                    '.vs-relation-record-dialog [data-field="email"] input');
                if (!email) return;
                document.removeEventListener('htmx:load', focusEmail);
                email.focus();
            });
        }''')
        contact_values.nth(1).dblclick()
        expect(dialog.locator('.vs-screen')).to_have_attribute('data-initial-focus', 'false')
        expect(email).to_be_focused()
        email.fill('popup@example.test')
        email.blur()
        close.click()
        expect(dialog).to_have_count(0)
        expect(contact_values.nth(1)).to_have_value('popup@example.test')
        with Transaction().start(self.database, 1):
            self.assertEqual(Contact(contact_id).value, 'edited@example.test')
        page.reload(wait_until='domcontentloaded')
        contact_values.nth(1).dblclick()
        expect(email).to_have_value('popup@example.test')
        close.click()
        expect(dialog).to_have_count(0)
        with page.expect_response(
                lambda response: response.url.endswith('/records/save')):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            self.assertEqual(Contact(contact_id).value, 'popup@example.test')

        # The embedded form opens a new draft in place.
        addresses.get_by_role('button', name='New', exact=True).click()
        expect(address_name).to_have_value('')
        expect(dialog).to_have_count(0)
        with page.expect_response('**/field/party_name'):
            address_name.fill('Inline address')
            address_name.blur()
        expect(address_name).to_have_value('Inline address')
        with Transaction().start(self.database, 1):
            Address = Pool().get('party.address')
            self.assertFalse(Address.search([('party_name', '=', 'Inline address')]))
        with page.expect_response(
                lambda response: response.url.endswith('/records/save')):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            self.assertEqual(len(Address.search([
                        ('party_name', '=', 'Inline address')])), 1)

        # Accepting an edit while moving to a sibling must also be reversible.
        contact_values.nth(1).dblclick()
        email.fill('discard@example.test')
        email.blur()
        dialog.get_by_role('button', name='Next', exact=True).click()
        expect(email).to_have_value('second@example.test')
        expect(page.get_by_role('alertdialog')).to_have_count(0)
        with Transaction().start(self.database, 1):
            self.assertEqual(Contact(contact_id).value, 'popup@example.test')
        dialog.get_by_role('button', name='Previous', exact=True).click()
        expect(email).to_have_value('discard@example.test')
        with page.expect_response('**/field/email'):
            email.fill('cancelled@example.test')
            email.blur()
        page.keyboard.press('Escape')
        expect(contact_values.nth(1)).to_have_value('cancelled@example.test')
        contact_values.nth(1).dblclick()
        dialog.get_by_role('button', name='New', exact=True).click()
        expect(dialog.locator('.vs-relation-navigation-position')).to_have_text('4 / 4')
        expect(dialog.locator('.vs-relation-navigation')).to_be_visible()
        expect(dialog.locator('.vs-relation-dialog-actions button')).to_have_count(1)
        expect(dialog).to_have_count(1)
        close.click()
        expect(dialog).to_have_count(0)
        expect(page.get_by_role('alertdialog')).to_have_count(0)
        contact_values.nth(1).dblclick()
        email.fill('pending@example.test')
        email.blur()
        dialog.get_by_role('button', name='Delete', exact=True).click()
        expect(email).to_have_value('second@example.test')
        expect(dialog.locator('.vs-relation-navigation-position')).to_have_text('2 / 2')
        close.click()
        expect(dialog).to_have_count(0)
        pending = contacts.locator('[data-pending-relation="delete"]')
        expect(pending).to_have_count(1)
        expect(pending.locator('[data-field="value"] input')).to_have_value(
            'pending@example.test')
        with Transaction().start(self.database, 1):
            self.assertEqual(Contact(contact_id).value, 'popup@example.test')
        page.locator('.vs-tab-close').click()
        page.get_by_role('alertdialog').get_by_role(
            'button', name='Close without saving', exact=True).click()
        expect(contact_values).to_have_count(0)
        with Transaction().start(self.database, 1):
            self.assertEqual(Contact(contact_id).value, 'popup@example.test')

    @browser()
    def test_new_contact_focus(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            party, = pool.get('party.party').create([{
                        'name': 'Focus party',
                        'addresses': [('create', [
                                    {'party_name': f'Site {i}', 'sequence': i}
                                    for i in range(1, 52)])],
                        }])
            addresses = [party.addresses[i].rec_name for i in (0, -1)]
            View = pool.get('ir.ui.view')
            tree, = View.create([{
                        'model': 'party.contact_mechanism', 'type': 'tree',
                        'data': '<tree editable="1"><field name="address"/></tree>',
                        }])
            form, = View.create([{
                        'model': 'party.party', 'type': 'form',
                        'data': ('<form><field name="contact_mechanisms" '
                            f'view_ids="{tree.id}" colspan="4"/></form>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Contact focus', 'res_model': 'party.party',
                        'domain': PYSONEncoder().encode([('id', '=', party.id)]),
                        'act_window_views': [('create', [
                                    {'view': form.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Contact focus', 'action': str(action)}])
            batch_tree, = View.create([{
                        'model': 'party.contact_mechanism', 'type': 'tree',
                        'data': ('<tree editable="1" sequence="sequence">'
                            '<field name="address"/><field name="language"/>'
                            '<field name="sequence"/></tree>'),
                        }])
            batch, = View.create([{
                        'model': 'party.party', 'type': 'form',
                        'data': ('<form><field name="contact_mechanisms" '
                            'product="address,language" pre_validate="1" '
                            f'view_ids="{batch_tree.id}" colspan="4"/></form>'),
                        }])
            batch_action, = pool.get('ir.action.act_window').create([{
                        'name': 'Contacts by address', 'res_model': 'party.party',
                        'domain': PYSONEncoder().encode([('id', '=', party.id)]),
                        'act_window_views': [('create', [
                                    {'view': batch.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Contacts by address', 'action': str(batch_action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Contacts by address', exact=True).click()
        contacts = page.locator('[data-x2many="contact_mechanisms"]')
        contacts.get_by_role('button', name='New', exact=True).click()
        picker = page.get_by_role('dialog')
        choices = picker.get_by_role('listbox')
        expect(choices).to_have_accessible_name('Language')
        choices.select_option(index=[0, 1])
        picker.get_by_role('searchbox').fill('No such language')
        picker.get_by_role('button', name='Search').click()
        expect(choices.locator('option')).to_have_count(2)
        expect(choices.locator('option:checked')).to_have_count(2)
        picker.get_by_role('button', name='OK', exact=True).click()
        expect(choices).to_have_accessible_name('Address')
        expect(choices.locator('option')).to_have_count(50)
        choices.select_option(index=0)
        picker.get_by_role('button', name='Next', exact=True).click()
        expect(choices.locator('option')).to_have_count(2)
        expect(choices.locator('option:checked')).to_have_count(1)
        choices.select_option(index=[0, 1])
        picker.get_by_role('button', name='OK', exact=True).click()
        expect(picker).to_have_count(0)
        rows = contacts.locator('.vs-x2many-row')
        expect(rows).to_have_count(4)
        self.assertCountEqual([entry.input_value()
            for entry in rows.locator('[data-field="address"] [data-relation-input]').all()],
            addresses * 2)
        self.assertEqual(len({tuple(el.input_value() for el in
                    row.locator('[data-relation-input]').all()) for row in rows.all()}), 4)
        # In a bottom-insertion tree new records already have creation
        # order. Like Sao, leave their null sequences alone.
        self.assertEqual([el.input_value() for el in
            rows.locator('[data-field="sequence"] [data-numeric-editor]').all()],
            ['', '', '', ''])
        with page.expect_response('**/x2many/select'):
            rows.first.locator('input[aria-label="Select record"]').check()
        expect(contacts.locator('.vs-row-selected')).to_have_count(2)
        page.get_by_role('button', name='Contact focus', exact=True).click()
        # Both views have the same New button. Wait for the empty list.
        expect(page.locator('.vs-tab-active')).to_contain_text('Contact focus')
        expect(rows).to_have_count(0)
        contacts.get_by_role('button', name='New', exact=True).click()
        entry = contacts.locator('.vs-x2many-row-current [data-relation-input]')
        expect(entry).to_be_focused()
        page.keyboard.type('Test')
        expect(entry).to_have_value('Test')
