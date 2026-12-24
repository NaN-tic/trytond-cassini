from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.pyson import Eval, PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestNotebookLazyLoading(WebTestCase):
    modules = ['cassini']

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Menu = pool.get('ir.ui.menu')
            View = pool.get('ir.ui.view')
            Widget = pool.get('cassini.test.widget')

            group, = pool.get('res.group').create([{'name': 'Notebook reviewer'}])
            Widget.create([{'char_value': 'Notebook record', 'many2one_value': group.id}])
            states = PYSONEncoder().encode({'invisible': ~Eval('boolean_value')})
            form_view, = View.create([{
                        'model': 'cassini.test.widget',
                        'type': 'form',
                        'data': (
                            '<form>'
                            '<field name="char_value"/>'
                            '<field name="boolean_value"/>'
                            '<notebook>'
                            '<page id="first" string="First">'
                            '<separator id="initial" '
                            'string="Initial Page Content"/>'
                            '</page>'
                            '<page id="more" string="More" col="6">'
                            '<separator id="lazy" '
                            'string="Lazy Page Content"/>'
                            '<newline/>'
                            '<separator id="approval" string="Approval" colspan="6"/>'
                            '<label name="many2one_value"/>'
                            '<field name="many2one_value"/>'
                            '<label name="readonly_url_value"/>'
                            '<field name="readonly_url_value" widget="url"/>'
                            '</page>'
                            f"<page id='extra' string='Extra' states='{states}'>"
                            '<separator id="extra_content" string="Extra Content"/>'
                            '</page>'
                            '</notebook>'
                            '</form>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini Lazy Notebook',
                        'res_model': 'cassini.test.widget',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': form_view.id,
                        'act_window': action.id,
                        }])
            Menu.create([{
                        'name': 'Cassini Lazy Notebook',
                        'action': str(action),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role(
            'button', name='Cassini Lazy Notebook', exact=True).click()

        notebook = page.locator('.vs-notebook')
        first_tab = notebook.get_by_role('tab', name='First', exact=True)
        more_tab = notebook.get_by_role('tab', name='More', exact=True)
        more_page = notebook.locator(
            '[role="tabpanel"][data-notebook-page="1"]')
        expect(first_tab).to_have_attribute('aria-selected', 'true')
        expect(more_tab).to_have_attribute('aria-selected', 'false')
        expect(more_page).to_be_hidden()
        expect(more_page.get_by_text(
            'Lazy Page Content', exact=True)).to_have_count(0)
        expect(more_page.locator(
            '[hx-get][hx-trigger="intersect"]')).to_have_count(1)
        expect(more_page.locator(
            '[role="status"][aria-label="Loading"]')).to_have_count(1)
        toggle = page.locator('[data-field="boolean_value"] input[type="checkbox"]')
        extra_tab = notebook.get_by_role('tab', name='Extra', exact=True)
        expect(extra_tab).to_have_count(0)
        toggle.check()
        expect(extra_tab).to_be_visible()
        extra_tab.click()
        expect(notebook.get_by_text('Extra Content', exact=True)).to_be_visible()
        first_tab.click()
        toggle.uncheck()
        expect(extra_tab).to_have_count(0)
        expect(first_tab).to_have_attribute('aria-selected', 'true')
        page.evaluate(
            'window.__cassiniNotebookScreen = '
            'document.querySelector(".vs-screen")')
        notebook_requests = []
        page.on('request', lambda request: (
                notebook_requests.append(request)
                if '/notebook/' in request.url else None))

        with page.expect_response(
                lambda response: response.url.endswith(
                    '/content')) as lazy_response:
            more_tab.click()
        self.assertEqual(lazy_response.value.request.method, 'GET')
        self.assertEqual(len([
                    request for request in notebook_requests
                    if '/page/1' in request.url]), 1)
        expect(more_tab).to_have_attribute('aria-selected', 'true')
        expect(first_tab).to_have_attribute('aria-selected', 'false')
        expect(more_page).to_be_visible()
        expect(more_page.get_by_text(
            'Lazy Page Content', exact=True)).to_be_visible()
        expect(more_page.locator('[data-url-input]')).to_have_value(
            'https://readonly.example.test')
        self.assertTrue(page.evaluate(
            'window.__cassiniNotebookScreen === '
            'document.querySelector(".vs-screen")'))

        with page.expect_response(
                lambda response: response.url.endswith('/page/0')):
            first_tab.click()
        self.assertEqual(len([
                    request for request in notebook_requests
                    if '/page/0' in request.url]), 1)
        expect(first_tab).to_have_attribute('aria-selected', 'true')
        expect(more_page).to_be_hidden()

        # Reopening an already loaded page only changes the active tab.
        with page.expect_response(
                lambda response: response.url.endswith('/page/1')) as reopened:
            more_tab.click()
        self.assertEqual(reopened.value.request.method, 'POST')
        expect(more_page.get_by_text(
            'Lazy Page Content', exact=True)).to_be_visible()
        with page.expect_response(
                lambda response: response.url.endswith('/page/0')):
            first_tab.click()
        self.assertEqual(sum(request.method == 'GET'
            for request in notebook_requests), 1)

        page.reload()
        page.route('**/notebook/*/page/1/content', lambda route: route.fulfill(
                status=200, headers={'HX-Reswap': 'none'}, body=''), times=1)
        more_tab.click()
        retry = more_page.get_by_role('button', name='Retry', exact=True)
        expect(retry).to_be_visible()
        expect(more_page.get_by_role('status')).to_have_count(0)
        retry.click()
        expect(more_page.get_by_text(
            'Lazy Page Content', exact=True)).to_be_visible()

        # Empty cells above the separator must stay empty after a partial update.
        reviewer = more_page.locator('[data-field="many2one_value"]')
        entry = reviewer.locator('[data-relation-input]')
        expect(entry).to_have_value('Notebook reviewer')
        position = 'el => [getComputedStyle(el).gridColumn, getComputedStyle(el).gridRow]'
        initial = reviewer.evaluate(position)
        clear = reviewer.get_by_role('button', name='Clear the field')
        clear.click()
        expect(reviewer.locator('[data-relation-clear]')).to_have_count(0)
        expect(entry).to_have_value('')
        self.assertEqual(reviewer.evaluate(position), initial)
        # Leave too little room for the suggestions below the input.
        box = entry.bounding_box()
        page.set_viewport_size(dict(page.viewport_size,
                height=int(box['y'] + box['height'] + 12)))
        entry.fill('Notebook rev')
        choices = reviewer.get_by_role('listbox')
        expect(choices).to_be_in_viewport()
        popup = choices.bounding_box()
        self.assertGreaterEqual(popup['y'], 0)
        self.assertLessEqual(popup['y'] + popup['height'], entry.bounding_box()['y'])
        reviewer.get_by_role('option', name='Notebook reviewer').click()
        expect(clear).to_be_visible()
        expect(entry).to_have_value('Notebook reviewer')
        self.assertEqual(reviewer.evaluate(position), initial)
