import unittest

from proteus import Model
from trytond.pool import Pool
from trytond.tests.test_tryton import drop_db
from trytond.tests.tools import activate_modules
from trytond.transaction import Transaction

from trytond.modules.cassini.app import store_relation_values
from trytond.modules.cassini.engine import CassiniEngine


class TestNestedRelations(unittest.TestCase):

    def setUp(self):
        drop_db()
        super().setUp()

    def tearDown(self):
        drop_db()
        super().tearDown()

    def test(self):
        config = activate_modules('cassini')
        model = 'cassini.test.tree.node'
        Node = Model.get(model)
        root = Node(name='Root')
        branch = root.children.new(name='Branch')
        for name in ['First', 'Second', 'Third', 'Fourth', 'Detached']:
            branch.children.new(name=name)
        root.save()
        branch, = root.children
        leaves = {leaf.name: leaf.id for leaf in branch.children}
        with Transaction().start(config.database_name, 1) as transaction:
            pool = Pool()
            site, = pool.get('www.site').create([{
                        'name': 'Cassini', 'type': 'cassini',
                        'url': 'http://localhost/'}])
            with transaction.set_context(site=site.id):
                session = pool.get('www.session').new()
            workspace = pool.get('cassini.workspace').get(
                session, pool.get('res.user')(1))
            engine = CassiniEngine(workspace)
            form, = pool.get('ir.ui.view').create([{
                        'model': model, 'type': 'form',
                        'data': '<form><field name="name"/><field name="children"/></form>'}])
            parent = engine._open_window({'res_model': model,
                    'views': [(form.id, 'form')], 'res_id': root.id}, {}, {})
            key = str(branch.id)
            origin = {'tab': parent['id'], 'record': str(root.id),
                'field': 'children', 'item': key, 'parent_field': 'parent',
                'exclude_fields': ['parent'], 'form_view_id': form.id}
            dialog = engine.open_relation_modal(
                parent['id'], model, branch.id, origin=origin)
            rows = [leaves['Third'],
                {'id': leaves['Fourth'], 'values': {'name': 'Inline'}}]
            record, _ = engine.update_field(dialog['id'], key, 'children', rows)
            record['x2many'] = {'children': {'detached': [str(leaves['Detached'])]}}
            store_relation_values(engine, 'record', dialog, record, 'children', rows)
            engine.save_relation_draft(dialog['id'])

            # Reopen the branch and edit a remaining leaf in a second dialog.
            dialog = engine.open_relation_modal(
                parent['id'], model, branch.id, origin=origin)
            self.assertEqual(dialog['records'][key]['values']['children'], rows)
            leaf_key = str(leaves['Third'])
            leaf_dialog = engine.open_relation_modal(
                dialog['id'], model, leaves['Third'],
                origin=dict(origin, tab=dialog['id'], record=key, item=leaf_key))
            engine.update_field(leaf_dialog['id'], leaf_key, 'name', 'Edited')
            engine.save_relation_draft(leaf_dialog['id'])
            engine.save_relation_draft(dialog['id'])
            self.assertEqual(len(pool.get(model)(branch.id).children), 5)
            self.assertEqual(pool.get(model)(leaves['Third']).name, 'Third')
            engine.save_record(parent['id'], str(root.id))
            transaction.commit()

        branch.reload()
        self.assertEqual({leaf.id: leaf.name for leaf in branch.children}, {
                leaves['Third']: 'Edited', leaves['Fourth']: 'Inline'})
        self.assertIsNone(Node(leaves['Detached']).parent)
        self.assertFalse(Node.find([('id', 'in', [leaves['First'], leaves['Second']])]))
