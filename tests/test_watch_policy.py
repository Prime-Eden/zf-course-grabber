import unittest
from unittest.mock import patch

from course_grabber.watch_policy import DEFAULT_FOCUS_AFTER_SECONDS, watch_snapshot


class WatchPolicyTests(unittest.TestCase):
    def test_default_is_inactive_interactive_snapshot(self):
        self.assertEqual(watch_snapshot(), {
            'run_id': None, 'mode': 'interactive', 'active': False,
            'elapsed_seconds': 0.0, 'reason': None, 'focus_due': False})

    def test_interactive_has_no_implicit_monitor_deadline(self):
        result = watch_snapshot(run_id='run', active=True, elapsed_seconds=86400)
        self.assertTrue(result['active'])
        self.assertFalse(result['focus_due'])

    def test_long_mode_threshold_only_changes_focus_suggestion(self):
        self.assertEqual(DEFAULT_FOCUS_AFTER_SECONDS, 300)
        for elapsed, due in ((299.999, False), (300, True), (86400, True)):
            with self.subTest(elapsed=elapsed):
                result = watch_snapshot(run_id='run', mode='long', active=True,
                                        elapsed_seconds=elapsed)
                self.assertEqual(result['focus_due'], due)
                self.assertTrue(result['active'])
                self.assertEqual(result['run_id'], 'run')
                self.assertIsNone(result['reason'])

    def test_stopped_run_retains_last_state_without_focus(self):
        result = watch_snapshot(run_id='old-run', mode='long', active=False,
                                elapsed_seconds=7200, reason='session')
        self.assertEqual(result, {
            'run_id': 'old-run', 'mode': 'long', 'active': False,
            'elapsed_seconds': 7200.0, 'reason': 'session', 'focus_due': False})

    def test_explicit_threshold_is_configurable_without_task_semantics(self):
        result = watch_snapshot(run_id='run', mode='long', active=True,
                                elapsed_seconds=10, focus_after_seconds=10)
        self.assertTrue(result['focus_due'])
        self.assertTrue(result['active'])

    def test_existing_reason_is_preserved_without_diagnosing_sleep_or_crash(self):
        for reason in ('page_closed', 'session', 'throttle', 'context', None):
            with self.subTest(reason=reason):
                result = watch_snapshot(run_id='run', active=True, reason=reason)
                self.assertEqual(result['reason'], reason)
                self.assertTrue(result['active'])

    def test_no_clock_io_or_hidden_state_and_fresh_result_each_time(self):
        arguments = dict(run_id='run', mode='long', active=True, elapsed_seconds=300)
        with patch('time.monotonic', side_effect=AssertionError('clock read')), \
                patch('builtins.open', side_effect=AssertionError('file IO')):
            first, second = watch_snapshot(**arguments), watch_snapshot(**arguments)
        self.assertEqual(first, second)
        first['active'] = False
        self.assertTrue(second['active'])
        self.assertTrue(arguments['active'])

    def test_invalid_snapshots_are_rejected(self):
        for change in (dict(mode='short'), dict(run_id=''), dict(run_id=1),
                       dict(active=1), dict(active=True), dict(reason={})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                watch_snapshot(**change)

    def test_invalid_durations_cannot_trigger_focus(self):
        for field in ('elapsed_seconds', 'focus_after_seconds'):
            for value in (-1, float('nan'), float('inf'), True, '300', None):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    watch_snapshot(run_id='run', mode='long', active=True,
                                   **{field: value})


if __name__ == '__main__':
    unittest.main()
