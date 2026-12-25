from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.cassini.widgets import WidgetRenderer
from trytond.modules.voyager.tests.tools import browser


class TestSelectionDomain(WebTestCase):
    modules = ['cassini']

    @browser()
    def test_domain(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Widget = pool.get('cassini.test.widget')
            Widget.create([{'char_value': 'Draft', 'selection_value': 'draft',
                        'boolean_value': True}])
            view, = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__, 'type': 'form',
                        'data': ('<form><field name="boolean_value"/>'
                            '<field name="selection_value"/></form>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Filtered states', 'res_model': Widget.__name__,
                        'domain': ('["OR",["boolean_value","=",true],'
                            '["selection_value","=","marked"]]'),
                        'act_window_views': [('create', [
                                    {'view': view.id, 'sequence': 1}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Filtered states', 'action': str(action)}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Filtered states', exact=True).click()
        draft = page.locator('[data-field="selection_value"] option[value="draft"]')
        expect(draft).to_be_enabled()
        page.locator('[data-field="boolean_value"] input[type="checkbox"]').uncheck()
        expect(draft).to_be_disabled()
        expect(page.locator('[data-field="selection_value"] select')).to_have_value('draft')
        expect(page.locator('[data-field="selection_value"] option[value="marked"]')).to_be_enabled()

    def test_reference(self):
        with Transaction().start(self.database, 1):
            model = 'cassini.test.widget'
            definition = Pool().get(model).fields_get(['reference_value'])['reference_value']
            definition['selection'] = [('res.user', 'User'), ('res.group', 'Group')]
            renderer = WidgetRenderer({'model': model, 'domain': [
                        ('reference_value.id', '=', 4, 'res.group')]},
                {'values': {}}, {'fields': {'reference_value': definition}})
            self.assertEqual(renderer.selection(definition), [('res.group', 'Group')])
            self.assertEqual(renderer.relation_domain(dict(definition, relation='res.group')),
                [['id', '=', 4]])

            # The screen restricts candidate groups even without a domain
            # on the field. An OR only applies while its other branch fails.
            fields = Pool().get(model).fields_get(['many2one_value', 'boolean_value'])
            relation = fields['many2one_value']
            constraint = ('many2one_value', '=', 4)
            for domain, flag, expected, locked in [
                    ([constraint], False, [['id', '=', 4]], True),
                    (['OR', constraint, ('boolean_value', '=', True)],
                        False, [['id', '=', 4]], False),
                    (['OR', constraint, ('boolean_value', '=', True)], True, [], False)]:
                renderer = WidgetRenderer({'model': model, 'domain': domain},
                    {'values': {'many2one_value': 4, 'boolean_value': flag}},
                    {'fields': fields})
                self.assertEqual(renderer.relation_domain(relation), expected)
                self.assertEqual(renderer.states(relation, {})[0], locked)
