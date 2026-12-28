import re

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestMultipleTabs(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Menu = pool.get('ir.ui.menu')

            action, = ActionWindow.create([{
                        'name': 'Companies',
                        'res_model': 'res.group',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            Menu.create([{
                        'name': 'Companies',
                        'action': str(action),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        status = page.locator('.vs-connection-status')

        def lose_response(route):
            self.assertTrue(route.fetch().ok)
            route.abort()

        # The server already opened the panel. Retrying must leave it open.
        page.route('**/shell/menu', lose_response, times=1)
        page.locator('[data-panel-option="menu"]').click()
        expect(status).to_have_text('Trying to reconnect to the server…')
        expect(status).to_have_text('Connection restored.')
        expect(page.locator('#menu-tree')).to_be_visible()

        menu = page.get_by_role(
            'button', name='Companies', exact=True)
        # Permission errors are final.
        page.route('**/open/menu/*', lambda route: route.fulfill(
                status=403, body='Permission denied'), times=1)
        menu.click()
        expect(page.locator('.vs-notice-error')).to_have_text('Permission denied')
        expect(page.locator('.vs-reconnecting')).to_have_count(0)

        page.route('**/cassini/version', lambda route: route.fulfill(
                status=503), times=1)
        page.route('**/open/menu/*', lambda route: route.abort(), times=1)
        with page.expect_response('**/cassini/version') as first_probe:
            menu.click()
            expect(status).to_have_text('Trying to reconnect to the server…')
            expect(status).to_be_in_viewport()
            expect(status).to_have_css('color', 'rgb(164, 59, 59)')
            self.assertEqual(status.evaluate(
                'node => getComputedStyle(node, "::before").borderTopColor'),
                'rgb(164, 59, 59)')
        self.assertEqual(first_probe.value.status, 503)
        page.route('**/open/menu/*', lambda route: route.fulfill(
                status=502, body='<html>Gateway error</html>'), times=1)
        menu.click()
        expect(status).to_have_count(1)
        expect(status).to_have_text('Trying to reconnect to the server…')
        expect(status).to_have_text('Connection restored.')
        expect(status).to_have_css('color', 'rgb(40, 116, 60)')
        expect(page.locator('.vs-tab')).to_have_count(1)
        expect(page.get_by_text('Gateway error')).to_have_count(0)

        # A forced new tab cannot be replayed safely.
        page.route('**/open/menu/*', lose_response, times=1)
        menu.click(modifiers=['Control'])
        expect(status).to_have_text('Trying to reconnect to the server…')
        expect(status).to_contain_text('Check whether the action went through.')
        expect(page.locator('.vs-tab')).to_have_count(1)
        page.reload()
        expect(page.locator('.vs-tab')).to_have_count(2)
        page.locator('.vs-tab-close').last.click()
        expect(page.locator('.vs-tab')).to_have_count(1)
        opened = page.locator('#workspace-tabs .vs-tab')
        with page.expect_response('**/open/menu/*'):
            menu.click()
        expect(opened).to_have_count(1)
        menu.click(modifiers=['Control'])
        expect(opened).to_have_count(2)
        opened.first.locator('.vs-tab-title').click(modifiers=['Shift'])
        expect(opened).to_have_count(3)
        for count in (2, 1):
            opened.last.locator('.vs-tab-close').click()
            expect(opened).to_have_count(count)
        title = page.locator('.vs-window-title-text')
        expect(title).to_have_text('Companies')
        for label in (title, page.locator('.vs-tab-title')):
            self.assertTrue(label.evaluate(
                'node => node.scrollWidth <= node.clientWidth'))
        with page.expect_response(
                lambda response: '/record/new' in response.url):
            page.get_by_role('button', name='New', exact=True).click()
        first_name = page.locator('[data-field="name"] input')
        expect(first_name).to_be_visible()
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            first_name.press_sequentially('First unsaved tab')

        with page.expect_response(
                lambda response: '/open/menu/' in response.url):
            menu.click()
        expect(page.locator('.vs-tab')).to_have_count(2)
        with page.expect_response(
                lambda response: '/record/new' in response.url):
            page.get_by_role('button', name='New', exact=True).click()
        second_name = page.locator('[data-field="name"] input')
        expect(second_name).to_be_visible()
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            second_name.press_sequentially('Second unsaved tab')

        expect(page.locator('.vs-tab')).to_have_count(2)
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    'Second unsaved tab')

        expect(page.locator('#workspace-tabs .vs-tab-active')).to_have_css(
            'background-color', 'rgb(223, 223, 223)')
        titles = page.locator('#workspace-tabs .vs-tab-title')
        original = titles.first.get_attribute('hx-post')
        with page.expect_response('**/shell/move-tab'):
            titles.first.drag_to(titles.last)
        expect(titles.last).to_have_attribute('hx-post', original)
        expect(titles.first).to_have_attribute('aria-selected', 'true')
        page.reload(wait_until='domcontentloaded')
        expect(titles.last).to_have_attribute('hx-post', original)
        expect(second_name).to_have_value('Second unsaved tab')
        with page.expect_response('**/shell/move-tab'):
            titles.last.drag_to(titles.first)
        expect(titles.first).to_have_attribute('hx-post', original)
        first_tab = page.locator('.vs-tab-title').nth(0)
        first_url = first_tab.get_attribute('hx-post')
        first_location = re.compile(re.escape(first_url) + '#model=res.group$')
        with page.expect_response(
                lambda response: response.url.endswith(first_url)) as activation:
            first_tab.click()
        self.assertNotIn('#', activation.value.request.headers['hx-current-url'])
        expect(page).to_have_url(first_location)
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    'First unsaved tab')
        response = page.reload(wait_until='domcontentloaded')
        self.assertIn('no-store', response.headers['cache-control'])
        expect(page.locator('.vs-tab')).to_have_count(2)
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    'First unsaved tab')

        history_length = page.evaluate('history.length')
        with page.expect_response(
                lambda response: response.url.endswith(first_url)):
            first_tab.click()
        expect(first_name).to_have_value('First unsaved tab')
        self.assertEqual(page.evaluate('history.length'), history_length)

        page.locator('.vs-tab-title').nth(1).click(button='middle')
        dialog = page.get_by_role(
            'alertdialog', name='Unsaved changes')
        expect(dialog).to_be_visible()
        expect(dialog.get_by_text(
                'Second unsaved tab', exact=True)).to_be_visible()
        dialog.get_by_role(
            'button', name='Close without saving').click()
        expect(page.locator('.vs-tab')).to_have_count(1)

        # The previous history entry points to the discarded draft.
        # Passing it in either direction must keep the remaining draft.
        for navigate in (page.go_back, page.go_back, page.go_forward,
                page.go_forward):
            navigate()
            expect(page.locator('.vs-header')).to_be_visible()
            expect(page.locator('.vs-tab')).to_have_count(1)
            expect(first_name).to_have_value('First unsaved tab')
            expect(page).to_have_url(first_location)

        menu.click()
        expect(page.locator('.vs-tab')).to_have_count(2)
        page.locator('.vs-tab-title').first.click()
        expect(first_name).to_have_value('First unsaved tab')
        editor = first_name.element_handle()
        with page.expect_response(
                lambda response: response.url.endswith('/close')) as close:
            page.locator('.vs-tab-title').last.click(button='middle')
        self.assertEqual(close.value.status, 204)
        expect(page.locator('.vs-tab')).to_have_count(1)
        for panel in ('none', 'menu'):
            page.locator('[data-panel-option="menu"]').click()
            expect(page.locator('#cassini')).to_have_attribute(
                'data-panel', panel)
            self.assertTrue(editor.evaluate('input => input.isConnected'))
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('.vs-tab')).to_have_count(1)
        expect(first_name).to_have_value('First unsaved tab')

        # On small screens the menu replaces the workspace, preserving drafts.
        page.set_viewport_size({'width': 390, 'height': 844})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        panel_button = page.locator('[data-panel-option="menu"]')
        sidebar = page.locator('#main-menu')
        tabs = page.locator('#workspace-tabs')
        main = page.locator('.vs-main')
        expect(sidebar).to_be_hidden()
        expect(tabs).to_be_visible()
        expect(first_name).to_have_value('First unsaved tab')
        expect(title).to_be_hidden()
        trigger = tabs.locator('.vs-tab-active .vs-tab-actions')
        expect(trigger).to_be_visible()
        actions = page.locator('.vs-window-menu-list')
        trigger.click()
        expect(actions).to_be_visible()
        expect(trigger).to_have_attribute('aria-expanded', 'true')
        expect(actions.get_by_role('menuitem').first).to_have_text('Share tab')
        self.assertLessEqual(actions.bounding_box()['y']
            + actions.bounding_box()['height'], 844)
        tabs.locator('.vs-tab-active .vs-tab-title').click()
        expect(actions).to_be_hidden()
        tabs.locator('.vs-tab-active .vs-tab-title').click()
        expect(actions).to_be_visible()
        page.keyboard.press('Escape')
        expect(trigger).to_be_focused()
        expect(actions).to_be_hidden()
        expect(first_name).to_have_value('First unsaved tab')
        panel_button.click()
        expect(panel_button).to_have_attribute('aria-pressed', 'true')
        expect(sidebar).to_be_visible()
        expect(tabs).to_be_hidden()
        expect(main).to_be_hidden()
        box = sidebar.bounding_box()
        self.assertAlmostEqual(box['width'], 390, delta=1)
        self.assertAlmostEqual(box['y'] + box['height'], 844, delta=1)
        panel_button.click()
        expect(sidebar).to_be_hidden()
        expect(first_name).to_have_value('First unsaved tab')
        panel_button.click()
        menu.click()
        expect(sidebar).to_be_hidden()
        expect(main).to_be_visible()
        expect(tabs.locator('.vs-tab')).to_have_count(2)
        page.reload()
        expect(sidebar).to_be_hidden()
        expect(tabs).to_be_visible()
        page.locator('.vs-tab-active .vs-tab-title').click(button='middle')
        expect(first_name).to_have_value('First unsaved tab')
        page.locator('.vs-tab-close').click()
        page.get_by_role('button', name='Close without saving').click()
        expect(sidebar).to_be_visible()
        expect(main).to_be_hidden()
        expect(tabs).to_be_hidden()
        page.set_viewport_size({'width': 1280, 'height': 800})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        expect(sidebar).to_be_visible()
        expect(main).to_be_visible()
        self.assertLess(sidebar.bounding_box()['width'], 390)

        # Check horizontal clipping only. Tabs overlap the bottom border
        # of the header by one pixel.
        active_visible = """() => {
            const strip = document.querySelector('#workspace-tabs .vs-tab-list');
            const active = strip.querySelector('.vs-tab-active');
            const bounds = strip.getBoundingClientRect();
            const tab = active.getBoundingClientRect();
            return tab.left >= bounds.left - 1 && tab.right <= bounds.right + 1;
        }"""
        # Overflow the header before switching to a compact viewport.
        for count in range(1, 7):
            menu.click()
            expect(tabs.locator('.vs-tab')).to_have_count(count)
            page.wait_for_function(active_visible, timeout=5000)
            if count == 3:
                expect(tabs.locator('.vs-tab-scroll')).to_have_count(2)
                for arrow in tabs.locator('.vs-tab-scroll').all():
                    expect(arrow).to_be_hidden()
                self.assertEqual(tabs.bounding_box()['height'],
                    tabs.locator('.vs-tab-list').bounding_box()['height'])
            if count < 6:
                page.get_by_role('button', name='New', exact=True).click()
                expect(first_name).to_be_visible()

        header = page.locator('.vs-header')
        page.set_viewport_size({'width': 1880, 'height': 800})
        expect(tabs.locator('.vs-tab-scroll:visible')).to_have_count(0)
        for width in (1280, 390):
            page.set_viewport_size({'width': width, 'height': 800})
            expect(page.locator('#workspace')).to_have_attribute(
                'data-compact', 'true' if width == 390 else 'false')
            strip = tabs.locator('.vs-tab-list')
            expect(strip).to_have_css('overscroll-behavior-x', 'contain')
            page.wait_for_function(active_visible, timeout=5000)
            self.assertTrue(tabs.locator('.vs-tab-title').evaluate_all(
                '''nodes => nodes.every(n => n.title &&
                    getComputedStyle(n).textOverflow === "ellipsis")'''))
            if width == 390:
                expect(tabs.locator('.vs-tab-scroll:visible')).to_have_count(0)
                expect(strip).to_have_css('mask-image', 'none')
                expect(title).to_be_hidden()
                expect(tabs.locator('.vs-tab-actions')).to_have_count(1)
                expect(trigger).to_be_in_viewport()
                expect(tabs.locator('.vs-tab-active .vs-tab-close')).to_be_in_viewport()
                trigger.click()
                expect(actions).to_be_in_viewport()
                trigger.click()
                expect(actions).to_be_hidden()
            else:
                previous = tabs.get_by_role('button', name='Previous tab')
                following = tabs.get_by_role('button', name='Next tab')
                expect(previous).to_be_enabled()
                expect(following).to_be_disabled()
                expect(strip).to_have_css('mask-image', re.compile('linear-gradient'))
                end_mask = strip.evaluate('node => getComputedStyle(node).maskImage')
                for arrow in (previous, following):
                    self.assertEqual(arrow.bounding_box()['y'], strip.bounding_box()['y'])
                before = strip.evaluate('node => node.scrollLeft')
                clipped = strip.evaluate('''list => {
                    const left = list.getBoundingClientRect().left;
                    return Array.from(list.children).findLastIndex(
                        tab => tab.getBoundingClientRect().left < left - 1);
                }''')
                self.assertGreaterEqual(clipped, 0)
                previous.click()
                expect(strip.locator('.vs-tab').nth(clipped)).to_be_in_viewport(
                    ratio=0.99)
                expect(following).to_be_enabled()
                self.assertLess(strip.evaluate('node => node.scrollLeft'), before)
                expect(strip).not_to_have_css('mask-image', end_mask)
                following.click()
                expect(following).to_be_disabled()
                expect(trigger).to_be_hidden()
                expect(title).to_be_visible()
                self.assertTrue(title.evaluate(
                    'node => node.scrollWidth <= node.clientWidth'))
            tabs.hover()
            self.assertTrue(tabs.evaluate("node => node.offsetHeight === node.clientHeight"))
            page.mouse.wheel(0, -1500)
            expect(tabs.locator(".vs-tab-title").first).to_be_in_viewport()
            page.mouse.wheel(1500, 0)
            expect(tabs.locator('.vs-tab-close').last).to_be_in_viewport()
            page.mouse.wheel(-1500, 0)
            expect(tabs.locator('.vs-tab-title').first).to_be_in_viewport()
            expect(header).to_be_in_viewport()
            expect(panel_button).to_be_in_viewport()

        # The viewport blocks history overscroll. The tab strip keeps
        # native scrolling in both directions, including at its edges.
        expect(page.locator('html')).to_have_css('overscroll-behavior-x', 'none')
        self.assertEqual(strip.evaluate("""tabs => {
            tabs.scrollLeft = 0;
            function touch(type, x, y) {
                const event = new Event(type, {cancelable: true, bubbles: true});
                event.touches = [{clientX: x, clientY: y}];
                return tabs.dispatchEvent(event);
            }
            return [[80, 0], [-80, 0], [1, 80]].map(([x, y]) => {
                touch("touchstart", 100, 30);
                return touch("touchmove", 100 + x, 30 + y);
            });
        }"""), [True, True, True])

        # In a list with no horizontal overflow, both directions must
        # consume the gesture instead of traversing the six tab URLs.
        table = page.locator('.vs-active-panel .vs-table-wrap').first
        active_url = page.url
        self.assertEqual(table.evaluate("""node =>
            [[120, 0], [-120, 0], [10, 120], [120, 0, true]].map(
                ([deltaX, deltaY, ctrlKey]) => node.dispatchEvent(
                    new WheelEvent('wheel', {deltaX, deltaY, ctrlKey,
                        bubbles: true, cancelable: true})))"""),
            [False, False, True, True])
        table.hover()
        page.mouse.wheel(-120, 0)
        page.mouse.wheel(120, 0)
        expect(page).to_have_url(active_url)
        expect(tabs.locator('.vs-tab').last).to_have_class(
            re.compile('vs-tab-active'))

        page.set_viewport_size({'width': 1280, 'height': 800})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        # A browser that handles an edge swipe as Back must restore the
        # whole application, not replace the body with a workspace fragment.
        urls = tabs.locator('.vs-tab-title').evaluate_all(
            "tabs => tabs.map(tab => tab.getAttribute('hx-post'))")
        last_url = urls[-1]
        tabs.locator('.vs-tab-title').first.click()
        expect(first_name).to_be_visible()
        page.go_back()
        expect(page).to_have_url(re.compile(re.escape(last_url) + '#model=res.group'))
        expect(tabs.locator('.vs-tab')).to_have_count(6)
        expect(header).to_be_in_viewport()
        expect(panel_button).to_be_in_viewport()
        tabs.locator('.vs-tab-active .vs-tab-close').click()
        expect(tabs.locator('.vs-tab')).to_have_count(5)
        for navigate, targets in (
                (page.go_back, reversed(urls[:-1])),
                (page.go_forward, urls[1:-1])):
            for target in targets:
                navigate()
                expect(tabs.locator('.vs-tab-active .vs-tab-title')
                    ).to_have_attribute('hx-post', target)
                expect(tabs.locator('.vs-tab')).to_have_count(5)
                expect(header).to_be_in_viewport()
                expect(panel_button).to_be_in_viewport()
        page.set_viewport_size({'width': 390, 'height': 800})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        # Mobile navigation does not add entries or replay desktop fragments.
        length = page.evaluate('history.length')
        mobile_url = self.base_url + urls[0] + '#model=res.group'
        tabs.locator('.vs-tab-title').first.click()
        # Every draft has a Name input, including the previous tab.
        expect(page).to_have_url(mobile_url)
        expect(first_name).to_be_visible()
        self.assertEqual(page.evaluate('history.length'), length)
        page.go_back()
        expect(page).to_have_url(mobile_url)
        expect(first_name).to_be_visible()
        expect(header).to_be_in_viewport()
        panel_button.click()
        expect(sidebar).to_be_visible()
