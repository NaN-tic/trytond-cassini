from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

from playwright.sync_api import Page, expect
from trytond.exceptions import UserWarning
from trytond.pool import Pool
from trytond.pyson import Eval, PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser

from trytond.modules.cassini.search import format_timedelta, parse_timedelta
from trytond.modules.cassini.views import parse_architecture
from trytond.modules.cassini.widgets import WidgetRenderer, dict_keys


class TestViewsWidgets(WebTestCase):
    modules = ['cassini']
    timeout = 15000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            Group = pool.get('res.group')
            Lang = pool.get('ir.lang')
            Menu = pool.get('ir.ui.menu')
            ModelData = pool.get('ir.model.data')
            View = pool.get('ir.ui.view')
            Widget = pool.get('cassini.test.widget')
            Currency = pool.get('cassini.test.widget.currency')

            action, = pool.get('ir.action.url').create([{
                        'name': 'Widget action',
                        'url': '/cassini-icons/tryton-link.svg',
                        }])
            pool.get('ir.action.keyword').create([{
                        'keyword': 'form_action',
                        'model': 'cassini.test.widget,-1',
                        'action': action.id,
                        }])
            english, = Lang.search([('code', '=', 'en')])
            Lang.write([english], {'date': '%d/%m/%Y'})

            first_group, second_group, = Group.create([
                    {'name': 'Widget Group One'},
                    {'name': 'Widget Group Two'},
                    ])
            cls.second_group_id = second_group.id
            third_group, = Group.create([{'name': 'Widget Group Zero'}])
            Group.create([{
                        'name': (
                            'Very Long Widget Group Suggestion That Must '
                            'Stay on One Line'),
                        }])
            currency, = Currency.create([{
                        'name': 'Widget Euro',
                        'symbol': '€',
                        }])
            cls.today = date.today()
            cls.now = datetime.combine(cls.today, time(10, 30))
            pool.get('cassini.test.widget.key').create([
                    {'name': 'key', 'string': 'Text key', 'type_': 'char'},
                    {'name': 'excluded', 'string': 'Excluded key', 'type_': 'char'},
                    {'name': 'flag', 'string': 'Flag key', 'type_': 'boolean'},
                    {'name': 'price', 'string': 'Price key', 'type_': 'numeric',
                        'digits': 2},
                    {'name': 'day', 'string': 'Day key', 'type_': 'date'},
                    {'name': 'stamp', 'string': 'Stamp key', 'type_': 'datetime'},
                    {'name': 'shade', 'string': 'Shade key', 'type_': 'color'},
                    {'name': 'qty', 'string': 'Quantity key', 'type_': 'integer',
                        'domain': '[["qty", ">=", 0]]'},
                    {'name': 'ratio', 'string': 'Ratio key', 'type_': 'float',
                        'digits': 3},
                    {'name': 'choice', 'string': 'Single key', 'type_': 'selection',
                        'selection': 'b: Beta\na: Alpha', 'selection_sorted': False},
                    {'name': 'choices', 'string': 'Choices key',
                        'type_': 'multiselection', 'selection': 'b: Beta\na: Alpha'},
                    ])
            Widget.create([
                    {
                        'binary_value': b'binary',
                        'binary_filename': 'binary.txt',
                        'boolean_value': True,
                        'callto_value': '+34930000000',
                        'char_value': 'Widget Alpha',
                        'color_value': '#336699',
                        'currency_value': currency.id,
                        'date_value': cls.today,
                        'datetime_value': cls.now,
                        'dict_value': {'key': 'value'},
                        'document_value': b'document',
                        'document_filename': 'document.txt',
                        'email_value': 'alpha@example.test',
                        'float_value': 3.5,
                        'html_value': '<p>Alpha</p>',
                        'image_value': b'image',
                        'integer_value': 7,
                        'many2many_value': [('add', [
                                    first_group.id, second_group.id, third_group.id])],
                        'many2one_value': first_group.id,
                        'multiselection_value': ('first', 'second'),
                        'monetary_value': Decimal('12.30'),
                        'numeric_value': Decimal('0.20'),
                        'one2many_value': [
                            ('create', [{'name': 'Alpha Child %s' % i}
                                    for i in range(4)])],
                        'one2one_value': first_group.id,
                        'password_value': 'secret',
                        'progress_value': .6525,
                        'pyson_value': '{}',
                        'reference_value': str(first_group),
                        'richtext_value': 'Rich Alpha',
                        'selection_value': 'draft',
                        'sip_value': 'alpha@example.test',
                        'text_value': 'Text Alpha',
                        'time_value': time(10, 30),
                        'timedelta_value': timedelta(hours=2),
                        'timestamp_value': cls.now,
                        'url_value': 'https://example.test/alpha',
                        },
                    {
                        'binary_value': b'beta',
                        'binary_filename': 'beta.txt',
                        'char_value': 'Widget Beta',
                        'password_value': 'beta-secret',
                        'currency_value': currency.id,
                        'date_value': cls.today,
                        'many2one_value': second_group.id,
                        'monetary_value': Decimal('4.50'),
                        'numeric_value': Decimal('0.20'),
                        'one2many_value': [
                            ('create', [
                                    {'name': 'Beta Child One'},
                                    {'name': 'Beta Child Two'},
                                    ])],
                        'one2one_value': second_group.id,
                        'reference_value': str(first_group),
                        'selection_value': 'draft',
                        'time_value': time(10, 30),
                        },
                    {
                        'char_value': 'Widget Gamma',
                        'dict_value': {'key': 'value', 'qty': 3, 'ratio': 0.125,
                            'choice': 'a', 'day': cls.today, 'stamp': cls.now,
                            'shade': '#112233'},
                        'many2many_value': [('add', [third_group.id])],
                        'one2many_value': [('create', [{'name': 'Only child'}])],
                        },
                    ])

            link_action, = ActionWindow.create([{
                        'name': 'Cassini Widget Link',
                        'res_model': 'cassini.test.widget',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ModelData.create([{
                        'module': 'cassini',
                        'fs_id': 'test_widget_link',
                        'model': 'ir.action.act_window',
                        'db_id': link_action.id,
                        'noupdate': True,
                        }])

            View.create([{
                        'model': 'cassini.test.widget.child',
                        'type': 'form',
                        'data': (
                            '<form><field name="name"/>'
                            '<group id="workflow">'
                            '<button name="review" string="Review"/>'
                            '<button name="reopen" string="Reopen"/>'
                            '</group></form>'),
                        }, {
                        'model': 'cassini.test.widget.child',
                        'type': 'tree',
                        'data': (
                            '<tree><field name="widget"/><field name="name"/>'
                            '<button name="review" string="Review"/>'
                            '<button name="reopen" string="Reopen"/>'
                            '</tree>'),
                        }])
            (
                tree_view, form_view, list_form_view, calendar_view,
                scan_view,
                ) = View.create([
                    {
                        'model': 'cassini.test.widget',
                        'type': 'tree',
                        'data': (
                            '<tree>'
                            '<field name="char_value"/>'
                            '<field name="dict_value"/>'
                            '<field name="progress_value" widget="progressbar"/>'
                            '<field name="binary_value" '
                            'filename="binary_filename"/>'
                            '<field name="datetime_value" widget="date"/>'
                            '<field name="datetime_value" widget="time"/>'
                            '<field name="many2one_value"/>'
                            '<field name="many2many_value"/>'
                            '<field name="one2many_value"/>'
                            '<field name="monetary_value"/>'
                            '<field name="numeric_value" factor="100"/>'
                            '<field name="timedelta_value" sum="1"/>'
                            '<field name="selection_value"/>'
                            '<field name="integer_value" optional="1">'
                            '<suffix name="integer_value" string=" units"/>'
                            '</field>'
                            '<field name="boolean_value" tree_invisible="1"/>'
                            '<button name="open_dashboard" string="Dashboard"/>'
                            '<button name="mark" string="Mark"/>'
                            '<button name="mark" string="Hidden Mark" '
                            'tree_invisible="1"/>'
                            '<button name="mark" string="Mark selected" '
                            'multiple="1"/>'
                            '</tree>'),
                        },
                    {
                        'model': 'cassini.test.widget',
                        'type': 'form',
                        'data': (
                            '<form col="6" cursor="char_value">'
                            '<group id="payload" string="Payload" '
                            'expandable="1" col="4">'
                            '<field name="binary_value" widget="binary" '
                            'filename="binary_filename" '
                            'filename_visible="1" colspan="4"/>'
                            '<field name="boolean_value" widget="boolean"/>'
                            '</group>'
                            '<group id="unlimited" string="Unlimited" '
                            'col="-1" colspan="6">'
                            '<label name="callto_value"/>'
                            '<field name="callto_value" widget="callto"/>'
                            '<label name="email_value"/>'
                            '<field name="email_value" widget="email"/>'
                            '</group>'
                            '<label name="char_value"/>'
                            '<field name="char_value" widget="char"/>'
                            '<field name="color_value" widget="color"/>'
                            '<field name="date_value" widget="date"/>'
                            '<field name="datetime_value" widget="datetime"/>'
                            '<field name="dict_value" widget="dict"/>'
                            '<field name="document_value" widget="document" '
                            'filename="document_filename"/>'
                            '<field name="float_value" widget="float"/>'
                            '<field name="html_value" widget="html"/>'
                            '<field name="image_value" widget="image"/>'
                            '<field name="integer_value" widget="integer"/>'
                            '<field name="many2many_value" '
                            'widget="many2many"/>'
                            '<field name="many2one_value" widget="many2one"/>'
                            '<field name="multiselection_value" '
                            'widget="multiselection"/>'
                            '<field name="monetary_value"/>'
                            '<field name="numeric_value" widget="numeric" factor="100"/>'
                            '<field name="one2many_value" widget="one2many" '
                            'colspan="6"/>'
                            '<field name="one2one_value" widget="one2one"/>'
                            '<field name="password_value" widget="password"/>'
                            '<field name="progress_value" '
                            'widget="progressbar"/>'
                            '<field name="pyson_value" widget="pyson"/>'
                            '<field name="reference_value" '
                            'widget="reference"/>'
                            '<field name="richtext_value" widget="richtext"/>'
                            '<field name="selection_value" '
                            'widget="selection"/>'
                            '<field name="sip_value" widget="sip"/>'
                            '<field name="text_value" widget="text"/>'
                            '<field name="time_value" widget="time"/>'
                            '<field name="timedelta_value" '
                            'widget="timedelta"/>'
                            '<field name="timestamp_value"/>'
                            '<field name="url_value" widget="url"/>'
                            '<separator name="email_value" colspan="6"/>'
                            '<notebook colspan="6">'
                            '<page name="char_value">'
                            '<separator name="boolean_value"/>'
                            '</page>'
                            '</notebook>'
                            '<button name="change_character" '
                            'string="Change Character" type="instance" '
                            'icon="tryton-ok"/>'
                            '<group id="links" col="-1" colspan="6">'
                            '<link name="cassini.test_widget_link" '
                            'icon="tryton-open"/>'
                            '<link name="cassini.test_widget_link"/>'
                            '<link name="cassini.test_widget_link"/>'
                            '</group>'
                            '</form>'),
                        },
                    {
                        'model': 'cassini.test.widget',
                        'type': 'list-form',
                        'data': (
                            '<form>'
                            '<field name="char_value"/>'
                            '<field name="selection_value"/>'
                            '</form>'),
                        },
                    {
                        'model': 'cassini.test.widget',
                        'type': 'calendar',
                        'data': (
                            '<calendar dtstart="date_value" mode="month">'
                            '<field name="char_value"/>'
                            '</calendar>'),
                        },
                    {
                        'model': 'cassini.test.widget',
                        'type': 'form',
                        'data': (
                            '<form scan_code="submit" col="2">'
                            '<field name="char_value"/>'
                            '<field name="selection_value"/>'
                            '</form>'),
                        },
                    ])

            (
                widgets_action, list_form_action, calendar_action,
                scan_action,
                ) = (
                ActionWindow.create([
                        {
                            'name': 'Cassini Widget Matrix',
                            'res_model': 'cassini.test.widget',
                            'domain': '[]',
                            'context': '{}',
                            'search_value': '[]',
                            },
                        {
                            'name': 'Cassini List Form',
                            'res_model': 'cassini.test.widget',
                            'domain': '[]',
                            'context': '{}',
                            'search_value': '[]',
                            },
                        {
                            'name': 'Cassini Calendar',
                            'res_model': 'cassini.test.widget',
                            'domain': '[]',
                            'context': '{}',
                            'search_value': '[]',
                            },
                        {
                            'name': 'Cassini Scan Code',
                            'res_model': 'cassini.test.widget',
                            'domain': '[]',
                            'context': '{}',
                            'search_value': '[]',
                            },
                        ]))
            for sequence, view in enumerate((tree_view, form_view), 1):
                ActionWindowView.create([{
                            'sequence': sequence,
                            'view': view.id,
                            'act_window': widgets_action.id,
                            }])
            ActionWindowView.create([
                    {
                        'sequence': 1,
                        'view': list_form_view.id,
                        'act_window': list_form_action.id,
                        },
                    {
                        'sequence': 1,
                        'view': calendar_view.id,
                        'act_window': calendar_action.id,
                        },
                    {
                        'sequence': 1,
                        'view': scan_view.id,
                        'act_window': scan_action.id,
                        },
                    ])
            Menu.create([
                    {
                        'name': 'Cassini Widget Matrix',
                        'action': str(widgets_action),
                        },
                    {
                        'name': 'Cassini List Form',
                        'action': str(list_form_action),
                        },
                    {
                        'name': 'Cassini Calendar',
                        'action': str(calendar_action),
                        },
                    {
                        'name': 'Cassini Scan Code',
                        'action': str(scan_action),
                        },
                    ])
            transaction.commit()

    @browser()
    def test_dictionary(self, page: Page):
        with Transaction().start(self.database, 1):
            Widget = Pool().get('cassini.test.widget')
            fields = Widget.fields_get(['dict_value'])
            definition = fields['dict_value']
            definition['domain'] = PYSONEncoder().encode([
                    ('name', 'in', [Eval('char_value'), 'price'])])
            renderer = WidgetRenderer({'model': Widget.__name__,
                    'context': {'char_value': 'qty'},
                    'domain': [('dict_value.name', '!=', 'price')]},
                {'values': {'char_value': 'flag'}}, {'fields': fields})
            keys = dict_keys(definition, renderer.state_context, [], query='',
                screen_domain=renderer.screen_domain('dict_value'))
            self.assertEqual([key['name'] for key in keys], ['flag'])
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Cassini Widget Matrix', exact=True).click()
        row = page.locator('.vs-row', has=page.get_by_text('Widget Gamma', exact=True))
        expect(row.get_by_role('cell', name='(7)', exact=True)).to_be_visible()
        row.get_by_text('Widget Gamma', exact=True).dblclick()
        widget = page.locator('.vs-dict')
        expect(widget.get_by_label('Text key')).to_have_value('value')
        zone = page.evaluate('Intl.DateTimeFormat().resolvedOptions().timeZone')
        local = self.now.replace(tzinfo=ZoneInfo('UTC')).astimezone(ZoneInfo(zone))
        expect(widget.get_by_label('Stamp key')).to_have_value(
            local.strftime('%d/%m/%Y %H:%M:%S'))
        day = widget.get_by_label('Day key')
        day.fill('31/12/2025')
        day.press('Tab')
        expect(day).to_have_attribute('value', '31/12/2025')
        shade = widget.locator('[data-dict-key="shade"] input[type=text]')
        shade.fill('#abcdef')
        shade.press('Tab')
        expect(widget.locator('input[type=color]')).to_have_value('#abcdef')
        single = widget.get_by_label('Single key')
        expect(single.locator('option')).to_have_text(['', 'Beta', 'Alpha'])
        single.select_option('b')
        expect(single.locator('option[selected]')).to_have_text('Beta')
        qty = widget.locator('[data-dict-key="qty"]')
        for number in ['-1', '4']:
            qty.locator('[data-numeric-display]').click()
            qty.locator('[data-numeric-editor]').fill(number)
            qty.locator('[data-numeric-editor]').press('Tab')
            expect(qty.locator('[data-numeric-editor]')).to_have_attribute(
                'value', number)
            expect(widget.locator('[aria-invalid="true"]')).to_have_count(
                1 if number == '-1' else 0)
        widget.get_by_role('textbox', name='Search').fill('Flag')
        widget.get_by_role('option', name='Flag key').click()
        flag = widget.get_by_label('Flag key')
        expect(flag).to_be_focused()
        flag.check()
        expect(flag).to_have_attribute('checked', 'checked')
        widget.get_by_role('button', name='Add', exact=True).click()
        dialog = page.locator('.vs-dict-picker')
        expect(dialog.get_by_text('Flag key')).to_have_count(0)
        expect(dialog.get_by_text('Excluded key')).to_have_count(0)
        dialog.get_by_label('Choices key').check()
        dialog.get_by_label('Price key').check()
        dialog.get_by_role('button', name='OK').click()
        choices = widget.get_by_label('Choices key')
        choices.select_option(['a', 'b'])
        expect(choices.locator('option[selected]')).to_have_count(2)
        widget.get_by_label('Price key').click()
        editor = widget.locator('[data-dict-key="price"] [data-numeric-editor]')
        editor.fill('123.45')
        editor.press('Tab')
        expect(editor).to_have_attribute('value', '123.45')
        widget.locator('[data-dict-key="key"] [data-dict-remove]').click()
        expect(widget.get_by_label('Text key')).to_have_count(0)
        page.get_by_role('button', name='Save', exact=True).click()
        expect(page.locator('.vs-field-modified')).to_have_count(0)
        page.reload()
        expect(flag).to_be_checked()
        expect(choices).to_have_values(['a', 'b'])
        expect(editor).to_have_attribute('value', '123.45')
        with Transaction().start(self.database, 1):
            record, = Pool().get('cassini.test.widget').search([
                    ('char_value', '=', 'Widget Gamma')])
            self.assertEqual(record.dict_value, {
                    'qty': 4, 'ratio': 0.125, 'choice': 'b',
                    'day': date(2025, 12, 31), 'stamp': self.now, 'shade': '#abcdef',
                    'flag': True, 'choices': ('a', 'b'), 'price': Decimal('123.45')})

    @browser()
    def test_widgets(self, page: Page):
        with Transaction().start(self.database, 1):
            field = {'converter': 'company_work_time'}
            context = {'company_work_time': {
                    'd': 28800, 'h': 3600, 'm': 60, 's': 1}}
            duration = parse_timedelta('1d 30m', field, context)
            self.assertEqual(duration, timedelta(hours=8, minutes=30))
            self.assertEqual(format_timedelta(duration, field, context), '1d 00:30')
            self.assertEqual(format_timedelta(
                    timedelta(days=5, minutes=30), {}, {}, time_only=True), '120:30')

        architecture = parse_architecture({
                'arch': (
                    '<form><group name="char_value"/>'
                    '<separator name="email_value"/>'
                    '<notebook><page name="boolean_value"/></notebook>'
                    '<group name="char_value" string=""/></form>'),
                'fields': {
                    'boolean_value': {'string': 'Boolean'},
                    'char_value': {'string': 'Character'},
                    'email_value': {
                        'string': 'Email',
                        'states': '{"invisible": true}',
                        },
                    },
                })
        self.assertEqual(architecture[0].attrib['string'], 'Character')
        self.assertEqual(architecture[1].attrib['string'], 'Email')
        self.assertEqual(architecture[2][0].attrib['string'], 'Boolean')
        self.assertEqual(architecture[3].attrib['string'], '')
        self.assertEqual(
            architecture[1].attrib['states'], '{"invisible": true}')

        page.goto(
            f'{self.base_url}/{self.database}/cassini/',
            wait_until='domcontentloaded')
        expect(page.locator('link[rel="icon"]')).to_have_attribute(
            'href', '/cassini-static/cassini-orbit-192.png')
        page.locator('#username').fill(self.user)
        page.get_by_role('button', name='Sign in').click()
        page.locator('#password').fill(self.password)
        page.get_by_role('button', name='Sign in').click()
        self.wait_for_app(page)
        profile = page.locator('.vs-hint-profile .vs-welcome-hint-label')
        expect(profile).to_have_css('white-space', 'pre')
        self.assertEqual(profile.inner_text(),
            'Notifications\nPreferences and company\nLog out')
        welcome_title = page.get_by_role(
            'heading', name='What do you want to do?')
        self.assertLessEqual(
            float(welcome_title.evaluate(
                'element => parseFloat(getComputedStyle(element).fontSize)')),
            56)
        global_search_border = page.locator(
            '[data-global-search-input]').evaluate(
                '''element => {
                    const style = getComputedStyle(element);
                    return {
                        top: style.borderTopWidth,
                        right: style.borderRightWidth,
                        bottom: style.borderBottomWidth,
                        left: style.borderLeftWidth,
                        radius: style.borderRadius,
                    };
                }''')
        self.assertEqual(global_search_border['top'], '0px')
        self.assertEqual(global_search_border['right'], '0px')
        self.assertNotEqual(global_search_border['bottom'], '0px')
        self.assertEqual(global_search_border['left'], '0px')
        self.assertEqual(global_search_border['radius'], '0px')
        page.locator('[data-panel-option="menu"]').click()

        page.get_by_role(
            'button', name='Cassini Widget Matrix',
            exact=True).click()
        page.get_by_role(
            'button', name='Cassini Calendar', exact=True).click()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
        matrix_tab = page.get_by_role('tab', name='Cassini Widget Matrix', exact=True)
        matrix_tab.click()
        expect(matrix_tab).to_have_attribute('aria-selected', 'true')
        expect(page.locator('.vs-row-current')).to_have_count(0)
        expect(page.get_by_role(
            'button', name='Show inactive records')).to_have_count(0)
        expect(page.locator(
            '.vs-select-column input[aria-label="Select record"]:checked'
            )).to_have_count(0)
        expect(page.get_by_role(
            'button', name='Hidden Mark', exact=True)).to_have_count(0)
        alpha_relation = page.locator(
            '.vs-row', has=page.get_by_text(
                'Widget Alpha', exact=True)).get_by_text(
                    'Widget Group One', exact=True)
        expect(alpha_relation).to_be_visible()
        alpha_relation.hover()
        expect(alpha_relation).to_have_css('text-decoration-line', 'none')
        page.keyboard.down('Control')
        expect(alpha_relation).to_have_css('cursor', 'pointer')
        expect(alpha_relation).to_have_css('text-decoration-line', 'underline')
        page.keyboard.up('Control')
        expect(alpha_relation).to_have_css('text-decoration-line', 'none')
        alpha_row = page.locator(
            '.vs-row', has=page.get_by_text('Widget Alpha', exact=True))
        expect(alpha_row.get_by_text('02:00', exact=True)).to_be_visible()
        expect(page.locator('.vs-tree-total-page')).to_have_text('02:00')
        groups = alpha_row.locator('[data-relation-label="Many to Many"]')
        group_names = ['Widget Group One', 'Widget Group Two', 'Widget Group Zero']
        expect(groups).to_have_text(', '.join(group_names))
        expect(groups).to_have_css('text-decoration-line', 'none')
        page.keyboard.down('Control')
        expect(groups).to_have_css('text-decoration-line', 'underline')
        groups.click()
        page.keyboard.up('Control')
        popup = page.locator('.vs-tree-relation-dialog')
        expect(popup.locator('li')).to_have_text(group_names)
        group = popup.locator('li').nth(1)
        expect(group).to_have_css('font-style', 'italic')
        expect(group).to_have_css('text-decoration-line', 'none')
        group.click()
        expect(popup).to_be_visible()
        page.keyboard.down('Control')
        expect(group).to_have_css('text-decoration-line', 'underline')
        group.click()
        page.keyboard.up('Control')
        expect(popup).to_have_count(0)
        expect(page.locator('[data-field="name"] input')).to_have_value('Widget Group Two')
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
        matrix_tab.click()
        expect(matrix_tab).to_have_attribute('aria-selected', 'true')
        children = alpha_row.locator('[data-relation-label="One to Many"]')
        expect(children).to_have_text('(4)')
        children.click(modifiers=['Control'])
        expect(popup.locator('li')).to_have_text(
            ['Alpha Child %s' % i for i in range(4)])
        popup.locator('li').last.click(modifiers=['Control'])
        expect(popup).to_have_count(0)
        expect(page.locator('[data-field="name"] input')).to_have_value('Alpha Child 3')
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
        matrix_tab.click()
        expect(matrix_tab).to_have_attribute('aria-selected', 'true')
        gamma = page.locator('.vs-row', has=page.get_by_text('Widget Gamma', exact=True))
        expect(page.locator('.vs-row')).to_have_count(3)
        expect(gamma).to_contain_text('Only child')
        for title in ('Only child', 'Widget Group Zero'):
            gamma.get_by_text(title, exact=True).click(modifiers=['Control'])
            expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(3)
            expect(popup).to_have_count(0)
            expect(page.locator('[data-field="name"] input')).to_have_value(title)
            page.locator('.vs-tab-active .vs-tab-close').click()
            expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
            matrix_tab.click()
            expect(matrix_tab).to_have_attribute('aria-selected', 'true')
        beta = page.locator('.vs-row', has=page.get_by_text('Widget Beta', exact=True))
        expect(beta.locator('[data-relation-label="One to Many"]')).to_have_text(
            'Beta Child One, Beta Child Two')
        empty = beta.locator('[data-relation-label="Many to Many"]')
        expect(empty).to_have_text('(0)')
        empty.click(modifiers=['Control'])
        expect(popup).to_contain_text('No records')
        page.keyboard.press('Escape')
        expect(page.locator('.vs-row-current')).to_have_count(0)
        zone = page.evaluate('Intl.DateTimeFormat().resolvedOptions().timeZone')
        local = self.now.replace(tzinfo=ZoneInfo('UTC')).astimezone(ZoneInfo(zone))
        expect(alpha_row.get_by_text(
            local.strftime('%d/%m/%Y'), exact=True)).to_be_visible()
        expect(alpha_row.get_by_text(
            local.strftime('%H:%M:%S'), exact=True)).to_be_visible()
        progress = alpha_row.get_by_role('progressbar', name='Progress')
        expect(progress).to_have_text('65.25%')
        expect(progress).to_have_attribute('aria-valuenow', '65.25')
        expect(progress).to_have_attribute('title', '65.25%')
        tree_binary = alpha_row.locator('.vs-tree-binary')
        expect(tree_binary.get_by_text('6B', exact=True)).to_be_visible()
        expect(tree_binary.get_by_role(
            'link', name='Save as', exact=True)).to_have_attribute(
                'download', 'binary.txt')
        expect(alpha_row.get_by_text('20.00', exact=True)).to_be_visible()
        tree_monetary = alpha_row.locator('.vs-monetary-value')
        expect(tree_monetary.locator(
            '.vs-monetary-amount')).to_have_text('12.30')
        expect(tree_monetary.locator(
            '.vs-monetary-symbol')).to_have_text('€')
        with page.expect_download() as download_info:
            tree_binary.get_by_role(
                'link', name='Save as', exact=True).click()
        self.assertEqual(download_info.value.suggested_filename, 'binary.txt')
        with page.expect_response(
                lambda response: '/select?row=true' in response.url):
            alpha_relation.click()
        expect(alpha_row.locator('input[aria-label="Select record"]')).to_be_checked()
        expect(page.locator('.vs-relation-record-dialog')).to_have_count(0)
        with page.expect_response(
                lambda response: '/open/res.group/' in response.url):
            alpha_relation.click(modifiers=['Control'])
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(3)
        expect(page.locator('[data-field="name"] input')).to_have_value(
            'Widget Group One')
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
        matrix_tab.click()
        expect(matrix_tab).to_have_attribute('aria-selected', 'true')
        expect(alpha_row).to_be_visible()

        # Exercise filtering after navigating relations so every return to
        # the matrix starts from the original unfiltered list.
        filters = page.locator('details.vs-filter-popup')
        filters.locator('summary').click()
        filters.get_by_placeholder('Time Delta', exact=True).fill('1h60m')
        filters.get_by_role('button', name='Find').click()
        expect(page.locator('.vs-row')).to_have_count(1)
        expect(alpha_row).to_be_visible()
        search = page.locator('.vs-search-toolbar .vs-search-input')
        for query, count in [('"Time Delta": >2h', 0),
                ('"Time Delta": "02:00"', 1), ('', 3)]:
            search.fill(query)
            with page.expect_response(lambda response: (
                    response.request.method == 'POST'
                    and response.url.endswith('/search'))):
                search.press('Enter')
            expect(page.locator('.vs-row')).to_have_count(count)

        local_search_border = page.locator(
            '.vs-search-toolbar .vs-search-input').evaluate(
                '''element => {
                    const style = getComputedStyle(element);
                    return {
                        top: style.borderTopWidth,
                        right: style.borderRightWidth,
                        bottom: style.borderBottomWidth,
                        left: style.borderLeftWidth,
                        radius: style.borderRadius,
                    };
                }''')
        self.assertEqual(local_search_border['top'], '0px')
        self.assertEqual(local_search_border['right'], '0px')
        self.assertNotEqual(local_search_border['bottom'], '0px')
        self.assertEqual(local_search_border['left'], '0px')
        self.assertEqual(local_search_border['radius'], '0px')
        expect(page.locator('.htmx-request')).to_have_count(0)
        header_tabs = page.locator('#workspace-tabs')
        expect(header_tabs).to_be_visible()
        tab_box = header_tabs.locator('.vs-tab').last.bounding_box()
        tabs_box = header_tabs.bounding_box()
        self.assertLessEqual(
            abs(
                tab_box['x'] + tab_box['width']
                - tabs_box['x'] - tabs_box['width']),
            2)
        window_menu = page.locator('details.vs-window-menu')
        window_menu.locator('.vs-window-title').click()
        window_action = window_menu.get_by_role(
            'menuitem', name='Action', exact=True)
        expect(window_action).to_be_visible()
        window_action_layout = window_action.evaluate(
            '''element => {
                const icon = element.querySelector('.vs-icon');
                const text = element.querySelector('span');
                const iconBox = icon.getBoundingClientRect();
                const textBox = text.getBoundingClientRect();
                return {
                    display: getComputedStyle(element).display,
                    iconCenter: iconBox.top + iconBox.height / 2,
                    iconLeft: iconBox.left,
                    textCenter: textBox.top + textBox.height / 2,
                    textLeft: textBox.left,
                };
            }''')
        self.assertEqual(window_action_layout['display'], 'flex')
        self.assertLess(
            window_action_layout['iconLeft'],
            window_action_layout['textLeft'])
        self.assertLessEqual(abs(
            window_action_layout['iconCenter']
            - window_action_layout['textCenter']), 1)
        expect(window_menu.get_by_role(
            'menuitem', name='Mark', exact=True)).to_have_count(0)
        expect(window_menu.get_by_role(
            'menuitem', name='Mark selected',
            exact=True)).to_have_count(0)
        action_popup = page.locator(
            'details.vs-action-popup',
            has=page.locator('summary[aria-label="Action"]'))
        window_menu.get_by_role(
            'menuitem', name='Action', exact=True).click()
        expect(action_popup).to_have_attribute('open', '')
        expect(action_popup.get_by_role('separator')).to_have_count(1)
        expect(action_popup.locator(
            '.vs-popup-separator ~ [role=menuitem]', has_text='Mark selected')).to_be_visible()
        expect(action_popup.locator(
            '[role=menuitem]:has(+ .vs-popup-separator)')).to_have_text('Widget action')
        expect(action_popup.get_by_role(
            'menuitem', name='Mark', exact=True)).to_be_visible()
        expect(action_popup.get_by_role(
            'menuitem', name='Mark selected', exact=True)).to_be_visible()
        beta_row = page.locator(
            '.vs-row', has=page.get_by_text('Widget Beta', exact=True))
        expect(beta_row.get_by_role('progressbar')).to_have_text('')
        expect(beta_row.get_by_role(
            'button', name='Mark', exact=True).locator(
                'img[src$="tryton-ok.svg"]')).to_be_visible()
        page.get_by_role('checkbox', name='Select all records').check()
        expect(page.locator('.vs-row-selected')).to_have_count(3)
        pool = Pool(self.database)
        Widget = pool.get('cassini.test.widget')
        Warning = pool.get('res.user.warning')
        mark = Widget.mark

        def mark_with_warning(records):
            mark(records)
            for name in ('Mark, β', 'Second warning'):
                if Warning.check(name):
                    raise UserWarning(name, name, 'Check the selected row.')

        button = beta_row.get_by_role('button', name='Mark', exact=True)
        dialog = page.get_by_role('alertdialog')
        with patch.object(Widget, 'mark', side_effect=mark_with_warning):
            button.click()
            expect(dialog).to_contain_text('Check the selected row.')
            expect(beta_row).to_be_visible()
            cancel = dialog.get_by_role('button', name='Cancel')
            proceed = dialog.get_by_role('button', name='Continue')
            always = dialog.get_by_role('checkbox', name="Don't show again")
            expect(always).not_to_be_checked()
            always.check()
            box = cancel.bounding_box()
            self.assertGreater(proceed.bounding_box()['x'], box['x'] + box['width'])
            cancel.click()
            expect(dialog).to_have_count(0)
            with Transaction().start(self.database, 1, readonly=True):
                beta = Widget(int(beta_row.get_attribute('data-record')))
                self.assertEqual(beta.selection_value, 'draft')
            button.click()
            expect(dialog).to_contain_text('Mark, β')
            expect(always).not_to_be_checked()
            always.check()
            proceed.click()
            expect(dialog).to_contain_text('Second warning')
            expect(always).not_to_be_checked()
            proceed.click()
            expect(beta_row.get_by_text('Marked', exact=True)).to_be_visible()
            expect(dialog).to_have_count(0)
            button.click()
            expect(dialog).to_contain_text('Second warning')
            cancel.click()
            expect(dialog).to_have_count(0)
        expect(page.locator('.vs-row-selected')).to_have_count(1)
        expect(beta_row.get_by_role('checkbox', name='Select record')).to_be_checked()
        expect(alpha_row.get_by_text('Draft', exact=True)).to_be_visible()
        alpha_row.get_by_role(
            'checkbox', name='Select record').check()
        multiple_actions = page.locator('.vs-tree-multiple-actions')
        expect(multiple_actions).to_be_visible()
        expect(multiple_actions.get_by_role(
            'button', name='Mark selected', exact=True)).to_be_visible()
        action_width = page.wait_for_function(
            '''() => {
                const element = document.querySelector(
                    ".vs-tree-multiple-actions");
                return element?.getBoundingClientRect().width || false;
            }''').json_value()
        table_width = page.wait_for_function(
            '''() => {
                const element = document.querySelector(".vs-table");
                return element?.getBoundingClientRect().width || false;
            }''').json_value()
        self.assertGreater(action_width, table_width * .8)
        multiple_actions.get_by_role(
            'button', name='Mark selected', exact=True).click()
        expect(alpha_row.get_by_text('Marked', exact=True)).to_be_visible()

        page.locator('[aria-label="Columns"]').click()
        integer_column = page.locator(
            '.vs-column-option',
            has_text='Integer').get_by_role('checkbox')
        integer_column.check()
        expect(page.get_by_role(
                'button', name='Integer', exact=True)).to_be_visible()
        expect(page.locator(
            '.vs-tree-affix', has_text='units').first).to_be_visible()
        page.reload(wait_until='domcontentloaded')
        expect(page.get_by_role(
                'button', name='Integer', exact=True)).to_be_visible()

        # Hiding a button on one row must not shift the next action.
        expect(alpha_row.get_by_role('button', name='Dashboard')).to_have_count(0)
        expect(beta_row.get_by_role('button', name='Dashboard')).to_be_visible()
        # The last column contains a record action, not a model field.
        action_header = page.locator('.vs-table thead th:last-child')
        handle = action_header.get_by_role('separator', name='Resize Mark column')
        original_width = action_header.bounding_box()['width']
        with page.expect_response('**/tree/columns/width'):
            handle.press('ArrowRight')
        self.assertAlmostEqual(action_header.bounding_box()['width'],
            original_width + 16, delta=1)
        page.reload()
        self.assertAlmostEqual(action_header.bounding_box()['width'],
            original_width + 16, delta=1)
        handle.hover()
        box = handle.bounding_box()
        page.mouse.down()
        page.mouse.move(box['x'] + box['width'] / 2 - 16,
            box['y'] + box['height'] / 2, steps=4)
        with page.expect_response('**/tree/columns/width'):
            page.mouse.up()
        self.assertAlmostEqual(action_header.bounding_box()['width'],
            original_width, delta=1)
        with page.expect_response('**/tree/columns/width'):
            handle.dblclick()
        action = beta_row.get_by_role('button', name='Mark', exact=True)
        self.assertGreater(action_header.bounding_box()['width'],
            action.bounding_box()['width'])
        self.assertTrue(action.locator('span').last.evaluate(
            'label => label.scrollWidth <= label.clientWidth'))
        self.assertAlmostEqual(action.bounding_box()['x'],
            alpha_row.get_by_role('button', name='Mark', exact=True)
            .bounding_box()['x'], delta=1)
        page.locator('[aria-label="Columns"]').click()
        with page.expect_response('**/tree/columns/width'):
            page.get_by_role('menuitem', name='Reset Column Widths').click()
        self.assertAlmostEqual(action_header.bounding_box()['width'],
            original_width, delta=1)

        # Constrain the list so the sticky action covers the clicked row
        # when the selection response lands between the two clicks.
        select_all = page.get_by_role('checkbox', name='Select all records')
        if not select_all.is_checked():
            select_all.check()
        select_all.uncheck()
        expect(multiple_actions).to_have_count(0)
        cell = beta_row.get_by_text('Widget Beta', exact=True)
        cell.scroll_into_view_if_needed()
        cell.evaluate("""cell => {
            const wrap = cell.closest('.vs-table-wrap');
            wrap.querySelector('tfoot').hidden = true;
            wrap.scrollLeft = 0;
            const box = cell.getBoundingClientRect();
            const y = box.top + box.height / 2 - wrap.getBoundingClientRect().top;
            wrap.style.overflow = 'auto';
            wrap.style.maxHeight = (y + 46) + 'px';
        }""")
        box = cell.bounding_box()
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        page.mouse.click(x, y)
        expect(beta_row.get_by_role(
                'checkbox', name='Select record')).to_be_checked()
        expect(multiple_actions).to_be_attached()
        self.assertTrue(multiple_actions.evaluate('''(bar, [x, y]) => {
            const box = bar.querySelector('button').getBoundingClientRect();
            return box.left < x && x < box.right && box.top < y && y < box.bottom;
        }''', [x, y]))
        page.mouse.down(click_count=2)
        page.mouse.up(click_count=2)
        expect(page.locator('.vs-form')).to_be_visible()
        switch = page.get_by_label('Switch view')
        expect(switch).to_have_attribute('data-next-view', 'tree')
        switch.click()
        expect(page.locator(
            '.vs-screen > .vs-table-wrap > .vs-table')).to_be_visible()
        expect(page.locator(
            '.vs-table .vs-hierarchy-toggle-placeholder')).to_have_count(0)
        expect(page.locator('.vs-view-switcher')).to_have_count(0)
        switch = page.get_by_label('Switch view')
        expect(switch).to_have_attribute('data-next-view', 'form')
        switch.click()
        expect(page.locator('.vs-search-toolbar')).to_have_count(0)
        expect(page.locator(
            '[data-field="char_value"] input')).to_be_focused()
        expect(page.get_by_role('progressbar', name='Progress')).to_have_text('')
        widget_names = {
            'binary', 'boolean', 'callto', 'char', 'color', 'date',
            'datetime', 'dict', 'document', 'email', 'float', 'html',
            'image', 'integer', 'many2many', 'many2one', 'multiselection',
            'numeric', 'one2many', 'one2one', 'password', 'progressbar',
            'pyson', 'reference', 'richtext', 'selection', 'sip', 'text',
            'time', 'timedelta', 'timestamp', 'url',
            }
        for widget_name in widget_names:
            expect(page.locator(
                    f'[data-widget="{widget_name}"]').first).to_be_visible()
        password = page.locator('[data-field="password_value"]')
        entry = password.locator('input')
        expect(entry).to_have_attribute('type', 'password')
        show = password.get_by_role('button', name='Show password')
        self.assertLessEqual(show.bounding_box()['x'] + show.bounding_box()['width'],
            entry.bounding_box()['x'] + entry.bounding_box()['width'])
        show.click()
        expect(entry).to_have_attribute('type', 'text')
        expect(entry).to_have_value('beta-secret')
        password.get_by_role('button', name='Hide password').press('Enter')
        expect(entry).to_have_attribute('type', 'password')
        expect(entry).to_have_value('beta-secret')
        page.emulate_media(color_scheme='dark')
        expect(page.locator(
            '[data-field="selection_value"] option[value=""]')).to_have_count(1)
        choice = page.locator('[data-field="selection_value"] option[value="draft"]')
        expect(choice).to_have_css('background-color', 'rgb(32, 32, 32)')
        expect(choice).to_have_css('color', 'rgb(232, 241, 238)')
        page.emulate_media(color_scheme='light')
        expect(page.locator('html')).to_have_attribute('data-theme', 'light')
        binary = page.locator('[data-field="binary_value"]')
        expect(binary.locator('[data-binary-filename]')).to_have_value(
            'beta.txt')
        expect(binary.locator('[data-binary-size]')).to_have_value('4B')
        expect(binary.get_by_role(
            'link', name='Save as', exact=True)).to_have_attribute(
                'download', 'beta.txt')
        expect(binary.get_by_role(
            'button', name='Clear', exact=True)).to_be_visible()
        expect(binary.locator('[data-binary-select]')).to_have_count(0)
        reference = page.locator('[data-field="reference_value"]')
        model = reference.locator('[data-reference-model]')
        entry = reference.locator('[data-relation-input]')
        value = reference.locator('[data-relation-hidden]')
        expect(model.locator('option')).to_have_count(2)
        expect(model).to_have_value('res.group')
        expect(entry).to_have_value('Widget Group One')
        desktop = page.viewport_size
        for viewport in ({'width': 360, 'height': 740}, desktop):
            page.set_viewport_size(viewport)
            expect(page.locator("#workspace")).to_have_attribute(
                "data-compact", str(viewport["width"] <= 991).lower())
            expect(entry).to_be_visible()
            self.assertTrue(reference.evaluate('''field => {
                const model = field.querySelector('[data-reference-model]').getBoundingClientRect();
                const group = field.querySelector('.vs-relation-input-group').getBoundingClientRect();
                return model.right <= group.left && model.bottom > group.top &&
                    group.bottom > model.top && group.right <= field.getBoundingClientRect().right + 1;
            }'''))
        with page.expect_response(
                lambda response: response.url.endswith('/field/reference_value')):
            model.select_option('')
        expect(value).to_have_value('')
        expect(entry).to_have_value('')
        rate = page.locator('[data-field="numeric_value"]')
        expect(rate.locator('[data-numeric-display]')).to_have_value('20.00')
        rate.locator('[data-numeric-display]').click()
        with page.expect_response('**/field/numeric_value'):
            rate.locator('[data-numeric-editor]').fill('12.50')
            rate.locator('[data-numeric-editor]').blur()
        expect(rate.locator('[data-numeric-display]')).to_have_value('12.50')
        model.select_option('res.group')
        expect(value).to_have_value('res.group,-1')
        with page.expect_response(
                lambda response: response.url.endswith('/records/save')):
            page.get_by_role('button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            record, = Pool().get('cassini.test.widget').search([
                    ('char_value', '=', 'Widget Beta')])
            self.assertEqual(record.numeric_value, Decimal('0.125'))
            self.assertEqual(str(record.reference_value), 'res.group,-1')
        page.reload()
        save = page.get_by_role('button', name='Save', exact=True)
        expect(save).to_be_disabled()
        timestamp = page.locator('[data-field="datetime_value"] [data-temporal-input]')
        timestamp.fill('07/04/2024 08:03:00')
        expect(save).to_be_enabled()
        expect(timestamp).to_be_focused()
        with page.expect_response('**/records/save'):
            timestamp.press('Control+s')
        expect(save).to_be_disabled()
        expect(timestamp).to_have_value('07/04/2024 08:03:00')
        rate.locator('[data-numeric-display]').click()
        editor = rate.locator('[data-numeric-editor]')
        editor.fill('18.75')
        with page.expect_response('**/records/save'):
            editor.press('Control+s')
        expect(save).to_be_disabled()
        page.reload()
        expect(rate.locator('[data-numeric-display]')).to_have_value('18.75')
        expect(timestamp).to_have_value('07/04/2024 08:03:00')
        expect(model).to_have_value('res.group')
        expect(value).to_have_value('res.group,-1')
        expect(entry).to_have_value('')
        reference.get_by_role('button', name='Search a record').click()
        picker = page.get_by_role('dialog', name='Search Reference')
        picker.locator('[data-relation-search-row]',
            has_text='Widget Group One').click()
        picker.get_by_role('button', name='OK', exact=True).click()
        expect(entry).to_have_value('Widget Group One')
        reference.get_by_role('button', name='Clear the field').click()
        expect(value).to_have_value('res.group,-1')
        expect(reference.get_by_role('button', name='Search a record')).to_be_visible()
        entry.fill('Widget Group Two')
        with page.expect_response(
                lambda response: response.url.endswith('/field/reference_value')):
            reference.get_by_role('option', name='Widget Group Two').click()
        expect(model).to_have_value('res.group')
        expect(value).to_have_value('res.group,%s' % self.second_group_id)
        expect(entry).to_have_value('Widget Group Two')
        page.reload()
        expect(model).to_have_value('res.group')
        expect(entry).to_have_value('Widget Group Two')
        duration = page.locator('[data-field="timedelta_value"] input')
        expect(duration).to_have_attribute('type', 'text')
        expect(duration).to_have_value('')
        for text, expected in [
                ('0', '00:00'), ('90', '00:01:30'), (':15', '00:15'),
                ('-1d 5:3', '-1d 05:03'), ('1.5h', '01:30'),
                ('1d .042', '1d .042000'), ('', ''),
                ('1h30m15.25s', '01:30:15.250000')]:
            with page.expect_response(
                    lambda response: '/field/timedelta_value' in response.url):
                duration.fill(text)
                duration.blur()
            expect(duration).to_have_value(expected)
        page.reload()
        expect(duration).to_have_value('01:30:15.250000')
        numeric_input = page.locator(
            '[data-field="numeric_value"] input[type="number"]')
        expect(numeric_input).to_have_class('vs-input vs-numeric-input')
        expect(numeric_input).to_have_css('text-align', 'end')
        integer_input = page.locator(
            '[data-field="integer_value"] input[type="number"]')
        expect(integer_input).to_have_class('vs-input vs-numeric-input')
        monetary = page.locator('[data-field="monetary_value"]')
        expect(monetary.locator(
            'input[type="number"]')).to_have_class(
                'vs-input vs-numeric-input')
        expect(monetary.locator(
            '.vs-field-symbol')).to_have_text('€')
        filename = binary.locator('[data-binary-filename]')
        with page.expect_response(
                lambda response: '/field/binary_filename' in response.url):
            filename.fill('renamed.txt')
            filename.blur()
        expect(binary.locator('[data-binary-filename]')).to_have_value(
            'renamed.txt')
        expect(binary.get_by_role(
            'link', name='Save as', exact=True)).to_have_attribute(
                'download', 'renamed.txt')
        with page.expect_response(
                lambda response: '/field/binary_value' in response.url):
            binary.get_by_role('button', name='Clear', exact=True).click()
        expect(binary.locator('[data-binary-filename]')).to_have_value('')
        expect(binary.locator('[data-binary-size]')).to_have_value('')
        expect(binary.get_by_role(
            'link', name='Save as', exact=True)).to_have_count(0)
        expect(binary.get_by_role(
            'button', name='Clear', exact=True)).to_have_count(0)
        expect(binary.locator('[data-binary-select]')).to_be_visible()
        binary.locator('input[type="file"]').set_input_files({
            'name': 'empty.txt', 'mimeType': 'text/plain', 'buffer': b''})
        expect(binary.locator('[data-binary-size]')).to_have_value('0B')
        with page.expect_download() as download:
            binary.get_by_role('link', name='Save as', exact=True).click()
        self.assertEqual(download.value.path().read_bytes(), b'')
        binary.get_by_role('button', name='Clear', exact=True).click()
        expect(binary.locator('[data-binary-size]')).to_have_value('')
        with page.expect_response(
                lambda response: '/field/binary_value' in response.url):
            binary.locator('input[type="file"]').set_input_files({
                'name': 'updated.txt',
                'mimeType': 'text/plain',
                'buffer': b'Updated binary',
                })
        expect(binary.locator('[data-binary-filename]')).to_have_value(
            'updated.txt')
        expect(binary.locator('[data-binary-size]')).to_have_value('14B')
        expect(binary.get_by_role(
            'link', name='Save as', exact=True)).to_have_attribute(
                'download', 'updated.txt')
        expect(binary.get_by_role(
            'button', name='Clear', exact=True)).to_be_visible()
        expect(binary.locator('[data-binary-select]')).to_have_count(0)
        form_link = page.locator(
            '.vs-link-button', has_text='Cassini Widget Link')
        expect(form_link).to_have_count(3)
        centers = form_link.evaluate_all('''links => links.map(link => {
            const row = link.parentElement.getBoundingClientRect();
            const box = link.getBoundingClientRect();
            return (box.left + box.width / 2 - row.left) / row.width;
        })''')
        for center, expected in zip(centers, (1/6, 1/2, 5/6)):
            self.assertAlmostEqual(center, expected, delta=.02)
        form_link = form_link.first
        icon = form_link.locator('.vs-icon')
        expect(icon).to_have_css('width', '20px')
        expect(icon).to_have_css('height', '20px')
        expect(form_link).to_be_visible()
        link_content = form_link.evaluate(
            '''element => {
                element.style.height = '80px';
                const icon = element.querySelector('.vs-icon');
                const label = element.querySelector('.vs-link-label');
                const box = element.getBoundingClientRect();
                const iconBox = icon.getBoundingClientRect();
                const labelBox = label.getBoundingClientRect();
                return {
                    buttonCenter: box.top + box.height / 2,
                    contentCenter: (
                        Math.min(iconBox.top, labelBox.top)
                        + Math.max(iconBox.bottom, labelBox.bottom)) / 2,
                    justifyContent: getComputedStyle(element).justifyContent,
                };
            }''')
        self.assertEqual(link_content['justifyContent'], 'center')
        self.assertLessEqual(abs(
            link_content['buttonCenter']
            - link_content['contentCenter']), 1)
        for name in ('date', 'datetime', 'time', 'email', 'callto', 'url'):
            field = page.locator(f'[data-field="{name}_value"]')
            entry = field.locator('.vs-input')
            accessory = field.locator('.vs-temporal-picker, .vs-url-open')
            entry.focus()
            expect(entry).to_have_css('border-bottom-color', 'rgb(51, 122, 183)')
            for prop in ('border-bottom', 'box-shadow'):
                style = entry.evaluate(
                    '(el, prop) => getComputedStyle(el).getPropertyValue(prop)', prop)
                expect(accessory).to_have_css(prop, style)
        date_input = page.locator(
            '[data-field="date_value"] [data-temporal-input]')
        expect(date_input).to_have_attribute('type', 'text')
        expect(date_input).to_have_attribute(
            'data-temporal-format', '%d/%m/%Y')
        with page.expect_response(
                lambda response: '/field/date_value' in response.url):
            date_input.fill('3/4/25')
            date_input.blur()
        expect(date_input).to_have_value('03/04/2025')
        expect(page.locator('[data-field="date_value"] .vs-temporal-picker')
            ).to_have_css('border-bottom-color', 'rgb(215, 156, 54)')
        with page.expect_response(
                lambda response: '/field/date_value' in response.url):
            date_input.fill('0101')
            date_input.blur()
        expect(date_input).to_have_value('01/01/%s' % date.today().year)
        expect(date_input).to_have_attribute(
            'data-temporal-value', '%s-01-01' % date.today().year)
        with page.expect_response(
                lambda response: '/field/date_value' in response.url):
            date_input.press('d')
        expect(date_input).to_have_value('02/01/%s' % date.today().year)
        expect(date_input).to_have_attribute(
            'data-temporal-value',
            date(date.today().year, 1, 2).isoformat())
        with page.expect_response(
                lambda response: '/field/date_value' in response.url):
            date_input.press('=')
        browser_today = page.evaluate(
            '''() => {
                const value = new Date();
                const pad = number => String(number).padStart(2, "0");
                return [value.getFullYear(), pad(value.getMonth() + 1),
                    pad(value.getDate())].join("-");
            }''')
        expect(date_input).to_have_attribute(
            'data-temporal-value', browser_today)
        datetime_input = page.locator(
            '[data-field="datetime_value"] [data-temporal-input]')
        with page.expect_response(
                lambda response: '/field/datetime_value' in response.url):
            datetime_input.fill('7/4/24 8:3')
            datetime_input.press('Enter')
        expect(datetime_input).to_have_value('07/04/2024 08:03:00')
        time_input = page.locator(
            '[data-field="time_value"] [data-temporal-input]')
        expect(time_input).to_have_attribute('type', 'text')
        with page.expect_response(
                lambda response: '/field/time_value' in response.url):
            time_input.press('h')
        expect(time_input).to_have_attribute(
            'data-temporal-value', '11:30:00')
        character_label = page.locator(
            'label.vs-standalone-label', has_text='Character')
        expect(character_label).to_have_count(1)
        expect(character_label).to_have_class(
            'vs-standalone-label vs-label-required')
        expect(character_label).to_have_css('font-size', '14px')
        expect(page.locator(
            '[data-field="char_value"] > .vs-label')).to_have_count(0)
        email_label = page.locator(
            'label.vs-standalone-label', has_text='Email')
        expect(email_label).to_have_count(1)
        self.assertNotIn(
            'vs-label-required',
            email_label.get_attribute('class').split())
        expect(page.locator('.vs-required')).to_have_count(0)
        expect(page.locator(
                'label.vs-standalone-label', has_text='Date')).to_have_count(0)
        unlimited = page.locator(
            '[data-field="callto_value"]').locator(
                'xpath=ancestor::fieldset[1]')
        expect(unlimited.locator(
            ':scope > label.vs-standalone-label')).to_have_count(2)
        self.assertEqual(
            unlimited.evaluate(
                '''element => getComputedStyle(
                    element).gridTemplateColumns.split(" ").length'''),
            4)
        self.assertEqual(
            unlimited.evaluate(
                'element => getComputedStyle(element).borderTopWidth'),
            '0px')
        unlimited_centers = unlimited.locator(
            ':scope > label.vs-standalone-label, '
            ':scope > .vs-field').evaluate_all(
                '''elements => elements.map(element => {
                    const box = element.getBoundingClientRect();
                    return box.top + box.height / 2;
                })''')
        self.assertLessEqual(
            max(unlimited_centers) - min(unlimited_centers), 2)
        expect(page.locator(
            '.vs-separator-label', has_text='Email')).to_have_count(1)
        notebook = page.locator('.vs-notebook')
        notebook_tab = notebook.get_by_role(
            'tab', name='Character', exact=True)
        expect(notebook_tab).to_be_visible()
        expect(notebook_tab).to_have_css('font-size', '14px')
        expect(notebook_tab).to_have_attribute('aria-selected', 'true')
        expect(notebook.locator(
            '.vs-notebook-tabs')).to_have_css('overflow-y', 'hidden')
        expect(notebook.get_by_role(
            'tabpanel')).to_have_attribute(
                'aria-labelledby', notebook_tab.get_attribute('id'))
        notebook_geometry = notebook.evaluate(
            '''element => {
                const nav = element.querySelector('.vs-notebook-tabs');
                const active = nav.querySelector(
                    '.vs-local-tab-active');
                const list = nav.querySelector('.vs-tab-list');
                const page = element.querySelector('.vs-page');
                const navBox = nav.getBoundingClientRect();
                const activeBox = active.getBoundingClientRect();
                const pageBox = page.getBoundingClientRect();
                const navStyle = getComputedStyle(nav);
                const navLineStyle = getComputedStyle(nav, '::after');
                const activeStyle = getComputedStyle(active);
                const listStyle = getComputedStyle(list);
                const pageStyle = getComputedStyle(page);
                return {
                    activeBottom: activeBox.bottom,
                    activeBackground: activeStyle.backgroundColor,
                    activeBorderBottom: activeStyle.borderBottomWidth,
                    activeBorderLeft: activeStyle.borderLeftWidth,
                    activeLeft: activeBox.left,
                    listZIndex: listStyle.zIndex,
                    navBottom: navBox.bottom,
                    navBorderBottom: navStyle.borderBottomWidth,
                    navLineBackground: navLineStyle.backgroundColor,
                    navLineHeight: navLineStyle.height,
                    navPaddingLeft: navStyle.paddingLeft,
                    pageLeft: pageBox.left,
                    pageTop: pageBox.top,
                    pageBackground: pageStyle.backgroundColor,
                    pageBorderLeft: pageStyle.borderLeftWidth,
                };
            }''')
        self.assertLessEqual(abs(
            notebook_geometry['activeBottom']
            - notebook_geometry['navBottom']), 1)
        self.assertLessEqual(abs(
            notebook_geometry['pageTop']
            - notebook_geometry['navBottom']), 1)
        self.assertLessEqual(abs(
            notebook_geometry['activeLeft']
            - notebook_geometry['pageLeft']), 1)
        self.assertEqual(notebook_geometry['activeBorderBottom'], '0px')
        self.assertEqual(notebook_geometry['activeBorderLeft'], '1px')
        self.assertEqual(
            notebook_geometry['activeBackground'],
            notebook_geometry['pageBackground'])
        self.assertEqual(notebook_geometry['listZIndex'], '1')
        self.assertEqual(notebook_geometry['navBorderBottom'], '0px')
        self.assertEqual(notebook_geometry['navPaddingLeft'], '0px')
        self.assertEqual(notebook_geometry['navLineHeight'], '1px')
        self.assertNotEqual(
            notebook_geometry['navLineBackground'],
            'rgba(0, 0, 0, 0)')
        self.assertEqual(notebook_geometry['pageBorderLeft'], '1px')
        expect(page.locator(
            '.vs-page .vs-separator-label',
            has_text='Boolean')).to_have_count(1)
        form_columns = page.locator('.vs-form').get_attribute('style')
        self.assertIn('minmax(0, 1fr)', form_columns)
        self.assertGreater(
            page.locator(
                '[data-field="char_value"]').bounding_box()['width'],
            character_label.bounding_box()['width'])
        character_input = page.locator(
            '[data-field="char_value"] input')
        character_input_style = character_input.evaluate(
            '''element => {
                const style = getComputedStyle(element);
                const box = element.getBoundingClientRect();
                return {
                    borderBottom: style.borderBottomWidth,
                    borderLeft: style.borderLeftWidth,
                    borderRight: style.borderRightWidth,
                    borderTop: style.borderTopWidth,
                    height: box.height,
                };
            }''')
        self.assertEqual(character_input_style['borderBottom'], '1px')
        self.assertEqual(character_input_style['borderLeft'], '0px')
        self.assertEqual(character_input_style['borderRight'], '0px')
        self.assertEqual(character_input_style['borderTop'], '0px')
        self.assertLessEqual(character_input_style['height'], 32)
        character_centers = page.locator(
            'label.vs-standalone-label[for$="char_value-input"], '
            '[data-field="char_value"] input').evaluate_all(
                '''elements => elements.map(element => {
                    const box = element.getBoundingClientRect();
                    return box.top + box.height / 2;
                })''')
        self.assertLessEqual(
            max(character_centers) - min(character_centers), 2)
        boolean = page.locator('[data-field="boolean_value"] input[type="checkbox"]')
        expect(boolean).to_have_css('cursor', 'pointer')
        boolean_box = boolean.bounding_box()
        self.assertLessEqual(boolean_box['width'], 20)
        self.assertLessEqual(boolean_box['height'], 20)
        form_button = page.get_by_role(
            'button', name='Change Character', exact=True)
        expect(form_button.locator(
            'img[src$="tryton-ok.svg"]')).to_be_visible()
        self.assertGreater(
            form_button.bounding_box()['width'],
            form_button.locator('span').bounding_box()['width'] + 40)
        text_input = page.locator('[data-field="text_value"] textarea')
        text_input_handle = text_input.element_handle()
        with page.expect_response(
                lambda response: '/field/text_value' in response.url):
            text_input.fill('Text draft without replacing the input')
        self.assertTrue(text_input_handle.evaluate(
            'element => element.isConnected'))
        expect(text_input).to_be_focused()
        expect(text_input).to_have_value(
            'Text draft without replacing the input')

        one2many = page.locator('[data-field="one2many_value"]')
        expect(one2many.locator('.vs-x2many-panel')).to_be_visible()
        expect(one2many.locator('col[data-column-field="widget"]')).to_have_count(0)
        relation_label = one2many.locator('.vs-x2many-string')
        expect(relation_label).to_have_text('One to Many')
        expect(relation_label).to_have_css('font-size', '14px')
        relation_actions = one2many.get_by_role(
            'toolbar', name='Relation actions')
        for action in (
                'Switch', 'Previous', 'Next', 'New', 'Open',
                'Delete', 'Undelete'):
            expect(relation_actions.get_by_role(
                    'button', name=action, exact=True)).to_be_visible()
        expect(one2many.get_by_text(
                'Beta Child One', exact=True)).to_be_visible()
        expect(one2many.locator(
            '.vs-x2many-badge')).to_have_text('1 / 2')
        expect(one2many.locator(
            'summary[aria-label="Columns"]')).to_be_visible()
        first = one2many.locator('tr.vs-row').filter(has_text='Beta Child One')
        second = one2many.locator('tr.vs-row').filter(has_text='Beta Child Two')
        review = first.get_by_role('button', name='Review', exact=True)
        reopen = first.get_by_role('button', name='Reopen', exact=True)
        expect(reopen).to_have_count(0)
        review.click()
        expect(reopen).to_be_visible()
        expect(review).to_have_count(0)
        expect(second.get_by_role('button', name='Review')).to_be_visible()
        reopen.click()
        expect(review).to_be_visible()
        expect(text_input).to_have_value('Text draft without replacing the input')
        one2many_add_input = one2many.locator(
            '[data-x2many-add-input]')
        expect(one2many_add_input).to_be_editable()
        one2many_add_input.fill('Typed Child Search')
        one2many_add_input.press('F2')
        relation_search = page.get_by_role(
            'dialog', name='Search One to Many')
        expect(relation_search).to_be_visible()
        expect(relation_search.locator(
            'input[name="query"]')).to_have_value('Typed Child Search')
        page.get_by_role('button', name='Cancel', exact=True).click()
        one2many_add_input.fill('Typed Child Creation')
        one2many_add_input.press('F3')
        child_dialog = page.locator('.vs-relation-record-dialog')
        expect(child_dialog).to_be_visible()
        expect(child_dialog.locator(
            '[data-field="name"] input')).to_have_value(
                'Typed Child Creation')
        child_dialog.get_by_role(
            'button', name='Close', exact=True).click()
        expect(child_dialog).not_to_be_visible()
        expect(page.get_by_role('alertdialog')).to_have_count(0)
        expect(one2many.get_by_text('Typed Child Creation', exact=True)).to_have_count(0)
        relation_actions.get_by_role(
            'button', name='Switch', exact=True).click()
        expect(one2many.locator('.vs-x2many-form')).to_be_visible()
        expect(one2many.locator('[data-field="widget"]')).to_have_count(0)
        review_form = one2many.get_by_role('button', name='Review', exact=True)
        review_form.click()
        one2many.get_by_role('button', name='Reopen', exact=True).click()
        expect(review_form).to_be_visible()
        expect(text_input).to_have_value('Text draft without replacing the input')
        child_input = one2many.locator('[data-field="name"] input')
        expect(child_input).to_have_value('Beta Child One')
        with page.expect_response(
                lambda response: response.url.endswith('/field/name')):
            child_input.fill('Child draft')
        expect(child_input).to_have_css('border-bottom-color', 'rgb(215, 156, 54)')
        relation_actions.get_by_role('button', name='Next', exact=True).click()
        expect(child_input).to_have_value('Beta Child Two')
        expect(one2many.locator('.vs-field-modified')).to_have_count(0)
        relation_actions.get_by_role('button', name='Previous', exact=True).click()
        expect(child_input).to_have_value('Child draft')
        expect(child_input).to_have_css('border-bottom-color', 'rgb(215, 156, 54)')
        with page.expect_response(
                lambda response: response.url.endswith('/field/name')):
            child_input.fill('Beta Child One')
        expect(child_input).to_have_css('border-bottom-color', 'rgb(51, 122, 183)')
        relation_actions.get_by_role(
            'button', name='Switch', exact=True).click()

        one2many = page.locator('[data-field="one2many_value"]')
        second.get_by_text('Beta Child Two', exact=True).click()
        one2many.get_by_role('button', name='Open', exact=True).click()
        child_dialog = page.locator('.vs-relation-record-dialog')
        expect(child_dialog).to_be_visible()
        expect(child_dialog.locator(
            '[data-field="name"] input')).to_have_value('Beta Child Two')
        expect(child_dialog.locator('.vs-relation-navigation-position')).to_have_text('2 / 2')
        child_dialog.get_by_role('button', name='Close', exact=True).click()
        expect(child_dialog).not_to_be_visible()
        one2many.locator('.vs-row').first.dblclick()
        expect(child_dialog).to_be_visible()
        expect(child_dialog.locator('.vs-toolbar')).to_have_count(0)
        expect(child_dialog.locator('[data-field="widget"]')).to_have_count(0)
        expect(child_dialog.get_by_role(
            'button', name='Save', exact=True)).to_have_count(0)
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
        expect(child_dialog.locator(
            '[data-field="name"] input')).to_have_value('Beta Child One')
        navigation = child_dialog.get_by_role(
            'group', name='Relation actions', exact=True)
        expect(navigation).to_contain_text('1 / 2')
        expect(navigation.get_by_role(
            'button', name='Previous', exact=True)).to_be_disabled()
        expect(navigation.get_by_role(
            'button', name='Next', exact=True)).to_be_enabled()
        navigation.get_by_role(
            'button', name='Next', exact=True).click()
        child_dialog = page.locator('.vs-relation-record-dialog')
        expect(child_dialog.locator(
            '[data-field="name"] input')).to_have_value('Beta Child Two')
        navigation = child_dialog.get_by_role(
            'group', name='Relation actions', exact=True)
        expect(navigation).to_contain_text('2 / 2')
        expect(navigation.get_by_role(
            'button', name='Previous', exact=True)).to_be_enabled()
        expect(navigation.get_by_role(
            'button', name='Next', exact=True)).to_be_disabled()
        navigation.get_by_role(
            'button', name='Previous', exact=True).click()
        child_dialog = page.locator('.vs-relation-record-dialog')
        expect(child_dialog.locator(
            '[data-field="name"] input')).to_have_value('Beta Child One')
        child_dialog.get_by_role(
            'button', name='Close', exact=True).click()
        expect(child_dialog).not_to_be_visible()
        expect(page.locator(
            '#workspace-tabs .vs-tab-active .vs-tab-title')).to_contain_text(
                'Cassini Widget Matrix')
        page.get_by_role(
            'button', name='Close Cassini Calendar', exact=True).click()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(1)

        one2many = page.locator('[data-field="one2many_value"]')
        relation_actions = one2many.get_by_role(
            'toolbar', name='Relation actions')
        relation_actions.get_by_role(
            'button', name='New', exact=True).click()
        child_dialog = page.locator('.vs-relation-record-dialog')
        expect(child_dialog).to_be_visible()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(1)
        child_name = child_dialog.locator('[data-field="name"] input')
        expect(child_dialog.locator(
            '.vs-form input:focus, .vs-form select:focus, '
            '.vs-form textarea:focus')).to_have_count(1)
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            child_name.fill('Created Child in Popup')
        expect(child_dialog.locator('.vs-relation-dialog-actions button')).to_have_count(1)
        child_name.press('Alt+n')
        expect(child_name).to_have_value('')
        with page.expect_response('**/field/name'):
            child_name.fill('Second popup draft')
        switch = child_dialog.get_by_role('button', name='Switch view', exact=True)
        switch.click()
        expect(child_dialog.locator('.vs-row')).to_have_count(4)
        expect(child_dialog.locator('.vs-row-current')).to_contain_text('Second popup draft')
        switch.click()
        expect(child_name).to_have_value('Second popup draft')
        with page.expect_response('**/records/save'):
            child_dialog.get_by_role('button', name='Close', exact=True).click()
        expect(child_dialog).not_to_be_visible()
        expect(page.locator(
            '[data-field="one2many_value"]')).to_contain_text(
                'Created Child in Popup')
        second.get_by_text('Beta Child Two', exact=True).click()
        relation_actions.get_by_role('button', name='Open', exact=True).click()
        expect(child_name).to_have_value('Beta Child Two')
        position = child_dialog.locator('.vs-relation-navigation-position')
        expect(position).to_have_text('2 / 4')
        forward = child_dialog.get_by_role('button', name='Next', exact=True)
        back = child_dialog.get_by_role('button', name='Previous', exact=True)
        forward.click()
        expect(child_name).to_have_value('Created Child in Popup')
        forward.click()
        expect(child_name).to_have_value('Second popup draft')
        expect(position).to_have_text('4 / 4')
        switch.click()
        expect(child_dialog.locator('.vs-row')).to_have_count(4)
        child_dialog.locator('.vs-row').get_by_text('Beta Child Two', exact=True).click()
        switch.click()
        expect(child_name).to_have_value('Beta Child Two')
        switch.click()
        child_dialog.locator('.vs-row').get_by_text('Second popup draft', exact=True).dblclick()
        expect(position).to_have_text('4 / 4')
        child_dialog.get_by_role('button', name='Close', exact=True).click()
        expect(child_dialog).not_to_be_visible()
        one2many.get_by_text('Created Child in Popup', exact=True).dblclick()
        expect(position).to_have_text('3 / 4')
        back.click()
        expect(child_name).to_have_value('Beta Child Two')
        forward.click()
        expect(child_name).to_have_value('Created Child in Popup')
        with page.expect_response(
                lambda response: response.url.endswith('/field/name')):
            child_name.fill('Reopened child draft')
        child_dialog.get_by_role('button', name='Close', exact=True).click()
        expect(one2many).to_contain_text('Reopened child draft')
        expect(one2many.locator('.vs-x2many-row')).to_have_count(4)
        expect(one2many).to_contain_text('Second popup draft')
        with Transaction().start(self.database, 1):
            Child = Pool().get('cassini.test.widget.child')
            self.assertFalse(Child.search([
                        ('name', 'in', [
                                'Second popup draft',
                                'Created Child in Popup', 'Reopened child draft'])]))

        one2many.get_by_text('Second popup draft', exact=True).dblclick()
        expect(position).to_have_text('4 / 4')
        child_dialog.get_by_role('button', name='Delete', exact=True).click()
        expect(position).to_have_text('3 / 3')
        child_dialog.get_by_role('button', name='Close', exact=True).click()
        expect(child_dialog).to_have_count(0)
        deleted_rows = one2many.locator('.vs-x2many-row-deleted')
        undo = relation_actions.get_by_role('button', name='Undelete', exact=True)
        expect(deleted_rows).to_contain_text('Second popup draft')
        deleted_rows.click()
        undo.click()
        expect(deleted_rows).to_have_count(0)
        expect(one2many).to_contain_text('Second popup draft')

        one2many = page.locator('[data-field="one2many_value"]')
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            one2many.get_by_text(
                'Beta Child One', exact=True).click()
        one2many = page.locator('[data-field="one2many_value"]')
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            one2many.get_by_text(
                'Beta Child Two', exact=True).click(modifiers=['Control'])
        one2many = page.locator('[data-field="one2many_value"]')
        expect(one2many.locator('.vs-row-selected')).to_have_count(2)
        relation_actions = one2many.get_by_role(
            'toolbar', name='Relation actions')
        relation_actions.get_by_role(
            'button', name='Delete', exact=True).click()
        one2many = page.locator('[data-field="one2many_value"]')
        chooser = page.locator('.vs-relation-search-dialog')
        expect(chooser).to_have_count(0)
        deleted_rows = one2many.locator('.vs-x2many-row-deleted')
        expect(deleted_rows).to_have_count(2)
        expect(deleted_rows).to_contain_text([
                'Beta Child One', 'Beta Child Two'])
        undo = relation_actions.get_by_role('button', name='Undelete', exact=True)
        expect(undo).to_be_disabled()
        deleted_rows.first.click()
        expect(undo).to_be_enabled()
        undo.click()
        expect(deleted_rows).to_have_count(1)
        expect(deleted_rows).to_contain_text('Beta Child Two')
        expect(undo).to_be_disabled()
        deleted_rows.click()
        undo.click()
        expect(deleted_rows).to_have_count(0)
        expect(one2many.get_by_text(
                'Beta Child One', exact=True)).to_be_visible()
        many2many = page.locator('[data-field="many2many_value"]')
        expect(many2many.locator(
            '.vs-many2many-panel')).to_be_visible()
        many2many_actions = many2many.get_by_role(
            'toolbar', name='Relation actions')
        expect(many2many.locator(
            '[data-many2many-input]')).to_be_editable()
        expect(many2many.locator(
            'summary[aria-label="Columns"]')).to_be_visible()
        for action in ('Add', 'Remove', 'Undelete'):
            expect(many2many_actions.get_by_role(
                'button', name=action, exact=True)).to_be_visible()
        for one2many_action in (
                'Switch', 'Previous', 'Next', 'New', 'Open', 'Delete'):
            expect(many2many_actions.get_by_role(
                'button', name=one2many_action,
                exact=True)).to_have_count(0)
        many2many_input = many2many.locator(
            '[data-many2many-input]')
        many2many_input.fill('Typed Many to Many Search')
        many2many_input.press('F2')
        relation_search = page.get_by_role(
            'dialog', name='Search Many to Many')
        expect(relation_search).to_be_visible()
        expect(relation_search.locator(
            'input[name="query"]')).to_have_value(
                'Typed Many to Many Search')
        page.get_by_role('button', name='Cancel', exact=True).click()
        many2many_input.fill('Typed Many to Many Creation')
        many2many_input.press('F3')
        relation_record_dialog = page.locator(
            '.vs-relation-record-dialog')
        expect(relation_record_dialog).to_be_visible()
        expect(relation_record_dialog.locator(
            '[data-field="name"] input')).to_have_value(
                'Typed Many to Many Creation')
        relation_record_dialog.get_by_role(
            'button', name='Cancel', exact=True).click()
        page.get_by_role(
            'alertdialog', name='Unsaved changes').get_by_role(
                'button', name='Close without saving', exact=True).click()
        expect(relation_record_dialog).not_to_be_visible()
        many2many = page.locator('[data-field="many2many_value"]')
        many2many_input = many2many.locator('[data-many2many-input]')
        many2many_input.evaluate("el => el.scrollIntoView({block: 'center'})")
        with page.expect_response(
                lambda response: response.url.endswith('/autocomplete')):
            many2many_input.fill('Widget Group')
        completion = many2many.get_by_role('listbox')
        last_choice = completion.locator('.vs-relation-completion-action').last
        # A Playwright click may scroll even an overflow:hidden ancestor.
        # Check the actual hit target before any automatic scrolling.
        expect(last_choice).to_be_visible()
        self.assertTrue(last_choice.evaluate('''async el => {
            const list = el.closest('[role="listbox"]');
            await Promise.all(list.getAnimations().map(a => a.finished));
            const rect = el.getBoundingClientRect();
            const popup = list.getBoundingClientRect();
            const input = list.closest('[data-x2many-add-widget]')
                .querySelector('[data-many2many-input]').getBoundingClientRect();
            const panel = el.closest('.vs-x2many-panel').getBoundingClientRect();
            const x = rect.left + rect.width / 2;
            const y = rect.top + rect.height / 2;
            const gap = Math.min(Math.abs(popup.top - input.bottom),
                Math.abs(input.top - popup.bottom));
            const hit = document.elementFromPoint(x, y);
            if (!(gap < 6 && (y > panel.bottom || y < panel.top) &&
                    el.contains(hit))) {
                throw new Error(JSON.stringify({gap, input, popup, panel, y,
                    hit: hit?.className, parent: list.parentElement.className,
                    open: list.matches(':popover-open')}));
            }
            return true;
        }'''))
        # A soft keyboard can reduce the available space while the list is open.
        many2many_input.evaluate("""input => {
            Object.defineProperty(visualViewport, 'height', {
                value: input.getBoundingClientRect().bottom + 10, configurable: true});
            visualViewport.dispatchEvent(new Event('resize'));
        }""")
        popup = completion.bounding_box()
        self.assertGreaterEqual(popup['y'], 0)
        self.assertLessEqual(popup['y'] + popup['height'],
            many2many_input.bounding_box()['y'])
        page.evaluate("""() => {
            delete visualViewport.height;
            visualViewport.dispatchEvent(new Event('resize'));
        }""")
        many2many_input.press('ArrowDown')
        expect(completion.get_by_role('option').first).to_be_focused()
        page.keyboard.press('Escape')
        expect(completion).to_be_hidden()
        with page.expect_response(
                lambda response: response.url.endswith('/autocomplete')):
            many2many_input.fill('Widget Group T')
        expect(completion).to_be_visible()
        with page.expect_response(
                lambda response: response.url.endswith('/autocomplete')):
            many2many_input.fill('Widget Group Two')
        many2many_option = many2many.locator(
            '.vs-relation-option', has_text='Widget Group Two')
        expect(many2many_option).to_be_visible()
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/add')):
            many2many_option.click()
        many2many = page.locator('[data-field="many2many_value"]')
        expect(many2many.get_by_text(
            'Widget Group Two', exact=True)).to_be_visible()
        many2many_input = many2many.locator('[data-many2many-input]')
        with page.expect_response(
                lambda response: response.url.endswith('/autocomplete')):
            many2many_input.fill('Widget Group One')
        many2many_option = many2many.locator(
            '.vs-relation-option', has_text='Widget Group One')
        expect(many2many_option).to_be_visible()
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/add')):
            many2many_option.click()
        many2many = page.locator('[data-field="many2many_value"]')
        expect(many2many.get_by_text(
            'Widget Group One', exact=True)).to_be_visible()
        many2many_actions = many2many.get_by_role(
            'toolbar', name='Relation actions')
        many2many_actions.get_by_role(
            'button', name='Add', exact=True).click()
        expect(page.get_by_role(
            'dialog', name='Search Many to Many')).to_be_visible()
        page.get_by_role('button', name='Cancel', exact=True).click()
        many2many = page.locator('[data-field="many2many_value"]')
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            many2many.get_by_text(
                'Widget Group One', exact=True).click()
        many2many = page.locator('[data-field="many2many_value"]')
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            many2many.get_by_text(
                'Widget Group Two', exact=True).click(
                    modifiers=['Control'])
        many2many = page.locator('[data-field="many2many_value"]')
        expect(many2many.locator('.vs-row-selected')).to_have_count(2)
        many2many_actions = many2many.get_by_role(
            'toolbar', name='Relation actions')
        many2many_actions.get_by_role(
            'button', name='Remove', exact=True).click()
        many2many = page.locator('[data-field="many2many_value"]')
        expect(many2many.locator(
            '.vs-x2many-row-deleted')).to_have_count(2)
        many2many.get_by_role(
            'button', name='Undelete', exact=True).click()
        expect(many2many.locator('.vs-x2many-row-deleted')).to_have_count(1)
        many2many.get_by_role(
            'button', name='Undelete', exact=True).click()
        expect(page.locator(
            '[data-field="many2many_value"] '
            '.vs-x2many-row-deleted')).to_have_count(0)

        relation = page.locator(
            '[data-field="many2one_value"] [data-relation-input]')
        relation.click()
        expect(relation).to_have_css('border-bottom-color', 'rgb(51, 122, 183)')
        icons = page.locator('[data-field="many2one_value"] .vs-relation-icon')
        expect(icons).to_have_count(2)
        for prop in ('border-bottom', 'box-shadow'):
            style = relation.evaluate('(el, prop) => getComputedStyle(el).getPropertyValue(prop)', prop)
            for icon in icons.all():
                expect(icon).to_have_css(prop, style)
        page.emulate_media(reduced_motion='no-preference')
        page.evaluate('''() => {
            window.completionOpenings = 0;
            document.addEventListener('htmx:afterSwap', event => {
                const list = event.detail.elt;
                if (list.matches('.vs-relation-completion') &&
                        list.getAnimations().some(a => a.id === 'cassini-completion')) {
                    window.completionOpenings++;
                }
            });
        }''')
        expect(page.locator(
            '[data-field="many2one_value"] '
            '.vs-relation-completion')).not_to_be_visible()
        with page.expect_response(
                lambda response: '/many2one_value/autocomplete'
                in response.url):
            relation.fill('Widget Group O')
        completion = page.locator(
            '[data-field="many2one_value"] .vs-relation-completion')
        expect(completion).to_be_visible()
        with page.expect_response(
                lambda response: '/many2one_value/autocomplete'
                in response.url):
            relation.fill('Very Long Widget Group')
        long_option = completion.get_by_role(
            'option',
            name=(
                'Very Long Widget Group Suggestion That Must Stay on One '
                'Line'), exact=True)
        expect(long_option).to_be_visible()
        self.assertEqual(page.evaluate('window.completionOpenings'), 1)
        self.assertEqual(
            long_option.evaluate(
                'element => getComputedStyle(element).whiteSpace'),
            'nowrap')
        self.assertGreater(
            completion.bounding_box()['width'],
            relation.bounding_box()['width'])
        with page.expect_response(
                lambda response: '/many2one_value/autocomplete'
                in response.url):
            relation.fill('Widget Group O')
        expect(page.locator(
            '[data-field="many2one_value"] datalist')).to_have_count(0)
        with page.expect_response(
                lambda response: '/field/many2one_value'
                in response.url and '/autocomplete' not in response.url):
            completion.get_by_role(
                'option', name='Widget Group One', exact=True).click()
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                '[data-field="many2one_value"] '
                '[data-relation-input]')).to_have_value(
                    'Widget Group One')

        relation_widget = page.locator(
            '[data-field="many2one_value"] [data-relation-widget]')
        expect(relation_widget.get_by_role(
            'button', name='Open the record')).to_be_visible()
        expect(relation_widget.get_by_role(
            'button', name='Clear the field')).to_be_visible()
        relation_widget.get_by_role(
            'button', name='Open the record').click()
        relation_record_dialog = page.locator(
            '.vs-relation-record-dialog')
        expect(relation_record_dialog).to_be_visible()
        expect(relation_record_dialog.locator(
            '[data-field="name"] input')).to_have_value(
                'Widget Group One')
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(1)
        relation_record_dialog.get_by_role(
            'button', name='Cancel', exact=True).click()
        expect(relation_record_dialog).not_to_be_visible()

        relation_widget = page.locator(
            '[data-field="many2one_value"] [data-relation-widget]')
        relation_widget.get_by_role(
            'button', name='Open the record').click(
                modifiers=['Control'])
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
        relation_tab = page.locator(
            '#workspace-tabs .vs-tab',
            has_text='Widget Group One')
        expect(relation_tab).to_be_visible()
        relation_tab.locator('.vs-tab-close').click()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(1)

        relation_widget = page.locator(
            '[data-field="many2one_value"] [data-relation-widget]')
        with page.expect_response(
                lambda response: (
                    '/field/many2one_value' in response.url
                    and '/autocomplete' not in response.url)):
            relation_widget.get_by_role(
                'button', name='Clear the field').click()
        relation_widget = page.locator(
            '[data-field="many2one_value"] [data-relation-widget]')
        relation = relation_widget.locator('[data-relation-input]')
        with page.expect_response(
                lambda response: '/many2one_value/autocomplete'
                in response.url):
            relation.fill('Widget Group Tw')
        completion = relation_widget.locator('.vs-relation-completion')
        completion.get_by_role(
            'button', name='Search…', exact=True).click()
        relation_dialog = page.get_by_role(
            'dialog', name='Search Many to One')
        expect(relation_dialog).to_be_visible()
        expect(relation_dialog.locator(
            'input[name="query"]')).to_have_value('Widget Group Tw')
        expect(relation_dialog.locator(
            '.vs-relation-search-table')).to_be_visible()
        expect(relation_dialog.locator(
            'th', has_text='Name')).to_be_visible()
        group_two_row = relation_dialog.locator(
            '[data-relation-search-row]',
            has_text='Widget Group Two')
        group_two_row.click()
        expect(relation_dialog.get_by_role(
            'button', name='OK', exact=True)).to_be_enabled()
        relation_dialog.get_by_role(
            'button', name='OK', exact=True).click()
        expect(page.locator(
            '[data-field="many2one_value"] '
            '[data-relation-input]')).to_have_value(
                'Widget Group Two')

        relation_widget = page.locator(
            '[data-field="many2one_value"] [data-relation-widget]')
        with page.expect_response(
                lambda response: (
                    '/field/many2one_value' in response.url
                    and '/autocomplete' not in response.url)):
            relation_widget.get_by_role(
                'button', name='Clear the field').click()
        relation_widget = page.locator(
            '[data-field="many2one_value"] [data-relation-widget]')
        expect(relation_widget.locator(
            '[data-relation-input]')).to_have_value('')
        relation_widget.get_by_role(
            'button', name='Search a record').click()
        relation_dialog = page.get_by_role(
            'dialog', name='Search Many to One')
        relation_dialog.locator(
            '[data-relation-search-row]',
            has_text='Widget Group One').dblclick()
        expect(page.locator(
            '[data-field="many2one_value"] '
            '[data-relation-input]')).to_have_value(
                'Widget Group One')

        relation_widget = page.locator(
            '[data-field="many2one_value"] [data-relation-widget]')
        with page.expect_response(
                lambda response: (
                    '/field/many2one_value' in response.url
                    and '/autocomplete' not in response.url)):
            relation_widget.get_by_role(
                'button', name='Clear the field').click()
        relation_widget = page.locator(
            '[data-field="many2one_value"] [data-relation-widget]')
        expect(relation_widget.locator(
            '[data-relation-input]')).to_have_value('')
        relation = relation_widget.locator('[data-relation-input]')
        with page.expect_response(
                lambda response: '/many2one_value/autocomplete'
                in response.url):
            relation.fill('Created from Relation')
        completion = relation_widget.locator('.vs-relation-completion')
        completion.get_by_role(
            'button', name='Create…', exact=True).click()
        relation_record_dialog = page.locator(
            '.vs-relation-record-dialog')
        expect(relation_record_dialog).to_be_visible()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(1)
        related_name = relation_record_dialog.locator(
            '[data-field="name"] input')
        expect(related_name).to_have_value('Created from Relation')
        expect(relation_record_dialog.locator(
            '.vs-form input:focus, .vs-form select:focus, '
            '.vs-form textarea:focus')).to_have_count(1)
        with page.expect_response(
                lambda response: '/records/save' in response.url):
            relation_record_dialog.get_by_role(
                'button', name='OK', exact=True).click()
        expect(relation_record_dialog).not_to_be_visible()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(1)
        expect(page.locator(
                '[data-field="many2one_value"] '
                '[data-relation-input]')).to_have_value(
                    'Created from Relation')
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                '[data-field="many2one_value"] '
                '[data-relation-input]')).to_have_value(
                    'Created from Relation')

        page.get_by_role(
            'button', name='Change Character', exact=True).click()
        expect(page.locator(
                '[data-field="char_value"] input')).to_have_value(
                    'Instance Widget Beta')
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                '[data-field="char_value"] input')).to_have_value(
                    'Instance Widget Beta')

        page.get_by_role(
            'button', name='Cassini List Form',
            exact=True).click()
        expect(page.locator('.vs-list-form .vs-card')).to_have_count(3)
        expect(page.locator('#active-panel .vs-search-input')).to_be_focused()
        gamma_name = page.locator('.vs-list-form input[value="Widget Gamma"]')
        with page.expect_response('**/field/char_value'):
            gamma_name.fill('Second List Draft')
            gamma_name.blur()
        beta_card = page.locator(
            '.vs-card', has=page.locator(
                'input[value="Widget Beta"]'))
        beta_name = beta_card.locator('[data-field="char_value"] input')
        beta_name.press('Control+A')
        with page.expect_response(
                lambda response: '/field/char_value' in response.url):
            beta_name.press_sequentially('List Form Draft')
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
            'input[value="List Form Draft"]')).to_be_visible()
        expect(page.locator('input[value="Second List Draft"]')).to_be_visible()
        with page.expect_response(
                lambda response:
                response.url.endswith('/records/save')):
            page.get_by_role(
                'button', name='Save', exact=True).click()
        with Transaction().start(self.database, 1):
            saved = Widget.search([('char_value', 'in',
                        ['List Form Draft', 'Second List Draft'])])
            self.assertCountEqual([row.char_value for row in saved],
                ['List Form Draft', 'Second List Draft'])
        page.locator('.vs-window-title').click()
        page.get_by_role(
            'menuitem', name='Revisions', exact=True).click()
        expect(page.get_by_role(
                'dialog', name='Revisions')).to_be_visible()
        expect(page.locator(
                '.vs-revision-list li').first).to_be_visible()
        page.get_by_role('button', name='Close', exact=True).click()
        expect(page.get_by_role(
                'dialog', name='Revisions')).not_to_be_visible()

        page.locator('.vs-window-title').click()
        page.get_by_role('menuitem', name='View logs', exact=True).click()
        logs = page.locator('.vs-log-dialog')
        logs.get_by_role('button', name='Revisions', exact=True).click()
        page.get_by_role('button', name='Current values').click()
        expect(logs).to_have_count(0)
        expect(page.locator('.vs-revision-list')).to_have_count(0)

        page.get_by_role(
            'button', name='Cassini Calendar',
            exact=True).click()
        expect(page.locator('.vs-calendar')).to_be_visible()
        header = page.locator('.vs-calendar-header')
        expect(header.locator('button .vs-icon')).to_have_count(6)
        expect(header.locator('h2 + button')).to_have_accessible_name('Next')
        expect(page.locator('#active-panel .vs-search-input')).to_be_focused()
        expect(page.locator('.vs-calendar-event')).to_have_count(2)
        today = page.locator('.vs-calendar-day[aria-current="date"]')
        expect(today).to_have_attribute('aria-label', self.today.isoformat())
        expect(today.locator('.vs-calendar-event .vs-link-button',
                has_text='List Form Draft')).to_be_visible()
        expect(page.locator('.vs-calendar-detail')).to_have_count(0)
        desktop = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 560})
        main = page.locator('.vs-main')
        bars = [page.locator(selector) for selector in (
            '.vs-header', '#workspace-tabs', '#active-panel .vs-toolbar')]
        # Let the calendar and mobile layout settle before scrolling.
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        expect(page.locator('#cassini.vs-panel-none')).to_be_visible()
        expect(page.locator('.htmx-settling')).to_have_count(0)
        main.evaluate('''node => Promise.all(node.getAnimations({subtree: true})
            .filter(a => a.effect.getTiming().iterations !== Infinity)
            .map(a => a.finished.catch(() => {})))''')
        main.evaluate('node => { node.scrollLeft = 100; }')
        for bar in bars:
            expect(bar).to_be_visible()
        main.evaluate('node => { node.scrollTop = node.scrollHeight; }')
        for bar in bars:
            expect(bar).to_be_hidden()
        main.evaluate('node => { node.scrollTop = 0; }')
        for bar in bars:
            expect(bar).to_be_visible()
        expect(page.get_by_role('button', name='Unlock', exact=True)).to_be_visible()
        expect(page.locator('.vs-calendar-move')).to_have_count(0)
        with page.expect_response(
                lambda response: '/calendar/day/'
                in response.url and response.url.endswith('/new')):
            page.get_by_role(
                'button',
                name='New event on ' + date.today().isoformat()).click()
        expect(page.get_by_role('button', name='Lock', exact=True)).to_be_visible()
        page.set_viewport_size(desktop)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        expect(page.locator('.vs-calendar-event')).to_have_count(3)
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('.vs-calendar-event')).to_have_count(3)
        page.get_by_role(
            'navigation', name='Calendar mode').get_by_role(
                'button', name='Week', exact=True).click()
        expect(page.locator('.vs-calendar-week')).to_be_visible()
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('.vs-calendar-week')).to_be_visible()
        with page.expect_response(
                lambda response: '/calendar/mode/month'
                in response.url):
            page.get_by_role(
                'navigation', name='Calendar mode').get_by_role(
                    'button', name='Month', exact=True).click()
        initial_month = page.locator('.vs-calendar-header h2').text_content()
        with page.expect_response(
                lambda response: '/calendar/next'
                in response.url):
            page.get_by_role('button', name='Next', exact=True).click()
        expect(page.locator(
                '.vs-calendar-header h2')).not_to_have_text(initial_month)
        next_month = page.locator('.vs-calendar-header h2').text_content()
        self.assertNotEqual(next_month, initial_month)
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
                '.vs-calendar-header h2')).to_have_text(next_month)

        page.get_by_role(
            'button', name='Cassini Scan Code',
            exact=True).click()
        code = page.get_by_role('textbox', name='Code')
        code.fill('Scanned Character')
        with page.expect_response(
                lambda response: response.url.endswith('/scan')):
            page.get_by_role(
                'button', name='Scan', exact=True).click()
        active_char = page.locator(
            '.vs-active-panel > .vs-screen '
            '[data-field="char_value"] input')
        expect(active_char).to_have_value(
                    'Scanned Character')
        page.reload(wait_until='domcontentloaded')
        expect(active_char).to_have_value('Scanned Character')
