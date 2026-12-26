from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect
import trytond.config as config
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import ChatTestCase
from trytond.modules.voyager.tests.tools import browser


class TestAssistantDraft(ChatTestCase):
    modules = [*ChatTestCase.modules, "party"]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            action, = pool.get('ir.action.act_window').create([{
                'name': 'Draft groups', 'res_model': 'res.group',
                'domain': '[]', 'context': '{}', 'search_value': '[]',
                }])
            pool.get('ir.ui.menu').create([{
                'name': 'Draft groups', 'action': str(action),
                }])
            transaction.commit()

    @browser()
    def test(self, page):
        self.addCleanup(config.set, 'queue', 'worker', config.get('queue', 'worker'))
        config.set('queue', 'worker', 'True')
        self.addCleanup(config.set, 'bus', 'allow_subscribe',
            config.get('bus', 'allow_subscribe'))
        config.set('bus', 'allow_subscribe', 'True')
        subscriptions = []
        page.route('**/bus', lambda route: subscriptions.append(route))
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Draft groups', exact=True).click()
        page.get_by_role('button', name='New', exact=True).click()
        name = page.locator('[data-field="name"] input')
        expect(name).to_be_focused()
        name.fill('Unsaved group')
        search = page.get_by_label('Global search')
        search.fill('Improve the current name')
        expect(page.locator('[data-global-search-assistant-tip]')).to_be_visible()
        with page.expect_response(lambda r: r.url.endswith('/help/chat')) as response:
            search.press('Enter')
        self.assertTrue(response.value.ok, response.value.text()[:300])
        chat = page.locator('#assistant-chat')
        identifier = chat.get_attribute('data-conversation')
        from trytond.modules.nantic_connection.chat import Assistant
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            conversation, = pool.get('nantic.chat.conversation').search([
                ('identifier', '=', identifier)])
            tools = conversation.get_tools()
            content = tools['user_context'].execute(conversation)[0]
            self.assertIn('Unsaved group', content)
            self.assertIn('"is_new": true', content)
            transaction.commit()
        with Transaction().start(self.database, 1) as transaction:
            conversation = pool.get('nantic.chat.conversation')(conversation.id)
            assistant = Assistant(conversation, {})
            call = SimpleNamespace(tool_calls={'edit': {
                'name': 'interface', 'arguments': {'operations':
                    '[{"action":"set","values":{"name":"Improved group"}}]'},
                }})
            try:
                with patch('trytond.bus.Bus.publish') as publish:
                    blocked = assistant.run_tool_message(
                        call, forced_transaction_block_id='pending')
                    self.assertIn('Not applied', blocked['result']['edit']['content'])
                    publish.assert_not_called()
                    result = assistant.run_tool_message(call)
                self.assertIn('Improved group', result['result']['edit']['content'])
                self.assertIsNone(result['state'])
            finally:
                assistant.stop_tools_transaction()
            channel, message = publish.call_args.args
            self.assertIn('Unsaved group', tools['user_context'].execute(conversation)[0])
            self.assertFalse(pool.get('res.group').search([('name', '=', 'Improved group')]))
            transaction.commit()
        subscriptions[-1].fulfill(json={'channel': channel,
            'message': dict(message, message_id='change')})
        expect(name).to_have_value('Improved group')
        undo = chat.get_by_role('button', name='Undo assistant changes')
        expect(undo).to_be_visible()
        desktop = page.viewport_size
        page.set_viewport_size({'width': 390, 'height': 780})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        expect(page.locator('#assistant-undo button')).to_have_count(0)
        page.locator('[data-panel-option="help"]').click()
        expect(undo).to_be_in_viewport()
        undo.click()
        expect(undo).to_be_hidden()
        page.set_viewport_size(desktop)
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'false')
        expect(name).to_have_value('Unsaved group')
        expect(page.locator('#assistant-undo')).to_have_count(0)
        page.reload()
        expect(name).to_have_value('Unsaved group')
        expect(page.locator('#assistant-undo')).to_have_count(0)
        expect(undo).to_be_hidden()
        expect(page.get_by_role('button', name='Save', exact=True)).to_be_enabled()

        # Once the user saves, even the same tab cannot reuse the old draft.
        page.get_by_role('button', name='Save', exact=True).click()
        expect(page.get_by_role('button', name='Save', exact=True)).to_be_disabled()
        with Transaction().start(self.database, 1):
            conversation = pool.get('nantic.chat.conversation')(conversation.id)
            result = tools['interface'].execute(conversation, [
                {'action': 'set', 'values': {'name': 'Stale'}}])
            self.assertTrue(result[3])
            self.assertIn('no longer available', result[0])
        name.fill('Manual edit')
        search.fill('Edit this group again')
        with page.expect_response('**/help/chat'):
            search.press('Enter')
        expect(chat).not_to_have_attribute('data-conversation', identifier)
        identifier = chat.get_attribute('data-conversation')
        # A second tab for the same model must not retarget this request.
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Draft groups', exact=True).click()
        expect(page.locator('.vs-tab')).to_have_count(2)
        page.get_by_role('button', name='New', exact=True).click()
        expect(name).to_have_value('')
        with Transaction().start(self.database, 1) as transaction:
            conversation, = pool.get('nantic.chat.conversation').search([
                ('identifier', '=', identifier)])
            tools = conversation.get_tools()
            content = tools['user_context'].execute(conversation)[0]
            self.assertIn('Manual edit', content)
            self.assertIn('"is_new": false', content)
            parent, = pool.get('res.group').create([{'name': 'Confirmed group'}])
            tag = pool.get('nantic.chat.reference').get_or_create_llm_id(
                parent, conversation=conversation)
            transaction.commit()
        with Transaction().start(self.database, 1) as transaction:
            conversation = pool.get('nantic.chat.conversation')(conversation.id)
            with transaction.set_context(nantic_chat_provisional_record_keys=[
                    f'res.group:{parent.id}']):
                rejected = tools['interface'].execute(conversation, [
                    {'action': 'set', 'values': {'parent': tag}}])
                self.assertTrue(rejected[3])
            result = tools['interface'].execute(conversation, [
                {'action': 'set', 'values': {'name': 'Must roll back'}},
                {'action': 'set', 'values': {'users': 'invalid'}}])
            self.assertTrue(result[3])
            with patch('trytond.bus.Bus.publish') as publish:
                result = tools['interface'].execute(conversation, [
                    {'action': 'set', 'values': {'parent': tag.strip('§')}}])
            self.assertFalse(result[3], result)
            channel, message = publish.call_args.args
            transaction.commit()
        expect(name).to_have_value('')
        page.reload()
        expect(page.locator('#assistant-undo')).to_have_count(1)
        expect(page.locator('#assistant-undo button')).to_have_count(0)
        page.locator('.vs-tab-title').first.click()
        expect(name).to_have_value('Manual edit')
        expect(page.locator('#assistant-undo button')).to_have_count(0)
        page.locator('[data-panel-option="help"]').click()
        expect(undo).to_be_visible()
        parent_field = page.locator('[data-field="parent"] input:visible')
        expect(parent_field).to_have_value('Confirmed group')
        # The assistant undoes the same edit before the browser gets the event.
        with Transaction().start(self.database, 1) as transaction:
            conversation = pool.get('nantic.chat.conversation')(conversation.id)
            result = tools['interface'].execute(conversation, [{'action': 'undo'}])
            self.assertFalse(result[3], result)
            transaction.commit()
        page.get_by_role('button', name='Undo assistant changes').click()
        expect(parent_field).to_have_value('')
        expect(name).to_have_value('Manual edit')

        # Separate calls for one request share a single undo. The unrelated
        # second draft must survive both an invalid batch and the undo.
        search.fill('Prepare a third group')
        with page.expect_response('**/help/chat'):
            search.press('Enter')
        expect(chat).not_to_have_attribute('data-conversation', identifier)
        identifier = chat.get_attribute('data-conversation')
        with Transaction().start(self.database, 1) as transaction:
            conversation, = pool.get('nantic.chat.conversation').search([
                ('identifier', '=', identifier)])
            user_tag = pool.get('nantic.chat.reference').get_or_create_llm_id(
                pool.get('res.user')(1), conversation=conversation)
            transaction.commit()
        with Transaction().start(self.database, 1) as transaction:
            conversation = pool.get('nantic.chat.conversation')(conversation.id)
            interface = conversation.get_tools()['interface']
            result = interface.execute(conversation, [
                {'action': 'open', 'model': 'res.group', 'as': 'groups'},
                {'action': 'search', 'text': 'Confirmed group'},
                {'action': 'sort', 'field': 'name', 'direction': 'DESC'},
                {'action': 'open', 'model': 'res.group', 'as': 'created'},
                {'action': 'new'},
                {'action': 'set', 'values': {'name': 'Prepared group'}},
                {'action': 'add', 'field': 'users', 'record': user_tag}])
            self.assertFalse(result[3], result)
            self.assertIn('Prepared group', result[0])
            result = interface.execute(conversation, [
                {'action': 'close', 'tab': 'groups'},
                {'action': 'close', 'tab': 'created'}])
            self.assertTrue(result[3])
            with patch('trytond.bus.Bus.publish') as publish:
                result = interface.execute(conversation, [
                    {'action': 'close', 'tab': 'groups'},
                    {'action': 'remove', 'tab': 'created', 'field': 'users', 'index': 0},
                    {'action': 'open', 'model': 'party.party', 'as': 'party'},
                    {'action': 'new'},
                    {'action': 'set', 'values': {'name': 'Draft party'}},
                    {'action': 'add', 'field': 'contact_mechanisms',
                        'values': {'type': 'phone', 'other_value': '123456789'}},
                    {'action': 'focus', 'tab': 'created', 'field': 'name'}])
            self.assertFalse(result[3], result)
            self.assertFalse(pool.get('res.group').search([('name', '=', 'Prepared group')]))
            transaction.commit()
            self.assertIn('123456789', result[0])
            channel, message = publish.call_args.args
        subscriptions[-1].fulfill(json={'channel': channel,
            'message': dict(message, message_id='batch')})
        expect(page.locator('.vs-tab')).to_have_count(4)
        expect(name).to_have_value('Prepared group')
        page.get_by_role('button', name='Undo assistant changes').click()
        expect(page.locator('.vs-tab')).to_have_count(2)
        expect(name).to_have_value('Manual edit')

        # A clean tab closed by the assistant can be restored at its position.
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Draft groups', exact=True).click()
        expect(page.locator('.vs-tab')).to_have_count(3)
        search.fill('Close the groups window')
        with page.expect_response('**/help/chat'):
            search.press('Enter')
        expect(chat).not_to_have_attribute('data-conversation', identifier)
        identifier = chat.get_attribute('data-conversation')
        with Transaction().start(self.database, 1) as transaction:
            conversation, = pool.get('nantic.chat.conversation').search([
                ('identifier', '=', identifier)])
            reference = pool.get('nantic.chat.reference')
            menu, = pool.get('ir.ui.menu').search([('name', '=', 'Draft groups')])
            menu_tag = reference.get_or_create_llm_id(menu, conversation=conversation)
            group_tag = reference.get_or_create_llm_id(parent, conversation=conversation)
            transaction.commit()
        with Transaction().start(self.database, 1) as transaction:
            conversation = pool.get('nantic.chat.conversation')(conversation.id)
            interface = conversation.get_tools()['interface']
            result = interface.execute(conversation, [
                {'action': 'close'},
                {'action': 'open', 'menu': menu_tag, 'as': 'list'},
                {'action': 'search', 'domain': [['name', '=', 'Confirmed group']]},
                {'action': 'select', 'records': [group_tag]},
                {'action': 'switch', 'view': 'form'},
                {'action': 'highlight', 'field': 'name'}])
            self.assertFalse(result[3], result)
            self.assertIn('Confirmed group', result[0])
            result = interface.execute(conversation, [{'action': 'undo'}])
            self.assertFalse(result[3], result)
            transaction.commit()
        page.reload()
        expect(page.locator('.vs-tab')).to_have_count(3)
        expect(page.locator('.vs-row').first).to_be_visible()
        expect(page.get_by_role('button', name='Undo assistant changes')).to_have_count(0)

        search.fill('Show me party names and codes')
        with page.expect_response('**/help/chat'):
            search.press('Enter')
        expect(chat).not_to_have_attribute('data-conversation', identifier)
        identifier = chat.get_attribute('data-conversation')
        with Transaction().start(self.database, 1) as transaction:
            conversation, = pool.get('nantic.chat.conversation').search([
                ('identifier', '=', identifier)])
            interface = conversation.get_tools()['interface']
            with patch('trytond.bus.Bus.publish') as publish:
                result = interface.execute(conversation, [{
                    'action': 'open', 'model': 'party.party',
                    'title': 'Party directory', 'fields': ['name', 'code']}])
            self.assertFalse(result[3], result)
            channel, message = publish.call_args.args
            transaction.commit()
        subscriptions[-1].fulfill(json={'channel': channel,
            'message': dict(message, message_id='directory')})
        link = chat.locator('#chat-output > .vs-chat-windows [data-chat-window]')
        expect(link).to_contain_text('Close tab')
        expect(page.locator('#assistant-undo')).to_have_count(0)
        expect(page.locator('.vs-tab-active')).to_contain_text('Party directory')
        columns = page.locator('#active-panel col[data-column-field]')
        self.assertEqual(columns.evaluate_all(
            'cols => cols.map(col => col.dataset.columnField)'), ['name', 'code'])
        page.locator('.vs-tab-title').first.click()
        expect(link).to_contain_text('Activate tab')
        link.click()
        expect(link).to_contain_text('Close tab')
        expect(page.locator('.vs-tab')).to_have_count(4)
        link.click()
        expect(link).to_contain_text('Open tab')
        expect(page.locator('.vs-tab')).to_have_count(3)
        with Transaction().start(self.database, 1) as transaction:
            conversation = pool.get('nantic.chat.conversation')(conversation.id)
            conversation.add_message({'content': 'Here are the parties.'}, 'assistant')
            transaction.commit()
        page.reload()
        expect(chat.locator('.vs-chat-assistant + .vs-chat-windows')).to_be_visible()
        expect(link).to_contain_text('Open tab')
        link.click()
        expect(link).to_contain_text('Close tab')
        expect(columns).to_have_count(2)
        panel = page.locator('#active-panel')
        panel.get_by_role('button', name='New', exact=True).click()
        entry = panel.locator('[data-field="name"] input').first
        with page.expect_response('**/field/name'):
            entry.fill('Never saved')
            entry.blur()
        link.click()
        page.locator('.vs-unsaved-dialog .vs-button-danger').click()
        expect(link).to_contain_text('Open tab')

        # The link belongs to the message, not to the current workspace.
        context = page.context.browser.new_context()
        try:
            other = context.new_page()
            other.route('**/bus', lambda route: route.fulfill(status=501))
            self.login(other)
            other.locator('[data-panel-option="help"]').click()
            expect(other.locator('#assistant-chat')).to_be_visible()
            other.evaluate("""identifier => window.htmx.ajax("POST",
                document.documentElement.dataset.cassiniPath + "/help/chat/select",
                {values: {conversation: identifier}, target: "#help-panel",
                    swap: "outerHTML"})""", identifier)
            recovered = other.locator('[data-chat-window]')
            expect(recovered).to_contain_text('Open tab')
            recovered.click()
            expect(other.locator('.vs-tab-active')).to_contain_text('Party directory')
            expect(other.locator('#active-panel col[data-column-field]')).to_have_count(2)
            expect(link).to_contain_text('Open tab')
        finally:
            context.close()

        page.set_viewport_size({'width': 390, 'height': 780})
        expect(page.locator('#workspace')).to_have_attribute('data-compact', 'true')
        help_button = page.locator('[data-panel-option="help"]')
        if help_button.get_attribute('aria-pressed') != 'true':
            help_button.click()
        output = chat.locator('#chat-output')
        expect(output).to_be_visible()
        # Simulate a long reply without waiting for an external model.
        output.evaluate("""el => {
            const reply = document.createElement('div');
            reply.style.minHeight = '1800px';
            el.append(reply);
        }""")
        header = page.locator('#cassini > .vs-header')
        output.evaluate('el => el.scrollTop = 0')
        expect(header).to_be_visible()
        message = page.get_by_label('Message', exact=True)
        bottom = message.bounding_box()['y']
        output.evaluate('el => el.scrollTop = 150')
        expect(header).to_be_hidden()
        self.assertAlmostEqual(message.bounding_box()['y'], bottom, delta=1)
        output.evaluate('el => el.scrollTop = 0')
        expect(header).to_be_visible()
        message.fill('Unsent follow-up')
        page.get_by_role('button', name='User menu').click()
        page.get_by_role('menuitem', name='All notifications').click()
        expect(page.locator('.vs-tab-active')).to_contain_text('Notifications')
        expect(page.locator('.vs-main')).to_be_visible()
        expect(chat).to_be_hidden()
        page.locator('[data-panel-option="help"]').click()
        expect(message).to_be_visible()
        expect(message).to_have_value('Unsent follow-up')
