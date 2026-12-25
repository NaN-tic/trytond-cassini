import json
from unittest.mock import patch

from playwright.sync_api import Page, expect
from trytond.pool import Pool
from trytond.pyson import Eval, PYSONEncoder
from trytond.transaction import Transaction

from trytond.modules.cassini.tests.tools import WebTestCase
from trytond.modules.voyager.tests.tools import browser


class TestDynamicWidgets(WebTestCase):
    modules = ['cassini', 'babi']
    timeout = 20000

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with Transaction().start(cls.database, 1) as transaction:
            pool = Pool()
            ActionWindow = pool.get('ir.action.act_window')
            ActionWindowView = pool.get('ir.action.act_window.view')
            BabiTable = pool.get('babi.table')
            BabiWidget = pool.get('babi.widget')
            Dashboard = pool.get('babi.dashboard')
            DashboardItem = pool.get('babi.dashboard.item')
            Menu = pool.get('ir.ui.menu')
            View = pool.get('ir.ui.view')
            Widget = pool.get('cassini.test.widget')

            chart = json.dumps({
                    'data': [{
                            'type': 'bar',
                            'name': 'Cassini chart',
                            'x': ['A', 'B'],
                            'y': [2, 4],
                            }],
                    'layout': {'title': 'Cassini chart'},
                    'config': {'displaylogo': False},
                    })
            record, = Widget.create([{
                        'char_value': 'Dynamic widgets',
                        'richtext_value': '{"cassini": true}',
                        'text_value': chart,
                        }])
            view, = View.create([{
                        'model': 'cassini.test.widget',
                        'type': 'form',
                        'data': (
                            '<form col="1">'
                            '<label name="richtext_value"/>'
                            '<field name="richtext_value" widget="code" '
                            'language="json" height="260"/>'
                            '<label name="text_value"/>'
                            '<field name="text_value" widget="chart" '
                            'height="260"/>'
                            '<button name="open_dashboard" '
                            'string="Open Dashboard"/>'
                            '</form>'),
                        }])
            window, = ActionWindow.create([{
                        'name': 'Cassini Dynamic Widgets',
                        'res_model': 'cassini.test.widget',
                        'domain': '[["id", "=", %d]]' % record.id,
                        'context': '{}',
                        'search_value': '[]',
                        }])
            ActionWindowView.create([{
                        'sequence': 1,
                        'view': view.id,
                        'act_window': window.id,
                        }])

            # Compare the same grouped records on a board and in its window.
            samples = Widget.create([{'char_value': 'Graph sample', 'integer_value': value}
                    for value in (3, 5)])
            graph, = View.create([{
                        'model': 'cassini.test.widget', 'type': 'graph',
                        'data': ('<graph type="hbar">'
                            '<x><field name="char_value"/></x>'
                            '<y><field name="integer_value"/><field name="#"/></y>'
                            '</graph>'),
                        }])
            tree, = View.create([{
                        'model': 'cassini.test.widget', 'type': 'tree',
                        'data': '<tree><field name="integer_value"/></tree>',
                        }])
            entries, = ActionWindow.create([{
                        'name': 'Samples', 'res_model': 'cassini.test.widget',
                        'domain': '[["char_value", "=", "Graph sample"]]',
                        }])
            ids = Eval('_actions', {}).get(str(entries.id), {}).get(
                'active_ids', [s.id for s in samples])
            analysis, = ActionWindow.create([{
                        'name': 'Grouped widgets',
                        'res_model': 'cassini.test.widget',
                        'domain': PYSONEncoder().encode([('id', 'in', ids)]),
                        }])
            pool.get('ir.action.keyword').create([{
                        'keyword': 'graph_open', 'model': 'cassini.test.widget,-1',
                        'action': window.id,
                        }])
            board, = View.create([{
                        'type': 'board',
                        'data': ('<board><notebook><page id="data" string="Analysis">'
                            '<action name="%d"/><action name="%d"/></page>'
                            '<page id="links" string="Links"><link name="%d" empty="hide"/>'
                            '</page></notebook></board>'
                            % (entries.id, analysis.id, entries.id)),
                        }])
            overview, = ActionWindow.create([{'name': 'Widget overview'}])
            ActionWindowView.create([{
                        'sequence': 1, 'view': target.id, 'act_window': action.id,
                        } for target, action in [
                            (tree, entries), (graph, analysis), (board, overview)]])
            Menu.create([{'name': 'Widget overview', 'action': str(overview)}])

            table, = BabiTable.create([{
                        'name': 'Cassini Dashboard Source',
                        'type': 'table',
                        'internal_name': 'cassini_dashboard_source',
                        'query': 'SELECT 1 AS value',
                        'timeout': 30,
                        'preview_limit': 10,
                        }])
            with patch.object(
                    BabiWidget, 'check_parameters', lambda self: None):
                widget, = BabiWidget.create([{
                            'name': 'Cassini Dashboard Chart',
                            'type': 'value',
                            'table': table.id,
                            'timeout': 30,
                            'limit': 1000,
                            'show_title': True,
                            'show_legend': False,
                            'static': False,
                            'show_toolbox': 'on-hover',
                            'image_format': 'svg',
                            }])
            dashboard, = Dashboard.create([{
                        'name': 'Cassini Dashboard',
                        }])
            DashboardItem.create([{
                        'dashboard': dashboard.id,
                        'widget': widget.id,
                        'colspan': 2,
                        'height': 260,
                        }])
            Menu.create([{
                        'name': 'Cassini Dynamic Widgets',
                        'action': str(window),
                        }])
            cls.widget_id = widget.id
            cls.BabiWidget = BabiWidget
            cls.Dashboard = Dashboard
            transaction.commit()

    @browser()
    def test(self, page: Page):
        page.add_init_script('''
            window.CassiniMonaco = {
                KeyMod: {CtrlCmd: 1},
                KeyCode: {KeyS: 2},
                editor: {
                    create(host, options) {
                        let value = options.value || "";
                        const changes = [];
                        host.textContent = value;
                        return {
                            getModel() {
                                return {
                                    onDidChangeContent(callback) {
                                        changes.push(callback);
                                    },
                                };
                            },
                            onDidBlurEditorText() {},
                            addCommand() {},
                            getValue() { return value; },
                            setValue(next) {
                                value = next;
                                host.textContent = value;
                                changes.forEach(callback => callback());
                            },
                            dispose() { host.dataset.disposed = "true"; },
                        };
                    },
                },
            };
            window.Plotly = {
                version: "4.3.1",
                newPlot(node, data) {
                    node.dataset.plotlyRendered = "true";
                    node.dataset.plotlyType = data[0].type;
                    node.on = (event, handler) => {
                        if (event === 'plotly_click') {
                            node.onclick = () => handler({points: [{pointNumber: 0}]});
                        }
                    };
                    node.dataset.series = JSON.stringify(data.map(trace => trace.x));
                    return Promise.resolve();
                },
                purge() {},
            };
        ''')
        self.login(page)
        page.locator('[data-panel-option="menu"]').click()
        page.get_by_role('button', name='Widget overview', exact=True).click()
        plot = page.locator('[data-cassini-chart]')
        expect(plot).to_have_attribute('data-series', '[[8],[2]]')
        page.get_by_role('tab', name='Links', exact=True).click()
        expect(plot).to_be_hidden()
        expect(page.locator('.vs-link-count')).to_have_text('2')
        page.get_by_role('tab', name='Analysis', exact=True).click()
        page.locator('.vs-board-table').get_by_role('button', name='3', exact=True).click()
        expect(plot).to_have_attribute('data-series', '[[3],[1]]')
        plot.click()
        expect(page.locator('[data-code-widget]')).to_be_visible()
        page.get_by_role('button', name='Close Cassini Dynamic Widgets', exact=True).click()
        page.get_by_role('button', name='Grouped widgets', exact=True).click()
        expect(page.locator('[data-view="graph"] [data-cassini-chart]')).to_have_attribute(
            'data-series', '[[8],[2]]')
        plot.click()
        expect(page.locator('[data-code-widget]')).to_be_visible()
        for title in ('Grouped widgets', 'Widget overview'):
            page.get_by_role('button', name='Close ' + title, exact=True).click()

        code = page.locator('[data-code-widget]')
        expect(code).to_be_visible()
        expect(code.locator('[data-code-editor]')).to_contain_text(
            '{"cassini": true}')
        expect(code.locator('[data-code-source]')).to_have_class(
            'vs-input vs-code-source vs-code-source-ready')
        chart = page.locator(
            '[data-field="text_value"] [data-cassini-chart]')
        expect(chart).to_have_attribute('data-plotly-rendered', 'true')
        expect(chart).to_have_attribute('data-plotly-type', 'bar')

        with page.expect_response(
                lambda response: '/field/richtext_value' in response.url):
            code.evaluate('''element => {
                element._cassiniEditor.setValue('{"updated": true}');
            }''')
        page.reload(wait_until='domcontentloaded')
        expect(page.locator(
            '[data-code-source]')).to_have_value('{"updated": true}')

        dashboard_chart = json.dumps({
                'data': [{
                        'type': 'bar',
                        'name': 'Dashboard',
                        'x': ['A'],
                        'y': [5],
                        }],
                'layout': {},
                'config': {},
                })
        with patch.object(
                self.BabiWidget, 'on_change_with_chart',
                lambda self, name=None: dashboard_chart), patch.object(
                    self.Dashboard, 'get_view',
                    lambda dashboard, name: json.dumps([{
                            'widget': None, 'colspan': 2,
                            'children': [{'widget': self.widget_id}],
                            }])):
            page.get_by_role(
                'button', name='Open Dashboard', exact=True).click()
            dashboard = page.locator('.vs-dashboard-screen')
            expect(dashboard).to_be_visible()
            expect(dashboard.get_by_role(
                'heading', name='Cassini Dashboard')).to_be_visible()
            expect(dashboard.locator('.vs-dashboard-item')).to_have_count(2)
            dashboard_plot = dashboard.locator('[data-cassini-chart]')
            expect(dashboard_plot).to_have_count(1)
            expect(dashboard_plot).to_have_attribute(
                'data-plotly-rendered', 'true')
            self.assertIn('/cassini/share/dashboard-', page.url)
            dashboard_url = page.url
            recipient = page.context.browser.new_context()
            try:
                other = recipient.new_page()
                other.goto(dashboard_url, wait_until='domcontentloaded')
                other.locator('#username').fill(self.user)
                other.get_by_role('button', name='Sign in').click()
                other.locator('#password').fill(self.password)
                other.get_by_role('button', name='Sign in').click()
                expect(other.locator('.vs-dashboard-screen')).to_be_visible()
                expect(other.locator('[data-cassini-chart]')).to_have_count(1)
            finally:
                recipient.close()
            page.get_by_role(
                'tab', name='Cassini Dynamic Widgets', exact=True).click()
            page.get_by_role(
                'button', name='Open Dashboard', exact=True).click()
            expect(page.get_by_role(
                'tab', name='Cassini Dashboard', exact=True)).to_have_count(1)
            expect(dashboard).to_be_visible()

            # A shared link opens its own workspace when tabs are open.
            page.locator('.vs-tab-active .vs-tab-close').click()
            expect(dashboard).to_have_count(0)
            page.goto(dashboard_url, wait_until='domcontentloaded')
            expect(dashboard_plot).to_have_count(1)
            dashboard.get_by_role('button', name='Reload/Undo').click()
            expect(dashboard.locator(
                '[data-cassini-chart]')).to_have_attribute(
                    'data-plotly-rendered', 'true')
            expect(page.locator('#workspace-tabs .vs-tab')).to_have_count(1)
