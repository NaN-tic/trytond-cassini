import csv
import io
from urllib.parse import quote

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import ChatTestCase
from trytond.modules.voyager.tests.tools import browser


class TestConversationNavigation(ChatTestCase):
    timeout = 10000
    question = ('Long question ' + 'àéî  example ' * 1200 + '<test>'
        + '\n\thx_post="literal"  end of question')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            Conversation = pool.get('nantic.chat.conversation')
            View = pool.get('ir.ui.view')
            # Select and copy the original text, including whitespace that
            # the default message summary strips.
            View.create([{
                        'model': 'nantic.chat.message',
                        'type': 'tree',
                        'priority': 1,
                        'data': '<tree><field name="content"/></tree>',
                        }])
            cls.conversation_ids = {}
            for title in ('First conversation', 'Second conversation'):
                conversation = Conversation(identifier=title.split()[0], title=title)
                conversation.save()
                cls.conversation_ids[title] = conversation.id
                conversation.add_message(
                    {'content': cls.question, 'metadata': {}}, 'user')
                conversation.add_message(
                    {'content': '**Answer to ' + title + '**\n\n'
                        '```xml\n<example/>\n```'}, 'assistant')
            group, other = pool.get('res.group').create([
                    {'name': 'Assistant changes'}, {'name': 'No conversation'}])
            cls.group_id = group.id
            domain = quote(f'[["id","in",[{group.id}]]]')
            conversation.add_message({
                'content': ('🤔 *Finding groups*\n\n***\n'
                    '<details class="chat-details"><summary>References</summary>\n'
                    f'- <a href="/#{cls.database}/model/res.group;domain={domain}">'
                    'Matching groups</a>\n</details>'),
                }, 'assistant')
            conversation.add_message({
                'content': (f'[Open group]({group.__href__})\n\n'
                    f'[External](https://example.org/#{cls.database}/model/res.group/1)'),
                }, 'assistant')
            action, = pool.get('ir.action.act_window').create([{
                        'name': 'History groups', 'res_model': 'res.group',
                        'domain': '[["id","in",[%d,%d]]]' % (group.id, other.id),
                        }])
            pool.get('ir.ui.menu').create([{
                        'name': 'History groups', 'action': str(action)}])
            pool.get('nantic.chat.event').create([{
                        'conversation': cls.conversation_ids['Second conversation'],
                        'user': 1, 'event': 'write', 'target': 'title',
                        'record_model': 'res.group', 'record_id': group.id,
                        } for _ in range(40)])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        desktop = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 844})
        page.locator('[data-panel-option="help"]').click()
        empty = page.locator('#chat-output')
        expect(empty).to_be_visible()
        self.assert_pull_to_refresh_enabled(empty)
        expect(empty.locator('.vs-chat-message')).to_have_count(0)
        empty.hover()
        page.mouse.wheel(0, 500)
        navigation = page.locator('.vs-help-current')
        for height in (844, 480, 844):
            page.set_viewport_size({'width': 390, 'height': height})
            page.wait_for_function("""() => Math.abs(document.querySelector(
                '.vs-help-current').getBoundingClientRect().bottom
                - visualViewport.height) <= 1""")
            expect(navigation).to_be_in_viewport(ratio=.99)
            expect(page.locator('#message')).to_be_in_viewport(ratio=.99)
            expect(page.locator('.vs-header')).to_be_in_viewport(ratio=.99)
        page.set_viewport_size(desktop)
        page.get_by_role('button', name='Conversations', exact=True).click()
        panel = page.locator('.vs-active-panel')
        rows = panel.locator('.vs-row')
        expect(rows).to_have_count(2)
        page.set_viewport_size({'width': 390, 'height': 844})
        panel.locator('.vs-list-layout select').select_option('table')
        opened = rows.first.get_by_role('button', name='Open', exact=True)
        expect(opened).to_be_in_viewport(ratio=.99)
        self.assertTrue(opened.evaluate('''button => {
            const text = button.querySelector('span');
            return text.clientWidth >= text.scrollWidth;
        }'''))
        page.set_viewport_size(desktop)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        chat = page.locator('#assistant-chat')
        output = chat.locator('#chat-output')
        at_end = '''() => {
            const node = document.getElementById('chat-output');
            return node && node.scrollTop > 0 &&
                node.scrollHeight - node.clientHeight - node.scrollTop <= 1;
        }'''
        url = page.url.split('#')[0]
        panel_handle = panel.element_handle()
        panel.get_by_role('checkbox', name='Select all records').check()
        expect(panel.locator('.vs-row-selected')).to_have_count(2)
        for title in ('First conversation', 'Second conversation'):
            row = rows.filter(has_text=title)
            row.get_by_role('button', name='Open', exact=True).click()
            expect(chat.get_by_role('link', name=title)).to_be_visible()
            expect(chat.locator('.vs-chat-assistant').first).to_contain_text(
                'Answer to ' + title)
            self.assertTrue(panel_handle.evaluate('node => node.isConnected'))
            expect(panel.locator('.vs-row-selected')).to_have_count(1)
            expect(panel.locator('.vs-row-current')).to_contain_text(title)
            expect(row.get_by_role('checkbox', name='Select record')).to_be_checked()
            expect(panel.locator('.vs-window-heading')).to_have_attribute(
                'data-selected-count', '1')
            expect(page).to_have_url(
                f'{url}#model=nantic.chat.conversation&id={self.conversation_ids[title]}')
            page.wait_for_function(at_end, timeout=3000)
            # A late chart or diagram must not leave the end off-screen.
            chat.locator('.vs-chat-assistant').first.evaluate(
                'node => node.appendChild(document.createElement("div")).style.height = "400px"')
            page.wait_for_function(at_end, timeout=3000)
            if title == 'First conversation':
                output.evaluate('node => node.scrollTop = 320')

        # Switching between conversations keeps independent reading positions.
        for title in ('First conversation', 'Second conversation'):
            rows.filter(has_text=title).get_by_role(
                'button', name='Open', exact=True).click()
            expect(chat.get_by_role('link', name=title)).to_be_visible()
            if title == 'First conversation':
                expect(output).to_have_js_property('scrollTop', 320)
            else:
                page.wait_for_function(at_end, timeout=3000)

        # The fragment describes the selection and must never drive it.
        page.evaluate('''history.replaceState(history.state, "",
            "#model=res.user&id=1")''')
        page.reload(wait_until='domcontentloaded')
        second_id = self.conversation_ids['Second conversation']
        expect(page).to_have_url(
            f'{url}#model=nantic.chat.conversation&id={second_id}')
        expect(panel.locator('.vs-row-selected')).to_have_count(1)
        expect(panel.locator('.vs-row-current')).to_contain_text(
            'Second conversation')

        expect(chat.get_by_role('link', name='External')).to_have_attribute(
            'target', '_blank')
        chat.get_by_role('link', name='Open group').click()
        expect(page.locator('.vs-tab')).to_have_count(2)
        expect(panel.locator('[data-field="name"] input')).to_have_value('Assistant changes')
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(page.locator('.vs-tab')).to_have_count(1)
        chat.get_by_text('References', exact=True).click()
        chat.get_by_role('link', name='Matching groups').click()
        expect(page.locator('.vs-tab')).to_have_count(2)
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text('Assistant changes')
        page.locator('.vs-tab-active .vs-tab-close').click()
        expect(rows).to_have_count(2)

        page.locator('[data-panel-option="none"]').click()
        expect(page.locator('#help-sidebar')).to_have_count(0)
        panel.get_by_text('First conversation', exact=True).dblclick()
        expect(panel.locator('.vs-screen')).to_have_attribute('data-view', 'form')
        document = panel.frame_locator('iframe.vs-document-content')
        expect(document.locator('strong')).to_contain_text(
            'Answer to First conversation')
        expect(document.locator('pre code')).to_have_text('<example/>')
        expect(document.locator('h2').last).to_have_text('AI')
        panel.get_by_role('tab', name='Messages', exact=True).click()
        messages = panel.locator('[data-field="messages"]')
        question = messages.locator('.vs-value', has_text='Long question')
        question_cell = messages.locator('.vs-tree-content', has_text='Long question')
        question_cell.hover()
        expect(question_cell).to_have_attribute('title', self.question)
        question.select_text()
        page.wait_for_function(
            'text => window.getSelection().toString() === text', arg=self.question)
        page.evaluate('''Object.defineProperty(navigator, "clipboard", {
            value: {writeText: async text => { window.copied = text; }}
        })''')
        with page.expect_response(
                lambda response: response.url.endswith('/x2many/select')):
            messages.get_by_role('checkbox', name='Select all records').check()
        expect(messages.locator('.vs-row-selected')).to_have_count(2)
        messages.locator('.vs-column-popup > summary').click()
        messages.get_by_role('menuitem', name='Copy Selected Records').click()
        copied = list(csv.reader(io.StringIO(page.evaluate('window.copied')),
                delimiter='\t'))
        self.assertEqual(len(copied), 2)
        self.assertTrue(any(self.question in row for row in copied))
        self.assertTrue(any(
            '**Answer to First conversation**\n\n```xml\n<example/>\n```' in row
            for row in copied))

        page.set_viewport_size({'width': 390, 'height': 844})
        panel.get_by_role('button', name='Unlock', exact=True).click(timeout=5000)
        panel.locator('.vs-record-button').get_by_text('Open', exact=True).click()
        expect(chat.get_by_role('link', name='First conversation')).to_be_visible()
        expect(chat.locator('.vs-chat-assistant')).to_contain_text(
            'Answer to First conversation')
        expect(panel).to_be_hidden()
        output.evaluate('node => node.scrollTop = 540')
        page.reload(wait_until='domcontentloaded')
        expect(chat.get_by_role('link', name='First conversation')).to_be_visible()
        expect(output).to_have_js_property('scrollTop', 540)

        accordion = page.locator('#help-accordion')
        closed = accordion.locator('.vs-help-accordion-toggle[aria-expanded=false]')
        current = accordion.locator('.vs-help-current[aria-current=true]')
        expect(current).to_have_accessible_name('Assistant')
        actions = accordion.locator('.vs-help-heading-actions')
        # The popover changes visibility before its arrow finishes rotating.
        arrow_settled = """opened => {
            const button = document.querySelector(
                '#help-accordion .vs-help-current[aria-current=true]');
            const transform = getComputedStyle(button, '::after').transform;
            if (transform === 'none') return !opened;
            return opened && new DOMMatrix(transform).a === -1;
        }"""
        for index, title in enumerate((
                    'Documentation', 'Updates', 'Tickets and assistance',
                    'Assistant')):
            expect(closed).to_have_count(3)
            expect(closed.locator('span:visible')).to_have_count(0)
            expect(closed.locator('img:visible')).to_have_count(3)
            boxes = [closed.nth(i).bounding_box() for i in range(3)]
            expect(current).to_be_visible()
            expect(current.locator('img')).to_be_visible()
            boxes.insert(index, current.bounding_box())
            self.assertEqual(len({box['y'] for box in boxes}), 1)
            for left, right in zip(boxes, boxes[1:]):
                self.assertAlmostEqual(left['x'] + left['width'],
                    right['x'], delta=1)
            self.assertAlmostEqual(boxes[0]['y'] + boxes[0]['height'],
                page.viewport_size['height'], delta=1)
            body = accordion.locator('.vs-help-accordion-body')
            body.evaluate("""node => Promise.all(node.getAnimations()
                .filter(animation => animation.id === 'cassini-accordion')
                .map(animation => animation.finished))""")
            self.assertAlmostEqual(body.bounding_box()['y'],
                accordion.bounding_box()['y'], delta=1)
            expect(actions).to_be_hidden()
            arrow = current.evaluate(
                'button => getComputedStyle(button, "::after").borderBottomStyle')
            self.assertEqual(arrow, 'solid')
            current.click()
            expect(actions).to_be_visible()
            buttons = actions.locator('button.vs-help-heading-button:visible')
            self.assertTrue(buttons.evaluate_all("""items => items.length > 0 &&
                items.every((button, i) =>
                    getComputedStyle(button, '::after').content ===
                        JSON.stringify(button.getAttribute('aria-label')) &&
                    (!i || button.offsetTop >= items[i-1].offsetTop + items[i-1].offsetHeight))
                """))
            page.wait_for_function(arrow_settled, arg=True, timeout=5000)
            popup = actions.bounding_box()
            self.assertLessEqual(popup['y'] + popup['height'], boxes[0]['y'])
            self.assertGreaterEqual(popup['x'], 0)
            self.assertLessEqual(popup['x'] + popup['width'], 390)
            page.keyboard.press('Escape')
            expect(actions).to_be_hidden()
            page.wait_for_function(arrow_settled, arg=False, timeout=5000)
            toggle = accordion.get_by_role('button', name=title, exact=True)
            toggle.click()
            expect(current).to_have_accessible_name(title)
            expect(accordion.locator('.vs-help-accordion-toggle span:visible')
                ).to_have_count(0)
        expect(chat.get_by_role('link', name='First conversation')).to_be_visible()
        expect(output).to_have_js_property('scrollTop', 540)
        page.set_viewport_size({'width': 1280, 'height': 820})
        expect(current).to_be_hidden()
        expect(actions).to_be_visible()
        expect(accordion.locator('.vs-help-accordion-open header')
            ).to_be_visible()
        expect(closed.locator('span:visible')).to_have_count(3)

        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='History groups', exact=True).click()
        with page.expect_response('**/select?row=true'):
            panel.get_by_text('No conversation', exact=True).click()
        expect(panel.locator('[data-shortcut-action="logs"]')).to_be_enabled()
        panel.locator('.vs-window-title').click()
        page.get_by_role('menuitem', name='View logs', exact=True).click()
        logs = page.locator('.vs-log-dialog')
        expect(logs).to_be_visible()
        expect(logs.get_by_role('tab', name='Conversations')).to_have_count(0)
        logs.get_by_role('button', name='Close', exact=True).click()
        expect(logs).to_have_count(0)
        panel.get_by_text('Assistant changes', exact=True).dblclick()
        expect(panel.locator('.vs-screen')).to_have_attribute('data-view', 'form')
        expect(panel.locator('[data-action-category="relate"]')).not_to_contain_text(
            'Conversation Events')
        panel.locator('.vs-window-title').click()
        page.get_by_role('menuitem', name='View logs', exact=True).click()
        logs = page.locator('.vs-log-dialog')
        expect(logs).to_be_visible()
        tabs = logs.locator('.vs-notebook').get_by_role('tablist')
        records = tabs.get_by_role('tab', name='Logs', exact=True)
        events = tabs.get_by_role('tab', name='Conversations')
        expect(records).to_have_attribute('aria-selected', 'true')
        labels = logs.locator('.vs-log-details label')
        self.assertTrue(labels.evaluate_all(
            '([model, id]) => model.offsetTop === id.offsetTop'))
        events.click()
        expect(events).to_have_attribute('aria-selected', 'true')
        conversations = logs.get_by_role('tabpanel', name='Conversations')
        expect(conversations.locator('.vs-row').first).to_contain_text('Second conversation')
        close = logs.get_by_role('button', name='Close', exact=True)
        for size in (desktop, {'width': 390, 'height': 780}):
            page.set_viewport_size(size)
            expect(close).to_be_in_viewport(ratio=.99)
            gap = close.evaluate('''button =>
                button.parentElement.getBoundingClientRect().right
                - button.getBoundingClientRect().right''')
            self.assertAlmostEqual(gap, 0, delta=2)
            # The viewport resize and the log rows can settle on different
            # frames. Verify the panel really scrolls before checking its footer.
            page.wait_for_function("""() => {
                const panel = document.querySelector(
                    '.vs-log-dialog [role=tabpanel]:not([hidden])');
                if (!panel || !panel.clientHeight) return false;
                panel.scrollTop = panel.scrollHeight;
                return panel.scrollTop > 0;
            }""", timeout=5000)
            expect(close).to_be_in_viewport(ratio=.99)
        records.click()
        expect(records).to_have_attribute('aria-selected', 'true')
        expect(logs.locator('[data-column-model="ir.model.log"]')).to_be_visible()
        logs.get_by_role('button', name='Close', exact=True).click()
        expect(logs).to_have_count(0)
