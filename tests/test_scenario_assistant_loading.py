import json
import os
import re
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import time_ns
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond import __version__ as tryton_version
import trytond.config as config
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import ChatTestCase
from trytond.modules.voyager.tests.tools import browser


class TestAssistantLoading(ChatTestCase):
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(patch.dict(os.environ))
        os.environ.pop('DISPLAY', None)
        os.environ.pop('WAYLAND_DISPLAY', None)
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWizard = pool.get('ir.action.wizard')
            ActionWindow = pool.get('ir.action.act_window')
            Conversation = pool.get('nantic.chat.conversation')
            cls.has_workspaces = bool(ActionWindow.search([
                        ('res_model', '=', 'nantic.chat.workspace')], limit=1))
            Menu = pool.get('ir.ui.menu')
            Notification = pool.get('res.notification')
            Update = pool.get('nantic_connection.notification')
            UpdateWizard = pool.get(
                'nantic_connection.notification.wizard')
            Documentation = pool.get('nantic_connection.documentation')
            Paragraph = pool.get('nantic_connection.documentation.paragraph')
            manual, = Documentation.create([{
                        'title': 'Conversation manual',
                        'checksum': 'conversation-manual',
                        'type': pool.get('ir.model.data').get_id(
                            'nantic_connection', 'documentation_type_user_manual'),
                        'active': True,
                        }])
            Paragraph.create([{
                        'document': manual.id,
                        'sequence': sequence,
                        'content': content,
                        } for sequence, content in enumerate([
                            '# Conversation history',
                            'Browse {model:nantic.chat.conversation} here.',
                            'Read the **complete message**.',
                            '## Details',
                            'Review the {model:nantic.chat.conversation}.',
                            '### Next steps',
                            'Open {model:nantic.chat.conversation}.',
                            '- Reply\n- Archive',
                            '# Conversation lines',
                            'Browse {model:nantic.chat.conversation.line}.',
                            '# Wizard instructions',
                            'Select a site in {model:www.uri.builder.ask}.',
                            ], 1)])
            conversation = Conversation(
                identifier='12345678-1234-1234-1234-123456789012',
                title='Markdown conversation')
            conversation.save()
            png = (Path(__file__).parents[1] / 'static' / 'cassini-orbit-192.png').read_bytes()
            reader, = pool.get('res.user').create([{
                        'name': 'Another reader', 'login': 'another-reader',
                        'password': cls.password,
                        }])
            if cls.has_workspaces:
                Workspace = pool.get('nantic.chat.workspace')
                Workspace.create([{'name': 'Test desktop'}])
                with transaction.set_user(reader.id):
                    Workspace.create([{'name': 'Reader desktop'}])
            from trytond.modules.nantic_connection.chat_tools import (
                Artifact, RECORD_DELIMITER)
            image, _, _, _ = Artifact.execute(conversation, 'spring.png', png)
            cls.image_usage = image['usage']
            token = image['tag'][len(RECORD_DELIMITER):-len(RECORD_DELIMITER)]
            cls.image_token = token
            cls.svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="128" '
                'height="128"><title>Minairó</title><!-- Gorra -->'
                '<circle cx="64" cy="64" r="50" fill="#c63c32"/></svg>')
            svg, _, _, _ = Artifact.execute(
                conversation, 'minairo.svg', cls.svg, encoding='text')
            active, _, _, _ = Artifact.execute(conversation, 'active.svg',
                cls.svg.replace('<circle', '<circle onclick="alert(1)"'),
                encoding='text')
            cls.active_id = active['id']
            disguised, = pool.get('nantic.chat.artifact').create([{
                        'conversation': conversation.id, 'name': 'fake.png',
                        'mimetype': 'image/png', 'data': b'<svg></svg>',
                        }])
            cls.disguised_id = disguised.id
            audio, video, pdf, document = pool.get('nantic.chat.artifact').create([
                    {'conversation': conversation.id, 'name': name,
                        'mimetype': mime, 'data': data}
                    for name, mime, data in [
                        ('sound.mp3', 'audio/mpeg', b'ID3abcdef'),
                        ('movie.mp4', 'video/mp4', b'0000ftypisom'),
                        ('report.pdf', 'application/pdf', b'%PDF-1.4'),
                        ('notes.html', 'text/html', b'<script>alert(1)</script>'),
                        ]])
            conversation.add_message({
                    'content': 'First **literal** <test>',
                    'metadata': {'domain': [['id', 'in', [1, 2]]]},
                    }, 'user')
            Pool().get('nantic.chat.message').create([{
                        'conversation': conversation.id,
                        'type': 'assistant',
                        'content': f'🤔 *Step {index}*',
                        'execution_time': timedelta(seconds=1),
                        } for index in range(51)])
            conversation.add_message(SimpleNamespace(
                    content=(
                        '<details><summary>References</summary>\n\n'
                        '- **Reference one**\n\n</details>\n\n'
                        '```html\n<article onclick="alert(1)">'
                        '<mark>Preview</mark><script>alert(1)</script>'
                        '</article>\n```\n\n'
                        '**Assistant answer**\n\n'
                        '- First item\n'
                        '- Second item\n\n'
                        '| A | B |\n| --- | --- |\n'
                        f'| ![Spring](artifact:{token}) | *spring.png* |\n'
                        f'| ![Tagged](artifact:{image["tag"]}) | |\n\n'
                        f'![Minairó](artifact:{svg["tag"]})\n\n'
                        '![External](https://example.invalid/photo.png)\n\n'
                        f'![Sound](artifact:{audio.id}) ![Movie](artifact:{video.id}) '
                        f'![Report](artifact:{pdf.id}) ![Notes](artifact:{document.id})\n\n'
                        '```chart\n{"data":[{"type":"value","value":42}]}\n```\n\n'
                        '```chart\n{"data":[{"type":"bar","x":["A","B"],'
                        '"y":[1,2]},{"type":"bar","x":["A","B"],'
                        '"y":[3,4]}],"layout":{"width":1200}}\n```\n\n'
                        '```mermaid\nflowchart LR\nA --> B\n```\n\n'
                        '```tabulator\n{"columns":[{"title":"Party",'
                        '"field":"party.name","formatter":"html"}],'
                        '"data":[{"party.name":"<b>Alpha</b>"},'
                        '{"party.name":"Beta"}]}\n```\n\n'
                        '```chart\n{"data":[]}\n```\n\n'
                        '```tabulator\n{"columns":[]}\n```\n\n'
                        '```mermaid\n%%{init: {}}%%\ngraph LR\nA --> B\n```'),
                    tool_calls=None), 'assistant')
            conversation.set_execution_state('wait_confirmation')
            cls.markdown_id = conversation.id
            action, = ActionWindow.create([{
                        'name': 'Open assistant conversation',
                        'res_model': 'nantic.chat.conversation',
                        'domain': '[]',
                        'context': '{}',
                        'search_value': '[]',
                        }])
            Notification.create([{
                        'user': 1,
                        'label': 'Open markdown conversation',
                        'description': 'Open the assistant directly',
                        'icon': 'tryton-goblin',
                        'action': action.id,
                        'action_value': json.dumps(
                        conversation.get_open_action()),
                        }])
            wizard, = ActionWizard.create([{
                        'name': 'Cassini Help Wizard',
                        'wiz_name': 'www.uri.builder',
                        }])
            update = Update(
                datetime=datetime.now() + timedelta(minutes=2),
                subject_en='Wizard contextual update',
                subject_ca='Actualització contextual del wizard',
                subject_es='Actualización contextual del wizard',
                description_en='Contextual wizard documentation.',
                description_ca='Documentació contextual del wizard.',
                description_es='Documentación contextual del wizard.',
                severity='low')
            update.save()
            UpdateWizard.create([{
                        'notification': update.id,
                        'name': 'www.uri.builder',
                        }])
            artifact_update = Update(
                datetime=datetime.now() + timedelta(minutes=3),
                subject_en='Artifact update',
                description_en='Artifact update details.',
                severity='low')
            artifact_update.save()
            pool.get('nantic_connection.notification.model').create([{
                        'notification': artifact_update.id,
                        'name': 'ir.attachment',
                        }])
            version = '.'.join(tryton_version.split('.')[:2])
            version_update = Update(
                datetime=datetime.now() + timedelta(minutes=1),
                subject_en='Cassini version changes',
                subject_ca='Canvis de versió de Cassini',
                subject_es='Cambios de versión de Cassini',
                description_en=(
                    '## Version changes\n\n- First improvement\n- Second improvement'),
                description_ca=(
                    '## Canvis de versió\n\n- Primera millora\n- Segona millora'),
                description_es=(
                    '## Cambios de versión\n\n- Primera mejora\n- Segunda mejora'),
                version=version,
                severity='version_change')
            version_update.save()
            Menu.create([{
                        'name': 'Cassini Help Wizard',
                        'action': str(wizard),
                        }])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        # Leave requests queued while inspecting the in-progress UI.
        self.addCleanup(config.set, 'queue', 'worker',
            config.get('queue', 'worker'))
        config.set('queue', 'worker', 'True')

        def press_f1():
            global_search.focus()
            global_search.dispatch_event('keydown', {
                    'key': 'F1',
                    'code': 'F1',
                    'altKey': False,
                    'ctrlKey': False,
                    'shiftKey': False,
                    'metaKey': False,
                    })

        # A previous client may already have loaded Plotly before a hot update.
        page.add_init_script(
            'window.Plotly = {version: "3.6.0", newPlot() {}};')
        self.login(page)

        version_dialog = page.locator('.vs-version-changes-dialog')
        expect(version_dialog).to_be_visible()
        expect(version_dialog.locator('li')).to_have_count(2)
        expect(version_dialog.get_by_role(
            'button', name="Don't show again")).to_be_visible()
        version_dialog.get_by_role(
            'button', name="Don't show again").click()
        expect(version_dialog).not_to_be_visible()
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('.vs-version-changes-dialog')).to_have_count(0)

        panel_controls = page.get_by_role(
            'navigation', name='Side panel')
        expect(panel_controls.get_by_role(
            'button', name='No side panel')).to_be_visible()
        expect(panel_controls.get_by_role(
            'button', name='Menu', exact=True)).to_be_visible()
        expect(panel_controls.get_by_role(
            'button', name='Help', exact=True)).to_be_visible()
        no_panel = panel_controls.get_by_role(
            'button', name='No side panel')
        menu_panel = panel_controls.get_by_role(
            'button', name='Menu', exact=True)
        help_panel = panel_controls.get_by_role(
            'button', name='Help', exact=True)
        global_search = page.get_by_label('Global search')
        expect(no_panel).to_have_attribute('aria-pressed', 'true')
        with page.expect_response(
                lambda response: response.url.endswith('/shell/menu')):
            press_f1()
        expect(menu_panel).to_have_attribute('aria-pressed', 'true')
        with page.expect_response(
                lambda response: response.url.endswith('/shell/help')):
            press_f1()
        expect(help_panel).to_have_attribute('aria-pressed', 'true')
        with page.expect_response(
                lambda response: response.url.endswith('/shell/none')):
            press_f1()
        expect(no_panel).to_have_attribute('aria-pressed', 'true')
        expect(page.get_by_role(
            'dialog', name='Keyboard shortcuts')).to_have_count(0)
        global_search.fill('Parties')
        expect(page.locator(
            '[data-global-search-assistant-tip]')).not_to_be_visible()
        self.addCleanup(config.set, 'bus', 'allow_subscribe',
            config.get('bus', 'allow_subscribe'))
        config.set('bus', 'allow_subscribe', 'True')
        subscriptions = []
        page.route('**/bus', lambda route: subscriptions.append(route))
        global_message = 'Open the assistant from global search'
        global_search.fill(global_message)
        assistant_tip = page.locator('[data-global-search-assistant-tip]')
        expect(assistant_tip).to_be_visible()
        expect(assistant_tip.get_by_text('Assistant', exact=True)).to_be_visible()
        expect(assistant_tip.get_by_text('↵', exact=True)).to_be_visible()
        with page.expect_response(
                lambda response: response.url.endswith('/help/chat')):
            global_search.press('Enter')
        expect(page.locator('#help-sidebar')).to_be_visible()
        expect(page.get_by_role(
            'button', name='Assistant',
            exact=True)).to_have_attribute('aria-expanded', 'true')
        expect(page.locator('.vs-help-accordion-arrow')).to_have_count(0)
        expect(page.locator(
            '.vs-chat-message.vs-chat-user',
            has_text=global_message)).to_be_visible()
        expect(page.get_by_label('Global search')).to_have_value('')

        chat = page.locator('#assistant-chat')
        identifier = chat.get_attribute('data-conversation')
        stop = page.get_by_role('button', name='Stop', exact=True)
        expect(stop).to_be_visible()
        expect(page.locator('#chat-output .vs-chat-stop')).to_have_count(0)
        send = page.locator('[data-chat-send]')
        message = page.get_by_label('Message', exact=True)
        actions = page.locator('#help-section-actions')
        expect(actions.locator(':scope > :last-child')).to_have_attribute(
            'aria-label', 'Open assistant in a new window')
        message.fill('Unsent draft')
        with page.expect_popup() as opened:
            page.locator('[data-detach-assistant]').click()
        popup = opened.value
        detached = popup.get_by_label('Message', exact=True)
        expect(detached).to_have_value('Unsent draft')
        expect(message).not_to_be_visible()
        expect(popup.locator('#vs-icon-blue')).to_have_count(1)
        dock = popup.locator('#help-section-actions > :last-child')
        expect(dock).to_have_attribute('aria-label', 'Dock assistant')
        expect(dock).to_be_visible()
        detached.fill('Edited separately')
        page.locator('[data-show-assistant]').click()
        with popup.expect_event('close'):
            page.locator('[data-dock-assistant]').click()
        expect(message).to_be_visible()
        expect(message).to_have_value('Edited separately')
        with page.expect_popup() as opened:
            page.locator('[data-detach-assistant]').click()
        popup = opened.value
        expect(popup.locator('#message')).to_have_value('Edited separately')
        popup.locator('#message').fill('Docked from popup')
        with popup.expect_event('close'):
            # Firefox can close the page before Playwright receives the
            # click acknowledgement. Wait for the close event itself.
            popup.get_by_role('button', name='Dock assistant').evaluate(
                'button => { setTimeout(() => button.click(), 0) }')
        expect(message).to_have_value('Docked from popup')
        with page.expect_popup() as opened:
            page.locator('[data-detach-assistant]').click()
        popup = opened.value
        expect(popup.locator('#message')).to_have_value('Docked from popup')
        popup.locator('#message').fill('Closed manually')
        popup.close()
        expect(message).to_be_visible()
        expect(message).to_have_value('Closed manually')
        message.fill('Unsent follow-up')
        upload = page.locator('[data-chat-files]')
        upload.set_input_files({
                'name': 'draft.txt', 'mimeType': 'text/plain',
                'buffer': b'Pending attachment'})
        content = chat.locator('.vs-chat-user .vs-chat-content').first
        expect(content).to_have_text(global_message)
        original = content.element_handle()
        channel = f'nantic.chat.conversation:{identifier}'
        with page.expect_request('**/bus'):
            subscriptions.pop().fulfill(json={
                    'channel': channel,
                    'message': {'type': 'activity', 'message_id': 'heartbeat'},
                    })
        # A worker appends messages independently of conversation.write_date.
        # No periodic refresh while the subscription is healthy.
        refreshes = []
        page.on('request', lambda request: (
                refreshes.append(request) if '/help/chat/refresh' in request.url
                else None))
        with Transaction().start(self.database, 1) as transaction:
            Conversation = Pool().get('nantic.chat.conversation')
            conversation, = Conversation.search([
                    ('identifier', '=', identifier)])
            conversation.add_message(
                {'content': 'Background answer'}, 'assistant')
            conversation.add_message({
                    'content': '🤔 *First step*', 'execution_time': 60.25,
                    }, 'assistant')
            conversation.add_message({
                    'content': ('🤔 _Checking records_\n\n***\n'
                        '<details class="chat-details">'
                        '<summary>References</summary>\n'
                        '- <a href="/#test/model/res.group/4">Example group</a>'
                        '\n</details>'),
                    'execution_time': 4.5,
                    }, 'assistant')
            transaction.commit()
        page.wait_for_timeout(2200)
        self.assertFalse(refreshes)
        # When the bus fails, polling still delivers the answer.
        with page.expect_request('**/bus'):
            subscriptions.pop().fulfill(status=503)
        expect(chat.get_by_text('Background answer')).to_be_visible(timeout=8000)
        group = chat.locator('.vs-chat-thinking > details')
        expect(group.locator('summary em')).to_have_text('Checking records')
        expect(group.locator('.chat-details-body')).to_be_hidden()
        group.locator('summary').click()
        steps = group.locator('.chat-details-body em')
        expect(steps).to_have_text(['First step', 'Checking records'])
        expect(group.locator('a')).to_have_count(0)
        self.assertTrue(original.evaluate('node => node.isConnected'))
        expect(stop).to_be_visible()
        with Transaction().start(self.database, 1) as transaction:
            conversation, = Pool().get('nantic.chat.conversation').search([
                    ('identifier', '=', identifier)])
            conversation.set_execution_state(None)
            transaction.commit()
        with page.expect_request('**/bus'):
            subscriptions.pop().fulfill(json={
                    'channel': channel,
                    'message': {'type': 'activity', 'finished': True,
                        'message_id': 'done'},
                    })
        expect(stop).to_be_hidden(timeout=8000)
        expect(group.locator('summary')).to_have_text('🤔 Thought for 1:05')
        expect(steps.first).to_be_visible()
        expect(message).to_have_value('Unsent follow-up')
        self.assertTrue(subscriptions)
        subscription = subscriptions.pop()
        self.assertEqual(subscription.request.headers['x-requested-with'],
            'XMLHttpRequest')
        self.assertEqual(subscription.request.post_data_json['channels'],
            ['notification:1',
                'client:' + page.locator('#cassini').get_attribute('data-bus-client'),
                f'nantic.chat.conversation:{identifier}'])
        # An idle conversation only refreshes when notified.
        with Transaction().start(self.database, 1) as transaction:
            conversation, = Pool().get('nantic.chat.conversation').search([
                    ('identifier', '=', identifier)])
            conversation.add_message({
                    'content': '🤔 *Finishing*\n\n**Updated answer**',
                    'execution_time': 3600,
                    }, 'assistant')
            transaction.commit()
        with page.expect_response(
                lambda r: '/help/chat/refresh' in r.url) as refresh:
            subscription.fulfill(json={
                    'channel': f'nantic.chat.conversation:{identifier}',
                    'message': {'type': 'conversation', 'message_id': 'evt-1'},
                    })
        self.assertNotIn('id="help-panel"', refresh.value.text())
        expect(chat.locator('strong', has_text='Updated answer')).to_be_visible()
        expect(group.locator('summary')).to_have_text('🤔 Thought for 1:01:05')
        links = chat.locator('.vs-chat-assistant details')
        links.locator('summary').click()
        expect(links.locator('a')).to_have_text('Example group')
        expect(message).to_have_value('Unsent follow-up')
        self.assertEqual(upload.evaluate('input => input.files[0].name'),
            'draft.txt')
        upload.set_input_files([])
        message.focus()
        message.evaluate("field => field.setSelectionRange(2, 5)")
        loaded = page.locator('meta[name="cassini-loaded"]')
        before = loaded.get_attribute('content')
        with patch('trytond.modules.cassini.state.SERVER_STARTED',
                time_ns() // 1_000_000):
            page.evaluate("window.dispatchEvent(new Event('online'))")
            expect(loaded).not_to_have_attribute('content', before, timeout=10000)
        expect(message).to_have_value('Unsent follow-up')
        expect(message).to_be_focused()
        self.assertEqual(message.evaluate(
            'field => [field.selectionStart, field.selectionEnd]'), [2, 5])
        expect(steps.first).to_be_visible()
        expect(links.locator('a')).to_be_visible()
        config.set('bus', 'allow_subscribe', 'False')

        no_panel.click()
        expect(no_panel).to_have_attribute('aria-pressed', 'true')
        expect(page.locator('#main-menu')).to_have_count(0)
        page.get_by_role('button', name='User menu').click()
        notification = page.locator(
            '.vs-notification-item',
            has_text='Open markdown conversation').get_by_role(
                'menuitem')
        expect(notification).to_be_visible()
        with page.expect_response(
                lambda response: '/notification/' in response.url):
            notification.click()
        expect(page.locator('#help-sidebar')).to_be_visible()
        expect(page.get_by_role(
            'button', name='Assistant',
            exact=True)).to_have_attribute('aria-expanded', 'true')

        heading = page.locator('#chat-output > .vs-nan-conversation-pill').first
        title = heading.get_by_role('link', name='Markdown conversation')
        expect(title).to_be_visible()
        expect(title).to_have_attribute('target', '_self')
        notify = heading.get_by_role('combobox', name='Notifications')
        expect(heading.locator('svg')).to_be_visible()
        expect(notify.locator('option')).to_have_count(5)
        expect(notify.locator('option[value="on-notification"]')).to_have_text(
            'Only when the agent requests it')

        assistant = page.locator(
            '.vs-chat-message.vs-chat-assistant')
        expect(page.locator('.vs-chat-user .vs-chat-content')).to_have_text(
            'First **literal** <test>')
        history = page.locator('.vs-chat-thinking > details')
        expect(history.locator('summary')).to_have_text('🤔 Thought for 0:51')
        expect(history.locator('.chat-details-body em')).to_have_count(51)
        expect(assistant).to_be_visible()
        expect(page.locator('.vs-chat-author')).to_have_count(0)
        expect(assistant.locator('.vs-chat-table table')).to_be_visible()
        expect(assistant.locator('.vs-chat-content')).to_have_attribute(
            'data-markdown-key', re.compile('[0-9a-f]{64}'))
        self.assertIn(f'![description](artifact:{self.image_token})', self.image_usage)
        photos = assistant.locator('td img.vs-chat-image')
        expect(photos).to_have_count(3)
        expect(assistant.locator('img[alt="Tagged"]')).to_have_attribute(
            'src', photos.first.get_attribute('src'))
        expect(assistant.locator('img[alt="External"]')).to_have_count(0)
        drawing = assistant.locator('img[alt="Minairó"]')
        drawing.scroll_into_view_if_needed()
        expect(drawing).to_have_js_property('naturalWidth', 128)
        drawing_url = self.base_url + drawing.get_attribute('src')
        preview = page.request.get(drawing_url)
        self.assertIn('sandbox', preview.headers['content-security-policy'])
        self.assertEqual(preview.headers['content-type'].split(';')[0], 'image/svg+xml')
        original = page.request.get(drawing_url + '?download=1')
        self.assertEqual(original.body(), self.svg.encode())
        self.assertIn('attachment', original.headers['content-disposition'])
        url = self.base_url + photos.first.get_attribute('src')
        preview = page.request.get(url)
        self.assertEqual(preview.status, 200, preview.body()[:300])
        self.assertEqual(preview.headers['content-type'], 'image/png')
        photos.first.scroll_into_view_if_needed()
        expect(photos.first).to_have_js_property('naturalWidth', 192)
        prefix, _, image_id = url.rsplit('/', 2)
        self.assertEqual(page.request.get(
                f"{prefix.rsplit('/', 1)[0]}/0/artifact/{image_id}").status, 404)
        for tag, mime in [('audio', 'audio/mpeg'), ('video', 'video/mp4'),
                ('iframe', 'application/pdf')]:
            media = assistant.locator('.vs-chat-' + tag)
            expect(media).to_have_count(1)
            src = self.base_url + media.get_attribute('src')
            part = page.request.get(src, headers={'Range': 'bytes=1-3'})
            self.assertEqual(part.status, 206)
            self.assertEqual(part.headers['content-type'], mime)
            self.assertEqual(len(part.body()), 3)
            self.assertEqual(page.request.get(src, headers={
                        'Range': 'bytes=999-'}).status, 416)
        download = assistant.locator('a[download="notes.html"]')
        for path in [f'{prefix}/artifact/{self.active_id}',
                f'{prefix}/artifact/{self.disguised_id}',
                self.base_url + download.get_attribute('href')]:
            response = page.request.get(path)
            self.assertEqual(response.headers['content-type'], 'application/octet-stream')
            self.assertTrue(response.headers['content-disposition'].startswith('attachment'))
        guest = page.context.browser.new_context()
        try:
            self.assertEqual(guest.request.get(url, max_redirects=0).status, 302)
            reader = guest.new_page()
            reader.goto(f'{self.base_url}/{self.database}/cassini/')
            reader.locator('#username').fill('another-reader')
            reader.get_by_role('button', name='Sign in').click()
            reader.locator('#password').fill(self.password)
            reader.get_by_role('button', name='Sign in').click()
            reader.wait_for_url('**/cassini/app')
            self.assertEqual(guest.request.get(url, max_redirects=0).status, 404)
        finally:
            guest.close()
        references = assistant.locator('details', has_text='Reference one')
        references.locator('summary').click()
        expect(references.locator('li strong')).to_have_text('Reference one')
        expect(assistant.locator('article mark')).to_have_text('Preview')
        expect(assistant.locator('article[onclick], article script')).to_have_count(0)
        expect(assistant.locator('.vs-chart-value')).to_have_text('42')
        diagram = assistant.locator('img.vs-chat-diagram')
        expect(diagram).to_be_visible(timeout=20000)
        self.assertTrue(diagram.get_attribute('src').startswith(
                'data:image/svg+xml'))
        plot = assistant.locator('.js-plotly-plot')
        expect(plot.locator('.barlayer .point')).to_have_count(4, timeout=20000)
        self.assertEqual(page.evaluate('window.Plotly.version'), '4.3.1')
        plotly = page.locator(
            'script[src="https://cdn.plot.ly/plotly-4.3.1.min.js"]')
        expect(plotly).to_have_attribute('crossorigin', 'anonymous')
        expect(plotly).to_have_attribute('integrity', re.compile(r'^sha384-'))
        table = assistant.locator('.tabulator')
        cells = table.locator('.tabulator-cell')
        expect(cells).to_have_text(['<b>Alpha</b>', 'Beta'])
        tabulator = 'https://cdn.jsdelivr.net/npm/tabulator-tables@6.3.1/dist/'
        for resource in (
                page.locator(f'link[href="{tabulator}css/tabulator.min.css"]'),
                page.locator(f'script[src="{tabulator}js/tabulator.min.js"]')):
            expect(resource).to_have_attribute('crossorigin', 'anonymous')
            expect(resource).to_have_attribute('integrity', re.compile(r'^sha384-'))
        expect(table.locator('b')).to_have_count(0)
        table.locator('.tabulator-header-filter input').press_sequentially(
            'Beta')
        expect(cells).to_have_text(['Beta'])
        expect(assistant.locator('pre > code.language-chart')).to_have_count(1)
        expect(assistant.locator('pre > code.language-tabulator')).to_have_count(1)
        expect(assistant.locator('pre > code.language-mermaid')).to_contain_text(
            '%%{init:')
        items = assistant.locator('.vs-chat-content > ul > li')
        expect(items).to_have_count(2)

        with page.expect_response('**/help/chat?response=accepted') as accepted:
            page.locator('.vs-chat-confirmation').get_by_role(
                'button', name='Allow').click()
        self.assertTrue(accepted.value.ok)
        expect(page.locator('.vs-chat-confirmation')).to_have_count(0)
        with Transaction().start(self.database, 1):
            conversation = Pool().get('nantic.chat.conversation')(self.markdown_id)
            self.assertEqual(conversation.execution_state, 'tools_accepted')
            original = conversation.get_last_message_of('user')
            self.assertEqual(json.dumps(original.metadata['domain']),
                json.dumps([['id', 'in', [1, 2]]]))

        new_conversation = page.get_by_role(
            'button', name='New conversation')
        nan_toggle = page.get_by_role(
            'button', name='Choose a NaN')
        with page.expect_response(
                lambda response: '/help/nans' in response.url):
            nan_toggle.click()
        expect(page.get_by_role(
            'menuitem', name='Default')).to_be_visible()
        nan_toggle.click()

        nan_name = 'Freshly saved NaN for customer support'
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            Agent = pool.get('nantic.agent')
            Company = pool.get('company.company')
            Currency = pool.get('currency.currency')
            Party = pool.get('party.party')
            currency, = Currency.create([{
                        'name': 'NaN Test Currency',
                        'symbol': 'N',
                        'code': 'QNN',
                        'rounding': Decimal('0.01'),
                        }])
            company_party, = Party.create([{
                        'name': 'NaN Test Company',
                        }])
            company, = Company.create([{
                        'party': company_party.id,
                        'currency': currency.id,
                        }])
            Agent.create([{
                        'name': nan_name,
                        'mission': 'Test refreshing the available NaNs.',
                        'owner': 1,
                        'company': company.id,
                        'available_as_nan': True,
                        }])
            transaction.commit()
        with page.expect_response(
                lambda response: '/help/nans' in response.url):
            nan_toggle.click()
        nan_item = page.get_by_role('menuitem', name=nan_name)
        expect(nan_item).to_be_visible()
        nan_toggle.click()

        def resize(size):
            # The compact layout request replaces the workspace, including
            # any wizard. Wait before clicking controls in the new layout.
            page.set_viewport_size(size)
            expect(page.locator('#workspace')).to_have_attribute(
                'data-compact', 'true' if size['width'] <= 991 else 'false')

        desktop = page.viewport_size
        resize({'width': 390, 'height': 844})
        expect(message).to_be_in_viewport()
        tools = chat.locator('.vs-chat-tools > summary')
        documents = chat.get_by_role('button', name='Documents and attachments')
        expect(documents).to_be_in_viewport(ratio=1)
        tools.click()
        expect(chat.get_by_role('button', name='Attach files')).to_be_visible()
        tools.click()
        with page.expect_response('**/help/nans'):
            page.locator('.vs-help-current').click()
        expect(nan_toggle).to_be_hidden()
        expect(nan_item).to_be_visible()
        expect(page.get_by_role('menuitem', name='Default')).to_be_hidden()
        nan_item.click()
        expect(chat.locator('.vs-nan-conversation-pill')).to_contain_text(nan_name)
        expect(page.locator('#help-section-actions')).to_be_hidden()
        goblins = page.get_by_role(
            'button', name='Assistant tools' if self.has_workspaces else 'NaNs and elves',
            exact=True)
        if self.has_workspaces:
            workspaces = page.get_by_role('menuitem', name='Workspaces', exact=True)
            agents = page.get_by_role('menuitem', name='NaNs and elves', exact=True)
            with page.expect_response('**/help/nans'):
                page.locator('.vs-help-current').click()
            goblins.click()
            expect(agents).to_be_visible()
            expect(workspaces).to_be_in_viewport()
            goblins.click()
            page.locator('.vs-help-current').click()
            expect(page.locator('#help-section-actions')).to_be_hidden()
        resize(desktop)

        conversations = page.get_by_role(
            'button', name='Conversations', exact=True)
        expect(page.locator('.vs-conversation-select')).to_have_count(0)
        with page.expect_response(
                lambda response:
                '/help/resource/conversations' in response.url):
            conversations.click()
        expect(page.locator(
            '.vs-tab', has_text='Conversations')).to_be_visible()
        expect(page.locator('.vs-active-panel').get_by_text(
            'Markdown conversation', exact=True)).to_be_visible()

        page.get_by_role(
            'button', name='Documentation', exact=True).click()
        results = page.locator('.vs-help-document-result')
        expect(results).to_have_count(3)
        links = page.locator('.vs-help-document-links')
        expect(links.get_by_role('link')).to_have_text(['Full manual', 'Shortcuts'])
        expect(results.first).to_contain_text('Conversation history')
        expect(results.first).to_contain_text('Browse')
        expect(results.first).not_to_contain_text('complete message')
        content = page.locator('.vs-help-document-content')
        results.first.click()
        expect(content).to_contain_text('complete message')
        page.get_by_role('button', name='Back', exact=True).click()
        expect(results).to_have_count(3)
        page.get_by_role('button', name='Assistant', exact=True).click()

        if self.has_workspaces:
            expect(workspaces).to_be_hidden()
            goblins.click()
            with page.expect_response(
                    lambda response: '/help/resource/workspaces' in response.url):
                workspaces.click()
            expect(workspaces).to_be_hidden()
            expect(page.locator('.vs-tab', has_text='Workspaces')).to_be_visible()
            device_row = page.locator('tr', has_text='Test desktop')
            expect(device_row).to_be_visible()
            expect(page.locator('tr', has_text='Reader desktop')).to_have_count(0)
            disconnect = device_row.get_by_role('button', name='Disconnect', exact=True)
            expect(disconnect).to_be_hidden()
            device_row.get_by_role('button', name='Connect Minairó', exact=True).click()
            pairing = page.locator('.vs-wizard')
            instructions = pairing.get_by_text('Download the file and drag it')
            expect(instructions).to_be_visible()
            summary = pairing.get_by_text('Pairing code', exact=True)
            expect(summary).to_be_visible()
            field = pairing.locator('.vs-wizard-content textarea')
            expect(field).to_be_hidden()
            summary.click()
            expect(field).to_be_visible()
            code = field.input_value()
            self.assertEqual(set(json.loads(code)), {'url', 'code'})
            summary.click()
            expect(field).to_be_hidden()
            with page.expect_download() as downloaded:
                pairing.get_by_role('button', name='Download', exact=True).click()
            self.assertEqual(downloaded.value.suggested_filename, 'minairo.txt')
            self.assertEqual(downloaded.value.path().read_text(), code)
            expect(pairing).to_be_hidden()
            device = json.loads(code)
            response = page.request.post(device['url'] + 'pair', headers={
                    'Authorization': 'Bearer ' + device['code'],
                    })
            self.assertEqual(response.status, 200)
            page.get_by_role('button', name='Reload/Undo', exact=True).click()
            expect(disconnect).to_be_visible()
            disconnect.click()
            expect(disconnect).to_be_hidden()
            device_row.get_by_text('Test desktop', exact=True).dblclick()
            expect(page.get_by_role(
                'button', name='Connect Minairó', exact=True)).to_be_visible()
            expect(page.get_by_role(
                'button', name='Disconnect', exact=True)).to_be_hidden()

            goblins.click()
        with page.expect_response(
                lambda response: '/help/resource/agents' in response.url):
            (agents if self.has_workspaces else goblins).click()
        expect(page.locator(
            '.vs-tab', has_text='NaNs & Elves')).to_be_visible()

        new_conversation.click()
        expect(heading).not_to_contain_text(nan_name)
        expect(heading.locator('.vs-conversation-title')).to_have_text(
            'New conversation')
        notify.select_option('never')
        expect(heading.locator('.vs-notify-muted')).to_be_visible()
        notify.select_option('always')
        expect(heading.locator('.vs-notify-muted')).not_to_be_visible()
        expect(notify).to_have_attribute('title', 'Always')
        # Exercise the composer without accessing a microphone or speech API.
        page.evaluate("""() => {
            Object.defineProperty(navigator, "mediaDevices", {
                configurable: true,
                value: {getUserMedia: async () => ({getTracks: () => []})},
            });
            window.AudioContext = undefined;
            window.MediaRecorder = class extends EventTarget {
                start() { this.state = "recording"; }
                stop() {
                    this.state = "inactive";
                    this.dispatchEvent(new BlobEvent("dataavailable", {
                        data: new Blob(["voice"], {type: "audio/webm"}),
                    }));
                    this.dispatchEvent(new Event("stop"));
                }
            };
        }""")
        transcriptions = iter(['the loading', '  ', 'indicator'])
        disabled_during_transcription = []

        def transcribe(route):
            disabled_during_transcription.append(send.is_disabled())
            route.fulfill(json={'text': next(transcriptions)})

        page.route('**/help/chat/transcribe', transcribe)
        voice = page.get_by_role('button', name='Speech to text', exact=True)
        end_voice = page.get_by_role('button', name='Stop recording')
        send_voice = page.get_by_role('button', name='Send transcription')
        message.fill('Show')
        voice.click()
        expect(end_voice.locator('svg')).to_be_visible()
        expect(send_voice.locator('svg')).to_be_visible()
        expect(stop).to_be_hidden()
        with page.expect_response('**/help/chat/transcribe'):
            end_voice.click()
        expect(message).to_have_value('Show the loading')
        expect(message).to_be_focused()
        expect(voice).to_be_enabled()
        expect(send).to_have_accessible_name('Send')

        voice.click()
        with page.expect_response('**/help/chat/transcribe'):
            send_voice.click()
        expect(voice).to_be_enabled()
        expect(message).to_have_value('Show the loading')

        voice.click()
        with page.expect_response('**/help/chat'):
            send_voice.click()
        self.assertEqual(disabled_during_transcription, [True, True, True])

        indicator = page.get_by_role(
            'status', name='Assistant is working')
        expect(indicator).to_be_visible()
        expect(page.get_by_label('Message')).to_have_value('')
        user_message = page.locator(
            '.vs-chat-message.vs-chat-user',
            has_text='Show the loading indicator')
        expect(user_message).to_be_visible()

        expect(notify).to_have_value('always')
        with page.expect_response(
                lambda response: 'response=notify' in response.url) as change:
            notify.select_option('on-write')
        self.assertEqual(change.value.status, 204)
        page.get_by_role('button', name='Stop', exact=True).click()
        expect(notify).to_have_value('on-write')
        expect(notify).to_have_attribute(
            'title',
            'When records are updated or the agent requests it')
        expect(indicator).not_to_be_visible()
        page.locator('[data-chat-files]').set_input_files([
                {'name': 'picture.png', 'mimeType': 'image/png',
                    'buffer': (Path(__file__).parents[1] / 'static'
                        / 'cassini-orbit-192.png').read_bytes()},
                {'name': 'drawing.svg', 'mimeType': 'image/svg+xml',
                    'buffer': self.svg.encode()},
                {'name': 'active.svg', 'mimeType': 'image/svg+xml',
                    'buffer': self.svg.replace(
                        '<circle', '<circle onclick="alert(1)"').encode()},
                *[{'name': f'file-{i}.txt', 'mimeType': 'text/plain',
                    'buffer': b'Attachment'} for i in range(3, 6)]])
        with page.expect_response(
                lambda response: '/help/resource/artifacts' in response.url,
                timeout=5000) as artifacts:
            page.get_by_label('Message', exact=True).press('Enter')
        self.assertEqual(
            artifacts.value.status, 200, artifacts.value.text()[:300])
        expect(page.locator('.vs-chat-attachments li')).to_have_count(6)
        expect(page.locator('.vs-tab-active')).to_contain_text('Documents and attachments')
        rows = page.locator('#active-panel .vs-row')
        expect(rows).to_have_count(6)
        expect(rows.filter(has_text='file-5.txt')).to_be_visible()
        expect(rows.locator('.vs-tree-binary a')).to_have_count(6)
        expect(rows.locator('img.vs-tree-image')).to_have_count(2)
        for filename, width in [('picture.png', 96), ('drawing.svg', 128)]:
            thumbnail = rows.filter(has_text=filename).locator('img.vs-tree-image')
            thumbnail.scroll_into_view_if_needed()
            expect(thumbnail).to_have_js_property('naturalWidth', width)
        expect(rows.filter(has_text='active.svg').locator(
            'img.vs-tree-image')).to_have_count(0)
        expect(indicator).to_be_visible()
        with page.expect_response('**/help/resource/artifacts*'):
            documents.click()
        expect(rows).to_have_count(6)

        with page.expect_response(
                lambda response:
                '/help/section/documentation' in response.url):
            page.get_by_role(
                'button', name='Documentation', exact=True).click()

        documentation_actions = page.locator(
            '[data-help-section="documentation"] '
            '.vs-help-heading-actions')
        contextual = documentation_actions.get_by_role(
            'button', name='Contextual documentation', exact=True)
        search_words = documentation_actions.get_by_role(
            'button', name='Search words', exact=True)
        documentation = page.locator('#help-section-documentation')
        manual = documentation.get_by_role('link', name='Full manual')
        keyboard_shortcuts = documentation.get_by_role('link', name='Shortcuts')
        expect(manual).to_be_visible()
        expect(keyboard_shortcuts).to_be_visible()
        expect(contextual).to_have_attribute('aria-pressed', 'true')
        expect(search_words).to_have_attribute('aria-pressed', 'false')
        keyboard_shortcuts.click()
        shortcuts_dialog = page.get_by_role(
            'dialog', name='Keyboard shortcuts')
        expect(shortcuts_dialog).to_be_visible()
        shortcuts_dialog.get_by_role('button', name='Close').click()
        with page.expect_response(
                lambda response:
                '/help/documentation/search-mode' in response.url):
            search_words.click()
        expect(page.get_by_label('Search documentation')).to_be_visible()
        expect(keyboard_shortcuts).to_be_visible()
        expect(contextual).to_have_attribute('aria-pressed', 'false')
        expect(search_words).to_have_attribute('aria-pressed', 'true')
        with page.expect_response(
                lambda response:
                '/help/documentation/target' in response.url):
            page.get_by_role(
                'button', name='Contextual documentation',
                exact=True).click()
        expect(page.get_by_label(
            'Search documentation')).to_have_count(0)
        expect(contextual).to_have_attribute('aria-pressed', 'true')
        expect(search_words).to_have_attribute('aria-pressed', 'false')

        with page.expect_response(
                lambda response: '/help/section/updates' in response.url):
            page.get_by_role(
                'button', name='Updates', exact=True).click()
        update_actions = page.locator(
            '[data-help-section="updates"] .vs-help-heading-actions')
        pending = update_actions.get_by_role(
            'button', name='Pending', exact=True)
        latest = update_actions.get_by_role(
            'button', name='Latest', exact=True)
        expect(pending).to_have_attribute('aria-pressed', 'true')
        expect(latest).to_have_attribute('aria-pressed', 'false')
        updates = page.locator('[data-help-section="updates"]')
        item = updates.locator('.vs-help-update', has_text='Artifact update')
        expect(item).to_be_visible()
        expect(updates).not_to_contain_text('Wizard contextual update')
        item.click()
        detail = updates.locator('.vs-help-update-content')
        expect(detail).to_contain_text('Artifact update details.')
        updates.get_by_role('button', name='Back', exact=True).click()
        expect(updates.locator('.vs-help-update-content')).to_have_count(0)
        expect(item).to_have_count(0)
        with page.expect_response(
                lambda response: '/help/updates?filter=latest' in response.url):
            latest.click()
        expect(page.get_by_role(
            'button', name='Pending', exact=True)).to_have_attribute(
                'aria-pressed', 'false')
        expect(page.get_by_role(
            'button', name='Latest', exact=True)).to_have_attribute(
                'aria-pressed', 'true')
        expect(item).to_be_visible()
        with page.expect_response(
                lambda response:
                '/help/resource/updates' in response.url):
            page.get_by_role(
                'button', name='All updates', exact=True).click()
        expect(page.locator(
            '.vs-tab', has_text='My Notifications')).to_be_visible()

        with page.expect_response(
                lambda response: '/help/section/tickets' in response.url):
            page.get_by_role(
                'button', name='Tickets and assistance', exact=True).click()
        support_actions = page.locator(
            '[data-help-section="tickets"] .vs-help-heading-actions')
        assistance = support_actions.get_by_role(
            'button', name='Remote assistance', exact=True)
        expect(assistance).to_have_attribute('data-help-cobrowse', 'true')
        with page.expect_response(
                lambda response:
                '/help/resource/tickets' in response.url):
            page.get_by_role(
                'button', name='See tickets', exact=True).click()
        expect(page.locator(
            '.vs-tab', has_text='NaN-tic Tickets')).to_be_visible()

        panel_controls.get_by_role(
            'button', name='Menu', exact=True).click()
        page.get_by_role(
            'button', name='Cassini Help Wizard', exact=True).click()
        wizard_dialog = page.get_by_role(
            'dialog', name='Cassini Help Wizard')
        expect(wizard_dialog).to_be_visible()
        wizard_help = wizard_dialog.get_by_role(
            'button', name='Help', exact=True)
        expect(wizard_help).to_be_visible()
        wizard_help.click()
        wizard_dialog = page.get_by_role(
            'dialog', name='Cassini Help Wizard')
        help_panel = wizard_dialog.locator('.vs-wizard-help')
        expect(help_panel).to_be_visible()
        updates = help_panel.get_by_role('tab', name='Updates', exact=True)
        docs = help_panel.get_by_role('tab', name='Documentation', exact=True)
        expect(updates).to_have_attribute('aria-selected', 'true')
        expect(wizard_dialog.get_by_role(
            'button', name='Help', exact=True)).to_have_attribute(
                'aria-pressed', 'true')
        contextual_update = wizard_dialog.locator(
            '.vs-help-update', has_text='Wizard contextual update')
        expect(contextual_update).to_be_visible()
        contextual_update.click()
        wizard_dialog = page.get_by_role(
            'dialog', name='Cassini Help Wizard')
        expect(wizard_dialog.get_by_text(
            'Contextual wizard documentation.', exact=True)).to_be_visible()
        with page.expect_response(
                lambda response: '/wizard/help/back' in response.url):
            wizard_dialog.get_by_role(
                'button', name='Back', exact=True).click()
        wizard_dialog = page.get_by_role(
            'dialog', name='Cassini Help Wizard')
        with page.expect_response(
                lambda response: '/wizard/help/filter' in response.url):
            wizard_dialog.get_by_role(
                'button', name='All updates', exact=True).click()
        expect(page.get_by_role(
            'dialog', name='Cassini Help Wizard').locator(
                '.vs-wizard-help')).to_be_visible()
        viewport = page.viewport_size
        resize({'width': 390, 'height': 780})
        docs.click()
        expect(docs).to_have_attribute('aria-selected', 'true')
        result = wizard_dialog.locator('.vs-help-document-result')
        expect(result).to_contain_text('Wizard instructions')
        result.click()
        expect(wizard_dialog.locator('.vs-help-document-content')).to_contain_text(
            'Select a site')
        self.assertTrue(wizard_dialog.evaluate('el => el.scrollWidth <= el.clientWidth'))
        wizard_dialog.get_by_role('button', name='Back', exact=True).click()
        expect(result).to_be_visible()
        updates.click()
        expect(updates).to_have_attribute('aria-selected', 'true')
        expect(contextual_update).to_be_visible()
        resize(viewport)
        page.get_by_role(
            'dialog', name='Cassini Help Wizard').get_by_role(
                'button', name='Cancel', exact=True).click()
        expect(page.locator('.vs-wizard')).not_to_be_visible()
