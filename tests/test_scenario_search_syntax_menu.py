from datetime import datetime, timedelta, timezone

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.search import DomainParser
from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestSearchSyntaxMenu(WebTestCase):
    modules = ['cassini']
    timeout = 15000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Group = pool.get('res.group')
            Lang = pool.get('ir.lang')
            english, = Lang.search([('code', '=', 'en')])
            Lang.write([english], {'date': '%d/%m/%Y'})
            Menu = pool.get('ir.ui.menu')
            View = pool.get('ir.ui.view')

            groups = Group.create([
                    {'name': 'stock'},
                    {'name': 'stock lot'},
                    {'name': 'sale'},
                    ])
            cls.stock_id = groups[0].id
            view, = View.create([{
                        'model': 'res.group',
                        'type': 'tree',
                        'data': (
                            '<tree><field name="name"/>'
                            '<field name="write_uid" string="Tercer"/></tree>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Search Syntax',
                        'res_model': 'res.group',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[["name", "=", "stock"]]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': action.id,
                        }])
            section, = Menu.create([{
                        'name': (
                            'A deliberately long menu section that must stay '
                            'on one line'),
                        }])
            Menu.create([{
                        'name': 'Cassini Search Syntax',
                        'action': str(action),
                        'parent': section.id,
                        }])
            Widget = pool.get('cassini.test.widget')
            Widget.create([
                    {'char_value': 'Both', 'selection_value': 'marked',
                        'multiselection_value': ('first', 'second')},
                    {'char_value': 'One', 'selection_value': 'draft',
                        'multiselection_value': ('first',)},
                    ])
            choices, = View.create([{
                        'model': Widget.__name__, 'type': 'tree',
                        'data': '<tree><field name="char_value"/>'
                            '<field name="selection_value"/>'
                            '<field name="multiselection_value"/></tree>',
                        }])
            choice_action, = ActionWindow.create([{
                        'name': 'Search Choices', 'res_model': Widget.__name__,
                        'domain': '[]', 'context': '{}', 'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1, 'view': choices.id,
                        'act_window': choice_action.id}])
            Menu.create([{'name': 'Search Choices', 'action': str(choice_action)}])
            Group.fields_view_get(view_id=view.id, view_type='tree')
            Group.view_toolbar_get()
            transaction.commit()

    def test_partial_labels(self):
        parser = DomainParser({
                'start': {'type': 'datetime', 'string': 'Start'},
                'day': {'type': 'date', 'string': 'Day'},
                'origin': {'type': 'reference', 'string': 'Origin',
                    'selection': [('res.user', 'User'), ('res.group', 'Group')]},
                }, {'timezone': 'Europe/Madrid'})
        query = 'Origin: "Group, Test group"'
        domain = parser.parse(query)
        self.assertEqual(domain, [('origin.rec_name', 'ilike', '%Test group%', 'res.group')])
        self.assertEqual(parser.parse(parser.string(domain)), domain)
        self.assertEqual(parser.parse('Start: 2026-03-29..2026-03-29'), [
                ('start', '>=', datetime(2026, 3, 28, 23)),
                ('start', '<', datetime(2026, 3, 29, 22))])
        parser.context['timezone'] = 'UTC'
        today = datetime.now(timezone.utc).date()
        self.assertEqual(parser.parse('Day: -7d..avui'), [
                ('day', '>=', today - timedelta(days=7)), ('day', '<=', today)])
        self.assertEqual(parser.parse('Day: ..+1w'), [('day', '<=', today + timedelta(days=7))])
        parser = DomainParser({'content': {'type': 'full_text', 'string': 'Content'},
                'state': {
                    'type': 'selection', 'string': 'State',
                    'selection': [('a', 'Draft'), ('b', 'Drafted'),
                        ('c', 'Dragon')],
                    }})
        query = 'Content: "stock lot"'
        domain = parser.parse(query)
        self.assertEqual(domain, [('content', 'ilike', 'stock lot')])
        self.assertEqual(parser.string(domain), query)
        for text, expected in [
                ('draft', ['state', '=', 'a']),
                ('dra', ['state', 'in', ['a', 'b', 'c']]),
                ('!draft;raf', ['state', 'not in', ['a', 'b']]),
                ('unknown', ['state', '=', 'unknown'])]:
            with self.subTest(text=text):
                domain = parser.parse('State: ' + text, expand_selection=True)
                self.assertEqual(domain, [tuple(expected)])

    @browser()
    def test_selection(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Search Choices', exact=True).click()
        search = page.locator('.vs-active-panel .vs-search-input')
        completion = page.locator('.vs-search-completion')
        table = page.locator('.vs-table tbody')
        filters = page.locator('.vs-filter-popup')
        for field, title, key, label in [
                ('selection_value', 'Selection', 'marked', 'Marked'),
                ('multiselection_value', 'Multi-selection', 'second', 'Second')]:
            search.fill(title[:3])
            completion.get_by_role('option', name=title + ':', exact=True).click()
            query = f'{title}: {label}'
            option = completion.get_by_role('option', name=query, exact=True)
            expect(option).to_be_visible()
            search.fill(query[:-2])
            option.click()
            expect(search).to_have_value(query)
            expect(completion).to_be_hidden()
            with page.expect_response('**/search'):
                search.press('Enter')
            expect(table.get_by_text('Both', exact=True)).to_be_visible()
            expect(table.get_by_text('One', exact=True)).to_have_count(0)
            search.fill('')
            with page.expect_response('**/search'):
                search.press('Enter')
            expect(table.get_by_text('One', exact=True)).to_be_visible()
            filters.locator('summary').click()
            filters.locator(f'[name="filter__{field}__value"]').select_option(key)
            with page.expect_response('**/search'):
                filters.get_by_role('button', name='Find').click()
            expect(search).to_have_value(query)
            expect(table.get_by_text('Both', exact=True)).to_be_visible()
            expect(table.get_by_text('One', exact=True)).to_have_count(0)

        search.fill('Multi-selection: First;')
        completion.get_by_role(
            'option', name='Multi-selection: First;Second', exact=True).click()
        expect(search).to_have_value('Multi-selection: First;Second')

        search.fill('Selection: RAF')
        expect(completion.get_by_role(
                'option', name='Selection: Draft', exact=True)).to_be_visible()
        with page.expect_response('**/search'):
            search.press('Enter')
        expect(search).to_have_value('Selection: Draft')
        expect(table.get_by_text('One', exact=True)).to_be_visible()
        expect(table.get_by_text('Both', exact=True)).to_have_count(0)

        search.fill('Selection: a')
        with page.expect_response('**/search'):
            search.press('Enter')
        expect(search).to_have_value('Selection: Draft;Marked')
        expect(table.get_by_text('Both', exact=True)).to_be_visible()
        expect(table.get_by_text('One', exact=True)).to_be_visible()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()

        section = page.get_by_role(
            'button',
            name='A deliberately long menu section that must stay on one line',
            exact=True)
        hierarchy = section.locator(
            'xpath=ancestor::div[contains(@class, "vs-hierarchy-row")][1]')
        expect(hierarchy.locator(
            ':scope > .vs-hierarchy-content > .vs-tree-content'
            )).to_have_count(1)
        geometry = section.evaluate(
            '''element => ({
                clientHeight: element.clientHeight,
                scrollHeight: element.scrollHeight,
                whiteSpace: getComputedStyle(element).whiteSpace,
            })''')
        self.assertEqual(geometry['whiteSpace'], 'nowrap')
        self.assertLessEqual(
            geometry['scrollHeight'], geometry['clientHeight'] + 1)
        section.click()
        page.get_by_role(
            'button', name='Cassini Search Syntax', exact=True).click()

        search = page.locator('.vs-active-panel .vs-search-input')
        table = page.locator('.vs-table tbody')
        expect(search).to_have_value('Name: =stock')
        expect(table.get_by_text('stock', exact=True)).to_be_visible()
        expect(table.get_by_text('sale', exact=True)).to_have_count(0)
        failed_searches = []
        page.on('response', lambda response: (
                failed_searches.append((response.url, response.status))
                if '/search' in response.url and response.status >= 500
                else None))
        options = page.locator('.vs-search-completion').get_by_role('option')
        with page.expect_response(lambda response: (
                response.url.endswith('/search/draft'))):
            search.fill('C')
            expect(options.nth(1)).to_be_visible()
            search.press('ArrowDown')
            expect(options.first).to_be_focused()
        expect(page.locator('.vs-search-completion[data-query="C"]')).to_be_visible()
        expect(options.first).to_be_focused()
        page.keyboard.press('ArrowDown')
        expect(options.nth(1)).to_be_focused()
        page.keyboard.press('ArrowUp')
        expect(options.first).to_be_focused()
        page.keyboard.press('ArrowUp')
        expect(options.last).to_be_focused()
        page.keyboard.press('Escape')
        expect(search).to_be_focused()
        expect(options).to_have_count(0)
        completion = page.locator('.vs-search-completion')
        search.fill('Ter')
        options.get_by_text('Tercer:', exact=True).click()
        expect(search).to_have_value('Tercer: ')
        for query in ('Tercer: e', 'Tercer: empresa', 'Tercer:empresa',
                'Tercer: empresa ', 'Created by: empresa'):
            search.fill(query)
            expect(completion).to_have_attribute('data-query', query.strip())
            expect(completion).to_be_hidden()
            expect(search).to_have_attribute('aria-expanded', 'false')

        search.fill('C')
        expect(options.first).to_be_visible()
        with page.expect_response(lambda response: response.url.endswith('/search')):
            search.press('Enter')
        expect(page.locator('.vs-table tbody').get_by_text(
            'sale', exact=True)).to_have_count(0)
        expect(completion).to_be_hidden()
        expect(search).to_have_attribute('aria-expanded', 'false')
        search.fill('N')
        expect(page.locator('.vs-search-completion').get_by_role(
            'option', name='Name:', exact=True)).to_be_visible()

        search.fill('Name: =stock')
        with page.expect_response(lambda response: (
                response.request.method == 'POST'
                and response.url.endswith('/search'))):
            search.press('Enter')
        expect(table.get_by_text('stock', exact=True)).to_be_visible()
        expect(table.get_by_text('stock lot', exact=True)).to_have_count(0)
        expect(table.get_by_text('sale', exact=True)).to_have_count(0)

        search.fill('Name: stock')
        with page.expect_response(lambda response: (
                response.request.method == 'POST'
                and response.url.endswith('/search'))):
            search.press('Enter')
        expect(table.get_by_text('stock', exact=True)).to_be_visible()
        expect(table.get_by_text('stock lot', exact=True)).to_be_visible()
        expect(table.get_by_text('sale', exact=True)).to_have_count(0)

        # Replace the action default with a condition and a grouped OR.
        search.fill('ID: >0 (Name: =stock | Name: =sale)')
        with page.expect_response(lambda r: r.url.endswith('/search')):
            search.press('Enter')
        expect(table.get_by_text('stock', exact=True)).to_be_visible()
        expect(table.get_by_text('sale', exact=True)).to_be_visible()
        expect(table.get_by_text('stock lot', exact=True)).to_have_count(0)
        search.fill('')
        with page.expect_response(lambda r: r.url.endswith('/search')):
            search.press('Enter')
        page.reload()
        expect(search).to_have_value('')
        expect(table.get_by_text('sale', exact=True)).to_be_visible()
        expect(table.get_by_text('stock lot', exact=True)).to_be_visible()

        search.fill('Name: =stock | Name: =sale')
        with page.expect_response(lambda response: (
                response.request.method == 'POST'
                and response.url.endswith('/search'))):
            search.press('Enter')
        expect(table.get_by_text('stock', exact=True)).to_be_visible()
        expect(table.get_by_text('sale', exact=True)).to_be_visible()
        expect(table.get_by_text('stock lot', exact=True)).to_have_count(0)

        search.fill('Name: stock;sale')
        with page.expect_response(lambda response: (
                response.request.method == 'POST'
                and response.url.endswith('/search'))):
            search.press('Enter')
        expect(table.get_by_text('stock', exact=True)).to_be_visible()
        expect(table.get_by_text('sale', exact=True)).to_be_visible()
        expect(table.get_by_text('stock lot', exact=True)).to_have_count(0)

        search.fill('ID: =%d' % self.stock_id)
        with page.expect_response(lambda response: (
                response.request.method == 'POST'
                and response.url.endswith('/search'))):
            search.press('Enter')
        expect(table.get_by_text('stock', exact=True)).to_be_visible()
        expect(table.get_by_text('sale', exact=True)).to_have_count(0)
        expect(table.locator('.vs-row')).to_have_count(1)
        with page.expect_response(lambda response: (
                response.url.endswith('/search/draft')
                and '010124' in (response.request.post_data or ''))) as draft:
            search.fill('Created at: >=010124')
        self.assertEqual(draft.value.status, 200)
        suggestion = page.locator('.vs-search-completion').get_by_role(
            'option', name='"Created at": >=01/01/2024', exact=True)
        expect(suggestion).to_be_visible()
        search.press('ArrowDown')
        expect(suggestion).to_be_focused()
        page.keyboard.press('Enter')
        expect(search).to_have_value('"Created at": >=01/01/2024')

        filters = page.locator('details.vs-filter-popup')
        filters.locator('summary').click()
        start = filters.get_by_label('Created at (From)', exact=True)
        end = filters.get_by_label('Created at (To)', exact=True)
        start.fill('1/2/20 9:5')
        start.blur()
        expect(start).to_have_value('01/02/2020 09:05:00')
        end.fill('31-12-2060')
        end.press('d')
        expect(end).to_have_value('01/01/2061 00:00:00')
        filters.get_by_role('button', name='Find').click()
        expect(table.get_by_text('sale', exact=True)).to_be_visible()
        expect(search).to_have_value(
            '"Created at": >="01/02/2020 09:05:00" "Created at": <=01/01/2061')
        filters.locator('summary').click()
        expect(start).to_have_value('01/02/2020 09:05:00')
        expect(end).to_have_value('01/01/2061 00:00:00')
        start.fill('')
        start.blur()
        expect(start).to_have_attribute('data-temporal-value', '')
        self.assertEqual(failed_searches, [])
