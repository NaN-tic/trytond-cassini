import base64

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestPreferencesState(WebTestCase):
    modules = ['cassini']
    timeout = 10000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            Group = Pool().get('res.group')
            User = Pool().get('res.user')
            long_group, = Group.create([{
                        'name': (
                            'A deliberately very long group membership name '
                            * 12),
                        }])
            user, = User.create([{
                        'name': 'Cassini Preferences Tester',
                        'login': 'cassini-preferences-tester',
                        'password': cls.password,
                        'avatar': base64.b64decode(
                            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1'
                            'HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAA'
                            'SUVORK5CYII='),
                        'groups': [('add', [long_group.id])],
                        }])
            cls.user = user.login
            cls.user_name = user.name
            transaction.commit()

    @browser()
    def test(self, page: Page):
        self.login(page)
        trigger = page.get_by_role('button', name='User menu')
        photo = trigger.locator('.vs-user-avatar img')
        expect(photo).to_be_visible()
        page.wait_for_function(
            '() => document.querySelector(".vs-user-avatar img")?.naturalWidth > 0')
        status = trigger.locator('.vs-user-name')
        expect(status).not_to_be_visible()
        page.emulate_media(reduced_motion='no-preference')
        position = photo.bounding_box()['x']
        photo.click()
        expect(status).to_contain_text(self.user_name)
        expect(status).to_be_visible()
        menu = page.locator('.vs-user-menu')
        expect(menu).to_be_visible()
        expect(status).to_have_css('animation-name', 'vs-user-name-in')
        expect(menu).to_have_css('animation-name', 'vs-user-menu-in')
        expect(menu.get_by_role('menuitem', name='Preferences').locator(
            'svg.vs-icon')).to_be_visible()
        lock = menu.get_by_role('switch', name='Auto-Lock')
        self.assertIn('read-only', lock.get_attribute('title'))
        actions = menu.locator('.vs-user-menu-actions')
        for label in ('Bloqueig automàtic', 'Bloqueo automático'):
            self.assertTrue(actions.evaluate("""(actions, label) => {
                actions.querySelector('.vs-auto-lock span').textContent = label;
                return Array.from(actions.children).every(
                    item => item.offsetTop === actions.firstElementChild.offsetTop);
            }""", label), label)
        self.assertAlmostEqual(photo.bounding_box()['x'], position, delta=1)
        photo.click()
        expect(status).not_to_be_visible()
        expect(page.locator('.vs-user-menu')).not_to_be_visible()
        page.emulate_media(reduced_motion='reduce')
        desktop = page.viewport_size
        page.set_viewport_size({'width': 360, 'height': 740})
        trigger.click()
        expect(status).to_be_visible()
        expect(status).to_have_css('animation-name', 'none')
        expect(menu).to_have_css('animation-name', 'none')
        page.emulate_media(reduced_motion=None)
        self.assertGreaterEqual(status.bounding_box()['x'], 0)
        self.assertLessEqual(photo.bounding_box()['x'] + photo.bounding_box()['width'], 360)
        page.get_by_role(
            'menuitem', name='Preferences', exact=True).click()

        dialog = page.locator('.vs-preferences-dialog')
        expect(dialog).to_be_visible()
        expect(status).not_to_be_visible()
        self.assertTrue(dialog.evaluate(
            'node => node.scrollWidth <= node.clientWidth'))
        email = dialog.locator('[data-field="email"] input').bounding_box()
        password = dialog.locator('[data-field="password"] input').bounding_box()
        self.assertGreater(password['y'], email['y'])
        page.set_viewport_size(desktop)
        with page.expect_navigation(wait_until='domcontentloaded'):
            with page.expect_response(
                    lambda response:
                    response.url.endswith('/preferences/save')) as saved:
                dialog.get_by_role(
                    'button', name='Save', exact=True).click()
        self.assertEqual(saved.value.status, 303)
        expect(page.locator('#preferences-title')).not_to_be_visible()
        page.get_by_role('button', name='User menu').click()
        page.get_by_role(
            'menuitem', name='Preferences', exact=True).click()
        dialog = page.locator('.vs-preferences-dialog')
        expect(dialog).to_be_visible()
        tabs = dialog.get_by_role('tab')
        expect(tabs).to_have_count(5)
        positions = tabs.evaluate_all(
            '(tabs) => tabs.map((tab) => ({'
            'x: tab.getBoundingClientRect().x, '
            'y: tab.getBoundingClientRect().y}))')
        self.assertTrue(all(
                abs(position['y'] - positions[0]['y']) < 2
                for position in positions))
        self.assertGreater(positions[1]['x'], positions[0]['x'])
        expect(dialog.locator('[role="tabpanel"]')).to_have_count(5)
        expect(dialog.locator('[role="tabpanel"]:visible')).to_have_count(1)
        expect(dialog.locator(
                '.vs-notebook > .vs-page > h3')).to_have_count(0)

        name_input = dialog.locator('[data-field="name"] input')
        email_input = dialog.locator('[data-field="email"] input')
        password_input = dialog.locator('[data-field="password"] input')
        name_box = name_input.bounding_box()
        email_box = email_input.bounding_box()
        password_box = password_input.bounding_box()
        self.assertGreater(email_box['y'], name_box['y'] + 5)
        self.assertLessEqual(abs(email_box['y'] - password_box['y']), 2)
        self.assertGreaterEqual(email_box['width'], 180)
        self.assertGreaterEqual(password_box['width'], 180)
        email_label = dialog.locator(
            'label.vs-standalone-label', has_text='Email')
        email_label_box = email_label.bounding_box()
        self.assertLessEqual(
            abs(
                email_label_box['y'] + email_label_box['height'] / 2
                - email_box['y'] - email_box['height'] / 2),
            2)

        avatar = dialog.locator('[data-field="avatar"]')
        image = avatar.locator('.vs-image-preview')
        expect(image).to_be_visible()
        self.assertGreater(
            image.evaluate('element => element.naturalWidth'), 0)
        expect(avatar.get_by_role(
            'link', name='Save as', exact=True)).to_be_visible()
        expect(avatar.get_by_role(
            'button', name='Clear', exact=True)).to_be_visible()
        expect(avatar.locator('input[type="file"]')).not_to_be_visible()

        with page.expect_response(
                lambda response:
                '/preferences/notebook/' in response.url
                and response.url.endswith('/page/2')):
            dialog.get_by_role(
                'tab', name='Access Permissions', exact=True).click()
        membership = dialog.locator('[role="tabpanel"]:visible')
        long_cell = membership.locator(
            '.vs-x2many-row .vs-tree-content',
            has_text='A deliberately very long group membership name')
        expect(long_cell).to_be_visible()
        truncation = long_cell.locator(':scope > .vs-value').evaluate(
            '''element => {
                const style = getComputedStyle(element);
                return {
                    clientWidth: element.clientWidth,
                    scrollWidth: element.scrollWidth,
                    textOverflow: style.textOverflow,
                    whiteSpace: style.whiteSpace,
                };
            }''')
        self.assertGreater(
            truncation['scrollWidth'], truncation['clientWidth'])
        self.assertEqual(truncation['textOverflow'], 'ellipsis')
        self.assertEqual(truncation['whiteSpace'], 'nowrap')

        long_cell.hover()
        expect(long_cell).to_have_attribute('title', long_cell.inner_text())

        table = membership.locator('.vs-x2many-table')
        resizer = table.locator('[data-column-resizer]').first
        expect(resizer).to_have_css('opacity', '0')
        table.locator('thead').hover()
        self.assertIsNone(long_cell.get_attribute('title'))
        expect(resizer).to_have_css('opacity', '1')
        self.assertEqual(resizer.evaluate(
            '''element => getComputedStyle(element, '::after').width'''),
            '2px')
        column = table.locator(
            'col[data-column-field]').first
        old_width = column.evaluate(
            'element => element.getBoundingClientRect().width')
        with page.expect_response(
                lambda response:
                response.url.endswith('/tree/columns/width')
                and response.request.method == 'POST'):
            resizer.press('ArrowRight')
        resized_width = column.evaluate(
            'element => element.getBoundingClientRect().width')
        self.assertGreater(resized_width, old_width + 10)
        page.reload(wait_until='domcontentloaded')
        dialog = page.locator('.vs-preferences-dialog')
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role(
            'tab', name='Access Permissions',
            exact=True)).to_have_attribute('aria-selected', 'true')
        persisted_width = dialog.locator(
            '[role="tabpanel"]:visible '
            '.vs-x2many-table col[data-column-field]').first.evaluate(
                'element => element.getBoundingClientRect().width')
        self.assertLessEqual(abs(persisted_width - resized_width), 3)
        with page.expect_response('**/tree/columns/width'):
            resizer.dblclick()
        self.assertAlmostEqual(column.bounding_box()['width'],
            table.evaluate('node => node.parentElement.clientWidth / 2'), delta=1)

        with page.expect_response(
                lambda response:
                '/preferences/notebook/' in response.url
                and response.url.endswith('/page/4')):
            dialog.get_by_role(
                'tab', name='Preferences', exact=True).click()
        expect(dialog.get_by_role(
                'tab', name='Preferences', exact=True)).to_have_attribute(
                    'aria-selected', 'true')
        expect(dialog.locator('[role="tabpanel"]:visible')).to_have_count(1)
        expect(dialog.locator('[role="tabpanel"]:visible')).to_contain_text(
            'Language')

        email = page.locator('[data-field="email"] input')
        email.press('Control+A')
        with page.expect_response(
                lambda response: '/preferences/field/email' in response.url):
            email.press_sequentially('draft@example.test')
        page.reload(wait_until='domcontentloaded')
        expect(page.locator('#preferences-title')).to_be_visible()
        expect(page.get_by_role(
                'tab', name='Preferences', exact=True)).to_have_attribute(
                    'aria-selected', 'true')
        expect(page.locator(
                '.vs-preferences-dialog '
                '[role="tabpanel"]:visible')).to_contain_text('Language')
        expect(page.locator(
                '[data-field="email"] input')).to_have_value(
                    'draft@example.test')
        page.get_by_role('button', name='Cancel').click()
        expect(page.locator('#preferences-title')).not_to_be_visible()
