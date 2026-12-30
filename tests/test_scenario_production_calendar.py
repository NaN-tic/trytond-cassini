import unittest

from trytond.modules.cassini.engine import CassiniEngine
from trytond.modules.cassini.state import decode_value
from trytond.modules.company.tests.tools import create_company
from trytond.pool import Pool
from trytond.tests.test_tryton import drop_db
from trytond.tests.tools import activate_modules
from trytond.transaction import Transaction


class TestProductionCalendar(unittest.TestCase):

    def setUp(self):
        drop_db()
        super().setUp()

    def tearDown(self):
        drop_db()
        super().tearDown()

    def test(self):
        config = activate_modules(['cassini', 'production'], create_company)
        with Transaction().start(config.database_name, 1,
                context=config.context) as transaction:
            pool = Pool()
            site, = pool.get('www.site').create([{
                        'name': 'Cassini', 'type': 'cassini',
                        'url': 'http://localhost/'}])
            with transaction.set_context(site=site.id):
                session = pool.get('www.session').new()
            workspace = pool.get('cassini.workspace').get(
                session, pool.get('res.user')(1))
            engine = CassiniEngine(workspace)
            tab = engine._open_window({
                    'res_model': 'production',
                    'views': [(None, 'calendar'), (None, 'form')],
                    }, {}, {})
            today = pool.get('ir.date').today()
            self.assertEqual(tab['view_type'], 'calendar')
            draft = engine.new_record(tab['id'])
            engine.update_field(tab['id'], draft['key'], 'planned_start_date', today)
            self.assertEqual(tab['view_type'], 'form')
            self.assertTrue(draft['new'])
            values = decode_value(draft['values'])
            self.assertEqual(values['planned_start_date'], today)
            self.assertIsNone(values.get('product'))
