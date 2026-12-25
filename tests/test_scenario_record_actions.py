from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.pyson import Eval, PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestRecordActions(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionKeyword = pool.get('ir.action.keyword')
            Attachment = pool.get('ir.attachment')
            Group = pool.get('res.group')
            Menu = pool.get('ir.ui.menu')
            Note = pool.get('ir.note')

            action, = ActionWindow.create([{
                        'name': 'Cassini Record Actions',
                        'res_model': 'res.group',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            related_action, = ActionWindow.create([{
                        'name': 'Cassini Related Groups',
                        'res_model': 'res.group',
                        'domain': PYSONEncoder().encode([
                                ('id', '=', Eval('active_id', -1)),
                                ]),
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ActionKeyword.create([{
                        'keyword': 'form_relate',
                        'model': 'res.group,-1',
                        'action': related_action.id,
                        }])
            Menu.create([{
                        'name': 'Cassini Record Actions',
                        'action': str(action),
                        }])
            Group.create([{
                        'name': 'Cassini Empty Attachment Group',
                        }])
            group, = Group.create([{'name': 'Cassini Action Group'}])
            cls.attachment_group_id = group.id
            cls.log_action = 'long_action_' * 10
            pool.get('ir.model.log').create([{
                        'resource': str(group),
                        'user': 1,
                        'event': 'button',
                        'target': cls.log_action if not i else f'action_{i}',
                        } for i in range(40)])
            Attachment.create([{
                        'name': 'cassini-action.txt',
                        'type': 'data',
                        'data': b'Cassini attachment',
                        'resource': str(group),
                        }])
            note, = Note.create([{
                        'message': 'Cassini note',
                        'resource': str(group),
                        }])
            Note.write([note], {'unread': True})
            transaction.commit()

    @browser()
    def test(self, page: Page):
        # Measure the panel without its vertical entrance animation.
        page.emulate_media(reduced_motion='reduce')
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        expect(page.locator('.vs-sidebar[data-panel-kind="menu"]')).to_have_css(
            'background-color', 'rgb(248, 248, 248)')
        page.get_by_role(
            'button', name='Cassini Record Actions',
            exact=True).click()

        group_name = page.get_by_text(
            'Cassini Action Group', exact=True)
        expect(group_name).to_have_count(1)
        rows = page.locator('.vs-row')
        initial_rows = rows.count()
        window_menu = page.locator('details.vs-window-menu')
        expect(window_menu.locator('.vs-window-title')).to_have_attribute(
            'aria-label', 'Window actions: Cassini Record Actions')
        expect(page.locator('.vs-window-heading-label')).to_have_text(
            'Cassini Record Actions')
        expect(page.locator('.vs-toolbar')).to_have_css(
            'border-bottom-width', '0px')
        for selector in ('.vs-header', '.vs-toolbar'):
            expect(page.locator(selector)).to_have_css(
                'background-color', 'rgb(248, 248, 248)')
        expect(page.locator('.vs-search-toolbar')).to_have_css(
            'border-top-width', '0px')
        expect(page.locator('.vs-search-toolbar')).to_have_css(
            'background-color', 'rgb(255, 255, 255)')
        main_box = page.locator('.vs-main').bounding_box()
        panel_box = page.locator('#active-panel').bounding_box()
        self.assertAlmostEqual(
            panel_box['y'] + panel_box['height'],
            main_box['y'] + main_box['height'], delta=1)
        table_top = page.locator('.vs-table-wrap').bounding_box()['y']
        toolbar_height = page.locator('.vs-toolbar').bounding_box()['height']
        title = window_menu.locator('.vs-window-title-text')
        arrow = window_menu.locator('.vs-window-title-icon')
        actions = window_menu.locator('.vs-window-menu-list')
        page.emulate_media(reduced_motion='no-preference')
        arrow.click()
        expect(actions).to_be_visible()
        expect(actions).to_have_css('animation-name', 'vs-unfold')
        title.click()
        expect(actions).to_be_hidden()
        page.emulate_media(reduced_motion='reduce')
        title.click()
        expect(actions).to_be_visible()
        expect(actions).to_have_css('animation-name', 'none')
        page.emulate_media(reduced_motion='no-preference')
        expect(page.locator('.vs-toolbar')).to_have_css('z-index', '150')
        expect(window_menu.locator(
            '.vs-window-menu-list')).to_have_css('z-index', '155')
        expect(window_menu.locator(
            '.vs-window-menu-list')).to_have_css('position', 'absolute')
        self.assertAlmostEqual(
            page.locator('.vs-table-wrap').bounding_box()['y'],
            table_top, delta=1)
        self.assertAlmostEqual(
            page.locator('.vs-toolbar').bounding_box()['height'],
            toolbar_height, delta=1)
        labels = actions.get_by_role('menuitem').all_text_contents()
        self.assertEqual([label.strip() for label in labels], [
                'Share tab', 'Switch view', 'Previous', 'Next', 'Search',
                'New', 'Save', 'Reload/Undo', 'Duplicate', 'Delete',
                'View logs', 'Attachments', 'Notes', 'Action',
                'Relate', 'Print', 'Export', 'Import', 'Close tab',
                ])
        for name, keys in [('View logs', 'Ctrl+Shift+L'), ('New', 'Alt+N'),
                ('Attachments', 'Ctrl+Shift+T'), ('Notes', 'Ctrl+Shift+O'),
                ('Action', 'Ctrl+E'), ('Close tab', 'Alt+W')]:
            item = actions.get_by_role('menuitem', name=name, exact=True)
            expect(item).to_have_attribute('data-shortcut', keys)
            self.assertIn(keys, item.evaluate(
                "el => getComputedStyle(el, '::after').content"))
        expect(actions.get_by_role('separator')).to_have_count(7)
        expect(actions.locator(
            '[data-share-tab] + hr.vs-popup-separator')).to_be_visible()
        viewport = page.viewport_size
        self.assertGreater(actions.bounding_box()['height'], 384)
        self.assertLessEqual(
            actions.get_by_role('menuitem').first.bounding_box()['height'], 32)
        # Resizing replaces the desktop toolbar with a new mobile menu.
        arrow.click()
        expect(actions).to_be_hidden()
        page.set_viewport_size({'width': 390, 'height': 540})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        page.locator('#workspace-tabs .vs-tab-active .vs-tab-actions').click()
        expect(actions).to_be_visible()
        box = actions.bounding_box()
        self.assertLessEqual(box['y'] + box['height'], 540)
        self.assertTrue(actions.evaluate(
            'menu => menu.scrollHeight > menu.clientHeight'))
        page.set_viewport_size(viewport)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        if actions.is_visible():
            arrow.click()
        expect(actions).to_be_hidden()

        empty_group = page.get_by_text(
            'Cassini Empty Attachment Group', exact=True)
        empty_group.click()
        empty_attachments = page.locator('details.vs-attachment-popup')
        empty_attachments.locator('summary').click()
        empty_preview = empty_attachments.get_by_role(
            'menuitem', name='Preview', exact=True)
        expect(empty_preview).to_be_enabled()
        empty_preview.click()
        preview = page.locator('aside.vs-attachment-preview')
        expect(preview).to_contain_text('No attachments')
        preview.get_by_role('button', name='Close', exact=True).click()

        group_row = group_name.locator('xpath=ancestor::tr')
        group_position = group_row.evaluate(
            'row => Array.from(row.parentElement.children).indexOf(row) + 1')
        with page.expect_response(
                lambda response: '/select?row=true' in response.url):
            group_name.click()
        expect(group_row.get_by_role(
            'checkbox', name='Select record')).to_be_checked()
        expect(page.get_by_role(
            'group', name='Record navigation')).to_contain_text(
                '%s/%s' % (group_position, initial_rows))

        tabs = page.locator('#workspace-tabs .vs-tab')
        tab_count = tabs.count()
        title.click()
        actions.get_by_role('menuitem', name='View logs', exact=True).click()
        logs = page.get_by_role('dialog', name='Logs (Cassini Action Group)')
        expect(logs.get_by_label('Model', exact=True)).to_have_value('res.group')
        expect(logs.get_by_label('ID', exact=True)).to_have_value(
            str(self.attachment_group_id))
        expect(logs.get_by_label('Created at')).not_to_have_value('')
        expect(logs.locator('.vs-table')).to_be_visible()
        expect(logs.locator('col[data-column-field="resource"]')).to_have_count(0)
        action = logs.get_by_text(self.log_action, exact=True)
        expect(action).to_have_css('text-overflow', 'ellipsis')
        action.hover()
        expect(action.locator('..')).to_have_attribute('title', self.log_action)
        self.assertGreater(logs.evaluate('el => el.offsetWidth'),
            viewport['width'] * .9)
        page.set_viewport_size({'width': 390, 'height': 780})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        expect(logs.locator('.vs-table')).to_have_attribute('data-layout', 'cards')
        self.assertTrue(logs.evaluate('el => el.scrollWidth <= el.clientWidth'))
        close = logs.get_by_role('button', name='Close', exact=True)
        for height in (780, 360):
            page.set_viewport_size({'width': 390, 'height': height})
            expect(close).to_be_in_viewport(ratio=.99)
            self.assertTrue(logs.evaluate('el => el.scrollHeight <= el.clientHeight'))
            listing = logs.locator('.vs-screen > .vs-table-wrap')
            self.assertTrue(listing.evaluate('''el => {
                el.scrollTop = el.scrollHeight;
                return el.clientHeight > 0 && el.scrollTop > 0;
            }'''))
            expect(close).to_be_in_viewport(ratio=.99)
        page.set_viewport_size(viewport)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        expect(tabs).to_have_count(tab_count)
        logs.get_by_role('button', name='Close').click()
        expect(logs).to_have_count(0)
        expect(group_row.get_by_role('checkbox', name='Select record')).to_be_checked()

        long_name = 'Report-' + 'monthly-' * 15 + '2026-12.txt'
        attachment_popup = page.locator('details.vs-attachment-popup')
        expect(attachment_popup.locator(
            '.vs-resource-badge')).to_have_text('1')
        attachment_popup.locator('summary').click()
        expect(attachment_popup.get_by_role(
            'menuitem', name='cassini-action.txt')).to_be_visible()
        with page.expect_response(
                lambda response: response.url.endswith(
                    '/attachments/upload')):
            attachment_popup.locator(
                '[data-attachment-input]').set_input_files({
                    'name': long_name,
                    'mimeType': 'text/plain',
                    'buffer': b'Second attachment',
                    })
        attachment_popup = page.locator('details.vs-attachment-popup')
        expect(attachment_popup.locator(
            '.vs-resource-badge')).to_have_text('2')
        with page.expect_response(
                lambda response: response.url.endswith(
                    '/attachments/upload')):
            attachment_popup.locator('summary').evaluate(
                '''summary => {
                    const transfer = new DataTransfer();
                    transfer.items.add(new File(
                        ["Dropped attachment"], "dropped.txt",
                        {type: "text/plain"}));
                    summary.dispatchEvent(new DragEvent("drop", {
                        bubbles: true,
                        cancelable: true,
                        dataTransfer: transfer,
                    }));
                }''')
        attachment_popup = page.locator('details.vs-attachment-popup')
        expect(attachment_popup.locator(
            '.vs-resource-badge')).to_have_text('3')
        attachment_popup.locator('summary').click()
        for mobile in (False, True):
            if mobile:
                page.set_viewport_size({'width': 390, 'height': 780})
                expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
                page.locator('.vs-mobile-tools').click()
                attachment_popup.locator('summary').click()
            item = attachment_popup.get_by_role('menuitem', name=long_name, exact=True)
            expect(item).to_be_visible()
            expect(item).to_have_attribute('title', long_name)
            prefix = item.locator('.vs-attachment-name > span').first
            expect(prefix).to_have_css('text-overflow', 'ellipsis')
            self.assertTrue(prefix.evaluate(
                    'el => el.scrollWidth > el.clientWidth && el.clientWidth > 0'))
            self.assertTrue(attachment_popup.locator('.vs-popup-menu').evaluate(
                    'el => el.scrollWidth <= el.clientWidth'))
        page.set_viewport_size(viewport)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        attachment_popup.locator('summary').click()
        preview_menu_item = attachment_popup.get_by_role(
            'menuitem', name='Preview', exact=True)
        expect(preview_menu_item.locator(
            '.vs-attachment-preview-toggle')).to_have_class(
                'vs-attachment-preview-toggle')
        preview_menu_item.click()
        preview = page.locator('aside.vs-attachment-preview')
        expect(preview).to_be_visible()
        expect(preview.get_by_role(
            'heading', name='Attachment preview')).to_have_count(0)
        expect(preview).to_have_css('resize', 'horizontal')
        expect(preview).to_have_css('direction', 'rtl')
        expect(preview).to_have_css('background-color', 'rgb(255, 255, 255)')
        preview_box = preview.bounding_box()
        panel_box = page.locator('#active-panel').bounding_box()
        self.assertAlmostEqual(
            preview_box['y'] + preview_box['height'],
            panel_box['y'] + panel_box['height'], delta=1)
        preview_width = preview.bounding_box()['width']
        preview.evaluate('element => element.style.width = "28rem"')
        self.assertGreater(preview.bounding_box()['width'], preview_width)
        attachment_name = preview.get_by_role('heading', level=4)
        expect(attachment_name).to_be_visible()
        expect(attachment_name).to_have_css('text-align', 'center')
        expect(attachment_name).to_have_css('font-weight', '700')
        expect(preview.locator(
            '.vs-attachment-preview-toolbar')).to_have_css(
                'justify-content', 'center')
        close_button = preview.get_by_role('button', name='Close', exact=True)
        self.assertGreater(
            close_button.bounding_box()['x'],
            preview.locator(
                '.vs-attachment-preview-navigation').bounding_box()['x'])
        attachment_popup.locator('summary').click()
        expect(attachment_popup.get_by_role(
            'menuitem', name='Preview', exact=True).locator(
                '.vs-attachment-preview-toggle')).to_have_class(
                    'vs-attachment-preview-toggle '
                    'vs-attachment-preview-toggle-active')
        expect(attachment_popup.get_by_role(
            'menuitem', name='Preview', exact=True).locator(
                '.vs-attachment-preview-toggle')).to_have_css(
                    'background-color', 'rgb(51, 122, 183)')
        attachment_popup.locator('summary').click()
        expect(preview.locator(
            '.vs-attachment-preview-count')).to_have_text('1/3')
        preview.get_by_role('button', name='Next', exact=True).click()
        preview = page.locator('aside.vs-attachment-preview')
        expect(preview.locator(
            '.vs-attachment-preview-count')).to_have_text('2/3')
        page.set_viewport_size({'width': 390, 'height': 740})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        popup = page.get_by_role('dialog', name='Attachment preview')
        expect(popup).to_be_visible()
        self.assertTrue(popup.evaluate('dialog => dialog.matches(":modal")'))
        self.assertLessEqual(popup.bounding_box()['width'], 390)
        popup.get_by_role('button', name='Next', exact=True).click()
        expect(popup.locator('.vs-attachment-preview-count')).to_have_text('3/3')
        page.reload(wait_until='domcontentloaded')
        expect(popup.locator('.vs-attachment-preview-count')).to_have_text('3/3')
        page.keyboard.press('Escape')
        expect(preview).to_have_count(0)
        page.locator('.vs-toolbar-actions .vs-mobile-tools').click()
        attachment_popup.locator('summary').click()
        preview_menu_item.click()
        expect(popup).to_be_visible()
        page.set_viewport_size(viewport)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        expect(popup).to_have_count(0)
        expect(preview).to_have_css('resize', 'horizontal')
        preview.get_by_role('button', name='Close', exact=True).click()
        expect(page.locator('aside.vs-attachment-preview')).to_have_count(0)
        attachment_popup.locator('summary').click()
        attachment_popup.get_by_role(
            'menuitem', name='Manage...', exact=True).click()
        attachment_dialog = page.locator('.vs-relation-record-dialog')
        expect(attachment_dialog).to_be_visible()
        expect(attachment_dialog).to_contain_text(
            'Attachments (Cassini Action Group)')
        attachment_actions = attachment_dialog.get_by_role(
            'toolbar', name='Relation actions')
        for action in ('Switch', 'Previous', 'Next', 'New', 'Open',
                'Delete', 'Undelete'):
            expect(attachment_actions.get_by_role(
                'button', name=action, exact=True)).to_be_visible()
        expect(attachment_actions.get_by_role(
            'button', name='New', exact=True)).to_be_enabled()
        attachment_rows = attachment_dialog.locator(
            '.vs-x2many-content .vs-row')
        attachment_row_count = attachment_rows.count()
        attachment_actions.get_by_role(
            'button', name='Switch', exact=True).click()
        attachment_binary = attachment_dialog.locator(
            '.vs-x2many-form [data-field="data"]').first
        expect(attachment_binary.get_by_role(
            'link', name='Save as', exact=True)).to_be_visible()
        expect(attachment_binary.locator(
            '[data-binary-select]')).to_have_count(0)
        download_link = attachment_binary.get_by_role(
            'link', name='Save as', exact=True)
        with page.expect_download() as download_info:
            download_link.click()
        self.assertEqual(
            download_info.value.suggested_filename,
            download_link.get_attribute('download'))
        with page.expect_response(
                lambda response: '/x2many/' in response.url
                and '/field/data' in response.url):
            attachment_binary.get_by_role(
                'button', name='Clear', exact=True).click()
        expect(attachment_binary.locator(
            '[data-binary-size]')).to_have_value('')
        expect(attachment_binary.locator(
            '[data-binary-select]')).to_be_visible()
        with page.expect_response(
                lambda response: '/x2many/' in response.url
                and '/field/data' in response.url):
            attachment_binary.locator('input[type="file"]').set_input_files({
                'name': 'replacement.txt',
                'mimeType': 'text/plain',
                'buffer': b'Replacement attachment',
                })
        expect(attachment_binary.locator(
            '[data-binary-size]')).to_have_value('22B')
        expect(attachment_binary.get_by_role(
            'link', name='Save as', exact=True)).to_have_attribute(
                'download', 'replacement.txt')
        attachment_actions.get_by_role(
            'button', name='Switch', exact=True).click()
        attachment_actions.get_by_role(
            'button', name='New', exact=True).click()
        expect(attachment_rows).to_have_count(attachment_row_count + 1)
        new_attachment = attachment_rows.last
        expect(new_attachment.locator(
            'input:not([readonly])').first).to_be_visible()
        with page.expect_response(
                lambda response: '/x2many/' in response.url
                and '/field/data' in response.url):
            new_attachment.locator('input[type="file"]').set_input_files({
                'name': 'managed-through-dialog.txt',
                'mimeType': 'text/plain',
                'buffer': b'Managed attachment',
                })
        with page.expect_response(
                lambda response: '/x2many/' in response.url
                and '/field/name' in response.url):
            name_input = new_attachment.locator(
                'input[type="text"]:not([readonly])').first
            name_input.fill('managed-through-dialog.txt')
            name_input.blur()
        with page.expect_response(
                lambda response: response.url.endswith('/records/save')):
            attachment_dialog.get_by_role('button', name='OK', exact=True).click()
        expect(attachment_dialog).to_have_count(0)
        with Transaction().start(self.database, 1):
            Attachment = Pool().get('ir.attachment')
            attachments = Attachment.search([
                    ('resource', '=', 'res.group,%s' % (
                        self.attachment_group_id,)),
                    ('name', '=', 'managed-through-dialog.txt'),
                    ])
            self.assertEqual(len(attachments), 1)
            self.assertEqual(attachments[0].data, b'Managed attachment')

        notes = page.locator('[data-shortcut-action="note"]')
        expect(notes.locator('.vs-resource-badge')).to_have_text('1/1')
        notes.click()
        note_dialog = page.locator('.vs-relation-record-dialog')
        expect(note_dialog).to_be_visible()
        expect(note_dialog).to_contain_text(
            'Notes (Cassini Action Group)')
        note_actions = note_dialog.get_by_role(
            'toolbar', name='Relation actions')
        expect(note_actions.get_by_role(
            'button', name='New', exact=True)).to_be_enabled()
        expect(note_actions.get_by_role(
            'button', name='Open', exact=True)).to_be_enabled()
        for action in ('Cancel', 'OK'):
            message = 'Note via dialog ' + action
            note_actions.get_by_role(
                'button', name='New', exact=True).click()
            text = note_dialog.locator('[data-field="message"] textarea')
            text.fill(message)
            text.blur()
            note_dialog.get_by_role('button', name='Close', exact=True).click()
            expect(note_actions).to_be_visible()
            expect(note_dialog).to_contain_text(message)
            note_dialog.get_by_role('button', name=action, exact=True).click()
            expect(note_dialog).to_have_count(0)
            with Transaction().start(self.database, 1):
                Note = Pool().get('ir.note')
                saved = Note.search([('message', '=', message)])
                if action == 'Cancel':
                    self.assertFalse(saved)
                else:
                    self.assertEqual(len(saved), 1)
                    self.assertEqual(str(saved[0].resource),
                        'res.group,%s' % self.attachment_group_id)
            if action == 'Cancel':
                notes.click()

        relate = page.locator(
            'details.vs-action-popup[data-action-category="relate"]')
        relate.locator('summary').click()
        relate.get_by_role(
            'menuitem', name='Cassini Related Groups').click()
        expect(page.locator(
            '.vs-tab-active .vs-tab-title')).to_have_text(
                'Cassini Related Groups (Cassini Action Group)')
        page.locator('.vs-tab-active .vs-tab-close').click()

        window_menu.locator('.vs-window-title').click()
        window_menu.get_by_role(
            'menuitem', name='Duplicate', exact=True).click()
        expect(rows).to_have_count(initial_rows + 1)

        window_menu.locator('.vs-window-title').click()
        window_menu.get_by_role(
            'menuitem', name='Export',
            exact=True).click()
        export_dialog = page.get_by_role(
            'dialog', name='CSV Export: Cassini Record Actions')
        expect(export_dialog).to_be_visible()
        expect(export_dialog.get_by_text(
            'All Fields', exact=True)).to_be_visible()
        expect(export_dialog.get_by_text(
            'Fields Selected', exact=True)).to_be_visible()
        expect(export_dialog.locator(
            '[data-csv-selected-field="name"]')).to_have_count(1)
        parent_field = export_dialog.locator(
            '[data-csv-field-choice][data-csv-field="parent"]')
        with page.expect_response(
                lambda response: '/csv/fields' in response.url):
            parent_field.locator(
                'xpath=ancestor::li[1]').locator(
                    '[data-csv-expand]').click()
        expect(parent_field.locator(
            'xpath=ancestor::li[1]').locator(
                ':scope > .vs-csv-field-children')).to_contain_text('Name')
        export_dialog.locator('[name="export_name"]').fill(
            'Cassini Group Export')
        with page.expect_response(
                lambda response: response.url.endswith('/export/save')):
            export_dialog.get_by_role(
                'button', name='Save Export', exact=True).click()
        export_dialog = page.get_by_role(
            'dialog', name='CSV Export: Cassini Record Actions')
        expect(export_dialog.get_by_role(
            'button', name='Cassini Group Export',
            exact=True)).to_be_visible()
        export_dialog.get_by_role(
            'button', name='Cassini Group Export', exact=True).click()
        export_dialog.get_by_text(
            'CSV Parameters', exact=True).click()
        export_dialog.locator('[name="delimiter"]').fill(';')
        with page.expect_download() as download_info:
            export_dialog.get_by_role(
                'button', name='Save As...', exact=True).click()
        download = download_info.value
        self.assertEqual(download.suggested_filename, 'res_group.csv')
        export_content = download.path().read_text()
        self.assertIn('Cassini Action Group', export_content)
        export_dialog.get_by_role(
            'button', name='Close', exact=True).click()

        window_menu.locator('.vs-window-title').click()
        window_menu.get_by_role(
            'menuitem', name='Delete', exact=True).click()
        confirmation = page.get_by_role(
            'alertdialog', name='Confirm action')
        expect(confirmation).to_contain_text(
            'Delete this record?')
        expect(confirmation.get_by_role('checkbox')).to_have_count(0)
        confirmation.get_by_role(
            'button', name='Continue', exact=True).click()
        expect(rows).to_have_count(initial_rows)

        window_menu.locator('.vs-window-title').click()
        window_menu.locator('.vs-window-menu-list').evaluate(
            'menu => { menu.scrollTop = menu.scrollHeight; }')
        window_menu.get_by_role(
            'menuitem', name='Import', exact=True).click()
        import_dialog = page.get_by_role(
            'dialog', name='CSV Import: Cassini Record Actions')
        expect(import_dialog).to_be_visible()
        import_dialog.locator('[name="file"]').set_input_files({
            'name': 'groups.csv',
            'mimeType': 'text/csv',
            'buffer': b'Name\nCassini Imported Group\n',
            })
        with page.expect_response(
                lambda response: response.url.endswith(
                    '/import/autodetect')):
            import_dialog.get_by_role(
                'button', name='Auto-Detect', exact=True).click()
        expect(import_dialog.locator(
            '[data-csv-selected-field="name"]')).to_have_count(1)
        expect(import_dialog.locator('[name="skip"]')).to_have_value('1')
        with page.expect_response(
                lambda response: response.url.endswith('/import')):
            import_dialog.get_by_role(
                'button', name='Import', exact=True).click()
        expect(page.get_by_text(
                'Cassini Imported Group', exact=True)).to_be_visible()
        expect(rows).to_have_count(initial_rows + 1)

        switch = page.get_by_label('Switch view')
        expect(switch).to_have_attribute('data-next-view', 'form')
        switch.click()
        name = page.locator('[data-field="name"] input')
        original_name = name.input_value()
        name.press('Control+A')
        with page.expect_response(
                lambda response: '/field/name' in response.url):
            name.press_sequentially('Unsaved Action Group')
        expect(name).to_have_value('Unsaved Action Group')

        page.get_by_role(
            'button', name='Discard changes', exact=True).click()
        confirmation = page.get_by_role(
            'alertdialog', name='Confirm action')
        expect(confirmation).to_contain_text(
            'Discard the unsaved changes to this record?')
        keep = confirmation.get_by_role('button', name='Keep editing')
        expect(keep).to_be_focused()
        keep.click()
        expect(name).to_have_value('Unsaved Action Group')
        page.get_by_role(
            'button', name='Discard changes', exact=True).click()
        confirmation.get_by_role(
            'button', name='Discard', exact=True).click()
        expect(page.locator(
                '[data-field="name"] input')).to_have_value(
                    original_name)
