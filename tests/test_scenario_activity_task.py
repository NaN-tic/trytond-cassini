import unittest
from datetime import datetime
from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


@unittest.skipUnless(
    {'project_activity', 'project_contact', 'project_role',
        'electronic_mail_activity'} <= set(get_modules()),
    'Requires project activity, contacts, roles and activity mail')
class TestActivityTask(WebTestCase):
    modules = ['cassini', 'project_activity', 'project_contact', 'project_role',
        'electronic_mail_activity']
    timeout = 20000

    @browser()
    def test(self, page: Page):
        from trytond.modules.company.tests import create_company, create_employee

        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            company = create_company()
            employee = create_employee(company)
            User = pool.get('res.user')
            User.write([User(1)], {
                    'companies': [('add', [company.id])], 'company': company.id,
                    'employees': [('add', [employee.id])], 'employee': employee.id,
                    })
            with transaction.set_context(
                    company=company.id, employee=employee.id):
                party, = pool.get('party.party').create([{'name': 'Customer'}])
                kind, = pool.get('activity.type').create([{'name': 'Team meeting'}])
                Work = pool.get('project.work')
                workflow, = pool.get('project.work.workflow').create([{
                            'name': 'Task', 'lines': [('create', [
                                        {'status': Work.default_status()}])],
                            }])
                tracker, = pool.get('project.work.tracker').create([{
                            'name': 'Task', 'workflow': workflow.id}])
                Activity = pool.get('activity.activity')
                now = datetime.now().replace(microsecond=0)
                activity, = Activity.create([{
                            'activity_type': kind.id,
                            'subject': 'New task from meeting',
                            'date': now.date(), 'dtstart': now, 'party': party.id,
                            'employee': employee.id, 'company': company.id,
                            }])
            pool.get('ir.ui.view').create([{
                        'model': Work.__name__,
                        'inherit': pool.get('ir.model.data').get_id(
                            'project', 'work_view_form'),
                        'data': ('<data><xpath expr="/form/field[@name=\'name\']" '
                            'position="after"><field name="activity_type"/>'
                            '<field name="activity_text"/></xpath></data>'),
                        }])
            view, = pool.get('ir.ui.view').create([{
                        'model': Activity.__name__, 'type': 'form',
                        'data': ('<form><field name="subject"/>'
                            '<field name="resource"/><field name="party"/>'
                            '<field name="contacts" mode="tree"/>'
                            '<button name="create_resource"/></form>'),
                        }])
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'Meeting', 'res_model': Activity.__name__,
                        'act_window_views': [('create', [{'view': view.id}])],
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'Meeting', 'action': str(action)}])
            transaction.commit()

        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Meeting', exact=True).click()
        # A new contact defaults its company and receives its display name.
        contacts = page.locator('[data-field="contacts"]')
        with page.expect_response('**/x2many/new') as response:
            contacts.get_by_role('button', name='New', exact=True).click()
        self.assertTrue(response.value.ok)
        contact = contacts.locator('.vs-x2many-row [data-relation-input]')
        contact.fill('Pam')
        with page.expect_response('**/field/contacts/x2many/*/field/party'):
            contacts.get_by_role('option', name='Pam Beesly').click()
        # The live value changes before the server replaces the contact row.
        expect(contact).to_have_attribute('value', 'Pam Beesly')
        expect(contact).to_have_value('Pam Beesly')
        with page.expect_response('**/records/save'):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1) as transaction:
            with transaction.set_context(company=company.id, companies=[company.id]):
                saved, = Activity(activity.id).contacts
                self.assertEqual(saved.company.id, company.id)
                self.assertEqual(saved.party.name, 'Pam Beesly')

        page.get_by_role('button', name='Create Resource', exact=True).click()
        # NaN-tic supplies the task tracker from the wizard.
        with patch.dict(Work._defaults, tracker=lambda: tracker.id):
            with page.expect_response('**/wizard/open_task') as response:
                page.locator('.vs-wizard .vs-dialog-actions').get_by_text(
                    'Next', exact=True).click()
        self.assertTrue(response.value.ok)
        expect(page.locator('.vs-wizard')).to_have_count(0)
        expect(page.locator(
            '.vs-screen [data-field="name"] input')).to_have_value(
                'New task from meeting')
        with Transaction().start(self.database, 1):
            task = Activity(activity.id).resource
            self.assertEqual(task.name, 'New task from meeting')
            title = task.rec_name

        # Save while the description still has focus.
        activity_type = page.locator(
            '[data-field="activity_type"] [data-relation-input]')
        activity_type.fill('Team meeting')
        with page.expect_response('**/field/activity_type'):
            page.get_by_role('option', name='Team meeting', exact=True).click()
        description = page.locator('[data-field="activity_text"] textarea')
        description.fill('Follow-up meeting')
        with page.expect_response('**/records/save'):
            description.press('Control+s')
        expect(activity_type).to_have_value('')
        expect(description).to_have_value('')
        with Transaction().start(self.database, 1):
            follow_up, = Activity.search([
                    ('resource', '=', str(task)),
                    ('description', '=', 'Follow-up meeting'),
                    ])
            self.assertEqual(follow_up.activity_type.id, kind.id)

        page.get_by_role('tab', name='Meeting', exact=True).click()
        expect(page.locator(
            '[data-field="resource"] [data-relation-input]')).to_have_value(title)

        # Reuse the same task instead of creating another one.
        resource = page.locator('[data-field="resource"]')
        resource.locator('[data-reference-model]').select_option('')
        expect(resource.locator('[data-relation-hidden]')).to_have_value('')
        with page.expect_response('**/records/save'):
            page.get_by_role('button', name='Save', exact=True).click()

        # Like NaN-tic, populate the readonly One2Many from a search.
        def suggest_tasks(start):
            start.tasks = Work.search([('party', '=', start.party.id),
                    ('type', '=', 'task')])

        with Transaction().start(self.database, 1):
            Start = Pool().get('activity.create_resource.start')
        with patch.object(Start, 'on_change_party', suggest_tasks, create=True):
            page.get_by_role('button', name='Create Resource', exact=True).click()
            wizard = page.locator('.vs-wizard')
            rows = wizard.locator('[data-field="tasks"] .vs-row')
            expect(rows).to_have_count(1)
            expect(rows).to_contain_text('New task from meeting')
        entry = wizard.locator('[data-field="task"] [data-relation-input]')
        entry.fill('New task from meeting')
        with page.expect_response('**/wizard/field/task'):
            wizard.get_by_role('option', name=title, exact=True).click()
        # The click sets the live value before HTMX replaces the field.
        expect(entry).to_have_attribute('value', title)
        expect(entry).to_have_value(title)
        with page.expect_response('**/wizard/open_task') as response:
            wizard.locator('.vs-dialog-actions').get_by_text(
                'Next', exact=True).click()
        self.assertTrue(response.value.ok)
        expect(wizard).to_have_count(0)
        with Transaction().start(self.database, 1):
            self.assertEqual(Activity(activity.id).resource.id, task.id)
