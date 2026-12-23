import unittest

from trytond.pool import Pool
from trytond.tests.test_tryton import DB_NAME, activate_module, drop_db
from trytond.transaction import Transaction

from trytond.modules.cassini.widgets import WidgetRenderer


class TestQuantityDigits(unittest.TestCase):

    def test(self):
        drop_db()
        self.addCleanup(drop_db)
        activate_module(['cassini', 'purchase', 'sale'])
        with Transaction().start(DB_NAME, 1):
            pool = Pool()
            get_id = pool.get('ir.model.data').get_id
            unit = get_id('product', 'uom_unit')
            kg = get_id('product', 'uom_kilogram')
            for model in ['purchase.line', 'sale.line']:
                view = {'arch': '<tree/>', 'fields': pool.get(model).fields_get(
                        ['unit', 'quantity'])}
                cache = {}
                for relation, value, expected in [
                        (unit, 2.0, '2'),
                        ((kg, 'Kilogram'), 2.0, '2.00'),
                        (kg, 2.5, '2.50'),
                        (None, 2.5, '2.5')]:
                    with self.subTest(model=model, unit=relation, value=value):
                        renderer = WidgetRenderer(
                            {'model': model}, {'values': {'unit': relation}},
                            view, render_cache=cache, language=pool.get('ir.lang').get())
                        self.assertEqual(
                            renderer.format_numeric('quantity', value), expected)
                        if relation == unit:
                            editor, _, _ = renderer.numeric_display(
                                value, "float", view["fields"]["quantity"], {})
                            self.assertEqual(str(editor), "2")
