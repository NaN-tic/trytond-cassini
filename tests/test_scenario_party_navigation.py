from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.pyson import PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestPartyNavigation(WebTestCase):
    modules = ['cassini', 'party']

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            Action = pool.get('ir.action.act_window')
            action = Action(pool.get('ir.model.data').get_id(
                    'party', 'act_party_form'))
            pool.get('ir.ui.menu').create([{
                        'name': 'Browse parties',
                        'action': str(action),
                        }])
            parties = pool.get('party.party').create([{
                        'name': f'Customer {i:03d}',
                        'addresses': [('create', [{
                                        'city': 'Girona',
                                        'postal_code': '17001',
                                        }])],
                        'contact_mechanisms': [('create', [{
                                        'type': 'email',
                                        'value': f'customer{i}@example.test',
                                        }])],
                        } for i in range(110)])
            cls.party_id = parties[1].id
            encode = PYSONEncoder().encode
            addresses, = Action.create([{
                        'name': 'Customer addresses',
                        'res_model': 'party.address',
                        'domain': encode([
                                ('party', '=', cls.party_id),
                                ('city', 'in', ['Girona']),
                                ['OR', ('postal_code', '=', '17001'),
                                    ('postal_code', '=', '17002')]]),
                        'context': encode({'default_party': parties[0].id}),
                        'act_window_views': [('create', [{
                                        'sequence': index,
                                        'view': pool.get('ir.model.data').get_id(
                                            'party', view),
                                        } for index, view in enumerate(
                                        ['address_view_tree',
                                            'address_view_form'], 1)])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Customer addresses',
                        'action': str(addresses),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        menu = page.get_by_role('button', name='Browse parties', exact=True)
        expect(menu).to_be_visible()
        menu.click()
        expect(page.locator('.vs-screen')).to_have_attribute(
            'data-view', 'tree')
        expect(page.locator('.vs-tree-loader')).to_have_count(1)
        expect(page.get_by_text('Customer 109', exact=True)).to_have_count(0)
        # Open the boundary row without scrolling the tree loader into view.
        rows = page.locator('.vs-active-panel .vs-row')
        loaded = rows.count()
        self.assertLess(loaded, 110)
        page.locator('.vs-tree-loader').evaluate("""loader => {
            const observer = loader._cassiniObserver;
            const disconnect = observer.disconnect.bind(observer);
            window.loaderDisconnected = false;
            observer.disconnect = () => {
                disconnect();
                window.loaderDisconnected = true;
            };
        }""")
        rows.last.dispatch_event('dblclick')
        name = page.locator('.vs-screen [data-field="name"] input').first
        expect(name).to_have_value(f'Customer {loaded - 1:03d}')
        self.assertTrue(page.evaluate('window.loaderDisconnected'))
        page.get_by_role('button', name='Next record', exact=True).click()
        expect(name).to_have_value(f'Customer {loaded:03d}')
        page.reload()
        expect(name).to_have_value(f'Customer {loaded:03d}')
        page.get_by_role('button', name='Previous record', exact=True).click()
        expect(name).to_have_value(f'Customer {loaded - 1:03d}')
        page.get_by_role('button', name='Next record', exact=True).click()
        expect(name).to_have_value(f'Customer {loaded:03d}')
        page.get_by_label('Switch view').click()
        expect(page.locator('.vs-active-panel .vs-row-selected')).to_contain_text(
            f'Customer {loaded:03d}')
        expect(page.locator('.vs-tree-loader')).to_have_count(1)
        with page.expect_response(
                lambda response: '/tree/records' in response.url):
            page.locator('.vs-main').evaluate(
                'element => { element.scrollTop = element.scrollHeight; }')
        expect(page.get_by_text('Customer 109', exact=True)).to_have_count(1)
        page.get_by_text('Customer 001', exact=True).dblclick()
        screen = page.locator('.vs-screen')
        expect(screen).to_have_attribute('data-view', 'form')
        name = screen.locator('[data-field="name"] input').first
        expect(name).to_have_value('Customer 001')
        contacts = screen.locator('[data-field="contact_mechanisms"]')
        expect(contacts.locator(
            'input[value="customer1@example.test"]').first).to_be_visible()
        desktop = page.viewport_size
        form = screen.locator(':scope > .vs-form')
        for width in (320, 390, 820):
            page.set_viewport_size({'width': width, 'height': 760})
            expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
            expect(contacts).to_be_visible()
            self.assertTrue(form.evaluate('''form => [
                form, ...form.querySelectorAll(
                    '.vs-group, .vs-page, .vs-field:not(.vs-field-compact)')
            ].every(el => el.scrollWidth <= el.clientWidth + 1)'''))
            self.assertGreater(name.bounding_box()['width'], 155)
            self.assertGreater(contacts.bounding_box()['width'], width * .8)
        page.set_viewport_size({'width': 390, 'height': 480})
        main = page.locator('.vs-main')
        bars = [page.locator(selector) for selector in (
            '.vs-header', '#workspace-tabs', '#active-panel .vs-toolbar')]
        main.evaluate('node => { node.scrollTop = 0; }')
        for bar in bars:
            expect(bar).to_be_visible()
        main.evaluate('node => { node.scrollTop = 180; }')
        for bar in bars:
            expect(bar).to_be_hidden()
        main.evaluate('node => { node.scrollTop = 0; }')
        for bar in bars:
            expect(bar).to_be_visible()
        expect(bars[0]).to_be_in_viewport(ratio=.99)
        tabs = screen.locator('.vs-notebook').first.get_by_role('tab')
        tabs.nth(1).click()
        expect(screen.locator('[data-field="identifiers"]').first
            ).to_be_visible()
        page.set_viewport_size(desktop)
        page.reload()
        expect(name).to_have_value('Customer 001')
        expect(tabs.nth(1)).to_have_attribute('aria-selected', 'true')
        tabs.first.click()
        expect(contacts.locator(
            'input[value="customer1@example.test"]').first).to_be_visible()
        city = screen.locator(
            '[data-field="addresses"] [data-field="city"] input')
        expect(city).to_have_value('Girona')
        page.get_by_role(
            'button', name='Customer addresses', exact=True).click()
        expect(screen).to_have_attribute('data-view', 'tree')
        # The last form is visible even before the activation responds.
        titles = page.locator('#workspace-tabs .vs-tab-title')
        party_url = titles.first.get_attribute('hx-post')
        pending = []
        page.route('**' + party_url, pending.append, times=1)
        with page.expect_request('**' + party_url):
            titles.first.click()
        preview = page.locator('.vs-active-panel[inert]')
        expect(preview).to_be_visible()
        expect(preview.locator(
            '[data-field="city"] input')).to_have_value('Girona')
        with page.expect_response('**' + party_url):
            pending[0].continue_()
        expect(preview).to_have_count(0)
        expect(city).to_have_value('Girona')
        titles.last.click()
        expect(screen).to_have_attribute('data-view', 'tree')
        with page.expect_response('**/select'):
            rows.first.get_by_role('checkbox', name='Select record').check()
        page.locator('.vs-window-title').click()
        page.get_by_role('menuitem', name='Delete', exact=True).click()
        page.get_by_role('alertdialog').get_by_role(
            'button', name='Continue', exact=True).click()
        expect(rows).to_have_count(0)

        page.route('**' + party_url, pending.append, times=1)
        with page.expect_request('**' + party_url):
            titles.first.click()
        expect(preview).to_have_count(0)
        with page.expect_response('**' + party_url):
            pending[1].continue_()
        expect(name).to_have_value('Customer 001')
        expect(city).to_have_value('')
        expect(contacts.locator(
            'input[value="customer1@example.test"]').first).to_be_visible()
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(page.locator('.vs-tab')).to_have_count(1)
        page.get_by_role('button', name='New', exact=True).click()
        party = screen.locator('[data-field="party"]')
        expect(party.locator('[data-relation-input]')).to_have_value(
            'Customer 001')
        open_icon = party.locator('[data-relation-open] .vs-icon')
        expect(open_icon).to_be_visible()
        entry = party.locator('[data-relation-input]').bounding_box()
        icon = open_icon.bounding_box()
        self.assertLessEqual(icon['x'] + icon['width'], entry['x'])
        self.assertGreater(icon['width'], 16)
        expect(party.locator('input[type="hidden"]')).to_have_value(
            str(self.party_id))
        expect(screen.locator('[data-field="city"] input')).to_have_value(
            'Girona')
        expect(screen.locator(
                '[data-field="postal_code"] input')).to_have_value('')
        page.reload()
        expect(party.locator('[data-relation-input]')).to_have_value(
            'Customer 001')
