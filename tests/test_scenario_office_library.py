import unittest

from playwright.sync_api import Page, expect
from trytond.modules import get_modules
from trytond.pool import Pool
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


@unittest.skipUnless('office' in get_modules(), 'Requires office')
class TestOfficeLibrary(WebTestCase):
    modules = ['cassini', 'office']

    @browser()
    def test(self, page: Page):
        with Transaction().start(self.database, 1) as transaction:
            pool = Pool()
            style = pool.get('ir.model.data').get_id('office', 'style_compact')
            folder, = pool.get('office.category').create([{
                        'name': 'Handbook', 'document_style': style}])
            guide, = pool.get('ir.attachment').create([{
                        'name': 'Guide.md', 'type': 'text', 'unlinked': True,
                        'content': '# Guide\n\n## Start',
                        'categories': [('add', [folder.id])]}])
            child, = pool.get('office.category').create([{
                        'name': 'Details', 'parent': folder.id}])
            appendix, = pool.get('ir.attachment').create([{
                        'name': 'Appendix.md', 'type': 'text', 'unlinked': True,
                        'content': '# Appendix', 'categories': [('add', [child.id])]}])
            guide.content += (
                f'\n\n[Next]({self.base_url}/#{self.database}/model/ir.attachment/{appendix.id};views=%5B1%5D)'
                '\n\n[Start here](#start) [Web](https://example.org/#other/model/ir.attachment/1)')
            guide.save()
            library = pool.get('ir.model.data').get_id(
                'office', 'action_attachment_by_category')
            pool.get('ir.ui.menu').create([{'name': 'Library',
                        'action': 'ir.action.act_window,%s' % library}])
            transaction.commit()
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Library', exact=True).click()
        page.get_by_text('Handbook', exact=True).first.dblclick()
        reader = page.locator('.vs-library')
        expect(reader.locator('article h1')).to_have_text('Guide')
        expect(reader.locator('.vs-markdown-page')).to_have_css('font-size', '15px')
        expect(reader.locator('article h1')).to_have_css('color', 'rgb(32, 67, 97)')
        expect(reader.locator('.vs-library-index')).to_contain_text('Start')
        expect(reader.locator('article a', has_text='Web')).to_have_attribute(
            'target', '_blank')
        expect(reader.locator('article a', has_text='Start here')).to_have_attribute(
            'href', '#' + reader.locator('article h2').get_attribute('id'))
        reader.locator('article a', has_text='Next').click()
        expect(reader.locator('article h1')).to_have_text('Appendix')
        expect(reader.locator('aside [aria-current=true]')).to_have_text('Appendix')
        reader.get_by_role('button', name='Back', exact=True).click()
        expect(reader.locator('article h1')).to_have_text('Guide')
        reader.get_by_role('button', name='▾ Details').click()
        expect(reader.get_by_role('button', name='▸ Details')).to_be_visible()
        reader.locator('header label', has_text='Split').click()
        with page.expect_response('**/library/preview/*', timeout=5000) as preview:
            reader.locator('textarea').fill('# Edited')
        self.assertEqual(preview.value.status, 200, preview.value.text()[:300])
        expect(reader.locator('article h1')).to_have_text('Edited')
        search = reader.get_by_role('searchbox')
        guide = reader.locator('aside').get_by_text('Guide', exact=True)
        search.fill('other')
        expect(guide).to_have_count(0)
        search.fill('gui')
        expect(guide).to_be_visible()
        expect(reader.locator('textarea')).to_have_value('# Edited')
        reader.locator('header label', has_text='Read').click()
        expect(reader.locator('.vs-library-index')).to_contain_text('Edited')
        reader.get_by_role('button', name='▸ Details').click()
        page.get_by_role('button', name='Keep editing').click()
        reader.locator('header label', has_text='Edit').click()
        expect(reader.locator('textarea')).to_have_value('# Edited')
        expect(reader.locator('article')).to_be_hidden()
        reader.get_by_role('button', name='Save', exact=True).click()
        expect(reader.locator('textarea')).to_be_hidden()
        page.reload()
        expect(reader.locator('article h1')).to_have_text('Edited')

        reader.get_by_role('button', name='▸ Details').click()
        reader.locator('aside').get_by_text('Appendix', exact=True).click()
        expect(reader.locator('article h1')).to_have_text('Appendix')
        reader.locator('aside').get_by_text('Guide', exact=True).click()
        expect(reader.locator('article h1')).to_have_text('Edited')
        reader.get_by_role('button', name='History', exact=True).click()
        expect(page.get_by_role('button', name='Restore', exact=True)).to_be_visible()
