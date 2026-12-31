import asyncio
import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread, get_ident
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from course_grabber import browser_selection, courses
from tests.test_selection_term import prime_monitor


class BrowserSelectionTests(unittest.TestCase):
    def setUp(self):
        self.jw = SimpleNamespace(username='demo', logged_in=True, student_info={}, _req=Mock())
        self.cm = courses.CourseManager(self.jw)
        prime_monitor(self.cm)
        self.cm.browser = Mock()
        self.cm.add_course('C', '课程', choices=['B', 'A'], kklxdm='10')
        self.monitor = courses.MonitorRun(self.jw.username, '2', None)
        self.cm._stop_events['C'] = self.monitor
        gate = patch.object(courses, 'xk_gate')
        gate.start()
        self.addCleanup(gate.stop)

    def poll(self):
        return self.cm._check_course('C', self.monitor)

    def test_ordered_selection_uses_current_page_and_block(self):
        writes = []
        self.cm._selection_context['block_fields']['10'] = dict(xklc='1', rwlx='7')

        def page(data, name, permit):
            self.assertTrue(permit(True))
            self.assertEqual(name, '课程')
            self.assertEqual((data['kklxdm'], data['rwlx']), ('10', '7'))
            if 'jxb_ids' in data:
                writes.append(data['jxb_ids'])
                return '{"flag":"1"}', '', 0
            return json.dumps([dict(jxb_id=i, jxbrl=2, yxzrs=1) for i in 'XAB']), '', 0

        self.cm.browser.request.side_effect = page
        self.assertTrue(self.poll()['grabbed'])
        self.assertEqual(writes, ['B'])
        self.jw._req.assert_not_called()

    def test_stop_before_click_releases_pending_write(self):
        def page(data, name, permit):
            self.assertTrue(permit(False))
            self.cm.stop_monitoring()
            self.assertFalse(permit(True))
            return None, 'cancelled', 0

        self.cm.browser.request.side_effect = page
        result = self.cm._submit_select('C', {'jxb_id': 'A'}, kklxdm='10', stop_event=self.monitor)
        self.cm.browser.request.assert_called_once()
        self.assertEqual(result['err'], 'cancelled')
        self.assertFalse(self.cm._writes)

    def test_missing_receipt_does_not_send_again(self):
        def page(data, name, permit):
            self.assertTrue(permit(True))
            return None, 'network', 0

        self.cm.browser.request.side_effect = page
        for _ in range(2):
            result = self.cm._submit_select('C', {'jxb_id': 'A'}, kklxdm='10')
            self.assertTrue(result['outcome_unknown'])
        self.cm.browser.request.assert_called_once()
        self.jw._req.assert_not_called()

    def test_denial_stops_without_fallback(self):
        self.cm.browser.request.return_value = ('"0"', '', 0)
        detail = self.cm.get_course_detail('C', kklxdm='10')
        self.assertEqual(detail['error'], 'verification')
        self.cm.browser.request.assert_called_once()
        self.jw._req.assert_not_called()

    def test_receipt_must_match_class_and_term(self):
        data = dict(kch_id='C', jxb_ids='B', xkxnm='2026', xkxqm='3')
        receipt = SimpleNamespace(url=browser_selection.BASE_URL + courses.XK_SELECT,
                                  request=SimpleNamespace(post_data='kch_id=C&jxb_ids=B&xkxqm=3'))
        self.assertTrue(browser_selection._matches(receipt, courses.XK_SELECT_CANDIDATES, data))
        for change in [dict(jxb_ids='A'), dict(xkxqm='12')]:
            self.assertFalse(browser_selection._matches(receipt, courses.XK_SELECT_CANDIDATES, {**data, **change}))

    def test_close_during_queue_does_not_launch_browser(self):
        driver = browser_selection.BrowserSelection(self.jw, 1)
        entered, release = Event(), Event()
        def block(*args):
            entered.set()
            release.wait(2)
        with patch.object(driver, '_act', side_effect=block):
            worker = Thread(target=driver.request, args=({}, '', None))
            worker.start()
            try:
                self.assertTrue(entered.wait(1))
                driver.close()
                self.assertEqual(driver.request({}, '', None)[1], 'cancelled')
            finally:
                release.set()
                worker.join(2)

    def test_slow_read_allows_other_page_click_and_close_drains_receipt(self):
        driver = browser_selection.BrowserSelection(self.jw, 2)
        self.addCleanup(driver.close)
        self.cm.browser = driver
        entered, clicked, release = Event(), Event(), Event()
        owners = set()
        blank = MagicMock(url='about:blank')
        blank.is_closed.return_value = False
        page = MagicMock(url=browser_selection.BASE_URL + courses.XK_INDEX)
        page.is_closed.return_value = False
        button = MagicMock(is_visible=AsyncMock(return_value=True))
        page.locator.return_value.element_handle = AsyncMock(return_value=button)
        button.get_attribute = AsyncMock(return_value="chooseCourseZzxk('B','B','C')")
        button.is_enabled = AsyncMock(return_value=True)
        button.click = AsyncMock(side_effect=lambda **kw: clicked.set())

        async def wait_release():
            owners.add(get_ident())
            await asyncio.wait_for(asyncio.to_thread(release.wait, 3), 4)
            return SimpleNamespace(status=200, text=AsyncMock(return_value='{"flag":"1"}'))

        async def read(current, data, *args):
            owners.add(get_ident())
            if data['kch_id'] == 'slow':
                self.assertIs(current, blank)
                entered.set()
                await wait_release()
                return '[]', '', 0
            return '[{"jxb_id":"B","jxbrl":2,"yxzrs":1}]', '', 0

        async def opening():
            owners.add(get_ident())
            driver._context = SimpleNamespace(new_page=AsyncMock(side_effect=[blank, page]))

        driver._open = AsyncMock(side_effect=opening)
        driver._read = read
        driver._check_scope = AsyncMock()
        receipt = page.expect_response.return_value.__aenter__.return_value
        with patch.object(browser_selection, 'record_browser_timing') as timing, ThreadPoolExecutor(2) as pool:
            driver.warm_up()
            driver.warm_up()
            driver._warming.result(1)
            driver._context.new_page.assert_awaited_once()
            blank.goto.assert_not_called()
            self.assertFalse(driver._pages)
            self.assertEqual(driver.request({'kch_id': 'slow'}, '', lambda _: False)[1], 'cancelled')
            self.assertEqual(driver.request({'kch_id': 'slow', 'jxb_ids': 'B'}, '', lambda _: True)[1], 'missing_page')
            button.click.assert_not_awaited()
            slow = pool.submit(driver.request, {'kch_id': 'slow'}, '', lambda _: True)
            try:
                self.assertTrue(entered.wait(1))
                receipt.value = wait_release()
                fast = pool.submit(self.poll)
                self.assertTrue(clicked.wait(1))
                self.assertFalse(slow.done())
                driver.close()
            finally:
                release.set()
            self.assertTrue(fast.result(2)['grabbed'])
            self.assertEqual(slow.result(2)[0], '[]')
            self.assertEqual({c.args[0] for c in timing.call_args_list},
                             {'queue', 'classes', 'detect_click', 'receipt'})
        driver._open.assert_awaited_once()
        button.click.assert_awaited_once()
        self.assertEqual(len(owners), 1)

    def test_retire_only_old_browse_pages_after_active_read(self):
        driver = browser_selection.BrowserSelection(self.jw, 3)
        self.addCleanup(driver.close)
        self.cm.browser = driver
        entered, release, closed = Event(), Event(), Event()
        pages = [MagicMock(url=browser_selection.BASE_URL + courses.XK_INDEX, close=AsyncMock())
                 for _ in range(3)]
        for page in pages:
            page.is_closed.return_value = False
        pages[1].close.side_effect = closed.set
        driver._context = SimpleNamespace(new_page=AsyncMock(side_effect=pages))

        async def read(page, *args):
            if page is pages[1]:
                entered.set()
                await asyncio.to_thread(release.wait, 3)
            return '[]', '', 0

        driver._read = read
        self.assertEqual(driver.request({'kch_id': 'C'}, '', lambda _: True)[0], '[]')
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(self.cm.get_course_detail, 'C', '10')
            try:
                self.assertTrue(entered.wait(1))
                prime_monitor(self.cm, ('2026', '12'))
                self.assertEqual(self.cm.get_course_detail('C', '10')['source'], 'live')
                self.assertFalse(closed.is_set())
            finally:
                release.set()
            self.assertIn('error', old.result(1))
        self.assertTrue(closed.wait(1))
        pages[0].close.assert_not_awaited()
        pages[2].close.assert_not_awaited()
        self.assertEqual(len(driver._pages), 2)

    def test_browse_reuses_block_page_and_discards_timeout_without_click(self):
        driver = browser_selection.BrowserSelection(self.jw, 2)
        self.addCleanup(driver.close)
        pages = [MagicMock(url=browser_selection.BASE_URL + courses.XK_INDEX, close=AsyncMock()) for _ in range(2)]
        for page in pages:
            page.is_closed.return_value = False
        driver._context = SimpleNamespace(new_page=AsyncMock(side_effect=pages))
        driver._read = AsyncMock(side_effect=[('[]', '', 0), TimeoutError(), ('[]', '', 0)])
        def permit(commit):
            return True
        permit.browse_only = True
        for cid, expected in [('A', ''), ('B', 'page_timeout'), ('B', '')]:
            self.assertEqual(driver.request({'kch_id': cid}, '', permit)[1], expected)
        self.assertEqual([c.args[0] for c in driver._read.await_args_list], [pages[0], *pages])
        pages[0].close.assert_awaited_once()
        self.assertEqual(driver.request({'kch_id':'B','jxb_ids':'J'}, '', permit)[1], 'missing_page')

    def test_disconnected_browser_only_reopens_for_next_read(self):
        driver = browser_selection.BrowserSelection(self.jw, 2)
        self.addCleanup(driver.close)
        driver._context = MagicMock()
        old = driver._browser = Mock(is_connected=Mock(return_value=False), close=AsyncMock())
        old_driver = driver._driver = SimpleNamespace(stop=AsyncMock())
        driver._blank = MagicMock()
        driver._pages[('old',)] = MagicMock()
        page = MagicMock(close=AsyncMock())
        async def opening():
            driver._context = SimpleNamespace(new_page=AsyncMock(return_value=page))
        driver._open = AsyncMock(side_effect=opening)
        driver._read = AsyncMock(return_value=('[]', '', 0))
        self.assertEqual(driver.request({'kch_id':'B','jxb_ids':'J'}, '', lambda _: True)[1], 'missing_page')
        driver._open.assert_not_awaited()
        self.assertEqual(driver.request({'kch_id':'B'}, '', lambda _: True)[0], '[]')
        driver._open.assert_awaited_once()
        old_driver.stop.assert_awaited_once()
        self.assertNotIn(('old',), driver._pages)
        self.assertIs(driver._read.await_args.args[0], page)

    def test_action_identity_and_disconnect_after_click(self):
        driver = browser_selection.BrowserSelection(self.jw, 1)
        self.addCleanup(driver.close)
        driver._context = MagicMock()
        driver._check_scope = AsyncMock()
        driver._browser = Mock(is_connected=Mock(return_value=True), close=AsyncMock())
        button = MagicMock(is_enabled=AsyncMock(return_value=True))
        async def disconnect(**kwargs):
            driver._browser.is_connected.return_value = False
            raise TimeoutError()
        button.click = AsyncMock(side_effect=disconnect)
        for visible, cid, error in [(False, 'A', 'class_action'), (True, 'B', 'class_action'),
                                    (True, 'A', 'network')]:
            page = MagicMock(url=browser_selection.BASE_URL + courses.XK_INDEX, close=AsyncMock())
            page.is_closed.return_value = False
            page.locator.return_value.element_handle = AsyncMock(return_value=button)
            button.is_visible = AsyncMock(return_value=visible)
            button.get_attribute = AsyncMock(return_value=f"chooseCourseZzxk('J','J','{cid}')")
            driver._pages[(None,)*5 + ('A',)] = page
            self.assertEqual(driver.request({'kch_id':'A','jxb_ids':'J'}, '', lambda _: True)[1], error)
            page.close.assert_awaited_once()
        button.click.assert_awaited_once()

    def test_auto_expand_reply_arrives_before_click(self):
        driver = browser_selection.BrowserSelection(self.jw, 1)
        page = MagicMock()
        locator = page.locator.return_value
        locator.fill = locator.press = locator.wait_for = AsyncMock()
        locator.filter.return_value.count = AsyncMock(return_value=0)
        async def state():
            listeners = dict(c.args for c in page.on.call_args_list)
            url = browser_selection.BASE_URL + courses.XK_CLASSES
            old = Mock(url=url, post_data='kch_id=A')
            listeners['response'](SimpleNamespace(url=url, request=old, status=200, text=AsyncMock(return_value='stale')))
            request = Mock(url=url, post_data='kch_id=A')
            listeners['request'](request)
            listeners['response'](SimpleNamespace(url=url, request=request, status=200, text=AsyncMock(return_value='[]')))
            return '0'
        locator.locator.return_value.input_value = AsyncMock(side_effect=state)
        click = locator.locator.return_value.click = AsyncMock()
        driver._check_scope = AsyncMock()
        self.assertEqual(asyncio.run(driver._read(page, {'kch_id':'A'}, '', False, lambda: None))[0], '[]')
        click.assert_not_awaited()

    def test_login_response_takes_precedence_over_missing_controls(self):
        driver = browser_selection.BrowserSelection(self.jw, 1)
        self.addCleanup(driver.close)
        page = MagicMock(url=browser_selection.BASE_URL + courses.XK_INDEX, close=AsyncMock())
        page.is_closed.return_value = False
        driver._context = SimpleNamespace(new_page=AsyncMock(return_value=page))
        async def navigate(*args, **kwargs):
            dict(c.args for c in page.on.call_args_list)['response'](SimpleNamespace(url=page.url, status=200,
                text=AsyncMock(return_value='<form action="login_slogin.html"></form>')))
            raise TimeoutError()
        page.goto = AsyncMock(side_effect=navigate)
        self.assertEqual(driver.request({'kch_id':'A'}, '', lambda _: True)[1], 'session')
        page.goto.assert_awaited_once()
        page.close.assert_awaited_once()

    def test_cancel_before_navigation_discards_blank_page(self):
        driver = browser_selection.BrowserSelection(self.jw, 1)
        self.addCleanup(driver.close)
        blank = MagicMock(url='about:blank', close=AsyncMock())
        blank.is_closed.return_value = False
        driver._context = SimpleNamespace(new_page=AsyncMock(return_value=blank))
        driver._read = AsyncMock()
        result = driver.request({'kch_id': 'A'}, '', lambda commit: not commit)
        self.assertEqual(result[1], 'cancelled')
        driver._read.assert_not_awaited()
        blank.close.assert_awaited_once()
        self.assertFalse(driver._pages)

    def test_same_page_serializes_and_rechecks_cancellation(self):
        driver = browser_selection.BrowserSelection(self.jw, 2)
        self.addCleanup(driver.close)
        driver._context = SimpleNamespace(new_page=AsyncMock(return_value=MagicMock()))
        entered, release, cancelled = Event(), Event(), Event()

        async def read(*args):
            entered.set()
            await asyncio.to_thread(release.wait, 2)
            return '[]', '', 0

        driver._read = read
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(driver.request, {'kch_id': 'A'}, '', lambda _: True)
            try:
                self.assertTrue(entered.wait(1))
                second = pool.submit(driver.request, {'kch_id': 'A', 'jxb_ids': 'B'}, '',
                                     lambda _: not cancelled.is_set())
                driver.request({'kch_id': 'B'}, '', lambda _: False)
                self.assertFalse(second.done())
                cancelled.set()
            finally:
                release.set()
            self.assertEqual(first.result(1)[0], '[]')
            self.assertEqual(second.result(1)[1], 'cancelled')

    def test_local_preflight_stops_before_launch(self):
        driver = browser_selection.BrowserSelection(self.jw, 2)
        self.addCleanup(driver.close)
        driver._open = AsyncMock()
        for missing, error in [('edge', 'page'), ('playwright', 'playwright'), ('session_ready', 'session')]:
            state = dict(edge=True, playwright=True, session_ready=True)
            state[missing] = False
            self.jw.browser_startup_check = Mock(return_value=state)
            self.assertEqual(driver.request({}, '', lambda _: True)[1], error)
        driver._open.assert_not_awaited()


def measure_queue(driver_type):
    """单独运行。仅替换页面 I/O，保留实际线程、浏览器队列及全局闸门。"""
    import inspect
    from statistics import median

    clock = time.perf_counter
    for count in (1, 2, 3):
        samples = []
        for _ in range(5):
            driver = driver_type(SimpleNamespace(logged_in=True), 10)
            stamps = {}

            def begin(data):
                action = data.get('jxb_ids', data['kch_id'])
                stamps[action] = clock()
                return dict(A=.140, B=.300, C=.080, W=.020)[action]

            async def asynchronous(data, *args):
                await asyncio.sleep(begin(data))

            def synchronous(data, *args):
                time.sleep(begin(data))

            driver._act = asynchronous if inspect.iscoroutinefunction(driver._act) else synchronous

            def run(cid):
                data = dict(xkxnm='1', xkxqm='1', xklc='1', kklxdm='1', xkkz_id='1', kch_id=cid)
                with courses.xk_gate():
                    driver.request(data, '', lambda _: True)
                if cid == 'A':
                    stamps['found'] = clock()
                    with courses.xk_gate(urgent=True):
                        driver.request(dict(data, jxb_ids='W'), '', lambda _: True)
                    stamps['done'] = clock()

            try:
                with ThreadPoolExecutor(count) as pool:
                    start = clock()
                    jobs = []
                    for cid in 'ABC'[:count]:
                        jobs.append(pool.submit(run, cid))
                        time.sleep(.005)
                    for job in jobs:
                        job.result(4)
                    samples.append((stamps['W'] - stamps['found'], stamps['done'] - start, clock() - start))
            finally:
                driver.close()
        print(count, 'queue/A/total ms', [round(median(col) * 1000, 3) for col in zip(*samples)])


if __name__ == '__main__':
    measure_queue(browser_selection.BrowserSelection)
