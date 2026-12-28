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
                        }])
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
        loader = page.locator('.vs-tree-loader')
        loader_cell = loader.locator('td')
        expect(loader_cell.locator(
            '[role="status"][aria-label="Loading"]')).to_have_count(1)
        tree = page.locator('.vs-active-panel .vs-table-wrap')
        expect(tree.locator(
                'tbody > .vs-tree-loader:last-child')).to_have_count(1)
        main = page.locator('.vs-main')
        total = tree.locator('.vs-tree-total')
        expect(total.locator('.vs-tree-total-selected')).to_have_text('0')
        expect(total.locator('.vs-tree-total-page')).to_have_text('-')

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
