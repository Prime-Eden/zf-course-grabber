import shutil
import unittest
from contextlib import contextmanager
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, '需要 Playwright')
class DashboardResizeTests(unittest.TestCase):
    @contextmanager
    def dashboard(self):
        templates = Path(__file__).resolve().parents[1] / 'course_grabber/templates'
        html = Environment(loader=FileSystemLoader(templates), autoescape=True).get_template('index.html').render()
        with sync_playwright() as pw:
            if Path(pw.chromium.executable_path).exists():
                browser = pw.chromium.launch()
            elif shutil.which('msedge') or Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe').exists():
                browser = pw.chromium.launch(channel='msedge')
            else:
                self.skipTest('需要 Chromium 或 Edge')
            page = browser.new_page(viewport={'width': 1440, 'height': 940}, reduced_motion='reduce')
            page.set_default_timeout(3000)
            page.add_init_script("localStorage.setItem('dashboard-tour-v1','1')")

            def respond(route):
                if route.request.resource_type == 'document':
                    return route.fulfill(body=html, content_type='text/html; charset=utf-8')
                route.fulfill(json=dict(ok=True, logged_in=True, tasks=[], categories=[], courses=[],
                                        term=dict(xnm='2026', xqm='12', generation=2)))

            page.route('**/*', respond)
            page.goto('http://offline.test/')
            page.get_by_text('从课程库选班').wait_for()
            try:
                yield page
            finally:
                browser.close()

    def drag(self, page, handle, dx=0, dy=0):
        handle.scroll_into_view_if_needed()
        box = handle.bounding_box()
        x = round(box['x'] + box['width'] / 2)
        y = round(box['y'] + box['height'] / 2)
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx, y + dy, steps=5)
        page.mouse.up()

    def widths(self, page):
        return page.locator('.dual').evaluate(
            'el=>getComputedStyle(el).gridTemplateColumns.split(" ").map(parseFloat)')

    def test_reopening_class_details_shares_one_pending_read(self):
        with self.dashboard() as page:
            calls = []
            def detail(route):
                calls.append(route.request.url)
                route.fulfill(json=dict(ok=True, generation=3, browse_id='same', classes=[
                    dict(jxb_id='J', teacher='合成教师', extra=dict(jxb_mc='一班'))]))
            page.route('**/api/course/*', detail)
            page.evaluate("""() => {
              renderResults({generation:2, browse_id:'same',term:{xnm:'2026',xqm:'12'},
                courses:[{course_id:'C',kklxdm:'10',name:'数学'},{course_id:'D',kklxdm:'10',name:'物理'}]});
              const button=document.querySelector('[data-view-index]');
              button.click();button.click();button.click();
            }""")
            page.get_by_text('合成教师').wait_for()
            self.assertEqual(len(calls), 1)
            self.assertIn('browse_id=same', calls[0])
            page.locator('[data-view-index="1"]').click()
            page.locator('#cls-1').get_by_text('合成教师').wait_for()
            self.assertTrue(page.locator('#cls-0').is_visible())
            self.assertEqual(len(calls), 2)

    def test_class_trail_is_read_only_across_pages_and_ignores_late_results(self):
        with self.dashboard() as page:
            page.evaluate("""() => {
              searchPageSize=1;
              acceptSelectionTerm({xnm:'2026',xqm:'12',generation:2,browse_id:'same'});
              renderResults({generation:2,browse_id:'same',term:{xnm:'2026',xqm:'12'},
                courses:[{course_id:'C',name:'甲课'},{course_id:'D',name:'乙课'}]});
              window.requests=[];
              window.fetch=url=>new Promise(resolve=>{
                requests.push(url);
                window.finishRead=data=>resolve({ok:true,json:async()=>data});
              });
            }""")
            detail = dict(ok=True, browse_id='same', checked_at=1700000000, source='live',
                          classes=[dict(jxb_id='J', teacher='合成甲', remaining=0),
                                   dict(jxb_id='K', teacher='合成乙', remaining=3)])
            button = page.locator('[data-view-index]')
            button.click()
            page.evaluate('goPage(2)')
            page.evaluate('data=>finishRead(data)', detail)
            self.assertNotIn('合成甲', page.locator('#searchRes').inner_text())
            page.evaluate('goPage(1)')
            button.click()
            panel = page.locator('#cls-0')
            self.assertEqual(panel.locator('.class-facts').count(), 2)
            self.assertEqual(panel.locator('[data-single]').count(), 0)
            panel.locator('[data-pin]').click()
            page.evaluate('goPage(2)')
            button.click()
            page.evaluate('data=>finishRead(data)', detail)
            panel.locator('[data-pin]').click()
            page.locator('#trailOpen').click()
            self.assertEqual(page.locator('#trailCards section').count(), 2)
            self.assertEqual(page.evaluate('requests.length'), 2)
            card = page.locator('#trailCards section').first
            card.locator('[data-recheck]').click()
            page.evaluate("finishRead({ok:false,error:'verification'})")
            for text in ('官网', '教务查询', '2023', '当时余 0'):
                self.assertIn(text, card.inner_text())
            card.locator('[data-recheck]').click()
            page.evaluate("acceptSelectionTerm({xnm:'2027',xqm:'3',generation:3,browse_id:'new'})")
            page.evaluate('data=>finishRead(data)', detail)
            self.assertTrue(page.locator('#trailOpen').is_hidden())
            self.assertEqual(page.locator('#trailCards section').count(), 0)
            self.assertEqual(page.evaluate('requests.length'), 4)

    def test_class_trail_bounds_history_and_clears_on_owner_change(self):
        with self.dashboard() as page:
            page.evaluate("""async () => {
              const term={xnm:'2026',xqm:'12',generation:2,browse_id:'same'};
              window.fetch=async()=>({ok:true,json:async()=>({ok:true,browse_id:'same',classes:[]})});
              displayedPlan={owner:'one'};
              renderResults({term,generation:2,browse_id:'same',
                courses:Array.from({length:14},(_,i)=>({name:'课程'+i,course_id:String(i)}))});
              for(let i=0;i<14;i++){
                goPage(i<10?1:2);
                document.querySelectorAll('[data-view-index]')[i%10].click();
                await new Promise(resolve=>setTimeout(resolve,0));
                if(!i)document.querySelector('[data-pin]').click();
              }
              window.fetch=async()=>({json:async()=>({ok:true,owner:'two',term,tasks:[],monitoring:false})});
            }""")
            page.locator('#trailOpen').click()
            self.assertEqual(page.locator('#trailList button').count(), 13)  # 12 门和比较入口
            self.assertEqual(page.locator('#trailCards h3').inner_text(), '课程0')
            page.evaluate('refreshTasks()')
            self.assertTrue(page.locator('#trailOpen').is_hidden())
            self.assertEqual(page.locator('#trailList button').count(), 0)

    def test_portal_login_uses_only_selected_endpoint(self):
        with self.dashboard() as page:
            page.route('**/api/health*', lambda route: route.fulfill(json=dict(logged_in=False)))
            page.route('**/api/login*', lambda route: route.fulfill(json=dict(ok=False, error='登录失败')))
            page.reload()
            page.locator('#pwd').fill('direct-example')
            page.locator('#loginMethod').select_option('cas')
            self.assertEqual(page.locator('#pwd').input_value(), '')
            page.locator('#uname').fill('demo')
            page.locator('#pwd').fill('portal-example')
            with page.expect_request('**/api/login/cas'):
                page.locator('#pwd').press('Enter')

    def test_suggested_round_needs_only_one_dialog(self):
        with self.dashboard() as page:
            task = dict(task_id='A', course_id='A', course_name='数学', status='idle',
                        kklxdm='10', choices=[], attempts=0, interval=1, log=[])
            page.route('**/api/tasks', lambda route: route.fulfill(json=dict(
                ok=True, monitoring=False, owner='demo', tasks=[task],
                term=dict(xnm='2026', xqm='12', suggested_phase='2', browse_id='current'))))
            page.route('**/api/monitor/review', lambda route: route.fulfill(json=dict(
                ok=True, confirmation=7, round_hint='第2轮')))
            page.evaluate('refreshTasks()')
            self.assertEqual(page.evaluate('selectedPhase()'), '2')
            page.locator('#startBtn').click()
            page.locator('#launchDialog').wait_for()
            self.assertIn('第2轮', page.locator('#launchNotice').inner_text())
            with page.expect_request('**/api/monitor/start') as request:
                page.locator('#launchAccept').click()
            plan = request.value.post_data_json
            self.assertEqual((plan['phase'], plan['confirmation']), ('2', 7))
            self.assertEqual(plan['mode'], 'interactive')
            page.locator('#launchDialog').wait_for(state='hidden')
            page.locator('#targetPhase input[value="3"]').check()
            page.evaluate('refreshTasks()')
            self.assertEqual(page.evaluate('selectedPhase()'), '3')

    def test_long_watch_cancel_and_confirm(self):
        with self.dashboard() as page:
            posts = []
            task = dict(task_id='A', course_id='A', course_name='数学', status='idle',
                        kklxdm='10', choices=[], attempts=0, interval=1, log=[])
            page.route('**/api/tasks', lambda route: route.fulfill(json=dict(
                ok=True, monitoring=False, owner='demo', tasks=[task],
                watch=dict(active=False, focus_after_seconds=300),
                term=dict(xnm='2026', xqm='12', suggested_phase='2'))))
            page.on('request', lambda req: posts.append(req.url.split('/api/')[-1])
                    if req.method == 'POST' else None)
            page.evaluate('refreshTasks()')
            page.locator('#startBtn').click()
            page.locator('#watchChoice [value=long]').check()
            self.assertIn('5 分钟', page.locator('#watchDelay').inner_text())
            page.locator('#launchDialog [value=cancel]').click()
            self.assertEqual(posts, ['monitor/review'])
            page.locator('#startBtn').click()
            page.locator('#launchDialog').wait_for()
            self.assertTrue(page.locator('#watchChoice [value=interactive]').is_checked())
            page.locator('#watchChoice [value=long]').check()
            with page.expect_request('**/api/monitor/start') as request:
                page.locator('#launchAccept').click()
            self.assertEqual(request.value.post_data_json['mode'], 'long')
            self.assertEqual(posts, ['monitor/review', 'monitor/review', 'grab/accept-risk', 'monitor/start'])

    def test_watch_focus_uses_only_existing_snapshots(self):
        with self.dashboard() as page:
            calls = []
            page.on('request', lambda req: calls.append(req.url))
            focus = page.locator('#focusDialog')
            def observe(run='one', mode='long', active=True, due=True):
                page.evaluate('d=>{monitoring=d.watch.active;observeWatch(d)}', dict(
                    owner='demo', watch=dict(run_id=run, mode=mode, active=active,
                                            elapsed_seconds=310, focus_due=due)))
            observe(mode='interactive')
            observe(due=False)
            observe(active=False)
            self.assertTrue(focus.is_hidden())
            self.assertIn('上次', page.locator('#watchSummary').inner_text())
            page.locator('#searchKw').focus()
            observe()
            self.assertTrue(focus.is_hidden())
            page.evaluate('document.activeElement.blur()')
            observe()
            self.assertTrue(focus.is_visible())
            self.assertTrue(focus.locator('.fc-flow').is_hidden())
            page.locator('#focusClose').click()
            page.wait_for_function("sessionStorage.getItem('focus-dismissed')==='demo:one'")
            observe()
            self.assertTrue(focus.is_hidden())
            self.assertEqual(calls, [])
            page.reload()
            page.get_by_text('从课程库选班').wait_for()
            observe()
            self.assertTrue(focus.is_hidden())
            observe(run='two')
            self.assertTrue(focus.is_visible())

    def test_append_confirms_only_new_task(self):
        with self.dashboard() as page:
            tasks = [dict(task_id=key, course_id=key, course_name=name, status=status,
                          kklxdm='10', choices=[], attempts=0, interval=1, log=[])
                     for key, name, status in [('A', '数学', 'running'), ('B', '物理', 'idle')]]
            tasks[0]['monitor_phase'] = '2'
            page.route('**/api/tasks', lambda route: route.fulfill(json=dict(
                ok=True, monitoring=True, owner='demo', tasks=tasks, term=dict(xnm='2026', xqm='12'))))
            page.evaluate('refreshTasks()')
            page.locator('[data-append]').click()
            courses = page.locator('#launchCourses').inner_text()
            self.assertIn('物理', courses)
            self.assertNotIn('数学', courses)
            with page.expect_request('**/api/monitor/start') as request:
                page.locator('#launchAccept').click()
            plan = request.value.post_data_json
            self.assertEqual((plan['append_id'], plan['phase']), ('B', '2'))
            self.assertEqual(plan['task_ids'], ['A', 'B'])
            self.assertNotIn('mode', plan)

    def test_fold_and_week_scale_survive_reload(self):
        with self.dashboard() as page:
            grid = page.locator('#xkMiniTable .week-grid')
            before = grid.bounding_box()['height']
            page.locator('[data-scale]').select_option('50')
            self.assertLess(grid.bounding_box()['height'], before)
            for panel in ('catalogPanel', 'taskPanel'):
                page.locator(f'#{panel} .fold-tools').click()
            page.reload()
            page.locator('[data-scale]').wait_for()
            self.assertEqual(page.locator('[data-scale]').input_value(), '50')
            self.assertTrue(page.locator('#catalogFilters').is_hidden())
            self.assertTrue(page.locator('#taskTools').is_hidden())
            page.locator('#catalogPanel .fold-tools').click()
            self.assertTrue(page.locator('#searchKw').is_visible())

    def test_failed_week_sync_keeps_last_grid_read_only(self):
        with self.dashboard() as page:
            page.route('**/api/selected', lambda r: r.fulfill(json=dict(ok=True, courses=[
                dict(course_id='C', do_id='D', name='数学', time='星期一第1-2节{1-16周}')])))
            page.evaluate('syncXkSchedule()')
            page.route('**/api/selected', lambda r: r.fulfill(json=dict(ok=False, error='模拟失败')))
            page.evaluate('syncXkSchedule()')
            self.assertIn('模拟失败', page.locator('#weekNotice').inner_text())
            page.locator('#xkMiniTable .event').click()
            self.assertIn('数学', page.locator('#xkCourseDetail').inner_text())
            self.assertNotIn('退选', page.locator('#xkCourseDetail').inner_text())

    def test_independent_splitters_and_reset(self):
        with self.dashboard() as page:
            left = page.get_by_role('button', name='调整选课任务高度')
            right = page.get_by_role('button', name='调整课表高度')

            def heights():
                page.get_by_text('从课程库选班').wait_for()
                return [page.locator(selector).evaluate('el=>el.offsetHeight')
                        for selector in ('#taskPanel', '#xkSchedulePanel')]

            task, week = heights()
            self.drag(page, left, dy=54)
            self.assertEqual(heights(), [task + 54, week])
            self.drag(page, right, dy=-90)
            self.assertEqual(heights(), [task + 54, week - 90])
            page.reload()
            self.assertEqual(heights(), [task + 54, week - 90])
            left.dblclick()
            self.assertEqual(heights(), [task, week - 90])
            right.press('ArrowDown')
            self.assertEqual(heights(), [task, week - 74])
            right.dblclick()
            self.assertEqual(heights(), [task, week])

    def test_width_drag_memory_views_and_keyboard(self):
        with self.dashboard() as page:
            grip = page.get_by_role('separator', name='调整左右区域宽度')
            initial = self.widths(page)
            self.drag(page, grip, dx=80)
            adjusted = self.widths(page)
            self.assertAlmostEqual(adjusted[0], initial[0] + 80, delta=1)
            self.assertAlmostEqual(adjusted[2], initial[2] - 80, delta=1)
            page.reload()
            page.get_by_text('从课程库选班').wait_for()
            self.assertAlmostEqual(self.widths(page)[0], adjusted[0], delta=1)
            for view in ('arrange', 'monitor', 'overview'):
                page.locator('.views [data-view="'+view+'"]').click()
                self.assertTrue(grip.is_visible())
                self.assertAlmostEqual(self.widths(page)[0], adjusted[0], delta=1)
            page.get_by_role('button', name='Focus', exact=True).click()
            self.assertTrue(page.locator('#focusDialog').is_visible())
            page.locator('#focusClose').click()
            self.assertAlmostEqual(self.widths(page)[0], adjusted[0], delta=1)
            page.locator('#xkPanelToggle').click()
            self.assertAlmostEqual(self.widths(page)[0], adjusted[0], delta=1)
            page.locator('#xkPanelToggle').click()
            grip.press('ArrowLeft')
            self.assertAlmostEqual(self.widths(page)[0], adjusted[0] - 16, delta=1)
            self.assertIsNotNone(grip.get_attribute('aria-valuetext'))
            grip.press('Home')
            self.assertAlmostEqual(self.widths(page)[0], 300, delta=1)
            grip.press('End')
            self.assertAlmostEqual(self.widths(page)[2], 300, delta=1)
            grip.press('Enter')
            self.assertAlmostEqual(self.widths(page)[0], initial[0], delta=1)
            self.assertIsNone(page.evaluate("localStorage.getItem('course-layout-width')"))
            grip.press('ArrowRight')
            grip.dblclick()
            self.assertAlmostEqual(self.widths(page)[0], initial[0], delta=1)

    def test_global_reset_and_mobile_restore(self):
        with self.dashboard() as page:
            grip = page.get_by_role('separator', name='调整左右区域宽度')
            initial = self.widths(page)
            self.drag(page, grip, dx=-60)
            for label in ('调整选课任务高度', '调整课表高度'):
                page.get_by_role('button', name=label).press('ArrowDown')
            page.set_viewport_size({'width': 390, 'height': 844})
            self.assertFalse(grip.is_visible())
            self.assertLessEqual(page.locator('.dual').evaluate('el=>el.getBoundingClientRect().right'), 390)
            page.reload()
            page.get_by_text('从课程库选班').wait_for()
            page.set_viewport_size({'width': 1000, 'height': 940})
            self.assertGreaterEqual(min(self.widths(page)[::2]), 299)
            self.assertLessEqual(page.locator('.dual').evaluate('el=>el.getBoundingClientRect().right'), 1000)
            page.set_viewport_size({'width': 1440, 'height': 940})
            self.assertAlmostEqual(self.widths(page)[0], initial[0] - 60, delta=1)
            page.get_by_role('button', name='显示设置', exact=True).click()
            page.get_by_role('button', name='重置工作台宽高').click()
            self.assertEqual(page.locator('#layoutResetStatus').inner_text(), '已恢复默认宽高')
            for key in ('course-layout-width', 'course-height-taskList', 'course-height-xkSchedBody'):
                self.assertIsNone(page.evaluate('(key)=>localStorage.getItem(key)', key))
            self.assertEqual(page.locator('.dash-column.resized').count(), 0)
            self.assertAlmostEqual(self.widths(page)[0], initial[0], delta=1)
            page.get_by_role('button', name='完成', exact=True).click()
            page.reload()
            page.get_by_text('从课程库选班').wait_for()
            self.assertAlmostEqual(self.widths(page)[0], initial[0], delta=1)
