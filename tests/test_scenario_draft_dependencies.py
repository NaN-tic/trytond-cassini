from decimal import Decimal
from unittest.mock import patch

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

            # Both deferred methods must see the updated sequence but
            # the original amount, just like separate calls in Sao.
            fields = {
                'sequence': {'on_change_with': ['name']},
                'amount': {'on_change_with': ['name', 'sequence']},
                'image_url': {'on_change_with': ['name', 'sequence', 'amount']},
                'parent': {'on_change_with': ['amount']},
                }
            record = Node(name='Line', sequence=1, amount=Decimal(5))
            with (patch.object(Node, 'on_change_with_sequence',
                        lambda line: 2, create=True),
                    patch.object(Node, 'on_change_with_amount',
                        lambda line: line.amount * line.sequence, create=True),
                    patch.object(Node, 'on_change_with_image_url',
                        lambda line: f'{line.sequence}/{line.amount}', create=True)):
                CassiniEngine.apply_on_change_with(record, {'fields': fields}, ['name'])
            self.assertEqual(record.amount, Decimal(10))
            self.assertEqual(record.image_url, '2/5')
