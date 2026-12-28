from decimal import Decimal

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestTreePageSelection(WebTestCase):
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
                        'name': 'Lazy record %04d' % index,
                        'sequence': index,
                        'amount': Decimal('10.25') if index >= 0 else None,
                        }
                    for index in range(-1, 1005)
                    ])
            view, = View.create([{
                        'model': 'cassini.test.tree.node',
                        'type': 'tree',
                        'data': (
                            '<tree><field name="name"/><field name="sequence"/>'
                            + '<field name="amount"/>' * 9 + '</tree>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Lazy Tree',
                        'res_model': 'cassini.test.tree.node',
                        'domain': '[["amount", "!=", null]]',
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
                        'sequence': 1,
                        'name': 'All records',
                        'domain': '[]',
                        'count': True,
                        'act_window': action.id,
                        }, {
                        'sequence': 2,
                        'name': 'Last records',
                        'domain': '[["sequence", ">=", 960]]',
                        'count': True,
                        'act_window': action.id,
                        }, {
                        'sequence': 3,
                        'name': 'One record',
                        'domain': '[["sequence", "=", 960]]',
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
        rows = page.locator('.vs-active-panel .vs-row')
        select_all = page.get_by_role('checkbox', name='Select all records')
        all_pages = page.get_by_role('button', name='Select all 1,005 records', exact=True)
        expect(rows).to_have_count(32)
        count = record_position.get_by_role('button', name='+1k')
        with page.expect_response('**/records/count'):
            count.click()
        expect(count).to_have_count(0)
        expect(record_position.locator('span')).to_have_attribute('title', '1,005')
        expect(page.locator('.vs-page-navigation-position')).to_have_text('Page: 1 / 2')

        domains = page.get_by_role('navigation', name='Domains')
        sequence = page.locator('.vs-active-panel col[data-column-field="sequence"]')
        expect(sequence).to_have_count(1)
        domains.get_by_role('tab', name='One record').click()
        expect(rows).to_have_count(1)
        expect(sequence).to_have_count(0)
        domains.get_by_role('tab', name='Last records').click()
        expect(sequence).to_have_count(1)
        expect(rows.first).to_contain_text('Lazy record 0960')
        select_all.check()
        expect(record_position).to_contain_text('#45')
        expect(all_pages).to_have_count(0)
        expect(rows).to_have_count(32)
        rows.first.get_by_text('Lazy record 0960').click(modifiers=['Control'])
        expect(record_position).to_contain_text('#44')
        select_all.check()
        expect(record_position).to_contain_text('#45')
        select_all.uncheck()
        expect(record_position).to_have_text('_/45')
        domains.get_by_role('tab', name='All records').click()
        expect(rows.first).to_contain_text('Lazy record 0000')
        select_all.check()
        expect(record_position).to_contain_text('#1000')
        expect(all_pages).to_be_visible()
        expect(rows).to_have_count(32)
        page.reload(wait_until='domcontentloaded')
        expect(select_all).to_be_checked()
        expect(rows).to_have_count(32)
        rows.nth(1).get_by_role('checkbox', name='Select record').uncheck()
        expect(record_position).to_contain_text('#999')

        page.evaluate('''() => Object.defineProperty(navigator, "clipboard", {
            value: {writeText: text => new Promise(resolve => {
                window.copied = text;
                window.finishCopy = resolve;
            })}
        })''')
        page.keyboard.press('Control+c')
        expect(page.locator('.vs-column-popup')).not_to_have_attribute('open')
        notice = page.locator('#notifications [role="status"]')
        expect(notice).to_have_text('Copying 999 records to the clipboard…')
        page.wait_for_function('() => Boolean(window.copied)', timeout=15000)
        expect(notice).to_have_text('Copying 999 records to the clipboard…')
        page.evaluate('window.finishCopy()')
        expect(notice).to_have_text('Copied 999 records to the clipboard.')
        copied = page.evaluate('window.copied').splitlines()
        self.assertEqual(len(copied), 999)
        self.assertIn('Lazy record 0002', copied[1])
        self.assertIn('Lazy record 0999', copied[-1])
        expect(rows).to_have_count(32)

        desktop = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 760})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        expect(rows.first.locator('.vs-rec-name')).to_be_visible()
        page.evaluate('window.copied = null')
        page.locator('.vs-column-popup > summary').click()
        page.get_by_role('menuitem', name='Copy Selected Records').click()
        page.wait_for_function('() => Boolean(window.copied)', timeout=15000)
        page.evaluate('window.finishCopy()')
        self.assertEqual(page.evaluate('window.copied').splitlines(), [
                'Lazy record %04d' % i for i in range(1000) if i != 1])
        expect(rows).to_have_count(32)
        page.set_viewport_size(desktop)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')

        page.locator('.vs-window-title').click()
        page.get_by_role('menuitem', name='Export', exact=True).click()
        dialog = page.get_by_role('dialog', name='CSV Export: Cassini Lazy Tree')
        dialog.locator('[name="records"]').select_option('selected')
        with page.expect_download() as download:
            dialog.get_by_role('button', name='Save As...', exact=True).click()
        content = download.value.path().read_text()
        self.assertEqual(content.count('Lazy record '), 999)
        self.assertNotIn('Lazy record 0001', content)
        self.assertIn('Lazy record 0999', content)
        self.assertNotIn('Lazy record 1000', content)
        dialog.get_by_role('button', name='Close', exact=True).click()

        page.get_by_role('button', name='Next page', exact=True).click()
        expect(rows).to_have_count(5)
        expect(select_all).not_to_be_checked()
        select_all.check()
        expect(record_position).to_contain_text('#5')
        all_pages.click()
        expect(record_position).to_contain_text('#1005')
        expect(all_pages).to_have_count(0)
        expect(select_all).to_be_checked()
        expect(rows).to_have_count(5)
        rows.first.get_by_role('checkbox', name='Select record').uncheck()
        expect(record_position).to_contain_text('#1004')
        expect(select_all).not_to_be_checked()
        page.evaluate('window.copied = null')
        page.keyboard.press('Control+c')
        page.wait_for_function('() => Boolean(window.copied)', timeout=15000)
        page.evaluate('window.finishCopy()')
        copied = page.evaluate('window.copied').splitlines()
        self.assertEqual(len(copied), 1004)
        self.assertIn('Lazy record 0000', copied[0])
        self.assertIn('Lazy record 1004', copied[-1])
        self.assertNotIn('Lazy record 1000', '\n'.join(copied))
        page.get_by_role('button', name='Previous page', exact=True).click()
        expect(rows).to_have_count(32)
        expect(record_position).to_contain_text('#1004')
        expect(select_all).to_be_checked()
        select_all.uncheck()
        expect(record_position).not_to_contain_text('#')
        search = page.locator('.vs-active-panel .vs-search-input')
        search.fill('Amount: 10.25')
        with page.expect_response('**/search'):
            search.press('Enter')
        select_all.check()
        all_pages.click()
        expect(record_position).to_contain_text('#1005')
        page.locator('.vs-main').evaluate(
            'element => { element.scrollTop = element.scrollHeight; }')
        expect(rows).to_have_count(132)
        expect(page.locator('.vs-active-panel .vs-row-selected')).to_have_count(132)
        expect(rows.last.get_by_role('checkbox', name='Select record')).to_be_checked()
        expect(record_position).to_contain_text('#1005')
        page.locator('.vs-window-title').click()
        page.get_by_role('menuitem', name='Delete', exact=True).click()
        confirmation = page.get_by_role('alertdialog', name='Confirm action')
        expect(confirmation).to_contain_text('Delete the 1005 selected records?')
        confirmation.get_by_role('button', name='Cancel', exact=True).click()
        domains.get_by_role('tab', name='Last records').click()
        expect(record_position).to_have_text('_/45')
        expect(select_all).not_to_be_checked()
        domains.get_by_role('tab', name='All records').click()
        expect(rows.first).to_contain_text('Lazy record 0000')
        select_all.check()
        expect(record_position).to_contain_text('#1000')
        page.locator('.vs-window-title').click()
        page.get_by_role('menuitem', name='Delete', exact=True).click()
        confirmation = page.get_by_role('alertdialog', name='Confirm action')
        expect(confirmation).to_contain_text('Delete the 1000 selected records?')
        confirmation.get_by_role('button', name='Continue', exact=True).click()
        expect(rows).to_have_count(5)
        expect(rows.first).to_contain_text('Lazy record 1000')
