from trytond.pool import Pool
from trytond.pyson import Eval, PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.engine import CassiniEngine
from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.cassini.widgets import WidgetRenderer


class TestDraftDependencies(WebTestCase):
    modules = ['cassini']

    def test_draft(self):
        with Transaction().start(self.database, 1):
            Node = Pool().get('cassini.test.tree.node')
            view = {'fields': Node.fields_get()}
            children = view['fields']['children']
            root = WidgetRenderer({'model': Node.__name__},
                {'new': True, 'values': {'name': 'Draft'}}, view)
            child = WidgetRenderer({'model': Node.__name__, 'relation_origin': {
                        'parent_eval': root.parent_eval('children', children)}},
                {'new': True, 'values': {'name': 'Child'}}, view)
            leaf = WidgetRenderer({'model': Node.__name__, 'relation_origin': {
                        'parent_eval': child.parent_eval('children', children)}},
                {'new': True}, view)
            path = '_parent_parent._parent_parent.name'
            self.assertEqual(leaf.evaluate(PYSONEncoder().encode(Eval(path))), 'Draft')
            self.assertEqual(leaf.record_context['parent'], -1)
            record = leaf.dependency_record(['_parent_parent.name', path])
            self.assertEqual(record.parent.name, 'Child')
            self.assertEqual(record.parent.parent.name, 'Draft')

            # A change in the draft schedules direct dependencies only.
            fields = {
                'sequence': {'on_change_with': ['name']},
                'amount': {'on_change_with': ['name', 'sequence']},
                'image_url': {'on_change_with': ['name', 'amount']},
                'parent': {'on_change_with': ['amount']},
                }
            self.assertEqual(CassiniEngine._dependent_fields(
                    {'fields': fields}, ['name']), ['sequence', 'image_url', 'amount'])
