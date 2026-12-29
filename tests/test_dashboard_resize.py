import shutil
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, '需要 Playwright')
class DashboardResizeTests(unittest.TestCase):
    def test_independent_splitters_and_reset(self):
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
            left = page.get_by_role('button', name='调整选课任务高度')
            right = page.get_by_role('button', name='调整课表高度')

            def drag(handle, dy):
                handle.scroll_into_view_if_needed()
                box = handle.bounding_box()
                y = round(box['y'] + box['height'] / 2)
                page.mouse.move(box['x'] + 8, y)
                page.mouse.down()
                page.mouse.move(box['x'] + 8, y + dy, steps=5)
                page.mouse.up()

            def heights():
                page.get_by_text('从课程库选班').wait_for()
                return [page.locator(selector).evaluate('el=>el.offsetHeight')
                        for selector in ('#taskPanel', '#xkSchedulePanel')]

            task, week = heights()
            drag(left, 54)
            self.assertEqual(heights(), [task + 54, week])
            drag(right, -90)
            self.assertEqual(heights(), [task + 54, week - 90])
            page.reload()
            self.assertEqual(heights(), [task + 54, week - 90])
            left.dblclick()
            self.assertEqual(heights(), [task, week - 90])
            right.press('ArrowDown')
            self.assertEqual(heights(), [task, week - 74])
            right.dblclick()
            self.assertEqual(heights(), [task, week])
            browser.close()
