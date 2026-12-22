from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestMobileToolbar(WebTestCase):
    modules = ['cassini']
    timeout = 15000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            Group = pool.get('res.group')
            Menu = pool.get('ir.ui.menu')

            alpha, beta = Group.create([
                    {'name': 'Mobile Alpha'},
                    {'name': 'Mobile Beta'},
                    ])
            cls.alpha_id, cls.beta_id = alpha.id, beta.id
            pool.get('ir.attachment').create([{
                        'name': 'mobile.txt', 'type': 'data',
                        'data': b'Mobile', 'resource': str(alpha),
                        }])
            pool.get('ir.note').create([{
                        'message': 'Mobile note', 'resource': str(alpha),
                        }])
            actions = ActionWindow.create([
                    {
                        'name': title,
                        'res_model': 'res.group',
                        'domain': '[["name", "like", "Mobile%"]]',
                        'context': '{}',
                        'search_value': '[]',
                        }
                    for title in ('Mobile Toolbar', 'Other Groups')])
            Menu.create([
                    {
                        'name': action.name,
                        'action': str(action),
                        }
                    for action in actions])
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()

        with page.expect_response(
                lambda response: '/open/menu/' in response.url):
            page.get_by_role(
                'button', name='Mobile Toolbar', exact=True).click()
        screen = page.locator('.vs-active-panel > .vs-screen')
        actions = screen.locator('.vs-toolbar-actions')
        tools = actions.locator('.vs-mobile-tools')
        search = actions.locator('.vs-mobile-search')
        bar = screen.locator('.vs-search-toolbar')
        expect(bar.locator('.vs-search-input')).to_be_focused()
        navigation = actions.locator('.vs-record-navigation')
        layout = actions.get_by_role('combobox', name='List layout')
        expect(actions.locator('.vs-list-layout')).to_be_hidden()
        expect(navigation).to_be_visible()
        expect(tools).to_be_hidden()
        popup = actions.locator('.vs-toolbar-secondary')
        buttons = popup.locator('[data-shortcut-action]')
        corners = buttons.evaluate_all('''buttons => buttons.map(button => {
            const style = getComputedStyle(button);
            return [style.borderTopLeftRadius, style.borderTopRightRadius]
                .map(radius => parseFloat(radius) > 0);
        })''')
        self.assertEqual(corners, [
                [True, False], [False, True],
                [True, False], [False, False], [False, True],
                ])
        notes = buttons.nth(1).bounding_box()
        self.assertGreater(
            buttons.nth(2).bounding_box()['x'], notes['x'] + notes['width'])
        page.set_viewport_size({'width': 359, 'height': 754})
        expect(actions.locator('.vs-window-lock')).to_be_visible()
        user = page.get_by_role('button', name='User menu')
        user.click()
        auto_lock = page.get_by_role('switch', name='Auto-Lock')
        expect(auto_lock).to_be_checked()
        auto_lock.click()
        expect(auto_lock).not_to_be_checked()
        user.click()
        expect(navigation.locator('button').first).to_be_hidden()
        counter = navigation.locator('.vs-record-navigation-position')
        expect(counter).to_be_in_viewport()
        self.assertGreater(counter.bounding_box()['x'], layout.bounding_box()['x'])
        self.assertLess(counter.bounding_box()['x'], search.bounding_box()['x'])
        expect(actions.locator('[data-shortcut-action=switch]')).to_be_visible()
        expect(actions.locator('[data-shortcut-action=new]')).to_be_visible()
        expect(actions.locator('[data-shortcut-action=reload]')).to_be_visible()
        save = actions.locator('[data-shortcut-action=save]')
        expect(save).to_be_hidden()
        expect(bar).to_be_hidden()
        search.click()
        expect(bar.locator('.vs-search-input')).to_be_focused()
        bookmarks = bar.locator('.vs-bookmark-popup')
        expect(bookmarks).to_be_visible()
        expect(bookmarks).to_be_disabled()
        expect(bookmarks).to_have_attribute('title', 'No bookmarks')
        self.assertTrue(bar.evaluate('''bar => {
            const toolbar = bar.parentElement;
            return toolbar.scrollWidth <= toolbar.clientWidth &&
                bar.offsetWidth <= toolbar.clientWidth;
        }'''))
        expect(bar.locator('.vs-page-navigation')).to_be_hidden()
        expect(bar.locator('.vs-search-navigation')).to_be_hidden()
        expect(counter).to_be_visible()
        search.click()
        expect(bar).to_be_hidden()
        expect(popup).to_be_hidden()

        def check_tools():
            tools.click()
            expect(popup).to_be_visible()
            entries = popup.locator(':scope > button, :scope > details > summary')
            expect(entries).to_have_count(5)
            expect(popup.locator(':scope > details[open]')).to_have_count(0)
            rows = entries.evaluate_all("""items => items.map(item => ({
                text: getComputedStyle(item, '::after').content,
                top: item.getBoundingClientRect().top,
                bottom: item.getBoundingClientRect().bottom
            }))""")
            self.assertEqual([row['text'] for row in rows], [
                    '"Attachments"', '"Notes"', '"Actions"', '"Related"', '"Print"'])
            for previous, current in zip(rows, rows[1:]):
                self.assertGreaterEqual(current['top'], previous['bottom'] - 1)

        check_tools()
        action = popup.locator('[data-action-category=action]')
        action.locator('summary').click()
        expect(action.locator('.vs-popup-menu')).to_be_visible()
        page.keyboard.press('Escape')
        expect(popup).to_be_hidden()

        names = screen.locator('.vs-rec-name')
        expect(layout).to_have_value('name')
        expect(names).to_have_text(['Mobile Alpha', 'Mobile Beta'])
        expect(names.first).to_be_visible()
        expect(screen.locator('.vs-sort-label').first).to_be_hidden()
        row = screen.locator('.vs-row').first
        row.get_by_role('checkbox').check()
        expect(screen.locator('.vs-window-heading')).to_have_attribute(
            'data-selected-count', '1')
        expect(layout).to_have_value('name')
        expect(bar).to_be_hidden()
        expect(bar.locator('.vs-search-input')).not_to_be_focused()
        columns = screen.locator('.vs-column-popup > summary')
        columns.click()
        choices = screen.get_by_role('menuitemradio')
        expect(choices).to_have_text(['Record name only', 'Table', 'List'])
        expect(choices.first).to_have_attribute('aria-checked', 'true')
        choices.nth(1).click()
        expect(layout).to_have_value('table')
        expect(screen.locator('.vs-sort-label').first).to_be_visible()
        columns.click()
        expect(choices.nth(1)).to_have_attribute('aria-checked', 'true')
        choices.last.click()
        expect(layout).to_have_value('cards')
        expect(row.locator('td[data-title]').first).to_be_visible()
        expect(row.get_by_role('checkbox')).to_be_checked()
        page.reload(wait_until='domcontentloaded')
        expect(layout).to_have_value('cards')
        expect(row.locator('td[data-title]').first).to_be_visible()
        # A new tab for the same action restores the layout. Other actions
        # can use the same model and tree without sharing the preference.
        original_tab = screen.get_attribute('data-tab')
        page.locator('.vs-tab-active .vs-tab-close').click()
        page.get_by_role('button', name='Other Groups', exact=True).click()
        expect(layout).to_have_value('name')
        layout.select_option('table')
        # Keep both views taller than the viewport so the browser cannot
        # reset the list offset simply by clamping it to a short form.
        spacing = page.add_style_tag(content="""
            #active-panel > .vs-screen { min-height: 200vh; }
            #active-panel > .vs-screen > .vs-table-wrap { margin-top: 80vh; }
        """)
        main = page.locator('.vs-main')
        main.evaluate('node => node.scrollTop = 400')
        expect(main).to_have_js_property('scrollTop', 400)
        expect(row).to_be_in_viewport()
        row.dblclick()
        expect(screen).to_have_attribute('data-view', 'form')
        expect(main).to_have_js_property('scrollTop', 0)
        expect(actions).to_be_in_viewport()
        expect(screen.locator('[data-field=name] input')).to_be_in_viewport()
        spacing.evaluate('node => node.remove()')
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Mobile Toolbar', exact=True).click()
        expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(2)
        expect(layout).to_have_value('cards')
        self.assertNotEqual(screen.get_attribute('data-tab'), original_tab)
        layout.select_option('name')

        def hold(target, y):
            # Release before the toolbar response is available.
            pending = []
            page.route('**/record/*/select?*', lambda route: pending.append(route),
                times=1)
            target.dispatch_event('pointerdown', {
                'pointerType': 'touch', 'isPrimary': True, 'button': 0,
                'clientX': 140, 'clientY': y})
            expect(screen.locator('.vs-row-selected .vs-rec-name')).to_have_text(
                target.text_content())
            target.dispatch_event('pointerup', {'pointerType': 'touch'})
            target.dispatch_event('click')
            self.assertEqual(len(pending), 1)
            pending[0].continue_()
            expect(popup).to_be_visible()
            expect(popup.locator(':scope > *')).to_have_count(6)

            box = popup.bounding_box()
            self.assertGreaterEqual(box['y'], 0)
            self.assertLessEqual(box['y'] + box['height'], 754)

        hold(names.last, 240)
        switch = popup.locator('.vs-row-switch').bounding_box()
        attachments = popup.locator('.vs-attachment-popup').bounding_box()
        self.assertGreater(attachments['y'] - switch['y'] - switch['height'], 4)
        expect(screen.locator('.vs-row-selected .vs-rec-name')).to_have_text(
            'Mobile Beta')
        action.locator('summary').click()
        expect(action.locator('.vs-popup-menu')).to_be_visible()
        page.keyboard.press('Escape')
        expect(popup).to_be_hidden()
        tools.click()
        expect(popup.locator(':scope > *')).to_have_count(5)
        tools.click()
        hold(names.first, 690)
        popup.get_by_role('button', name='Switch view').click()
        expect(actions.locator('.vs-list-layout')).to_have_count(0)
        expect(search).to_have_count(0)
        name = screen.locator('[data-field=name] input')
        expect(name).to_have_value('Mobile Alpha')
        expect(screen).to_have_attribute('data-initial-focus', 'false')
        expect(screen.locator('.vs-form [autofocus], .vs-form :focus')
            ).to_have_count(0)

        check_tools()
        badges = popup.locator('.vs-resource-badge')
        expect(badges).to_have_count(2)
        for badge in badges.all():
            expect(badge).to_be_visible()
            expect(badge).to_contain_text('1')
        tools.click()
        active_tab = screen.get_attribute('data-tab')
        base = page.url.split('#')[0]
        url = f'{base}#model=res.group&id={self.alpha_id}'
        beta_url = f'{base}#model=res.group&id={self.beta_id}'
        expect(page).to_have_url(url)

        # A two-finger trackpad scroll reaches Firefox as wheel events,
        # even when the viewport simulates a phone.
        label = screen.locator('label[for$="name-input"]').first
        for target, dx, dy, zoom in (
                (page.locator('#workspace-tabs'), 120, 0, False),
                (actions, 120, 0, False),
                (screen.locator('.vs-notebook-tabs').first, 120, 0, False),
                (label, 120, 0, True),
                (label, 120, 200, False)):
            self.assertTrue(target.evaluate('''(node, [dx, dy, zoom]) =>
                node.dispatchEvent(new WheelEvent('wheel', {
                    deltaX: dx, deltaY: dy, ctrlKey: zoom,
                    bubbles: true, cancelable: true
                }))''', [dx, dy, zoom]))
        label.hover()
        with page.expect_response(
                lambda r: r.url.endswith('/record/next'), timeout=5000):
            page.mouse.wheel(120, 0)
        expect(name).to_have_value('Mobile Beta')
        expect(screen).to_have_attribute('data-tab', active_tab)
        expect(page).to_have_url(beta_url)
        label.hover(position={'x': 8, 'y': 5})
        with page.expect_response(
                lambda r: r.url.endswith('/record/previous'), timeout=5000):
            for _ in range(5):
                page.mouse.wheel(-20, 0)
        expect(name).to_have_value('Mobile Alpha')
        expect(screen).to_have_attribute('data-tab', active_tab)
        expect(page).to_have_url(url)

        def swipe(dx, dy=0, target=None, start=180, second=None):
            if target is None:
                target = screen.locator(':scope > .vs-form')
            return target.evaluate("""(node, [dx, dy, start, second]) => {
                function touch(type, x, y) {
                    const e = new Event(type, {bubbles: true, cancelable: true});
                    e.touches = type === 'touchend' ? [] :
                        [{clientX: x, clientY: y}];
                    if (second !== null && e.touches.length) {
                        e.touches.push({clientX: start + 40 +
                            (type === 'touchmove' ? second : 0), clientY: 310});
                    }
                    return node.dispatchEvent(e);
                }
                touch('touchstart', start, 280);
                const native = touch('touchmove', start + dx, 280 + dy);
                const offset = node.closest('.vs-form')?.style.translate;
                touch('touchend', start + dx, 280 + dy);
                return native ? '' : offset || 'intercepted';
            }""", [dx, dy, start, second])

        self.assertFalse(swipe(-110, target=page.locator('#workspace-tabs')))
        self.assertFalse(swipe(110, target=actions))
        self.assertFalse(swipe(-110, 200))
        name.focus()
        self.assertFalse(swipe(-110, target=name))
        name.evaluate('node => node.blur()')
        self.assertFalse(swipe(-40, 120, target=name))
        # A long value must retain native horizontal scrolling.
        original = name.input_value()
        name.evaluate('node => node.value = node.value.repeat(12)')
        self.assertTrue(name.evaluate('node => node.scrollWidth > node.clientWidth'))
        self.assertFalse(swipe(-110, target=name))
        name.evaluate('(node, value) => node.value = value', original)
        self.assertEqual(swipe(-30, target=name), '-30px')
        self.assertFalse(swipe(-110, second=110))
        self.assertEqual(swipe(-30, second=-30), '-30px')
        self.assertEqual(swipe(-30), '-30px')
        with page.expect_response(
                lambda r: r.url.endswith('/record/next')):
            self.assertEqual(swipe(-110, target=name, start=351), '-110px')
        expect(name).to_have_value('Mobile Beta')
        expect(counter).to_have_text('2/2')
        expect(screen).to_have_attribute('data-tab', active_tab)
        expect(page).to_have_url(beta_url)
        with page.expect_response(
                lambda r: r.url.endswith('/record/previous')):
            self.assertEqual(swipe(110, start=8), '110px')
        expect(name).to_have_value('Mobile Alpha')
        expect(counter).to_have_text('1/2')
        expect(screen).to_have_attribute('data-tab', active_tab)
        expect(page).to_have_url(url)
        expect(search).to_have_count(0)
        actions.locator('[data-shortcut-action=switch]').click()
        expect(search).to_be_visible()
        for dx in (110, -110):
            self.assertEqual(swipe(dx, target=names.first), 'intercepted')
            self.assertEqual(swipe(dx, target=names.first, second=dx),
                'intercepted')
        self.assertFalse(swipe(110, target=names.first, second=-110))
        self.assertFalse(swipe(10, 110, target=names.first))
        expect(screen).to_have_attribute('data-view', 'tree')
        expect(screen).to_have_attribute('data-tab', active_tab)
        search.click()
        expect(bar.locator('.vs-search-input')).to_be_focused()
        names.first.dblclick()
        expect(screen).to_have_attribute('data-view', 'form')
        expect(screen).to_have_attribute('data-initial-focus', 'false')
        expect(name).not_to_be_focused()
        name.click()
        expect(name).to_be_focused()
        name.select_text()
        with page.expect_response(lambda r: '/field/name' in r.url):
            name.press_sequentially('Edited group')
        expect(save).to_be_visible()
        swipe(-110)
        dialog = page.locator('.vs-unsaved-dialog')
        dialog.get_by_role('button', name='Cancel').click()
        expect(name).to_have_value('Edited group')
        actions.locator('[data-shortcut-action=new]').click()
        dialog.get_by_role('button', name='Continue without saving').click()
        expect(name).to_have_value('')
        expect(name).to_be_focused()
