import unittest
import threading
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch, mock_open

from course_grabber import courses
from tests.test_selection_term import prime_context


class SubmissionGuardTests(unittest.TestCase):
    def join(self, thread):
        thread.join(3)
        self.assertFalse(thread.is_alive())

    def manager(self, response):
        request = Mock(side_effect=response)
        manager = courses.CourseManager(SimpleNamespace(student_info={}, _req=request))
        prime_context(manager)
        return manager, request

    def test_timeout_blocks_later_manual_write(self):
        mgr, request = self.manager([TimeoutError(), '{"flag":"1"}'])
        with patch.object(courses, 'xk_gate'):
            mgr._submit_select('C1', {'jxb_id': 'J1'})
            mgr._submit_select('C1', {'jxb_id': 'J2'})
        self.assertEqual(request.call_count, 1)

    def test_late_receipt_after_restart_or_recreate(self):
        for recreate in (False, True):
            for reply in ('{"flag":"1"}', TimeoutError()):
                with self.subTest(recreate=recreate, reply=reply):
                    entered, release = threading.Event(), threading.Event()
                    mgr, request = self.manager(None)
                    mgr._categories = [{'kklxdm': '10'}]
                    mgr.add_course('C1', kklxdm='10')
                    mgr.add_course('C2', kklxdm='10')
                    mgr._fetch_class_list = Mock(return_value={'classes': [
                        {'jxb_id': 'J1', 'remaining': 1, 'is_full': False}]})
                    def send(*args, **kwargs):
                        entered.set()
                        if not release.wait(3):
                            raise AssertionError('send not released')
                        if isinstance(reply, Exception):
                            raise reply
                        return reply
                    request.side_effect = send
                    with patch.object(courses, 'xk_gate'), patch.object(courses.random, 'uniform', return_value=0):
                        mgr.start_task('C1')
                        old = mgr._threads['C1']
                        self.addCleanup(release.set)
                        self.assertTrue(entered.wait(3))
                        mgr.stop_task('C1')
                        if recreate:
                            mgr.remove_course('C1')
                            mgr.add_course('C1', kklxdm='10')
                        mgr.start_task('C1')
                        self.join(mgr._threads['C1'])
                        stopped = mgr.tasks['C1'].to_dict().copy()
                        release.set()
                        self.join(old)
                    self.assertEqual(request.call_count, 1)
                    self.assertEqual(mgr.tasks['C1'].to_dict(), stopped)
                    self.assertIsNone(mgr.last_global_result)
                    self.assertEqual(mgr.tasks['C2'].status, courses.TaskStatus.IDLE)
                    mgr.remove_course('C1')
                    self.assertEqual(mgr.get_status()['writes'][0]['state'],
                                     'unknown' if isinstance(reply, Exception) else 'success')

    def test_double_manual_and_manual_auto_compete(self):
        for automatic in (False, True):
            mgr, request = self.manager(None)
            entered, release = threading.Event(), threading.Event()
            def send(*args, **kwargs):
                entered.set()
                if not release.wait(3):
                    raise AssertionError('send not released')
                return '{"flag":"1"}'
            request.side_effect = send
            with patch.object(courses, 'xk_gate'):
                thread = threading.Thread(target=mgr._submit_select, args=('C1', {'jxb_id': 'J1'}))
                thread.start()
                self.addCleanup(release.set)
                self.assertTrue(entered.wait(3))
                result = mgr._submit_select('C1', {'jxb_id': 'J2'},
                                            stop_event=threading.Event() if automatic else None)
                self.assertTrue(result['outcome_unknown'])
                release.set()
                self.join(thread)
            self.assertEqual(request.call_count, 1)

    def test_cancel_releases_and_confirmed_failure_releases(self):
        mgr, request = self.manager(['{"flag":"0"}', '{"flag":"1"}'])
        stop = threading.Event()
        with patch.object(courses, 'xk_gate') as gate:
            gate.return_value.__enter__.side_effect = stop.set
            self.assertEqual(mgr._submit_select('C1', {}, stop_event=stop)['err'], 'cancelled')
            request.assert_not_called()
            self.assertEqual(mgr.get_status()['writes'], [])
            gate.return_value.__enter__.side_effect = None
            self.assertEqual(mgr._submit_select('C1', {})['flag'], '0')
            self.assertEqual(mgr._submit_select('C1', {})['flag'], '1')
        self.assertEqual(request.call_count, 2)

    def test_stop_or_recreate_during_initialization(self):
        for recreate in (False, True):
            mgr, request = self.manager([])
            mgr._categories = [{'kklxdm': '10'}]
            mgr.add_course('C1', kklxdm='10')
            def initialize(**kwargs):
                if recreate:
                    mgr.remove_course('C1')
                    mgr.add_course('C1', kklxdm='10')
                else:
                    mgr.stop_monitoring()
            mgr._init_selection = initialize
            mgr.start_monitoring()
            self.assertEqual(mgr._threads, {})
            request.assert_not_called()

    def test_success_blocks_equivalent_term(self):
        mgr, request = self.manager(['{"flag":"1"}', '{"flag":"1"}'])
        with patch.object(courses, 'xk_gate'):
            mgr._submit_select('C1', {'jxb_id': 'J1'}, '2026', '1')
            mgr._submit_select('C1', {'jxb_id': 'J2'}, '2026', '3')
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args_list[0].kwargs['data']['xkxqm'], '3')

    def test_empty_selected_query_cannot_unlock_unknown(self):
        mgr, request = self.manager([TimeoutError(), [], '{"flag":"1"}'])
        with patch.object(courses, 'xk_gate'):
            mgr._submit_select('C1', {})
            self.assertEqual(mgr.get_selected_courses()['courses'], [])
            self.assertTrue(mgr._submit_select('C1', {})['outcome_unknown'])
        self.assertEqual(request.call_count, 2)  # One write and one read.

    def test_stop_after_commit_does_not_erase_success(self):
        stop = threading.Event()
        mgr, request = self.manager(None)
        def send(*args, **kwargs):
            stop.set()
            return '{"flag":"1"}'
        request.side_effect = send
        with patch.object(courses, 'xk_gate'):
            self.assertEqual(mgr._submit_select('C1', {}, stop_event=stop)['flag'], '1')
            self.assertTrue(mgr._submit_select('C1', {})['outcome_unknown'])
        request.assert_called_once()
        self.assertEqual(mgr.get_status()['writes'][0]['state'], 'success')

    def test_status_route_keeps_deleted_write_without_raw_receipt(self):
        # Isolate the app's secret-file initialization from real local files.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app as app_module
        mgr, request = self.manager(['{"flag":"1","msg":"private-receipt"}'])
        mgr._categories = [{'kklxdm': '10'}]
        mgr.add_course('C1', kklxdm='10')
        with patch.object(courses, 'xk_gate'):
            mgr._submit_select('C1', {})
        mgr.remove_course('C1')
        client = app_module.app.test_client()
        with patch.object(app_module, '_cm', return_value=(
            SimpleNamespace(username='test', _heartbeat_running=False), mgr
        )):
            result = client.get('/api/status').get_json()
        self.assertEqual(result['tasks'], [])
        self.assertEqual(result['writes'][0]['state'], 'success')
        self.assertNotIn('private-receipt', str(result))


if __name__ == '__main__':
    unittest.main()
