from pathlib import Path
import re
import shutil
import subprocess
import unittest

from jinja2 import Environment, FileSystemLoader

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


TEMPLATES = Path(__file__).resolve().parents[1] / 'course_grabber/templates'


def navigation_template():
    return Environment(loader=FileSystemLoader(TEMPLATES)).get_template('course_navigation.html').render()


class CourseChangeTrackerTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), '需要 Node')
    def test_silent_baseline_changes_and_account_term_isolation(self):
        script = re.search(r'<script>([\s\S]*?)</script>', navigation_template()).group(1)
        model = script.split('window.courseNavigation =', 1)[0]
        checks = r"""
const assert = require('node:assert/strict');
const tracker = createCourseChangeTracker(t => t.waiting_phase ? '等待开放' : t.status);
const task = {task_id:'A',course_id:'C',kklxdm:'10',course_name:'合成课程',status:'running',attempts:1};
const snapshot = (tasks,owner='synthetic-a',xqm='3') => ({owner,term:{xnm:'2026',xqm},tasks});
assert.equal(tracker.observe(snapshot([task])).recent.length,0);
const unchanged = tracker.observe(snapshot([{...task,attempts:99,last_msg:'检查完成',last_checked_at:900}]));
assert.equal(unchanged.changed,false);
const waiting = tracker.observe(snapshot([{...task,waiting_phase:'2'}]));
assert.equal(waiting.count,1);
assert.equal(waiting.recent[0].text,'等待开放');
assert.equal(tracker.observe(snapshot([{...task,waiting_phase:'2'}])).changed,false);
const success = tracker.observe(snapshot([{...task,status:'success'}]));
assert.equal(success.recent.length,1);
assert.equal(success.recent[0].text,'success');
assert.equal(tracker.observe(snapshot([])).recent[0].removed,true);
const account = tracker.observe(snapshot([{...task,status:'failed'}],'synthetic-b'));
assert.equal(account.reset,true);
assert.equal(account.recent.length,0);
assert.equal(tracker.observe(snapshot([task],'synthetic-b','12')).recent.length,0);
tracker.reset();
assert.equal(tracker.observe(snapshot([task])).recent.length,0);
for(let i=0;i<9;i++)tracker.observe(snapshot([task,...Array.from({length:i+1},(_,j)=>({...task,task_id:'B'+j,course_id:'B'+j}))]));
const bounded=tracker.observe(snapshot([task]));
assert.equal(bounded.recent.length,6);
assert.equal(bounded.recent.every(t=>t.removed),true);
"""
        subprocess.run(['node', '-e', model + checks], check=True, capture_output=True, text=True, encoding='utf-8')

    def test_complete_template_renders(self):
        html = Environment(loader=FileSystemLoader(TEMPLATES)).get_template('index.html').render()
        self.assertIn('最近任务变化', html)


@unittest.skipUnless(sync_playwright, '需要 Playwright')
class CourseNavigationBrowserTests(unittest.TestCase):
    def setUp(self):
        self.pw = sync_playwright().start()
        self.addCleanup(self.pw.stop)
        if Path(self.pw.chromium.executable_path).exists():
            self.browser = self.pw.chromium.launch()
        elif shutil.which('msedge') or Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe').exists():
            self.browser = self.pw.chromium.launch(channel='msedge')
        else:
            self.skipTest('需要 Chromium 或 Edge')
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page(viewport={'width': 1366, 'height': 800}, reduced_motion='reduce')
        self.page.set_default_timeout(3000)
        self.requests = []
        self.page.on('request', lambda request: self.requests.append(request.url))
        self.page.route('**/*', lambda route: route.abort())
        setup = r"""
let lastSearchData=null,searchPage=1,searchPageSize=10;
function taskState(t){return t.waiting_phase?'等待开放':t.status}
const workspace=document.getElementById('page-xk');
function setView(view){
  courseNavigation.beforeView(view);
  workspace.dataset.view=view;
  courseNavigation.afterView(view);
}
const fixtureTask=(id,status='running')=>({task_id:id,course_id:id,kklxdm:'10',course_name:'合成课程'+id,status});
function markup(tasks,n=1){
  return tasks.map(t=>`<article class="task-item" tabindex="-1" data-task-id="${t.task_id}" data-course-id="${t.course_id}" data-course-block="10"><b>${t.course_name}</b><button data-remove="${t.course_id}">移除</button><details data-tid="${t.task_id}"><summary>合成日志</summary><pre style="height:35px;overflow:auto">${Array(20).fill('合成记录'+n).join('\n')}</pre></details><small>检查 ${n} 次</small></article>`).join('');
}
function show(tasks,owner='synthetic-a',xqm='3',n=1){
  courseNavigation.patchTaskList(document.getElementById('taskList'),markup(tasks,n));
  courseNavigation.observe({owner,term:{xnm:'2026',xqm},tasks});
}
"""
        skeleton = """<style>
body{margin:0;--brand:#3657c6;--brand-soft:#e9efff;--border:#ddd;--text:#222;--text-2:#555;--raised:#f8f8f8}
#page-xk{min-height:2400px;padding-top:140px}
#taskList{max-height:280px;overflow:auto} .task-item{padding:16px;border:1px solid #ddd}
#searchRes .course-row{height:160px}
[data-view=arrange] #taskPanel,[data-view=monitor] #searchRes{display:none}
</style><div id="page-xk" data-view="overview"><div id="taskPanel"><div id="taskList"></div></div>
<div id="searchRes"><div class="course-row" data-course-id="A" data-course-block="10"><button>A</button></div><div class="course-row" data-course-id="B" data-course-block="10"><button>B</button></div></div></div>"""
        self.page.set_content(skeleton + '<script>' + setup + '</script>' + navigation_template())

    def test_polling_preserves_nodes_logs_focus_and_recent_changes(self):
        self.page.evaluate("show([fixtureTask('A'),fixtureTask('B')])")
        self.assertTrue(self.page.locator('#courseChanges').is_hidden())
        self.page.evaluate("""() => {
          window.row=document.querySelector('[data-task-id="A"]');
          window.remove=row.querySelector('button');
          window.details=row.querySelector('details'); details.open=true;
          window.log=details.querySelector('pre'); log.scrollTop=30;
          remove.focus();
          show([fixtureTask('A'),fixtureTask('B')],'synthetic-a','3',2);
        }""")
        preserved = self.page.evaluate("[row===document.querySelector('[data-task-id=A]'),remove===document.activeElement,details.open,log.scrollTop]")
        self.assertEqual(preserved, [True, True, True, 30])
        self.page.evaluate("show([fixtureTask('A','success'),fixtureTask('B')])")
        self.assertEqual(self.page.locator('#courseChanges li').count(), 1)
        self.assertTrue(self.page.locator('#courseChanges ol').is_hidden())
        self.page.locator('#courseChanges summary').click()
        self.page.evaluate("""() => {
          window.change=document.querySelector('#courseChanges li'); window.mutations=[];
          new MutationObserver(records=>mutations.push(...records)).observe(change,{subtree:true,childList:true,attributes:true,characterData:true});
          show([fixtureTask('A','success'),fixtureTask('B')],'synthetic-a','3',5);
        }""")
        self.assertEqual(self.page.evaluate('mutations.length'), 0)
        self.page.locator('#courseChanges button').click()
        self.assertEqual(self.page.evaluate('document.activeElement.dataset.taskId'), 'A')
        self.assertEqual(self.page.evaluate("document.querySelector('[data-task-id=A]').getAnimations().length"), 0)
        self.page.evaluate("show([fixtureTask('A','failed')],'synthetic-b')")
        self.assertTrue(self.page.locator('#courseChanges').is_hidden())
        self.page.evaluate("show([fixtureTask('A','success')],'synthetic-b','12')")
        self.assertTrue(self.page.locator('#courseChanges').is_hidden())
        self.assertEqual(self.requests, [])

    def test_view_change_tracks_course_identity_and_respects_reduced_motion(self):
        self.page.evaluate("""() => {
          show([fixtureTask('A'),fixtureTask('B')]);
          document.querySelector('[data-task-id=B] button').focus();
          setView('arrange');
        }""")
        self.page.wait_for_function("Math.abs(document.querySelector('#searchRes [data-course-id=B]').getBoundingClientRect().top-88)<2")
        self.page.evaluate("setView('monitor')")
        self.page.wait_for_function("Math.abs(document.querySelector('[data-task-id=B]').getBoundingClientRect().top-88)<2")
        self.assertEqual(self.page.evaluate('document.getAnimations().length'), 0)
        self.assertEqual(self.requests, [])

    def test_narrow_screen_location_motion_cancels_on_reset(self):
        self.page.set_viewport_size({'width': 390, 'height': 844})
        self.page.emulate_media(reduced_motion='no-preference')
        self.page.evaluate("show([fixtureTask('A')])")
        self.page.evaluate("show([fixtureTask('A','success')])")
        self.page.locator('#courseChangesOpen').click()
        self.page.locator('#courseChanges button').click()
        self.assertEqual(self.page.evaluate('document.activeElement.dataset.taskId'), 'A')
        self.assertGreater(self.page.evaluate('document.getAnimations().length'), 0)
        self.page.evaluate('courseNavigation.reset()')
        self.assertEqual(self.page.evaluate('document.getAnimations().length'), 0)
        self.assertTrue(self.page.locator('#courseChanges').is_hidden())
        self.assertEqual(self.requests, [])

    def test_course_anchor_uses_cached_page_without_fetching(self):
        self.page.evaluate("""() => {
          show([fixtureTask('B')]);
          document.querySelector('[data-task-id=B] button').focus();
          document.getElementById('searchRes').replaceChildren();
          lastSearchData={courses:[...Array.from({length:10},(_,i)=>({course_id:'C'+i,kklxdm:'10'})),{course_id:'B',kklxdm:'10'}]};
          window.filteredCourses=()=>lastSearchData.courses;
          window.renderResults=()=>{
            document.getElementById('searchRes').innerHTML='<div class="course-row" data-course-id="B" data-course-block="10"><button>B</button></div>';
          };
          setView('arrange');
        }""")
        self.page.wait_for_function('searchPage===2')
        self.page.wait_for_function("Math.abs(document.querySelector('#searchRes [data-course-id=B]').getBoundingClientRect().top-88)<2")
        self.assertEqual(self.requests, [])
