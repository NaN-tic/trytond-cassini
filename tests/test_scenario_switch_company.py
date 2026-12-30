from playwright.sync_api import Page, expect
from trytond.ir.avatar import generate
from trytond.modules import get_modules
from trytond.modules.company.tests import create_company, create_employee
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestSwitchCompany(WebTestCase):
    modules = ['cassini', 'company']
    if 'party_avatar' in get_modules():
        modules.append('party_avatar')
    timeout = 15000

    @browser()
    def test(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            User = pool.get('res.user')
            Company = pool.get('company.company')
            first = create_company('First Company')
            second = create_company('Second Company', first.currency)
            other = create_company('Other Company', first.currency)
            Company.write([other], {'logo': generate(100, 'Sample')})
            Company.write([other], {'logo': None})
            self.assertEqual(other.avatars[0].image, generate(100, other.rec_name))
            logo = generate(100, 'Reports')
            Company.write([other], {'logo': logo})
            original = other.logo
            custom = generate(100, 'Personal')
            Company.write([other], {'avatar': custom})
            Avatar = pool.get('ir.avatar')
            self.assertEqual(other.logo, original)
            self.assertEqual(other.avatars[0].image, Avatar.convert(custom))
            Company.write([other], {'logo': generate(100, 'Updated')})
            self.assertEqual(other.avatars[0].image, Avatar.convert(custom))
            Company.write([other], {'avatar': None})
            self.assertEqual(other.avatars[0].image, Avatar.convert(other.logo))
            employee = create_employee(second)
            Company.write([second], {'logo': generate(100, 'Logo')})
            self.assertTrue(first.avatar_url)
            avatar_uuid = first.avatars[0].uuid
            self.assertEqual(second.avatars[0].image,
                pool.get('ir.avatar').convert(second.logo))
            User.write([User(1)], {
                    'companies': [('add', [first.id])],
                    'company': first.id,
                    })
            party_id = second.party.id
            view, = pool.get('ir.ui.view').create([{
                        'model': 'party.party', 'type': 'form',
                        'data': '<form><field name="lang" widget="many2one"/></form>',
                        'priority': 100,
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Party languages', 'res_model': 'party.party',
                        'domain': '[["id","=",%d]]' % party_id,
                        'act_window_views': [('create', [{'sequence': 1, 'view': view.id}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Party languages', 'action': str(action)}])
            for name, model in [('Test Users', 'res.user'),
                    ('Test Groups', 'res.group'), ('Test Parties', 'party.party')]:
                action, = pool.get('ir.action.act_window').create([{
                            'name': name, 'res_model': model,
                            'domain': '[]', 'context': '{}', 'search_value': '[]',
                            }])
                pool.get('ir.ui.menu').create([{
                            'name': name, 'action': str(action),
                            }])
            transaction.commit()
        self.login(page)
        trigger = page.get_by_role('button', name='Switch company')
        expect(page.locator('#user-menu-host')).to_be_visible()
        expect(trigger).to_have_count(0)
        company_hint = page.locator('.vs-hint-company')
        expect(company_hint).to_have_count(0)
        with Transaction().start(self.database, 1) as transaction:
            User = Pool().get('res.user')
            User.write([User(1)], {
                    'companies': [('add', [second.id])],
                    'employees': [('add', [employee.id])],
                    })
            transaction.commit()
        page.reload()
        expect(trigger).to_have_attribute('title', 'First Company')
        expect(company_hint).to_be_visible()
        expect(company_hint).to_have_text('Company')
        first_avatar = trigger.locator('img').get_attribute('src')
        self.assertIn(avatar_uuid, first_avatar)
        self.assertTrue(page.request.get(self.base_url + first_avatar).ok)
        trigger.click()
        expect(page.get_by_role('menuitemradio')).to_have_count(3)
        expect(page.get_by_role('menuitemradio').first).to_have_accessible_name('All companies')
        current = page.get_by_role('menuitemradio', name='First Company')
        expect(current).to_have_attribute('aria-checked', 'true')
        current.click()
        menu = page.locator('[data-panel-option="menu"]')
        menu.click()
        users = page.get_by_role('button', name='Test Users', exact=True)
        groups = page.get_by_role('button', name='Test Groups', exact=True)
        users.click()
        tabs = page.locator('.vs-tab')
        expect(tabs).to_have_count(1)
        other = page.context.new_page()
        other.goto(f'{self.base_url}/{self.database}/cassini/app')
        other.wait_for_url('**/cassini/w/*/app')
        expect(other.locator('.vs-tab')).to_have_count(0)
        other_trigger = other.get_by_role('button', name='Switch company')
        other_trigger.click()
        other.get_by_role('menuitemradio', name='Second Company').click()
        expect(other_trigger).to_have_attribute('title', 'Second Company')
        other.reload()
        expect(other_trigger).to_have_attribute('title', 'Second Company')
        expect(trigger).to_have_attribute('title', 'First Company')
        with Transaction().start(self.database, 1):
            Workspace = Pool().get('cassini.workspace')
            secondary, = Workspace.search([('window', '!=', 'main')])
            self.assertEqual(secondary.company_context['employee'], employee.id)
        toggle = other.get_by_role('switch', name='Always show information from all companies')
        all_companies = other.get_by_role('menuitemradio', name='All companies')
        other_trigger.click()
        expect(toggle).not_to_be_checked()
        document = other.locator('body').element_handle()
        all_companies.click()
        expect(other_trigger).to_have_attribute('title', 'All companies')
        other_trigger.click()
        expect(toggle).to_be_disabled()
        expect(toggle).not_to_be_checked()
        with Transaction().start(self.database, 1):
            context = Workspace(secondary.id).window_context()
            self.assertEqual(context['company_filter'], 'all')
            self.assertCountEqual(context['_companies'], [first.id, second.id])
        other.get_by_role('menuitemradio', name='Second Company').click()
        expect(other_trigger).to_have_attribute('title', 'Second Company')
        other_trigger.click()
        expect(toggle).not_to_be_checked()
        with Transaction().start(self.database, 1):
            self.assertEqual(Workspace(secondary.id).window_context()['_companies'], (second.id,))
        self.assertTrue(document.is_visible())
        toggle.click()
        expect(other.locator('#company-menu [role=switch]')).to_be_checked()
        other_trigger.click()
        expect(toggle).to_be_checked()
        with Transaction().start(self.database, 1):
            context = Workspace(secondary.id).window_context()
            self.assertEqual(context['company'], second.id)
            self.assertCountEqual(context['_companies'], [first.id, second.id])
            self.assertEqual(User(1).company_filter, 'one')
        all_companies.click()
        expect(other_trigger).to_have_attribute('title', 'All companies')
        other_trigger.click()
        other.get_by_role('menuitemradio', name='First Company').click()
        expect(other_trigger).to_have_attribute('title', 'First Company')
        other.locator('[data-panel-option="menu"]').click()
        other.get_by_role('button', name='Test Groups', exact=True).click()
        expect(other.locator('.vs-tab')).to_have_count(1)
        other_trigger.click()
        expect(toggle).to_be_checked()
        toggle.click()
        confirm = other.get_by_role('alertdialog', name='Confirm action')
        expect(confirm).to_contain_text('Changing the company filter')
        confirm.get_by_role('button', name='Continue').click()
        expect(other.locator('.vs-tab')).to_have_count(0)
        other_trigger.click()
        expect(toggle).not_to_be_checked()
        with Transaction().start(self.database, 1):
            context = Workspace(secondary.id).window_context()
            self.assertEqual(context['_companies'], (first.id,))
        other_trigger.click()
        other.get_by_role('button', name='Test Groups', exact=True).click()
        expect(other.locator('.vs-tab')).to_have_count(1)
        self.assertIn('/cassini/w/', other.url)
        expect(tabs).to_have_count(1)
        target = page.get_by_role('menuitemradio', name='Second Company')
        warning = page.get_by_role('alertdialog', name='Confirm action')
        trigger.click()
        target.click()
        expect(warning.get_by_role('checkbox')).not_to_be_checked()
        warning.get_by_role('button', name='Cancel').click()
        expect(trigger).to_have_attribute('title', 'First Company')
        expect(tabs).to_have_count(1)
        groups.click()
        expect(tabs).to_have_count(2)
        page.get_by_role('button', name='New', exact=True).click()
        with page.expect_response(lambda r: '/field/name' in r.url):
            page.locator('[data-field="name"] input').fill('Saved on switch')
            page.keyboard.press('Tab')
        trigger.click()
        target.click()
        warning.get_by_role('button', name='Cancel').click()
        expect(tabs).to_have_count(2)
        trigger.click()
        target.click()
        warning.get_by_role('checkbox').check()
        warning.get_by_role('button', name='Continue').click()
        dirty = page.get_by_role('alertdialog', name='Unsaved changes')
        expect(dirty).to_have_css('resize', 'none')
        dirty.evaluate('el => Promise.all(el.getAnimations().map(a => a.finished))')
        box = dirty.bounding_box()
        self.assertLess(box['width'], 700)
        self.assertLess(box['height'], page.viewport_size['height'] * .75)
        self.assertAlmostEqual(2 * box['x'] + box['width'], page.viewport_size['width'], delta=1)
        self.assertAlmostEqual(2 * box['y'] + box['height'], page.viewport_size['height'], delta=1)
        dirty.get_by_role('button', name='Cancel').click()
        expect(trigger).to_have_attribute('title', 'First Company')
        expect(tabs).to_have_count(1)
        # Opting out only skips the general warning, even after a reload.
        page.reload()
        trigger.click()
        target.click()
        expect(warning).to_have_count(0)
        dirty.get_by_role('button', name='Save and continue').click()
        expect(trigger).to_have_attribute('title', 'Second Company')
        expect(trigger.locator('img')).not_to_have_attribute('src', first_avatar)
        expect(tabs).to_have_count(0)
        with Transaction().start(self.database, 1):
            user = Pool().get('res.user')(1)
            self.assertEqual(user.company.id, first.id)
            self.assertIsNone(user.employee)
            self.assertTrue(Pool().get('res.group').search([
                        ('name', '=', 'Saved on switch')]))
        other.reload()
        expect(other.get_by_role('button', name='Switch company')).to_have_attribute(
            'title', 'First Company')
        expect(other.locator('.vs-tab')).to_have_count(1)
        expect(other.get_by_role('tab', name='Test Groups')).to_be_visible()
        other.close()
        if not users.is_visible():
            menu.click()
        users.click()
        expect(tabs).to_have_count(1)
        groups.click()
        expect(tabs).to_have_count(2)
        trigger.click()
        current.click()
        expect(trigger).to_have_attribute('title', 'First Company')
        expect(tabs).to_have_count(0)
        with Transaction().start(self.database, 1):
            self.assertIsNone(Pool().get('res.user')(1).employee)
        # With no tabs the switch is immediate, also on a narrow screen.
        page.set_viewport_size({'width': 360, 'height': 720})
        trigger.click()
        expect(target).to_be_in_viewport()
        target.click()
        expect(trigger).to_have_attribute('title', 'Second Company')
        # A warm menu must reflect a changed logo and revoked access.
        old_image = trigger.locator('img').get_attribute('src')
        with Transaction().start(self.database, 1) as transaction:
            Company = Pool().get('company.company')
            Company.write([Company(second.id)], {'logo': generate(100, 'New')})
            transaction.commit()
        page.reload()
        expect(trigger.locator('img')).not_to_have_attribute('src', old_image)
        with Transaction().start(self.database, 1) as transaction:
            User = Pool().get('res.user')
            User.write([User(1)], {'company': second.id,
                    'companies': [('remove', [first.id])]})
            transaction.commit()
        page.reload()
        expect(page.locator('#user-menu-host')).to_be_visible()
        expect(trigger).to_have_count(0)
        with Transaction().start(self.database, 1) as transaction:
            User.write([User(1)], {'company_filter': 'all'})
            transaction.commit()
        page.reload()
        trigger.click()
        page.get_by_role('menuitemradio', name='All companies').click()
        expect(trigger).to_have_attribute('title', 'All companies')
        with Transaction().start(self.database, 1):
            self.assertEqual(User(1).company.id, second.id)
        page.set_viewport_size({'width': 1280, 'height': 800})
        if not users.is_visible():
            menu.click()
        page.get_by_role('button', name='Test Parties', exact=True).click()
        page.locator('.vs-row').first.dblclick()
        values = page.locator('[data-field="lang"] .vs-company-values')
        expect(values).to_have_text('(multiple values)')
        values.click()
        dialog = page.get_by_role('dialog', name='Company values')
        expect(dialog).to_contain_text('Second Company')
        expect(dialog).not_to_contain_text('First Company')
        expect(dialog.locator('.vs-one2many-panel .vs-x2many-table '
                '[data-widget="many2one"] [data-relation-input]')).to_be_enabled()
        dialog.get_by_role('button', name='Cancel').click()
        with Transaction().start(self.database, 1) as transaction:
            User.write([User(1)], {'companies': [('add', [first.id])]})
            Party = Pool().get('party.party')
            Lang = Pool().get('ir.lang')
            english, = Lang.search([('code', '=', 'en')])
            transaction.commit()
        page.reload()
        if not users.is_visible():
            menu.click()
        page.get_by_role('button', name='Party languages', exact=True).click()
        expect(page.locator('.vs-tab-active')).to_contain_text('Party languages')
        page.set_viewport_size({'width': 360, 'height': 720})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        page.get_by_role('button', name='Unlock', exact=True).click()
        expect(page.get_by_role('button', name='Lock', exact=True)).to_be_visible()
        values.click()
        rows = dialog.locator('tbody tr')
        expect(rows).to_have_count(2)
        expect(dialog).not_to_contain_text('Other Company')
        entry = rows.last.locator('[data-relation-input]')
        lookup = rows.last.get_by_role('button', name='Search a record')
        expect(lookup).to_be_visible()
        lookup.click()
        picker = page.locator('#relation-modal .vs-relation-search-dialog')
        picker.locator('[data-relation-search-row]').filter(
            has_text='English').first.dblclick()
        expect(picker).to_be_hidden()
        expect(entry).to_have_value('English')
        rows.last.locator('[data-relation-open]').click()
        related = page.locator('.vs-relation-record-dialog')
        expect(related).to_be_visible()
        related.get_by_role('button', name='OK', exact=True).click()
        expect(related).to_be_hidden()
        expect(entry).to_have_value('English')
        rows.last.locator('[data-relation-clear]').click()
        expect(lookup).to_be_visible()
        entry.fill('English')
        rows.last.get_by_role('option', name='English', exact=True).first.click()
        dialog.get_by_role('button', name='OK').click()
        expect(dialog).to_have_count(0)
        expect(page.locator('.vs-field-modified .vs-company-values')).to_be_visible()
        with Transaction().start(self.database, 1, context={'company': second.id}):
            self.assertNotEqual(Party(party_id).lang, english)
        page.reload()
        values.click()
        expect(entry).to_have_value('English')
        rows.last.locator('[data-relation-clear]').click()
        expect(entry).to_have_value('')
        dialog.get_by_role('button', name='Cancel').click()
        expect(dialog).to_have_count(0)
        page.set_viewport_size({'width': 1280, 'height': 800})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        with page.expect_response('**/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1, context={'company': second.id}):
            self.assertEqual(Party(party_id).lang.id, english.id)
            with Transaction().set_context(company=first.id):
                self.assertNotEqual(Party(party_id).lang, english)
        trigger.click()
        target.click()
        expect(trigger).to_have_attribute('title', 'Second Company')
        if not users.is_visible():
            menu.click()
        groups.click()
        page.locator('.vs-row', has_text='Saved on switch').dblclick()
        page.get_by_role('button', name='Translate', exact=True).first.click()
        dialog = page.get_by_role('dialog', name='Translate')
        entry = dialog.locator('.vs-translation').first
        expect(entry.locator('.vs-input')).to_be_disabled()
        entry.get_by_role('checkbox').check()
        entry.locator('.vs-input').fill('Translated group')
        dialog.get_by_role('button', name='OK').click()
        expect(dialog).to_have_count(0)
        page.get_by_role('button', name='Translate', exact=True).first.click()
        expect(entry.locator('.vs-input')).to_have_value('Translated group')
