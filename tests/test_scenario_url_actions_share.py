from datetime import date
from urllib.parse import urlsplit

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.pyson import PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.engine import decode_shared_tab
from trytond.modules.cassini.state import decode_value
from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestURLActionsShare(WebTestCase):
    modules = ['cassini', 'babi']
    timeout = 15000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionKeyword = pool.get('ir.action.keyword')
            ActionURL = pool.get('ir.action.url')
            ActionWindow = pool.get('ir.action.act_window')
            Group = pool.get('res.group')
            Menu = pool.get('ir.ui.menu')
            ModelData = pool.get('ir.model.data')
            User = pool.get('res.user')

            window, other_window = ActionWindow.create([{
                        'name': 'Cassini URL Actions',
                        'res_model': 'res.group',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }, {
                        'name': 'Cassini Other Window',
                        'res_model': 'cassini.test.widget',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            pool.get('cassini.test.widget').create([
                    {'char_value': 'Earlier', 'date_value': date(2099, 12, 31)},
                    {'char_value': 'Later', 'date_value': date(2100, 1, 1)},
                    ])
            pool.get('ir.action.act_window.domain').create([{
                        'act_window': other_window.id,
                        'name': 'All dates',
                        'domain': '[]',
                        }, {
                        'act_window': other_window.id,
                        'name': 'Before 2100',
                        'domain': PYSONEncoder().encode([
                                ('date_value', '<', date(2100, 1, 1))]),
                        }])
            menu_url, keyword_url = ActionURL.create([
                    {
                        'name': 'Cassini External Menu',
                        'url': '/cassini-icons/tryton-link.svg#menu-url',
                        }, {
                        'name': 'Cassini URL Keyword',
                        'url': '/cassini-icons/tryton-link.svg#keyword-url',
                        },
                    ])
            ActionKeyword.create([{
                        'keyword': 'form_relate',
                        'model': 'res.group,-1',
                        'action': keyword_url.id,
                        }])
            babi_action = pool.get('ir.action.wizard')(
                ModelData.get_id('babi', 'act_babi_open_voyager'))
            Menu.create([
                    {
                        'name': 'Cassini External Menu',
                        'action': str(menu_url),
                    }, {
                        'name': 'Cassini URL Actions',
                        'action': str(window),
                        }, {
                        'name': 'Cassini Other Window',
                        'action': str(other_window),
                    }, {
                        'name': 'Cassini BABI URL',
                        'action': str(babi_action),
                        },
                    ])
            Group.create([
                    {'name': 'CassiniShareTarget'},
                    {'name': 'CassiniShareOther'},
                    ])
            recipient, = User.create([{
                        'name': 'Cassini Share Recipient',
                        'login': 'cassini-share-recipient',
                        'password': cls.password,
                        'groups': [],
                        }])
            cls.recipient = recipient.login
            # The recipient has no direct access to ir.ui.view_search.
            pool.get('ir.ui.view_search').create([{
                        'name': name, 'user': user, 'model': 'res.group',
                        'domain': '[["name", "=", "CassiniShareOther"]]',
                        } for name, user in [
                            ('Private search', 1), ('Recipient search', recipient.id),
                            ('Shared search', None)]])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        console_errors = []
        page.on(
            'console',
            lambda message: console_errors.append(message.text)
            if message.type in {'error', 'warning'} else None)
        page.add_init_script('''
            Object.defineProperty(navigator, "share", {
                configurable: true,
                value: async data => { window.cassiniSharedTab = data; },
            });
        ''')
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()

        external_menu = page.get_by_role(
            'link', name='Cassini External Menu', exact=True)
        expect(external_menu).to_have_attribute('target', '_blank')
        with page.expect_popup() as menu_popup_info:
            external_menu.click()
        menu_popup = menu_popup_info.value
        menu_popup.wait_for_load_state()
        self.assertTrue(menu_popup.url.endswith(
                '/cassini-icons/tryton-link.svg#menu-url'))
        menu_popup.close()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(0)

        with page.expect_popup() as babi_popup_info:
            page.get_by_role(
                'button', name='Cassini BABI URL', exact=True).click()
        babi_popup = babi_popup_info.value
        babi_popup.wait_for_load_state()
        self.assertIn(
            f'/{self.database}/babi/voyager', babi_popup.url)
        babi_popup.close()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(0)

        link_requests = []
        page.on('request', lambda request: link_requests.append(request.url)
            if request.url.endswith('/share') else None)
        page.get_by_role(
            'button', name='Cassini Other Window', exact=True).click()
        rows = page.locator('.vs-table tbody .vs-row')
        expect(rows).to_have_count(2)
        # Switching domains applies the live input, even before draft debounce.
        query = page.locator('.vs-active-panel .vs-search-input')
        query.fill('Later')
        page.get_by_role('tab', name='Before 2100').click()
        expect(rows).to_have_count(0)
        page.get_by_role('tab', name='All dates').click()
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text('Later')
        query.fill('')
        with page.expect_response('**/domain/1') as switched:
            page.get_by_role('tab', name='Before 2100').click()
        self.assertEqual(switched.value.status, 200)
        expect(rows).to_have_count(1)
        viewport = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 740})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        page.locator('#workspace-tabs .vs-tab-active .vs-tab-actions').click()
        window_menu = page.locator('details.vs-window-menu')
        share = window_menu.get_by_role('menuitem', name='Share tab')
        expect(share).to_be_visible()
        expect(share.locator('svg.vs-icon')).to_be_visible()
        self.assertEqual(link_requests, [])
        with page.expect_response('**/tab/*/share') as generated:
            share.click()
        self.assertEqual(generated.value.status, 200)
        self.assertEqual(len(link_requests), 1)
        page.wait_for_function('window.cassiniSharedTab !== undefined')
        dated_url = page.evaluate('window.cassiniSharedTab.url')
        payload = urlsplit(dated_url).path.rsplit('/', 1)[-1]
        shared_tab = decode_shared_tab(payload)
        self.assertEqual(shared_tab['active_domain'], 1)
        domains = decode_value(shared_tab['domain_tabs'])
        self.assertEqual(domains[1]['domain'][0][2], date(2100, 1, 1))
        page.set_viewport_size(viewport)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')

        page.get_by_role(
            'button', name='Cassini URL Actions', exact=True).click()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)

        search = page.locator('.vs-active-panel .vs-search-input')
        search.fill('Name: =CassiniShareTarget')
        with page.expect_response(lambda response: (
                response.request.method == 'POST'
                and response.url.endswith('/search'))):
            search.press('Enter')
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text('CassiniShareTarget')

        window_menu.locator('summary').click()
        window_items = window_menu.locator('[role="menuitem"]')
        expect(window_items.first).to_have_text('Share tab')
        expect(window_items.last).to_have_text('Close tab')
        expect(share).to_have_attribute('data-shortcut', 'Alt+S')
        window_menu.locator('summary').click()
        expect(share).to_be_hidden()
        page.keyboard.press('Alt+s')
        page.wait_for_function('url => window.cassiniSharedTab.url !== url',
            arg=dated_url)
        shared = page.evaluate('window.cassiniSharedTab')
        self.assertEqual(shared['title'], 'Cassini URL Actions')
        self.assertIn(f'/{self.database}/cassini/share/', shared['url'])
        self.assertNotEqual(shared['url'], page.url)

        anonymous_context = page.context.browser.new_context()
        anonymous_page = anonymous_context.new_page()
        anonymous_page.goto(shared['url'], wait_until='domcontentloaded')
        self.assertIn('/cassini/login/share/', anonymous_page.url)
        expect(anonymous_page.locator('input[name="next"]')).to_have_value(
            urlsplit(shared['url']).path)
        anonymous_page.locator('#username').fill(self.user)
        anonymous_page.get_by_role('button', name='Sign in').click()
        anonymous_page.locator('#password').fill(self.password)
        anonymous_page.get_by_role('button', name='Sign in').click()
        anonymous_page.wait_for_url(shared['url'])
        expect(anonymous_page.locator(
                '#workspace-tabs .vs-tab')).to_have_count(1)
        expect(anonymous_page.locator(
                '.vs-table tbody .vs-row')).to_have_count(1)
        anonymous_context.close()

        recipient_context = page.context.browser.new_context()
        recipient_page = recipient_context.new_page()
        recipient_page.goto(
            f'{self.base_url}/{self.database}/cassini/',
            wait_until='domcontentloaded')
        recipient_page.locator('#username').fill(self.recipient)
        recipient_page.get_by_role('button', name='Sign in').click()
        recipient_page.locator('#password').fill(self.password)
        recipient_page.get_by_role('button', name='Sign in').click()
        recipient_page.wait_for_url(f'{self.base_url}/{self.database}/cassini/app')
        expect(recipient_page.locator('#cassini')).to_be_visible()
        recipient_page.goto(dated_url, wait_until='domcontentloaded')
        expect(recipient_page.get_by_role(
            'tab', name='Before 2100')).to_have_attribute('aria-selected', 'true')
        expect(recipient_page.locator('.vs-table tbody .vs-row')).to_have_count(1)
        expect(recipient_page.locator(
                '#workspace-tabs .vs-tab')).to_have_count(1)
        recipient_page.goto(shared['url'], wait_until='domcontentloaded')
        expect(recipient_page.locator(
                '#workspace-tabs .vs-tab')).to_have_count(1)
        recipient_rows = recipient_page.locator(
            '.vs-table tbody .vs-row')
        expect(recipient_rows).to_have_count(1)
        expect(recipient_rows).to_contain_text('CassiniShareTarget')
        expect(recipient_page.get_by_text(
                'CassiniShareOther', exact=True)).to_have_count(0)
        bookmarks = recipient_page.locator('.vs-bookmark-popup')
        bookmarks.locator('summary').click()
        expect(bookmarks).to_contain_text('Recipient search')
        expect(bookmarks).to_contain_text('Shared search')
        expect(bookmarks).not_to_contain_text('Private search')
        recipient_context.close()

        page.evaluate('''() => {
            Object.defineProperty(navigator, "share", {
                value: async () => { throw new DOMException("", "NotAllowedError"); }
            });
            Object.defineProperty(navigator, "clipboard", {
                value: {writeText: async url => { window.copiedURL = url; }}
            });
        }''')
        window_menu.locator('summary').click()
        share.click()
        page.wait_for_function('url => window.copiedURL === url', arg=shared['url'])

        relate = page.locator(
            'details.vs-action-popup[data-action-category="relate"]')
        keyword_item = relate.locator('[role="menuitem"]', has_text='Cassini URL Keyword')
        expect(keyword_item).to_be_disabled()
        self.assertIsNone(keyword_item.get_attribute('href'))
        rows.first.locator('input[name="selected"]').check()
        expect(keyword_item).to_be_enabled()
        relate.locator('summary').click()
        items = relate.locator('[role="menuitem"]')
        keyword = relate.get_by_role(
            'menuitem', name='Cassini URL Keyword', exact=True)
        expect(keyword).to_have_attribute('target', '_blank')
        expect(items.first).to_have_text('Cassini URL Keyword')
        with page.expect_popup() as keyword_popup_info:
            keyword.click()
        keyword_popup = keyword_popup_info.value
        keyword_popup.wait_for_load_state()
        self.assertTrue(keyword_popup.url.endswith(
                '/cassini-icons/tryton-link.svg#keyword-url'))
        keyword_popup.close()
        expect(page.locator('.vs-url-tab')).to_have_count(0)
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
        self.assertFalse(any(
                'Empty string passed to getElementById()' in message
                for message in console_errors))
