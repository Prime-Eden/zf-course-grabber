import json
import unittest
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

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
