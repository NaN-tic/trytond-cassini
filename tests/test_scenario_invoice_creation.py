from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.company.tests import create_company, set_company
from trytond.modules.voyager.tests.tools import browser


class TestInvoiceCreation(WebTestCase):
    modules = ['cassini', 'account_invoice']

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            Site = pool.get('www.site')
            if not Site.search([('type', '=', 'cassini')]):
                Site.create([{
                            'name': 'Cassini',
                            'type': 'cassini',
                            'url': 'http://localhost/',
                            }])
            Action = pool.get('ir.action.act_window')
            ModelData = pool.get('ir.model.data')
            with set_company(create_company()):
                pool.get('ir.ui.menu').create([{
                            'name': name,
                            'action': str(Action(ModelData.get_id(
                                        'account_invoice', action))),
                            } for name, action in [
                            ('Bill customers', 'act_invoice_out_form'),
                            ('Bill suppliers', 'act_invoice_in_form')]])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        page.goto(f'{self.base_url}/{self.database}/cassini/')
        page.locator('#username').fill(self.user)
        page.locator('#password').fill(self.password)
        page.get_by_role('button', name='Sign in').click()
        page.locator('[data-panel-option="menu"]').click()
        for menu, invoice_type in [
                ('Bill customers', 'out'), ('Bill suppliers', 'in')]:
            page.get_by_role('button', name=menu, exact=True).click()
            expect(page.locator('.vs-screen')).to_have_attribute(
                'data-view', 'tree')
            page.get_by_role('button', name='New', exact=True).click()
            field = page.locator('.vs-screen [data-field="type"] select').first
            expect(field).to_have_value(invoice_type)
            page.reload()
            expect(field).to_have_value(invoice_type)
