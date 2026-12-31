import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

from course_grabber import courses
from tests.test_selection_term import prime_monitor


class MonitorScheduleTests(unittest.TestCase):
    def setUp(self):
        self.clock = 100.0
        self.session = SimpleNamespace(student_info={}, _req=Mock())
        self.manager = courses.CourseManager(self.session)
        for p in (patch.object(courses.time, 'perf_counter', lambda: self.clock),
                  patch.object(courses.time, 'sleep', self.advance),
                  patch.object(courses, '_xk_last', [0.0]),
                  patch.object(self.manager, '_now', lambda: self.clock),
                  patch.object(threading.Thread, 'start')):
            p.start()
            self.addCleanup(p.stop)
        prime_monitor(self.manager)

    def advance(self, seconds):
        self.clock += seconds

    def test_watch_clock_survives_append_refresh_and_freezes_when_stopped(self):
        cm = self.manager
        cm.add_course('A', kklxdm='10')
        with patch.object(courses.time, 'monotonic', lambda: self.clock), patch.object(cm, '_init_selection'):
            self.assertFalse(cm.start_monitoring(mode='invalid')[0])
            self.assertIsNone(cm.get_status()['watch']['run_id'])
            self.assertTrue(cm.start_monitoring(mode='long')[0])
        first = cm.get_status()['watch']['run_id']
        event = cm._stop_events['A']
        cm.add_course('B', kklxdm='10')
        ids = [task.task_id for task in cm.tasks.values()]
        with patch.object(courses.time, 'monotonic', lambda: self.clock):
            self.advance(299)
            prime_monitor(cm)
            self.assertTrue(cm.append_monitor(ids[-1], '2', ('2026', '3', ids))[0])
            self.assertFalse(cm.get_status()['watch']['focus_due'])
            self.advance(1)
            state = cm.get_status()['watch']
            self.assertEqual((state['run_id'], state['mode'], state['elapsed_seconds']), (first, 'long', 300))
            self.assertTrue(state['focus_due'])
            self.assertIs(cm._stop_events['A'], event)
            self.assertFalse(event.is_set())
            cm.stop_task('A')
            self.assertTrue(cm.get_status()['watch']['active'])
            self.advance(1)
            cm.stop_monitoring()
            self.advance(60)
            stopped = cm.get_status()['watch']
            self.assertEqual((stopped['run_id'], stopped['elapsed_seconds'], stopped['reason']), (first, 301, 'stopped'))
            self.assertFalse(stopped['focus_due'])
            with patch.object(cm, '_init_selection'):
                self.assertFalse(cm.start_monitoring()[0])  # stale evidence
            self.assertEqual(cm.get_status()['watch'], stopped)
            prime_monitor(cm)
            self.assertTrue(cm.start_task('A'))
            restarted = cm.get_status()['watch']
            self.assertNotEqual(restarted['run_id'], first)
            self.assertEqual((restarted['mode'], restarted['elapsed_seconds']), ('interactive', 0))
            cm._stop_for_access_check('session')
            self.assertEqual(cm.get_status()['watch']['reason'], 'session')
        self.session._req.assert_not_called()
        self.assertFalse(cm._writes)

    def run_one_cycle(self, n=1, duration=0.12, interval=0.1):
        for i in range(n):
            cid = str(i)
            self.manager.add_course(cid, kklxdm='10', interval=interval)
            self.manager.start_task(cid)
        run = self.manager._stop_events['0']
        delays = []

        def wait(seconds):
            delays.append(seconds)
            return len(delays) > 1

        def fetch(*args, **kwargs):
            self.advance(duration)
            return json.dumps([{'jxb_id': 'J', 'jxbrl': 1, 'yxzrs': 1}])

        if self.session._req.side_effect is None:
            self.session._req.side_effect = fetch
        with patch.object(run, 'wait', wait):
            self.manager._watch_loop('0', run)
        self.assertEqual(delays[0], 0)
        return delays[1]

    def test_page_timeout_only_rebuilds_twice(self):
        self.manager.add_course('A', kklxdm='10')
        self.manager.start_task('A')
        run = self.manager._stop_events['A']
        with patch.object(self.manager, '_fetch_class_list', return_value={'error':'page_timeout'}) as read, \
                patch.object(run, 'wait', side_effect=[False, False, False, True]) as wait:
            self.manager._watch_loop('A', run)
        self.assertEqual(read.call_count, 3)
        self.assertEqual([c.args[0] for c in wait.call_args_list], [0, 2, 4])
        self.assertEqual(self.manager.tasks['A'].status, courses.TaskStatus.STOPPED)
        self.session._req.assert_not_called()

    def test_zero_detail_stops_monitors_without_retry_or_write(self):
        self.session._req.return_value = '"0"'
        for cid in ('A', 'B'):
            self.manager.add_course(cid, kklxdm='10')
            self.manager.start_task(cid)
        run = self.manager._stop_events['A']
        with patch.object(run, 'wait', side_effect=[False, True]):
            self.manager._watch_loop('A', run)
        self.session._req.assert_called_once()
        self.assertEqual(self.manager.selection_state, 'verification')
        for task in self.manager.tasks.values():
            self.assertEqual(task.status, courses.TaskStatus.STOPPED)
            self.assertIn('拒绝访问', task.last_message)

    def test_numeric_zero_stops_enrichment_without_caching(self):
        self.session._req.return_value = '0'
        result = self.manager.enrich_courses(['A', 'B'])
        self.session._req.assert_called_once()
        self.assertEqual(result, {cid: {'classes': [], 'error': 'verification'} for cid in ('A', 'B')})
        self.assertFalse(self.manager._class_cache)

    def test_empty_detail_is_valid(self):
        self.session._req.return_value = '[]'
        self.assertEqual(self.manager._fetch_class_list('A'), {'classes': []})

    def test_incomplete_classes_do_not_report_availability(self):
        valid = {'jxb_id': 'J', 'jxbrl': 45, 'yxzrs': 0}
        for row in ({}, 'unknown', [], {'jxb_id': 'J', 'jxbrl': 45},
                    {'jxb_id': 'J', 'yxzrs': 0}, dict(valid, jxb_id=' '),
                    dict(valid, yxzrs='1人'), dict(valid, jxbrl=None),
                    dict(valid, yxzrs=False), dict(valid, jxbrl=-1)):
            with self.subTest(row=row):
                result = self.manager._parse_classes([row, valid])
                self.assertIn('error', result)
                self.assertFalse(result['classes'])
        for zero in (0, 0.0, '0'):
            with self.subTest(zero=zero):
                available, full = self.manager._parse_classes(
                    [dict(valid, yxzrs=zero), dict(valid, jxbrl=zero)])['classes']
                self.assertEqual(available['remaining'], 45)
                self.assertTrue(full['is_full'])

    def test_missing_count_backs_off_without_submitting(self):
        self.session._req.side_effect = ['[{"jxb_id":"J","jxbrl":45}]']
        with patch.object(self.manager, '_submit_select') as submit:
            self.assertGreaterEqual(self.run_one_cycle(), 2)
            submit.assert_not_called()
        self.session._req.assert_called_once()
        self.assertIn('无法判断余量', self.manager.tasks['0'].last_result)

    def test_queue_and_response_are_not_added_to_period(self):
        courses._xk_last[0] = self.clock
        self.assertAlmostEqual(self.run_one_cycle(duration=.04), .06)
        self.assertAlmostEqual(self.clock, 100.14)
        self.session._req.assert_called_once()

    def test_explicit_slower_interval_is_preserved(self):
        self.assertAlmostEqual(self.run_one_cycle(interval=.5), .38)

    def test_two_courses_share_read_budget(self):
        self.assertAlmostEqual(self.run_one_cycle(n=2), .08)

    def test_three_courses_share_read_budget(self):
        self.assertAlmostEqual(self.run_one_cycle(n=3), .18)

    def test_slow_response_skips_missed_ticks(self):
        self.assertEqual(self.run_one_cycle(duration=1.23), 0)
        self.session._req.assert_called_once()

    def test_response_just_over_period_does_not_wait_for_another_tick(self):
        self.assertEqual(self.run_one_cycle(duration=.12), 0)

    def test_throttle_keeps_retry_backoff_and_poll_cooldown(self):
        self.session._req.side_effect = lambda *a, **kw: '系统繁忙'
        with patch.object(courses.random, 'uniform', return_value=0):
            self.assertGreaterEqual(self.run_one_cycle(), 2)
        self.assertEqual(self.session._req.call_count, 3)
        self.assertAlmostEqual(self.clock, 103)

    def test_read_spacing_leaves_both_permits_available(self):
        permits = threading.BoundedSemaphore(2)
        courses._xk_last[0] = self.clock

        def during_wait(seconds):
            with courses.xk_gate(urgent=True):
                self.assertTrue(permits.acquire(blocking=False))
                permits.release()
            self.advance(seconds)

        with patch.object(courses, '_xk_sem', permits), patch.object(courses.time, 'sleep', during_wait):
            with courses.xk_gate():
                self.assertAlmostEqual(self.clock, 100.1)

    def test_waiting_refresh_is_shared_and_does_not_shorten_write_lifetime(self):
        self.session.student_info['xklcmc'] = '第一阶段'
        prime_monitor(self.manager)
        for cid in ('C1', 'C2', 'C3'):
            self.manager.add_course(cid, kklxdm='10')
            self.manager.start_task(cid)
        self.advance(.75)
        with patch.object(self.manager, '_init_selection') as refresh:
            for cid, ev in self.manager._stop_events.items():
                self.manager._check_course(cid, ev)
            refresh.assert_called_once_with(force=True)
        self.session._req.assert_not_called()
        context = self.manager._selection_context
        self.advance(29)
        self.assertTrue(self.manager._context_current(context, write=True))
        self.advance(.25)
        self.assertFalse(self.manager._context_current(context, write=True))

    def test_waiters_notice_shared_opening_without_another_request(self):
        self.session.student_info['xklcmc'] = '第一阶段'
        prime_monitor(self.manager)
        self.manager.add_course('C', kklxdm='10')
        self.manager.start_task('C')
        run = self.manager._stop_events['C']
        self.manager.selection_state = 'refreshing'
        self.manager._selection_generation += 1
        waits = []

        def wait(seconds):
            waits.append(seconds)
            self.advance(seconds)
            if len(waits) == 2:
                self.session.student_info['xklcmc'] = '第二阶段'
                prime_monitor(self.manager)
            return len(waits) > 2

        self.session._req.return_value = '[]'
        with patch.object(run, 'wait', wait):
            self.manager._watch_loop('C', run)
        self.assertEqual(waits[:2], [0, .1])
        self.session._req.assert_called_once()
        self.assertIn(courses.XK_CLASSES, self.session._req.call_args.args[0])
        self.assertEqual(self.manager.tasks['C'].attempt_count, 1)

    def test_api_interval_default_and_lower_bound(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app
        client = app.app.test_client()
        with patch.object(app, '_cm', return_value=(self.session, self.manager)):
            for interval in (None, .099, .1, .499, .5, .75, 1.0, 2.0):
                data = dict(course_id=str(interval), mode='any', kklxdm='10')
                if interval is not None:
                    data['interval'] = interval
                result = client.post('/api/tasks/add', json=data).get_json()
                self.assertEqual(result['ok'], interval != .099)
                if result['ok']:
                    self.assertEqual(self.manager.tasks[str(interval)].interval, interval or .1)
            task = self.manager.tasks['1.0']
            update = dict(course_id='1.0', task_id=task.task_id, interval=3)
            for change in ({'interval': .09}, {'interval': True}, {'task_id': 'old'}):
                self.assertFalse(client.post('/api/tasks/interval', json={**update, **change}).get_json()['ok'])
            self.assertEqual(task.interval, 1)
            self.assertTrue(client.post('/api/tasks/interval', json=update).get_json()['ok'])
            self.assertEqual(task.interval, 3)
            self.assertEqual(self.manager.tasks['2.0'].interval, 2)
