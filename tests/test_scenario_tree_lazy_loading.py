from decimal import Decimal
from time import time_ns
from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini import state
from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestTreeLazyLoading(WebTestCase):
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
            Menu = pool.get('ir.ui.menu')
            Node = pool.get('cassini.test.tree.node')
            View = pool.get('ir.ui.view')

            Node.create([
                    {
                        'name': ('Lazy record %03d' % index
                            + (' <tag> & "quotes"' if index == 125 else '')),
                        'sequence': index,
                        'amount': Decimal('10.25'),
                        }
                    for index in range(220)
                    ])
            view, = View.create([{
                        'model': 'cassini.test.tree.node',
                        'type': 'tree',
                        'data': (
                            '<tree><field name="name"/>'
                            '<field name="amount" sum="1"/></tree>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Lazy Tree',
                        'res_model': 'cassini.test.tree.node',
                        'context': '{}',
                        'search_value': '[]',
                        'order': '[["sequence", "ASC"]]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': action.id,
                        }])
            ActionWindowDomain.create([{
                        'name': 'All records',
                        'domain': '[]',
                        'count': True,
                        'act_window': action.id,
                        }])
            Menu.create([{
                        'name': 'Cassini Lazy Tree',
                        'action': str(action),
                        }] + [{
                        'name': 'Scroll entry %02d' % index,
                        'action': str(action),
                        } for index in range(32)])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role(
            'button', name='Cassini Lazy Tree', exact=True).click()

        record_position = page.locator('.vs-record-navigation-position')
        expect(record_position).to_have_text('_/220')
        rows = page.locator('.vs-active-panel .vs-row')
        expect(rows).to_have_count(100)
        # Results must cover both sticky controls in the tree header.
        search = page.get_by_label('Global search')
        search.fill('Scroll entry')
        popup = page.locator('#global-search-results .vs-search-results')
        expect(popup).to_be_visible()
        for column in ('vs-drag-column', 'vs-select-column'):
            cell = page.locator(f'.vs-active-panel .vs-table thead th.{column}')
            self.assertTrue(cell.evaluate('''cell => {
                const box = cell.getBoundingClientRect();
                return !!document.elementFromPoint(box.x + box.width / 2,
                    box.y + box.height / 2)?.closest('.vs-search-results');
            }'''), column)
        search.press('Escape')
        expect(popup).not_to_be_visible()
        loader = page.locator('.vs-tree-loader')
        expect(loader).to_have_attribute(
            'hx-trigger', 'cassini-tree-visible once')
        expect(loader).to_have_attribute('hx-target', 'this')
        self.assertIsNone(loader.get_attribute('hx-select'))
        loader_cell = loader.locator('td')
        self.assertEqual(
            int(loader_cell.get_attribute('colspan')),
            page.locator('.vs-active-panel .vs-table th').count())
        expect(loader_cell).to_have_css('display', 'table-cell')
        expect(loader_cell).to_have_css('text-align', 'center')
        expect(loader_cell.locator(
            '[role="status"][aria-label="Loading"]')).to_have_count(1)
        self.assertTrue(loader.get_attribute('hx-get').endswith(
                '/tab/'
                + page.locator('.vs-screen').get_attribute('data-tab')
                + '/tree/records'))

        tree = page.locator('.vs-active-panel .vs-table-wrap')
        expect(tree.locator(
                'tbody > .vs-tree-loader:last-child')).to_have_count(1)
        main = page.locator('.vs-main')
        panel = page.locator('.vs-active-panel')
        self.assertEqual(panel.bounding_box()['x'], main.bounding_box()['x'])
        self.assertEqual(panel.evaluate('panel => panel.offsetWidth'),
            main.evaluate('main => main.clientWidth'))
        self.assertAlmostEqual(tree.bounding_box()['x'],
            panel.bounding_box()['x'] + 1, delta=0.5)
        self.assertEqual(tree.evaluate('wrap => wrap.clientWidth'),
            panel.evaluate('panel => panel.clientWidth'))
        domains = page.get_by_role('navigation', name='Domains')
        expect(domains).to_be_visible()
        expect(domains.locator('.vs-domain-count')).to_have_css(
            'background-color', 'rgb(51, 122, 183)')
        header = page.locator('.vs-active-panel .vs-table th').first
        total = tree.locator('.vs-tree-total')
        total_row = tree.locator('.vs-tree-total-row')
        expect(total.locator('.vs-tree-total-selected')).to_have_text('0')
        expect(total.locator('.vs-tree-total-page')).to_have_text('-')
        expect(total_row).not_to_contain_text('Total')
        self.assertEqual(total_row.evaluate(
                'element => getComputedStyle(element).position'), 'sticky')
        self.assertEqual(total_row.evaluate(
                'element => getComputedStyle(element).bottom'), '0px')
        self.assertGreaterEqual(int(total.evaluate(
                'element => getComputedStyle(element).fontWeight')), 700)
        self.assertIn(total.evaluate(
                'element => getComputedStyle(element).textAlign'),
            {'end', 'right'})
        self.assertEqual(
            tree.evaluate(
                'element => getComputedStyle(element).overflowY'),
            'visible')
        self.assertEqual(
            header.evaluate(
                'element => getComputedStyle(element).position'),
            'sticky')
        # The toolbar offset is measured on the next animation frame.
        expect(header).not_to_have_css('top', '0px')
        main.evaluate('(element) => { element.scrollTop = 200; }')
        expect(header).to_be_visible()
        expect(total_row).to_be_visible()
        header_box = header.bounding_box()
        domains_box = domains.bounding_box()
        total_box = total_row.bounding_box()
        main_box = main.bounding_box()
        self.assertGreaterEqual(
            header_box['y'], domains_box['y'] + domains_box['height'] - 1)
        self.assertLessEqual(
            header_box['y'], domains_box['y'] + domains_box['height'] + 2)
        self.assertLessEqual(
            abs(
                total_box['y'] + total_box['height']
                - main_box['y'] - main_box['height']),
            2)

        # The longest name is in the next batch. Only fit the loaded rows.
        name_header = tree.locator('thead th').nth(2)
        fit = name_header.locator('[data-column-resizer]')
        original_width = name_header.bounding_box()['width']
        with page.expect_response('**/tree/columns/width'):
            fit.dblclick()
        fitted = name_header.bounding_box()['width']
        self.assertLess(fitted, original_width)
        expect(rows).to_have_count(100)
        self.assertTrue(rows.first.locator('.vs-tree-content').first.evaluate(
            'node => node.scrollWidth <= node.clientWidth'))

        # Dragging text within a cell still works. Shift must suppress the
        # native range on mouse down, before the row click is dispatched.
        main.evaluate('element => { element.scrollTop = 0; }')
        first_name = page.get_by_text('Lazy record 000', exact=True)
        x, y = first_name.evaluate('''element => {
            const range = document.createRange();
            range.selectNodeContents(element);
            const rect = range.getBoundingClientRect();
            return [rect.left + 1, rect.top + rect.height / 2];
        }''')
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 40, y, steps=5)
        page.mouse.up()
        self.assertIn('azy', page.evaluate('window.getSelection().toString()'))
        page.get_by_text('Lazy record 002', exact=True).hover()
        page.keyboard.down('Shift')
        page.mouse.down()
        self.assertTrue(page.evaluate('window.getSelection().isCollapsed'))
        page.mouse.up()
        page.keyboard.up('Shift')
        expect(tree.locator('.vs-row-selected')).to_have_count(3)
        expect(tree.locator('.vs-row-selected').first).to_have_css(
            'background-color', 'rgb(239, 245, 250)')
        expect(tree.locator('.vs-row-selected').last).to_have_css(
            'background-color', 'rgb(219, 233, 245)')
        self.assertTrue(page.evaluate('window.getSelection().isCollapsed'))

        with page.expect_response(
                lambda response: '/select?' in response.url):
            page.get_by_text('Lazy record 000', exact=True).click()
        expect(record_position).to_have_text('1/220')
        expect(total.locator(
                '.vs-tree-total-selected')).to_have_text('10.25')
        expect(total.locator('.vs-tree-total-page')).to_have_text('-')

        # Selection only replaces the toolbar and footer, even on a
        # partially loaded tree. The user can keep scrolling the same table.
        original = tree.element_handle()
        select_all = tree.get_by_role('checkbox', name='Select all records')
        second = rows.nth(1).get_by_role('checkbox', name='Select record')
        with page.expect_response(
                lambda response: response.url.endswith('/select')) as selected:
            second.check()
        self.assertNotIn('vs-table-wrap', selected.value.text())
        expect(record_position).to_contain_text('#2')
        page.locator('.vs-window-title').click()
        page.get_by_role('menuitem', name='Delete', exact=True).click()
        confirmation = page.get_by_role('alertdialog', name='Confirm action')
        expect(confirmation).to_contain_text('Delete the 2 selected records?')
        confirmation.get_by_role('button', name='Cancel', exact=True).click()
        expect(confirmation).to_have_count(0)
        expect(total.locator('.vs-tree-total-selected')).to_have_text('20.50')
        self.assertTrue(select_all.evaluate('input => input.indeterminate'))
        with page.expect_response(
                lambda response: response.url.endswith('/records/select')) as all_rows:
            select_all.check()
        self.assertNotIn('vs-table-wrap', all_rows.value.text())
        expect(tree.locator('.vs-row-selected')).to_have_count(100)
        expect(record_position).to_contain_text('#220')
        expect(total.locator('.vs-tree-total-selected')).to_have_text('-')
        second.uncheck()
        expect(record_position).to_contain_text('#219')
        self.assertTrue(select_all.evaluate('input => input.indeterminate'))
        second.check()
        expect(record_position).to_contain_text('#220')
        expect(select_all).to_be_checked()
        select_all.uncheck()
        expect(record_position).to_have_text('_/220')
        expect(tree.locator('.vs-row-selected')).to_have_count(0)
        expect(total.locator('.vs-tree-total-selected')).to_have_text('0')
        select_all.check()
        expect(record_position).to_contain_text('#220')
        self.assertTrue(original.evaluate('element => element.isConnected'))

        with page.expect_response(
                lambda response: '/tree/records' in response.url) \
                as response_info:
            main.evaluate(
                'element => { element.scrollTop = element.scrollHeight; }')
        response_markup = response_info.value.text()
        expect(rows.nth(125)).to_contain_text('Lazy record 125 <tag> & "quotes"')
        self.assertEqual(response_markup.count('<tr class="vs-row'), 100)
        self.assertNotIn('<table', response_markup)
        self.assertNotIn('<colgroup', response_markup)
        self.assertNotIn('<thead', response_markup)
        self.assertNotIn('<tbody', response_markup)
        self.assertNotIn('vs-tree-total-row', response_markup)
        self.assertNotIn('Lazy record 000', response_markup)
        self.assertIn('Lazy record 100', response_markup)
        self.assertIn('Lazy record 199', response_markup)
        expect(rows).to_have_count(200)
        expect(select_all).to_be_checked()
        self.assertFalse(select_all.evaluate('input => input.indeterminate'))
        expect(tree.locator('.vs-row-selected')).to_have_count(200)

        # An idle HTTP check detects a restart even without a bus connection.
        # Keep both the loaded chunks and the selection beyond the DOM.
        position = main.evaluate('element => element.scrollTop')
        self.assertGreater(position, 0)
        with patch.object(state, 'SERVER_STARTED', time_ns() // 1_000_000):
            loaded = page.locator('meta[name="cassini-loaded"]')
            before = loaded.get_attribute('content')
            page.evaluate('window.originalDocument = document')
            with page.expect_response('**/cassini/app'):
                page.evaluate(
                    'document.dispatchEvent(new Event("visibilitychange"))')
            expect(loaded).not_to_have_attribute('content', before)
            self.assertTrue(page.evaluate('window.originalDocument === document'))
            expect(rows).to_have_count(200)
            expect(record_position).to_contain_text('#220')
            expect(select_all).to_be_checked()
            expect(main).to_have_js_property('scrollTop', position)

        page.get_by_text('Lazy record 000', exact=True).click()
        expect(record_position).to_have_text('1/220')
        expect(total.locator(
                '.vs-tree-total-selected')).to_have_text('10.25')
        expect(total.locator('.vs-tree-total-page')).to_have_text('-')

        with page.expect_response(
                lambda response: '/select?' in response.url):
            page.get_by_text('Lazy record 100', exact=True).click()
        expect(record_position).to_have_text('101/220')

        with page.expect_response(
                lambda response: '/tree/records' in response.url) \
                as response_info:
            main.evaluate(
                'element => { element.scrollTop = element.scrollHeight; }')
        response_markup = response_info.value.text()
        self.assertEqual(response_markup.count('<tr class="vs-row'), 20)
        self.assertIn('vs-tree-total-row', response_markup)
        self.assertNotIn('Lazy record 100', response_markup)
        self.assertIn('Lazy record 200', response_markup)
        self.assertIn('Lazy record 219', response_markup)
        expect(rows).to_have_count(220)
        expect(total.locator(
                '.vs-tree-total-selected')).to_have_text('10.25')
        expect(total.locator(
                '.vs-tree-total-page')).to_have_text('2,255.00')
        expect(page.locator('.vs-tree-loader')).to_have_count(0)

        page.reload(wait_until='domcontentloaded')
        expect(rows).to_have_count(220)
        expect(record_position).to_have_text('101/220')
        expect(rows.nth(100).get_by_role('checkbox')).to_be_checked()
        expect(total.locator(
                '.vs-tree-total-page')).to_have_text('2,255.00')

        long_name = rows.nth(125).locator('.vs-tree-content').first
        value = long_name.locator('.vs-value')
        self.assertTrue(value.evaluate('node => node.scrollWidth > node.clientWidth'))
        expect(value).to_have_css('text-overflow', 'ellipsis')
        long_name.hover()
        expect(long_name).to_have_attribute('title', 'Lazy record 125 <tag> & "quotes"')
        with page.expect_response('**/tree/columns/width'):
            fit.dblclick()
        wider = name_header.bounding_box()['width']
        self.assertGreater(wider, fitted + 30)
        self.assertTrue(value.evaluate(
            'node => node.scrollWidth <= node.clientWidth'))
        page.reload()
        self.assertAlmostEqual(name_header.bounding_box()['width'], wider, delta=1)
        # Restore the original width for the horizontal scrolling checks.
        fit.hover()
        box = fit.bounding_box()
        page.mouse.down()
        page.mouse.move(box['x'] + box['width'] / 2 + original_width - wider,
            box['y'] + box['height'] / 2, steps=4)
        with page.expect_response('**/tree/columns/width'):
            page.mouse.up()

        name = rows.nth(100).locator('.vs-tree-content', has_text='Lazy record 100')
        name.hover()
        self.assertIsNone(name.get_attribute('title'))

        last = tree.locator('thead th:last-child')
        handle = last.locator('[data-column-resizer]')
        handle.hover()
        expect(handle).to_have_css('opacity', '1')
        initial_width = last.bounding_box()['width']
        box = handle.bounding_box()
        page.mouse.down()
        page.mouse.move(box['x'] + box['width'] / 2 - 64,
            box['y'] + box['height'] / 2, steps=4)
        with page.expect_response(
                lambda r: r.url.endswith('/tree/columns/width')):
            page.mouse.up()
        self.assertAlmostEqual(last.bounding_box()['width'],
            initial_width - 64, delta=2)
        page.reload()
        self.assertAlmostEqual(last.bounding_box()['width'],
            initial_width - 64, delta=2)
        with page.expect_response(
                lambda r: r.url.endswith('/tree/columns/width')):
            handle.press('ArrowRight')
        self.assertAlmostEqual(last.bounding_box()['width'],
            initial_width - 48, delta=2)

        # A saved column width can exceed the viewport when the sidebar
        # is opened or the browser is resized.
        with page.expect_response(
                lambda r: r.url.endswith('/tree/columns/width')):
            tree.locator('[data-column-resizer]').first.press('ArrowRight')
        page.reload()
        page.set_viewport_size({'width': 960, 'height': 720})
        bars = [page.locator(selector) for selector in (
            '.vs-header', '#workspace-tabs', '.vs-active-panel .vs-toolbar')]

        def check_scroll(scroller):
            for top in (32, 12):
                scroller.evaluate('(node, y) => { node.scrollTop = y; }', top)
                page.wait_for_function(
                    """y => Math.abs(document.querySelector('.vs-header')
                        .getBoundingClientRect().top + y) < 1""", arg=top)
            scroller.evaluate('node => { node.scrollTop = 300; }')
            for bar in bars:
                expect(bar).to_be_hidden()
            self.assertAlmostEqual(header.bounding_box()['y'], 0, delta=2)
            scroller.evaluate('node => { node.scrollTop = 40; }')
            for bar in bars:
                expect(bar).to_be_visible()
            expect(bars[0]).to_be_in_viewport(ratio=.99)
            self.assertGreater(scroller.evaluate('node => node.scrollTop'), 0)
            scroller.evaluate('node => { node.scrollTop = 0; }')

        layout = page.get_by_role('combobox', name='List layout')
        expect(tree.locator('.vs-rec-name').first).to_be_visible()
        expect(total_row).to_be_hidden()
        self.assertTrue(tree.evaluate(
            'wrap => wrap.scrollWidth === wrap.clientWidth'))
        check_scroll(main)
        layout.select_option('cards')
        expect(total_row).to_be_visible()
        check_scroll(main)
        expect(total.locator('.vs-tree-total-page')).to_have_text('2,255.00')
        layout.select_option('table')
        expect(tree).to_have_css('overflow-x', 'auto')
        self.assertAlmostEqual(tree.bounding_box()['x'],
            panel.bounding_box()['x'] + 1, delta=0.5)
        self.assertEqual(tree.evaluate('wrap => wrap.offsetWidth'),
            panel.evaluate('panel => panel.clientWidth'))
        self.assertTrue(main.evaluate(
            'main => main.scrollWidth === main.clientWidth'))
        expect(tree).to_have_css('overscroll-behavior-x', 'none')
        tree.hover()
        page.mouse.wheel(1500, 0)
        page.wait_for_function('''() => {
            const tree = document.querySelector('.vs-wide-tree');
            return tree.scrollLeft > 0 &&
                tree.scrollLeft + tree.clientWidth >= tree.scrollWidth - 1;
        }''')
        # At the right edge, only scrolling back into the list is native.
        self.assertEqual(tree.evaluate('''wrap => [120, -120].map(deltaX =>
            wrap.querySelector('td').dispatchEvent(new WheelEvent('wheel',
                {bubbles: true, cancelable: true, deltaX})))'''), [False, True])
        for bar in bars:
            expect(bar).to_be_visible()
        check_scroll(tree)
        self.assertGreater(tree.evaluate('wrap => wrap.scrollLeft'), 0)
        self.assertAlmostEqual(header.bounding_box()['y'],
            tree.bounding_box()['y'], delta=2)

        page.set_viewport_size({'width': 390, 'height': 844})
        expect(main).to_be_visible()
        self.assertTrue(main.evaluate(
            'main => main.scrollWidth === main.clientWidth'))
        menu = page.locator('[data-panel-option="menu"]')
        menu.click()
        expect(main).to_be_hidden()
        page.reload()
        sidebar = page.locator('#main-menu')
        expect(sidebar).to_be_visible()
        self.assert_pull_to_refresh_enabled(sidebar)
        expect(main).to_be_hidden()
        first = sidebar.locator('.vs-menu-item').first
        initial_y = first.bounding_box()['y']
        sidebar.evaluate('node => { node.scrollTop = 24; }')
        page.wait_for_function("""() => Math.abs(document.querySelector(
            '.vs-header').getBoundingClientRect().top + 24) < 1""")
        self.assertAlmostEqual(first.bounding_box()['y'], initial_y - 24, delta=1)
        sidebar.evaluate('node => { node.scrollTop = node.scrollHeight; }')
        expect(bars[0]).to_be_hidden()
        self.assertAlmostEqual(sidebar.evaluate('''node =>
            node.getBoundingClientRect().bottom -
            node.querySelector('#menu-tree').getBoundingClientRect().bottom -
            parseFloat(getComputedStyle(node).paddingBottom)'''), 0, delta=1)
        sidebar.evaluate('node => { node.scrollTop -= 16; }')
        page.wait_for_function("""() => Math.abs(document.querySelector(
            '.vs-header').getBoundingClientRect().bottom - 16) < 1""")
        sidebar.evaluate('node => { node.scrollTop = 0; }')
        expect(bars[0]).to_be_in_viewport(ratio=.99)
        menu.click()
        expect(main).to_be_visible()
        expect(rows.nth(100).get_by_role('checkbox')).to_be_checked()
