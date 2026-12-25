from unittest.mock import patch

from trytond.exceptions import ConcurrencyException
from trytond.pool import Pool
from trytond.rpc import RPC
from trytond.transaction import Transaction

from trytond.modules.cassini.engine import CassiniEngine
from trytond.modules.cassini.tests.tools import WebTestCase


class TestConcurrentEdits(WebTestCase):
    modules = ['cassini']

    def test_edit(self):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Widget = pool.get('cassini.test.widget')
            Workspace = pool.get('cassini.workspace')
            site, = pool.get('www.site').search([('type', '=', 'cassini')], limit=1)
            with transaction.set_context(site=site.id):
                session = pool.get('www.session').new()
            workspace = Workspace.get(session, pool.get('res.user')(1))
            first, second = Widget.create([{'char_value': 'First'}, {'char_value': 'Second',
                        'one2many_value': [('create', [{'name': 'Original'}])]}])
            line, = second.one2many_value
            Child = pool.get('cassini.test.widget.child')
            form, = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__, 'type': 'form',
                        'data': '<form><field name="one2many_value"/></form>'}])
            view, = pool.get('ir.ui.view').create([{
                        'model': Widget.__name__, 'type': 'tree',
                        'data': ('<tree editable="1" on_write="on_written">'
                            '<field name="char_value"/></tree>')}])
            engine = CassiniEngine(workspace)
            action = {'res_model': Widget.__name__, 'views': [(view.id, 'tree')]}
            source = engine._open_window(action, {}, {})
            other = engine._open_window(action, {}, {}, reuse=False)
            key, sibling = str(first.id), str(second.id)
            parent = engine._open_window({'res_model': Widget.__name__,
                    'views': [(form.id, 'form')], 'res_id': second.id}, {}, {})
            engine.update_field(parent['id'], sibling, 'one2many_value',
                [{'id': line.id, 'values': {'name': 'Local line'}}])
            engine.update_field(source['id'], key, 'char_value', 'Mine')
            transaction.commit()
        with Transaction().start(self.database, 1) as transaction:
            Widget.write([Widget(first.id)], {'char_value': 'Theirs'})
            Child.write([Child(line.id)], {'name': 'Other line'})
            transaction.commit()
        with Transaction().start(self.database, 1):
            engine = CassiniEngine(Workspace(workspace.id))
            with self.assertRaises(ConcurrencyException):
                engine.save_record(source['id'], key)
        with Transaction().start(self.database, 1):
            engine = CassiniEngine(Workspace(workspace.id))
            with self.assertRaises(ConcurrencyException):
                engine.save_record(parent['id'], sibling)
        with Transaction().start(self.database, 1):
            engine = CassiniEngine(Workspace(workspace.id))
            self.assertEqual(Child(line.id).name, 'Other line')
            self.assertEqual(Widget(first.id).char_value, 'Theirs')
            tab = engine.interface.get_tab(source['id'])
            self.assertEqual(tab['records'][key]['values']['char_value'], 'Mine')
            tab['records'][key]['dirty'] = []
            engine.load_tab(tab)
            engine.update_field(tab['id'], key, 'char_value', 'Merged')
            Widget.write([Widget(second.id)], {'char_value': 'Related'})

            def on_written(records):
                self.assertEqual([r.id for r in records], [first.id])
                return [second.id]

            with (patch.dict(Widget.__rpc__, on_written=RPC(instantiate=0)),
                    patch.object(Widget, 'on_written', staticmethod(on_written), create=True)):
                engine.save_record(tab['id'], key)
                refreshed = engine.interface.get_tab(other['id'])
                self.assertEqual(refreshed['records'][sibling]['values']['char_value'], 'Related')
                Widget.write([Widget(second.id)], {'char_value': 'From button'})
                engine.run_button(tab['id'], 'mark', record_key=key)
                self.assertEqual(refreshed['records'][sibling]['values']['char_value'],
                    'From button')
                engine.update_field(other['id'], sibling, 'char_value', 'Keep my draft')
                Widget.write([Widget(second.id)], {'char_value': 'From wizard'})
                engine._reload_wizard_source({'return_tab': tab['id'],
                        'data': {'model': Widget.__name__, 'ids': [first.id]}})
                self.assertEqual(refreshed['records'][sibling]['values']['char_value'],
                    'Keep my draft')
                self.assertEqual(tab['records'][sibling]['values']['char_value'], 'From wizard')
            self.assertEqual(Widget(first.id).char_value, 'Merged')
