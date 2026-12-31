import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from course_grabber.courses import CourseManager
from tests.test_selection_term import prime_context


class ReadRetentionTests(unittest.TestCase):
    def setUp(self):
        self.cm = CourseManager(SimpleNamespace(student_info={}))
        self.cm._xk_req = Mock(return_value=(True, [], ''))
        self.cm._record_browse_sample = Mock()
        self.cm._now = Mock(return_value=1000.)
        prime_context(self.cm)

    def test_two_hundred_rounds_no_extra_requests(self):
        cm = self.cm
        cm._fetch_block_rows = Mock(return_value=([{'course_id': 'A'}, {'course_id': 'B'}], ''))
        disk = SimpleNamespace(get_block=lambda *args: (None, None), save_block=lambda *args: None)
        with patch.dict('sys.modules', course_cache=disk):
            for i in range(200):
                cm._now.return_value = 1000. * i
                cm.session.student_info['xklc'] = str(i + 1)
                prime_context(cm, (str(2000 + i // 5), '3'))
                for cid in 'AB':
                    self.assertEqual(cm.get_course_detail(cid)['source'], 'live')
                    self.assertEqual(cm.get_course_detail(cid)['source'], 'cache')
        self.assertEqual((cm._xk_req.call_count, cm._fetch_block_rows.call_count), (400, 200))
        self.assertLessEqual(len(cm._class_cache), 130)
        self.assertLessEqual(len(cm._course_category), 66)
        self.assertLessEqual(len(cm._block_cache), 32)
        self.assertEqual(cm._block_cache.keys(), cm._block_source.keys())
        self.assertEqual(cm._block_cache.keys(), cm._block_ts.keys())

    def test_fallback_keeps_timestamp_and_cannot_cross_terms(self):
        cm = self.cm
        detail = cm.get_course_detail('C', '10')
        self.assertEqual(detail['checked_at'], 1000.)
        cm._now.return_value += 60
        cm._xk_req.return_value = False, None, 'network'
        stale = cm.get_course_detail('C', '10')
        self.assertEqual((stale['source'], stale['checked_at'], stale['stale']), ('cache', 1000., True))
        entered, release = Event(), Event()

        def slow(*args, **kwargs):
            entered.set()
            release.wait(3)
            return False, None, 'network'

        cm._xk_req.side_effect = slow
        key = next(iter(cm._class_cache))
        for i in range(130):
            cm._class_cache[(str(i), *key[1:])] = dict(ts=1001., data={})
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(cm.get_course_detail, 'C', '10')
            try:
                self.assertTrue(entered.wait(1))
                prime_context(cm, ('2026', '12'))
                self.assertIn(key, cm._class_cache)
            finally:
                release.set()
            self.assertEqual(job.result(1)['error'], 'network')
        self.assertFalse(cm._read_pins)

    def test_same_scope_over_budget_preserves_fallback_and_unknown(self):
        cm = self.cm
        key = ('2026', '3', 'A')
        cm._writes[key] = dict(state='unknown', write_id=1)
        for i in range(129):
            cm.get_course_detail(str(i), '10')
        prime_context(cm)
        self.assertEqual(cm.get_status()['cache_excess']['classes'], 1)
        self.assertEqual(cm._writes[key]['state'], 'unknown')
        self.assertEqual(cm.get_course_detail('0', '10')['source'], 'cache')
        self.assertEqual(cm._xk_req.call_count, 129)

    def test_only_browse_shares_inflight_and_invalidation_wins(self):
        cm = self.cm
        entered, joined, release = Event(), Event(), Event()

        def slow(*args, **kwargs):
            if kwargs['browse_only']:
                entered.set()
                release.wait(3)
            return True, [], ''

        cm._xk_req.side_effect = slow
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(cm.get_course_detail, 'C', '10')
            try:
                self.assertTrue(entered.wait(1))
                pending = next(iter(cm._class_cache.values()))['pending']
                wait = pending.result
                with patch.object(pending, 'result', side_effect=lambda: (joined.set(), wait())[1]):
                    second = pool.submit(cm.get_course_detail, 'C', '10')
                    self.assertTrue(joined.wait(1))
                    self.assertEqual(cm._xk_req.call_count, 1)
                    self.assertEqual(cm._fetch_class_list('C', kklxdm='10'), {'classes': []})
                    self.assertEqual(cm._xk_req.call_count, 2)
                    cm._invalidate_class_cache('C')
            finally:
                release.set()
            self.assertIn('error', first.result(1))
            self.assertEqual(first.result(), second.result(1))
        self.assertFalse(cm._class_cache)
        self.assertFalse(cm._read_pins)

    def test_failed_read_releases_pending(self):
        cm = self.cm
        cm._xk_req.side_effect = ValueError('offline')
        with self.assertRaises(ValueError):
            cm.get_course_detail('A', '10')
        self.assertFalse(cm._class_cache)
        cm._xk_req.side_effect = None
        self.assertEqual(cm.get_course_detail('A', '10')['source'], 'live')
