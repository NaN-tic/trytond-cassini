import hashlib
from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestShellDemo(WebTestCase):
    modules = ['cassini']
    timeout = 15000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowDomain = pool.get('ir.action.act_window.domain')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Group = pool.get('res.group')
            Menu = pool.get('ir.ui.menu')
            cls.settings_icon = pool.get('ir.model.data').get_id(
                'ir', 'settings_icon')
            Notification = pool.get('res.notification')
            View = pool.get('ir.ui.view')

            view, = View.create([{
                        'model': 'res.group',
                        'type': 'tree',
                        'data': (
                            '<tree>'
                            '<field name="name"/>'
                            '<field name="active" optional="1"/>'
                            '</tree>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Shell Groups',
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
            ActionWindowDomain.create([
                    {
                        'name': 'All groups',
                        'domain': '[]',
                        'count': True,
                        'act_window': action.id,
                        },
                    {
                        'name': 'Only active',
                        'domain': '[["active", "=", true]]',
                        'count': True,
                        'act_window': action.id,
                        },
                    {
                        'name': 'Without counter',
                        'domain': '[]',
                        'count': False,
                        'act_window': action.id,
                        },
                    ])
            section, = Menu.create([{
                        'name': 'Shell Tests',
                        'icon': 'tryton-settings',
                        }])
            Menu.create([{
                        'name': 'Shell Groups',
                        'icon': 'tryton-open',
                        'action': str(action),
                        'parent': section.id,
                        }])
            dynamic_selection_view, = View.create([{
                        'model': 'res.notification',
                        'type': 'tree',
                        'data': (
                            '<tree>'
                            '<field name="icon"/>'
                            '<field name="label"/>'
                            '</tree>'),
                        }])
            dynamic_selection_action, = ActionWindow.create([{
                        'name': 'Dynamic Selections',
                        'res_model': 'res.notification',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': dynamic_selection_view.id,
                        'act_window': dynamic_selection_action.id,
                        }])
            Menu.create([{
                        'name': 'Dynamic Selections',
                        'action': str(dynamic_selection_action),
                        'parent': section.id,
                        }])
            groups = Group.create([
                    {'name': 'Shell Group Alpha'},
                    {'name': 'Shell Group Beta'},
                    {'name': 'Shell Group Archived', 'active': False},
                    {'name': 'Other Archived', 'active': False},
                    ])
            cls.alpha_id = groups[0].id
            cls.group_count = Group.search_count([])
            cls.active_group_count = Group.search_count([
                    ('active', '=', True)])
            Group.fields_view_get(
                view_id=view.id, view_type='tree')
            Group.view_toolbar_get()
            Notification.fields_view_get(
                view_id=dynamic_selection_view.id, view_type='tree')
            Notification.view_toolbar_get()
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)

        root = f'/{self.database}/cassini/'
        manifest = page.locator('link[rel="manifest"]').get_attribute('href')
        response = page.request.get(self.base_url + manifest)
        self.assertEqual(response.status, 200)
        self.assertIn('application/manifest+json', response.headers['content-type'])
        data = response.json()
        for key in ('name', 'short_name'):
            self.assertEqual(data[key], f'Cassini {self.database}')
        for key in ('id', 'start_url', 'scope'):
            self.assertEqual(data[key], root)
        self.assertEqual(data['display'], 'standalone')
        script = page.locator('script[src*="/cassini-static/app.js"]')
        url = self.base_url + script.get_attribute('src')
        bundle = page.request.get(url)
        self.assertEqual(bundle.status, 200)
        for asset in (bundle, page.request.get(self.base_url + page.locator(
                'link[href*="/cassini-static/app.css"]').get_attribute('href'))):
            digest = hashlib.sha256(asset.body()).hexdigest()[:16]
            self.assertTrue(asset.url.endswith('?v=' + digest))
            self.assertIn('immutable', asset.headers['cache-control'])
        cached = page.request.get(url, headers={
                'If-None-Match': bundle.headers['etag'],
                })
        self.assertEqual(cached.status, 304)

        expect(page.locator('#main-menu')).to_have_count(0)
        expect(page.locator('#help-sidebar')).to_have_count(0)
        panel_controls = page.get_by_role(
            'navigation', name='Side panel')
        menu_panel = panel_controls.get_by_role(
            'button', name='Menu', exact=True)
        expect(menu_panel).to_have_attribute('aria-pressed', 'false')
        global_search = page.get_by_label('Global search')
        welcome_search = page.locator('[data-welcome-search]')
        global_search_handle = global_search.element_handle()
        with page.expect_response(
                lambda response: response.url.endswith(
                    '/global-search/results')):
            welcome_search.press_sequentially('Shell', delay=8)
        self.assertTrue(global_search_handle.evaluate(
            'element => element.isConnected'))
        expect(global_search).to_have_value('Shell')
        expect(global_search).to_be_focused()
        global_search.fill('')

        icon_path = f'/{self.database}/cassini/menu/icon/{self.settings_icon}'
        with page.expect_response(
                lambda response: response.url.split('?')[0] == self.base_url + icon_path
                ) as resource:
            menu_panel.click()
        self.assertEqual(resource.value.status, 200)
        self.assertIn('image/svg+xml', resource.value.headers['content-type'])
        self.assertIn('private', resource.value.headers['cache-control'])
        self.assertNotIn('no-store', resource.value.headers['cache-control'])
        expect(page.locator('#main-menu')).to_be_visible()
        menu_sidebar = page.locator('#main-menu')
        menu_width = menu_sidebar.bounding_box()['width']
        with page.expect_response(
                lambda response: response.url.endswith('/shell/width')):
            menu_sidebar.evaluate(
                'element => element.style.width = "24rem"')
        resized_menu_width = menu_sidebar.bounding_box()['width']
        self.assertGreater(
            resized_menu_width, menu_width)
        expect(menu_panel).to_have_attribute('aria-pressed', 'true')
        page.reload(wait_until='domcontentloaded')
        expect(menu_sidebar).to_be_visible()
        self.assertLessEqual(
            abs(menu_sidebar.bounding_box()['width'] - resized_menu_width), 1)
        menu_panel.click()
        expect(page.locator('#main-menu')).to_have_count(0)
        expect(menu_panel).to_have_attribute('aria-pressed', 'false')
        with Transaction().start(self.database, 1) as transaction:
            Menu = Pool().get('ir.ui.menu')
            Menu.create([{'name': 'Added while hidden'}])
            transaction.commit()
        menu_panel.click()
        expect(menu_sidebar).to_be_visible()
        expect(menu_sidebar.get_by_text(
            'Added while hidden', exact=True)).to_be_visible()
        page.route('**/shell/none', lambda route: route.fulfill(
                status=503), times=1)
        menu_panel.click()
        expect(page.locator('.vs-reconnecting')).to_be_visible()
        expect(page.locator('#main-menu')).to_have_count(0)
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('#main-menu')).to_have_count(0)
        expect(page.locator('#help-sidebar')).to_have_count(0)
        expect(menu_panel).to_have_attribute('aria-pressed', 'false')

        page.get_by_role('button', name='User menu').click()
        page.get_by_role(
            'menuitem', name='Switch light/dark mode').click()
        expect(page.locator('html')).to_have_attribute(
            'data-theme', 'dark')
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('html')).to_have_attribute(
            'data-theme', 'dark')

        page.locator('[data-panel-option="menu"]').click()
        expect(page.get_by_role(
                'button', name='Shell Groups', exact=True)).to_have_count(0)
        branch = page.get_by_role('button', name='Shell Tests', exact=True)
        child = page.get_by_role('button', name='Shell Groups', exact=True)
        with page.expect_response(
                lambda r: r.url.endswith('/toggle')) as first:
            branch.click()
        self.assertNotIn('id="menu-tree"', first.value.text())
        expect(child).to_be_visible()
        original_child = child.element_handle()
        for expanded in ('false', 'true'):
            with page.expect_response(
                    lambda r: r.url.endswith('/toggle')) as notification:
                branch.click()
            self.assertEqual(notification.value.status, 204)
            expect(branch).to_have_attribute('aria-expanded', expanded)
            self.assertEqual(original_child.is_visible(), expanded == 'true')
        # Tryton returns the most recently added favorite first.
        for name in ('Dynamic Selections', 'Shell Groups'):
            page.get_by_role(
                'button', name=f'Add {name} to favorites').click()
            expect(page.get_by_role(
                'button', name=f'Remove {name} from favorites')).to_be_visible()
        global_favorites = page.locator(
            '.vs-global-favorites-toggle[aria-label="Favorites"]')
        global_favorites.click()
        ordered = ['Shell Tests / Dynamic Selections', 'Shell Tests / Shell Groups']
        expect(page.locator(
            '.vs-global-favorites-popup [role="menuitem"]')).to_have_text(ordered)
        global_favorites.click()
        expect(page.locator(
            '.vs-welcome-favorite',
            has_text='Shell Groups')).to_be_visible()
        welcome_favorites = page.locator('.vs-welcome-favorites')
        expect(welcome_favorites.locator(
            '.vs-welcome-favorite')).to_have_text(ordered)
        # On mobile, closing a window should immediately reveal the previous
        # one, then the welcome screen we opened the first favorite from.
        desktop = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 844})
        menu_panel.click()
        expect(welcome_favorites).to_be_visible()
        welcome_favorites.get_by_text('Shell Groups').click()
        strip = page.locator('#workspace-tabs')
        active = strip.locator('.vs-tab-active')
        expect(active).to_contain_text('Shell Groups')
        first_id = active.get_attribute('data-tab-id')
        global_favorites.click()
        page.get_by_role('menuitem', name='Shell Tests / Dynamic Selections').click()
        expect(active).to_contain_text('Dynamic Selections')
        active.locator('.vs-tab-close').click()
        expect(strip.locator('.vs-tab')).to_have_count(1)
        expect(active).to_have_attribute('data-tab-id', first_id)
        expect(page.locator('.vs-active-panel > .vs-screen')).to_have_attribute(
            'data-tab', first_id)
        page.reload()
        expect(strip.locator('.vs-tab')).to_have_count(1)
        # Keep the first closing response in flight while closing the next tab.
        global_favorites.click()
        page.get_by_role('menuitem', name='Shell Tests / Dynamic Selections').click()
        expect(active).to_contain_text('Dynamic Selections')

        def close_next(route):
            response = route.fetch()
            strip.locator('.vs-tab-close').first.click()
            route.fulfill(response=response)

        page.route('**/tab/*/close', close_next, times=1)
        active.locator('.vs-tab-close').click()
        expect(strip.locator('.vs-tab')).to_have_count(0)
        expect(welcome_favorites).to_be_visible()
        page.reload()
        expect(welcome_favorites).to_be_visible()
        expect(menu_panel).to_have_attribute('aria-pressed', 'false')
        page.set_viewport_size(desktop)
        menu_panel.click()
        expect(child).to_be_visible()

        page.reload(wait_until='domcontentloaded')
        expect(child).to_be_visible()
        with page.expect_response(
                lambda response: '/open/menu/' in response.url) as opened:
            child.click()
        self.assertTrue(opened.value.ok)
        tabs = page.locator('#workspace-tabs .vs-tab')
        expect(tabs).to_have_count(1)
        domain_tabs = page.get_by_role(
            'navigation', name='Domains')
        all_groups = domain_tabs.get_by_role(
            'tab', name='All groups', exact=True)
        only_active = domain_tabs.get_by_role(
            'tab', name='Only active', exact=True)
        without_counter = domain_tabs.get_by_role(
            'tab', name='Without counter', exact=True)
        expect(all_groups).to_have_attribute('aria-selected', 'true')
        expect(only_active).to_have_attribute('aria-selected', 'false')
        expect(without_counter).to_have_attribute(
            'aria-selected', 'false')
        expect(domain_tabs.get_by_role('tab')).to_have_count(3)
        domain_counts = domain_tabs.locator('.vs-domain-count')
        expect(domain_counts).to_have_count(2)
        expect(domain_counts.nth(0)).to_have_text(str(self.group_count))
        expect(domain_counts.nth(1)).to_have_text(
            str(self.active_group_count))
        search = page.locator('.vs-active-panel .vs-search-input')
        archived = page.get_by_text('Shell Group Archived', exact=True)
        expect(archived).to_have_count(0)
        search.fill('Shell Group')
        page.get_by_role('button', name='Show inactive records').click()
        active_button = page.get_by_role('button', name='Show active records')
        expect(active_button).to_have_attribute('aria-pressed', 'true')
        expect(archived).to_be_visible()
        expect(page.locator('.vs-row')).to_have_count(1)
        expect(domain_counts.nth(0)).to_have_text('1')
        expect(domain_counts.nth(1)).to_have_text('0')
        page.reload(wait_until='domcontentloaded')
        expect(archived).to_be_visible()
        expect(search).to_have_value('Shell Group')
        search.fill('')
        active_button.click()
        expect(archived).to_have_count(0)
        expect(domain_counts.nth(0)).to_have_text(str(self.group_count))
        only_active.click()
        expect(only_active).to_have_attribute('aria-selected', 'true')
        page.locator('#main-menu').get_by_role(
            'button', name='Dynamic Selections', exact=True).click()
        expect(tabs).to_have_count(2)
        active_title = page.locator('#workspace-tabs .vs-tab-active .vs-tab-title')
        expect(active_title).to_have_text('Dynamic Selections', use_inner_text=True)
        expect(active_title).to_have_attribute(
            'title', 'Shell Tests / Dynamic Selections')
        page.locator('#main-menu').get_by_role(
            'button', name='Shell Groups', exact=True).click()
        expect(tabs).to_have_count(2)
        expect(active_title).to_have_text('Shell Groups', use_inner_text=True)
        expect(page.get_by_role(
            'tab', name='Only active', exact=True)).to_have_attribute(
                'aria-selected', 'true')
        toolbar = page.locator('.vs-toolbar')
        search = toolbar.get_by_placeholder('Search', exact=True)
        old_screen = page.locator('.vs-screen').element_handle()
        executed_searches = []
        page.on('request', lambda request: (
                executed_searches.append(request.url)
                if request.method == 'POST'
                and request.url.endswith('/search')
                else None))
        with page.expect_response(lambda response: (
                response.request.method == 'POST'
                and response.url.endswith('/search/draft'))):
            search.fill('N')
        self.assertTrue(old_screen.evaluate(
            'element => element.isConnected'))
        self.assertEqual(executed_searches, [])
        completion = toolbar.locator('.vs-search-completion')
        expect(completion).to_be_visible()
        name_completion = completion.get_by_role(
            'option', name='Name:', exact=True)
        expect(name_completion).to_be_visible()
        expect(search).to_be_focused()
        name_completion.click()
        expect(search).to_have_value('Name: ')
        expect(search).to_be_focused()
        expect(completion).not_to_be_visible()
        search.press_sequentially('Shell Group Alpha', delay=5)
        expect(page.get_by_text(
                'Shell Group Alpha', exact=True)).to_be_visible()
        expect(page.get_by_text(
                'Shell Group Beta', exact=True)).to_be_visible()
        self.assertEqual(executed_searches, [])
        with page.expect_response(lambda response: (
                response.request.method == 'POST'
                and response.url.endswith('/search'))):
            search.press('Enter')
        expect(page.get_by_text(
                'Shell Group Alpha', exact=True)).to_be_visible()
        expect(page.get_by_text(
                'Shell Group Beta', exact=True)).not_to_be_visible()
        expect(domain_counts.nth(0)).to_have_text('1')
        expect(domain_counts.nth(1)).to_have_text('1')

        search.fill('')
        toolbar.get_by_role(
            'button', name='Search', exact=True).click()
        expect(page.get_by_text(
                'Shell Group Alpha', exact=True)).to_be_visible()
        expect(page.get_by_text(
                'Shell Group Beta', exact=True)).to_be_visible()
        expect(domain_counts.nth(0)).to_have_text(str(self.group_count))
        expect(domain_counts.nth(1)).to_have_text(
            str(self.active_group_count))
        filters = page.locator('details.vs-filter-popup')
        filter_button = filters.locator(
            'summary[aria-label="Filters"]')
        filter_button.click()
        id_range = filters.locator(
            'input[name^="filter__id__"]')
        expect(id_range).to_have_count(2)
        id_range.nth(0).fill(str(self.alpha_id))
        id_range.nth(1).fill(str(self.alpha_id))
        filters.get_by_role('button', name='Find').click()
        expect(page.get_by_text(
                'Shell Group Alpha', exact=True)).to_be_visible()
        expect(page.get_by_text(
                'Shell Group Beta', exact=True)).not_to_be_visible()

        search = toolbar.get_by_placeholder('Search', exact=True)
        search.fill('')
        search.press('Enter')
        expect(page.get_by_text(
                'Shell Group Beta', exact=True)).to_be_visible()
        filters = page.locator('details.vs-filter-popup')
        filters.locator('summary[aria-label="Filters"]').click()
        filters.get_by_label('Name', exact=True).fill(
            'Shell Group Beta')
        filters.get_by_role('button', name='Find').click()
        expect(page.get_by_text(
                'Shell Group Beta', exact=True)).to_be_visible()
        expect(page.get_by_text(
                'Shell Group Alpha', exact=True)).not_to_be_visible()
        page.get_by_role(
            'button', name='Bookmark this filter').click()
        bookmark_dialog = page.locator('#modal')
        bookmark_dialog.get_by_label(
            'Bookmark Name').fill('Only beta')
        bookmark_dialog.get_by_role(
            'button', name='Save', exact=True).click()
        star = page.get_by_role('button', name='Remove this bookmark')
        expect(star).to_be_visible()
        bookmarks_button = toolbar.locator('.vs-bookmark-popup > summary')
        for control in (toolbar.locator('.vs-search-form button[type="submit"]'),
                star, bookmarks_button):
            control.hover()
            expect(control).to_have_css('border-left-width', '1px')
            self.assertTrue(control.evaluate('''button => {
                const style = getComputedStyle(button);
                const rect = button.getBoundingClientRect();
                return style.borderLeftColor === style.borderRightColor &&
                    [rect.left + .5, rect.right - .5].every(x =>
                        button.contains(document.elementFromPoint(
                            x, rect.top + rect.height / 2)));
            }'''))
        hover_color = bookmarks_button.evaluate(
            'el => getComputedStyle(el).borderLeftColor')
        bookmarks_button.press('Shift+Tab')
        expect(star).to_be_focused()
        expect(star).to_have_css('border-left-color', hover_color)

        search = toolbar.get_by_placeholder('Search', exact=True)
        with page.expect_response(
                lambda response: response.url.endswith('/search/draft')):
            search.fill('N')
        expect(page.get_by_role(
            'button', name='Remove this bookmark')).to_have_count(0)
        expect(page.get_by_role(
            'button', name='Bookmark this filter')).to_be_disabled()
        search.fill('')
        search.press('Enter')
        expect(page.get_by_text(
                'Shell Group Alpha', exact=True)).to_be_visible()
        expect(page.get_by_text(
                'Shell Group Beta', exact=True)).to_be_visible()
        bookmarks = page.locator('details.vs-bookmark-popup')
        bookmarks.locator(
            'summary[aria-label="Bookmarks"]').click()
        bookmarks.get_by_role(
            'menuitem', name='Only beta', exact=True).click()
        expect(page.get_by_text(
                'Shell Group Beta', exact=True)).to_be_visible()
        expect(page.get_by_text(
                'Shell Group Alpha', exact=True)).not_to_be_visible()
        page.get_by_role(
            'button', name='Remove this bookmark').click()
        expect(page.get_by_label('Bookmarks')).to_be_disabled()
        expect(page.get_by_label('Bookmarks')).to_have_attribute('title', 'No bookmarks')
        expect(page.get_by_role(
                'menuitem', name='Only beta', exact=True)).to_have_count(0)

        # The active domain fixes this field, even when it is optional.
        expect(only_active).to_have_attribute('aria-selected', 'true')
        page.locator('[aria-label="Columns"]').click()
        expect(page.locator('.vs-column-popup .vs-popup-menu')).to_be_visible()
        active = page.locator(
            '.vs-column-option', has_text='Active').get_by_role('checkbox')
        expect(active).to_have_count(0)
        page.locator('[aria-label="Columns"]').click()
        all_groups.click()
        expect(all_groups).to_have_attribute('aria-selected', 'true')
        page.locator('[aria-label="Columns"]').click()
        column_popup = page.locator(
            '.vs-column-popup .vs-popup-menu')
        expect(column_popup.get_by_role(
                'menuitem', name='Copy Selected Records')).to_be_visible()
        expect(column_popup.get_by_role(
                'menuitem', name='Reset Column Widths')).to_be_visible()
        active.check()
        self.assertTrue(page.locator(
            'details.vs-column-popup').evaluate(
                'element => element.open'))
        expect(page.get_by_role(
                'button', name='Active', exact=True)).to_be_visible()
        with page.expect_response(
                lambda response:
                response.url.endswith('/tree/columns/width')
                and response.request.method == 'POST'):
            page.locator('[data-reset-column-widths]').click()
        self.assertFalse(page.locator(
            'details.vs-column-popup').evaluate(
                'element => element.open'))
        selected_row = page.locator('.vs-table tbody tr').first
        selected_name = selected_row.locator('td').nth(2).inner_text()
        with page.expect_response(
                lambda response:
                '/record/' in response.url
                and response.url.endswith('/select')
                and response.request.method == 'POST'):
            selected_row.get_by_role('checkbox', name='Select record').check()
        # Firefox does not implement Playwright's clipboard permissions.
        # Capture the actual payload without modifying the system clipboard.
        page.evaluate('''Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async text => { window.copiedRows = text; }},
        })''')
        page.locator('[aria-label="Columns"]').click()
        copy = page.get_by_role('menuitem', name='Copy Selected Records')
        expect(copy).to_have_attribute('data-shortcut', 'Ctrl+C')
        copy.click()
        expect(page.get_by_role('status').filter(
            has_text='Copied 1 record to the clipboard.')).to_be_visible()
        expect(page.locator('details.vs-column-popup')).not_to_have_attribute(
            'open')
        self.assertTrue(selected_name)
        self.assertIn(selected_name, page.evaluate('window.copiedRows'))
        page.reload(wait_until='domcontentloaded')
        expect(page.get_by_role(
                'button', name='Active', exact=True)).to_be_visible()
        page.get_by_role(
            'button', name='Dynamic Selections', exact=True).click()
        expect(page.get_by_role(
            'button', name='Icon', exact=True)).to_be_visible()
        filters = page.locator('details.vs-filter-popup')
        filters.locator('summary[aria-label="Filters"]').click()
        icon_filter = page.get_by_role(
            'dialog', name='Filters').get_by_role(
                'combobox', name='Icon', exact=True)
        expect(icon_filter).to_be_visible()
        self.assertGreater(icon_filter.locator('option').count(), 1)
        page.reload(wait_until='domcontentloaded')
        expect(page.get_by_role(
                'button', name='Icon', exact=True)).to_be_visible()
