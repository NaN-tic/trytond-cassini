from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.cassini.widgets import WidgetRenderer
from trytond.modules.voyager.tests.tools import browser


class TestPysonStates(WebTestCase):
    modules = ['cassini']
    timeout = 15000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Menu = pool.get('ir.ui.menu')
            View = pool.get('ir.ui.view')
            PysonState = pool.get('cassini.test.pyson_state')

            record, = PysonState.create([{
                        'street_number_value': '12',
                        'street_area_value': 'Central',
                        }])
            view, = View.create([{
                        'model': 'cassini.test.pyson_state',
                        'type': 'form',
                        'data': (
                            '<form col="2">'
                            '<label name="street_value"/>'
                            '<field name="street_value"/>'
                            '<label name="street_name_value"/>'
                            '<field name="street_name_value"/>'
                            '<label name="street_number_value"/>'
                            '<field name="street_number_value"/>'
                            '<label name="street_area_value"/>'
                            '<field name="street_area_value"/>'
                            '</form>'),
                        }])
            action, = ActionWindow.create([{
                        'name': 'Cassini PYSON States',
                        'res_model': 'cassini.test.pyson_state',
                        'domain': '[["id", "=", %d]]' % record.id,
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': action.id,
                        }])
            Menu.create([{
                        'name': 'Cassini PYSON States',
                        'action': str(action),
                        }])
            PysonState.create([{
                        'street_unstructured': 'Old street',
                        'street_number_value': '42',
                        'street_name_value': 'Old',
                        'street_area_value': 'West',
                        }, {
                        'street_unstructured': 'Other street',
                        'street_number_value': '43',
                        'street_area_value': 'West',
                        }])
            for label, editable in [('Addresses', ''), ('Edit addresses', ' editable="1"')]:
                view, = pool.get('ir.ui.view').create([{
                            'model': PysonState.__name__, 'type': 'tree',
                            'data': (
                                f'<tree{editable}>'
                                '<field name="street_unstructured"/>'
                                '<field name="street_name_value">'
                                '<prefix id="street" string="Street:"/>'
                                '</field>'
                                '<field name="street_name_value"/>'
                                '<field name="street_area_value"/>'
                                '</tree>'),
                            }])
                action, = pool.get('ir.action.act_window').create([{
                            'name': label, 'res_model': PysonState.__name__,
                            'domain': '[["street_area_value", "=", "West"]]',
                            'order': '[["street_number_value", "ASC"]]',
                            'act_window_views': [('create', [{
                                            'sequence': 1, 'view': view.id}])],
                            }])
                pool.get('ir.ui.menu').create([{'name': label, 'action': str(action)}])
            transaction.commit()

    def test_editable_state(self):
        with Transaction().start(self.database, 1):
            renderer = WidgetRenderer(
                {'model': 'cassini.test.pyson_state'}, {}, {})
            definition = {'states': '{"editable": false}'}
            self.assertTrue(renderer.states(definition, {})[0])
            definition['states'] = '{"editable": true}'
            self.assertFalse(renderer.states(definition, {})[0])
            self.assertTrue(renderer.states(definition, {'readonly': '1'})[0])
            definition['states'] = '{"readonly": true, "editable": true}'
            self.assertTrue(renderer.states(definition, {})[0])
            self.assertTrue(renderer.states(definition, {'readonly': '0'})[0])
            self.assertTrue(renderer.states({}, {'states': '{"editable": false}'})[0])
            self.assertTrue(renderer.states({'readonly': True}, {'readonly': '0'})[0])

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role(
            'button', name='Cassini PYSON States', exact=True).click()

        street = page.locator(
            '[data-field="street_value"] textarea')
        expect(page.locator(
            '[data-field="street_name_value"]')).to_be_visible()
        expect(page.locator(
            '[data-field="street_number_value"] input')).to_be_enabled()
        number_label = page.get_by_text('Street Number', exact=True)
        expect(number_label).to_have_css('font-weight', '700')
        self.assertIsNone(page.locator(
            '[data-field="street_area_value"] input').get_attribute(
                'required'))
        street_name = page.locator(
            '[data-field="street_name_value"] input')
        with page.expect_response(
                lambda response: '/field/street_name_value' in response.url):
            street_name.fill('Named Street')
            street_name.blur()
        street.fill('Main Street')
        with page.expect_response(
                lambda response: '/field/street_value' in response.url):
            street.blur()
        expect(page.locator(
            '[data-field="street_name_value"]')).to_be_visible()
        expect(page.locator(
            '[data-field="street_number_value"] input')).to_be_disabled()
        expect(number_label).to_have_css('font-weight', '400')
        expect(page.locator(
            '[data-field="street_area_value"] input')).to_have_attribute(
                'required', 'required')
        expect(page.get_by_text(
            'Street Area', exact=True)).to_have_css('font-weight', '700')
        street_name = page.locator(
            '[data-field="street_name_value"] input')
        with page.expect_response(
                lambda response: '/field/street_name_value' in response.url):
            street_name.fill('')
            street_name.blur()
        expect(page.locator(
            '[data-field="street_name_value"]')).to_be_hidden()
        expect(page.get_by_text('Street Name', exact=True)).to_be_hidden()

        area = page.locator('[data-field="street_area_value"] input')
        area.fill('')
        save = page.get_by_role('button', name='Save', exact=True)
        save.click()
        alert = page.get_by_role('alert')
        expect(alert).to_contain_text('Street Area')
        expect(alert).to_be_in_viewport()
        box = alert.bounding_box()
        self.assertAlmostEqual(box['x'] + box['width'] / 2,
            page.viewport_size['width'] / 2, delta=1)
        self.assertLess(box['y'], 60)
        expect(area).to_be_focused()
        expect(street).to_have_value('Main Street')
        alert.get_by_role('button', name='Close').click()
        expect(alert).to_have_count(0)
        save.click()
        expect(alert).to_contain_text('Street Area')
        area.fill('Central')
        expect(alert).to_have_count(0)
        save.click()
        expect(alert).to_have_count(0)
        expect(page.locator('.vs-window-dirty-status')).to_have_count(0)

        page.get_by_role('button', name='Addresses', exact=True).click()
        rows = page.locator('.vs-active-panel .vs-row')
        expect(rows).to_have_count(2)
        expect(rows.first).to_contain_text('Street:')
        expect(rows.last).not_to_contain_text('Street:')
        page.get_by_role('button', name='Edit addresses', exact=True).click()
        names = rows.first.locator('[data-field="street_name_value"] input')
        expect(names).to_have_count(2)
        expect(rows.last.locator('[data-field="street_name_value"]')).to_have_count(0)
        names.last.fill('New')
        expect(names.first).to_have_value('New')
        expect(names.last).to_be_focused()
        names.last.fill('')
        expect(names).to_have_count(0)
        expect(rows.first).not_to_contain_text('Street:')
        unstructured = rows.first.locator('[data-field="street_unstructured"] input')
        expect(unstructured).to_be_focused()
        unstructured.fill('')
        expect(names).to_have_count(2)
        expect(rows.first).to_contain_text('Street:')
        expect(rows.last).not_to_contain_text('Street:')
