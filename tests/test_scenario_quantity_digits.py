from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.cassini.widgets import WidgetRenderer


class TestQuantityDigits(WebTestCase):
    modules = ['cassini', 'stock']

    def test(self):
        with Transaction().start(self.database, 1):
            pool = Pool()
            get_id = pool.get('ir.model.data').get_id
            unit = get_id('product', 'uom_unit')
            kg = get_id('product', 'uom_kilogram')
            # Stock moves use the same unit-dependent precision as order lines.
            fields = pool.get('stock.move').fields_get(['unit', 'quantity'])
            cache = {}
            for relation, value, expected in [
                    (unit, 2.0, '2'),
                    ((kg, 'Kilogram'), 2.0, '2.00'),
                    (kg, 2.5, '2.50'),
                    (None, 2.5, '2.5')]:
                with self.subTest(unit=relation, value=value):
                    renderer = WidgetRenderer(
                        {'model': 'stock.move'}, {'values': {'unit': relation}},
                        {'fields': fields}, render_cache=cache,
                        language=pool.get('ir.lang').get())
                    self.assertEqual(
                        renderer.format_numeric('quantity', value), expected)
                    if relation == unit:
                        editor, _, _ = renderer.numeric_display(
                            value, 'float', fields['quantity'], {})
                        self.assertEqual(str(editor), '2')
