from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.cassini.widgets import WidgetRenderer


class TestRelationHistory(WebTestCase):
    modules = ['cassini']

    def test_revision(self):
        with Transaction().start(self.database, 1) as transaction:
            Widget = Pool().get('cassini.test.widget')
            record, = Widget.create([{'char_value': 'Before'}])
            timestamp = record.create_date
            transaction.commit()
        with Transaction().start(self.database, 1) as transaction:
            Widget.write([Widget(record.id)], {'char_value': 'After'})
            transaction.commit()
        with Transaction().start(self.database, 1):
            tab = {'model': Widget.__name__}
            fields = Widget.fields_get(['many2one_value', 'one2many_value'])
            for definition in fields.values():
                definition.update(relation=Widget.__name__, datetime_field='datetime_value')
            view = {'fields': fields}
            values = {'many2one_value': record.id,
                'many2one_value.': {'rec_name': 'After'},
                'one2many_value': [record.id]}
            cache = {'x2many_names': {Widget.__name__: {record.id: 'After'}}}
            for when, label in [(timestamp, 'Before'), (None, 'After')]:
                values['datetime_value'] = when
                renderer = WidgetRenderer(tab, {'values': values}, view, render_cache=cache)
                self.assertEqual(renderer.display('many2one_value', text_only=True), label)
                self.assertIn(label, renderer.display('one2many_value', text_only=True))
                self.assertEqual(renderer.states(fields['one2many_value'], {})[0], bool(when))
