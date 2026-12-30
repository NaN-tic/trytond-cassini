import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from proteus import Model
from trytond.modules.cassini.app import RunButton
from trytond.modules.cassini.engine import CassiniEngine
from trytond.modules.company.tests.tools import create_company, get_company
from trytond.pool import Pool
from trytond.tests.test_tryton import drop_db
from trytond.tests.tools import activate_modules
from trytond.transaction import Transaction


class TestSupplierShipment(unittest.TestCase):

    def setUp(self):
        drop_db()
        super().setUp()

    def tearDown(self):
        drop_db()
        super().tearDown()

    def test(self):
        config = activate_modules(['cassini', 'stock'], create_company)
        company = get_company()
        Party = Model.get('party.party')
        Template = Model.get('product.template')
        Unit = Model.get('product.uom')
        Location = Model.get('stock.location')
        Move = Model.get('stock.move')
        supplier = Party(name='Supplier')
        supplier.save()
        unit, = Unit.find([('name', '=', 'Unit')])
        template = Template(name='Product', default_uom=unit, type='goods',
            list_price=Decimal('20'))
        template.save()
        product, = template.products
        source, = Location.find([('code', '=', 'SUP')])
        target, = Location.find([('code', '=', 'IN')])
        move = Move(product=product, unit=unit, quantity=1,
            from_location=source, to_location=target, company=company,
            unit_price=Decimal('10'), currency=company.currency)
        move.save()

        with Transaction().start(config.database_name, 1,
                context=config.context) as transaction:
            pool = Pool()
            Shipment = pool.get('stock.shipment.in')
            site, = pool.get('www.site').create([{
                        'name': 'Cassini', 'type': 'cassini',
                        'url': 'http://localhost/'}])
            with transaction.set_context(site=site.id):
                session = pool.get('www.session').new()
            workspace = pool.get('cassini.workspace').get(
                session, pool.get('res.user')(1))
            engine = CassiniEngine(workspace)
            tab = engine._open_window({'res_model': Shipment.__name__,
                    'views': [(None, 'form')]}, {}, {})
            engine.new_record(tab['id'])
            key = tab['current_record']
            engine.update_field(tab['id'], key, 'supplier', supplier.id)
            engine.update_field(tab['id'], key, 'incoming_moves', [move.id])
            self.assertEqual(tab['records'][key]['values']['incoming_moves'],
                [move.id])
            transaction.commit()

            # Receive saves the draft before executing the button. A setter
            # failure after inserting the header must roll back that insert.
            button = SimpleNamespace(engine=engine, tab=tab['id'], record=key,
                button='receive', kind='class', row=False)
            with patch.object(Shipment, 'set_incoming_moves',
                    side_effect=ValueError('Invalid move')):
                response = RunButton.render(button)
            self.assertIn(b'Invalid move', response.data)
            self.assertEqual(Shipment.search([]), [])

            engine = CassiniEngine(workspace)
            engine.save_record(tab['id'], key)
            shipment, = Shipment.search([])
            self.assertEqual([m.id for m in shipment.incoming_moves], [move.id])
            engine.run_button(tab['id'], 'receive', record_key=str(shipment.id))
            shipment, = Shipment.search([])
            self.assertEqual(shipment.state, 'received')
