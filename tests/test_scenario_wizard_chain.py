from unittest.mock import patch

from trytond.pool import Pool
from trytond.pyson import Eval, PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.engine import CassiniEngine
from trytond.modules.cassini.tests.tools import WebTestCase


class TestWizardChain(WebTestCase):
    modules = ['cassini']

    def test_chain(self):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            site, = pool.get('www.site').search([('type', '=', 'cassini')], limit=1)
            with transaction.set_context(site=site.id):
                session = pool.get('www.session').new()
            workspace = pool.get('cassini.workspace').get(session, pool.get('res.user')(1))
            engine = CassiniEngine(workspace)
            Wizard = pool.get('www.uri.builder', type='wizard')
            Report = pool.get('ir.model.graph', type='report')
            wizard = {'type': 'ir.action.wizard', 'id': 42, 'wiz_name': Wizard.__name__}
            window = {'type': 'ir.action.act_window', 'res_model': 'res.user',
                'pyson_domain': PYSONEncoder().encode([('id', '=', Eval('active_id'))])}
            report = {'type': 'ir.action.report', 'id': 44, 'report_name': Report.__name__}
            url = {'type': 'ir.action.url', 'url': 'https://example.org/'}
            source = {'model': 'www.site', 'id': site.id, 'ids': [site.id]}
            user = {'model': 'res.user', 'id': 1, 'ids': [1]}
            contexts = []

            def execute(session, data, state):
                context = Transaction().context
                contexts.append(tuple(context[k] for k in (
                            'action_id', 'active_model', 'active_id', 'active_ids', 'scope')))
                if context['action_id'] == 42:
                    return {'actions': [(dict(wizard, id=43), user),
                            (report, source), (window, user)]}
                return {'actions': [(report, user), (url, {})]}

            with (patch.object(Wizard, 'execute', side_effect=execute),
                    patch.object(Wizard, 'delete', return_value=None)):
                tab = engine.open_action(wizard, source, {'scope': 'test', 'active_id': 999})
            self.assertEqual(contexts, [(42, 'www.site', site.id, [site.id], 'test'),
                    (43, 'res.user', 1, [1], 'test')])
            self.assertEqual(engine.interface.tabs, [tab])
            self.assertEqual(tab['record_order'], ['1'])
            self.assertEqual(tab['context']['scope'], 'test')
            self.assertEqual(engine.open_urls, [url['url']])
            self.assertEqual(len(engine.pending_downloads), 2)

            def render(ids, data):
                self.assertEqual(Transaction().context['scope'], 'test')
                self.assertEqual(Transaction().context['active_ids'], ids)
                self.assertEqual(data['action_id'], report['id'])
                return 'txt', data['model'].encode(), False, 'Result'

            with patch.object(Report, 'execute', side_effect=render):
                self.assertEqual([engine.download_report(key).data
                        for key in engine.pending_downloads], [b'res.user', b'www.site'])

            # If a step still has a view, closing its child must reactivate
            # that step with the original context and draft still available.
            fields_view = pool.get('res.group').fields_view_get(view_type='form')
            step = {'view': {'fields_view': fields_view, 'state': 'start',
                    'values': {'name': 'In progress'}}}
            with (patch.object(Wizard, 'execute', side_effect=[
                        dict(step, actions=[(dict(wizard, id=43), user)]), step]),
                    patch.object(Wizard, 'delete', return_value=None)):
                parent = engine.open_action(wizard, source, {'scope': 'test'})
                child = engine.interface.active_tab
                self.assertEqual(child['context']['active_model'], 'res.user')
                self.assertEqual(child['context']['action_id'], 43)
                engine.close_tab(child['id'])
                self.assertIs(engine.interface.active_tab, parent)
                self.assertEqual(parent['context']['active_model'], 'www.site')
                self.assertEqual(parent['context']['action_id'], 42)
                self.assertEqual(parent['values']['name'], 'In progress')
                engine.close_tab(parent['id'])

            # A form button passes the embedded selection to the first step.
            Widget = pool.get('cassini.test.widget')
            record, = Widget.create([{'char_value': 'Selection',
                        'one2many_value': [('create', [
                                {'name': 'First'}, {'name': 'Second'},
                                {'name': 'Third'}])]}])
            form, = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__, 'type': 'form',
                        'data': '<form><field name="one2many_value"/></form>'}])
            tab = engine._open_window({'res_model': Widget.__name__,
                    'views': [(form.id, 'form')], 'res_id': record.id}, {}, {})
            key = str(record.id)
            ids = [line.id for line in record.one2many_value]
            selections = []

            def open_step(session, data, state):
                selections.append(Transaction().context['selected_relations'])
                return step

            with (patch.object(Widget, 'mark', return_value=wizard),
                    patch.object(Wizard, 'execute', side_effect=open_step),
                    patch.object(Wizard, 'delete', return_value=None)):
                for selected in (None, [str(i) for i in ids[1:]], []):
                    if selected is not None:
                        tab['records'][key]['x2many'] = {
                            'one2many_value': {'selected': selected}}
                    engine.run_button(tab['id'], 'mark', record_key=key)
                    child = engine.interface.active_tab
                    self.assertNotIn('selected_relations', child['context'])
                    engine.close_tab(child['id'])
            self.assertEqual(selections, [{'one2many_value': ids[:1]},
                    {'one2many_value': ids[1:]}, {}])
