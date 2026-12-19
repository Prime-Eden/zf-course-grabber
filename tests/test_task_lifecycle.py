import threading
import unittest
from copy import deepcopy
from unittest.mock import DEFAULT, Mock, patch

from course_grabber import courses
from course_grabber.courses import CourseManager, TaskStatus


class TaskLifecycleTests(unittest.TestCase):
    def setUp(self):
        jitter = patch.object(courses.random, 'uniform', return_value=0)
        jitter.start()
        self.addCleanup(jitter.stop)
        self.mgr = CourseManager(None)
        self.mgr._categories = [{'kklxdm': '10'}]
        self.mgr.add_course('C1', kklxdm='10')
        self.fetch = self.mgr._fetch_class_list = Mock(return_value={
            'classes': [{'jxb_id': 'J1', 'remaining': 1, 'is_full': False}],
        })
        self.submit = self.mgr._submit_select = Mock(return_value={'flag': '1'})

    def wait_for_exit(self, thread):
        thread.join(3)
        self.assertFalse(thread.is_alive(), '监控线程未退出')

    def start_paused(self, call, course_id='C1', error=None):
        """在指定调用内暂停本轮线程，返回放行并等它退出的函数。"""
        entered = threading.Event()
        release = threading.Event()

        def pause(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('等待测试放行超时')
            if error:
                raise error
            return DEFAULT

        call.side_effect = pause
        self.mgr.start_task(course_id)
        thread = self.mgr._threads[course_id]
        self.addCleanup(thread.join, 3)
        self.addCleanup(release.set)
        self.addCleanup(self.mgr.stop_task, course_id)
        self.assertTrue(entered.wait(3), '监控线程未进入预期调用')
        call.side_effect = None

        def finish():
            release.set()
            self.wait_for_exit(thread)

        return finish

    def test_stop_during_query_never_submits(self):
        finish = self.start_paused(self.fetch)
        self.mgr.stop_task('C1')
        task = self.mgr.tasks['C1']
        stopped = deepcopy(task.to_dict())
        finish()
        self.submit.assert_not_called()
        self.assertEqual(task.status, TaskStatus.STOPPED)
        self.assertEqual(task.to_dict(), stopped)
        self.assertIsNone(self.mgr.last_global_result)

    def test_remove_during_query_never_submits(self):
        finish = self.start_paused(self.fetch)
        self.mgr.remove_course('C1')
        finish()
        self.submit.assert_not_called()
        self.assertNotIn('C1', self.mgr.tasks)
        self.assertIsNone(self.mgr.last_global_result)

    def test_restart_during_query_only_new_run_submits(self):
        finish_old = self.start_paused(self.fetch)
        self.mgr.stop_task('C1')
        finish_new = self.start_paused(self.fetch)
        new_event = self.mgr._stop_events['C1']
        task = self.mgr.tasks['C1']
        running = deepcopy(task.to_dict())
        finish_old()
        self.submit.assert_not_called()
        self.assertEqual(task.to_dict(), running)
        finish_new()
        self.submit.assert_called_once()
        self.assertIs(self.submit.call_args.kwargs['stop_event'], new_event)
        self.assertEqual(task.status, TaskStatus.SUCCESS)
        self.assertEqual(task.attempt_count, 1)

    def test_remove_and_readd_does_not_submit_old_class_for_new_term(self):
        finish_old = self.start_paused(self.fetch)
        self.mgr.remove_course('C1')
        self.mgr.add_course('C1', xnm='2027', xqm='2', kklxdm='10')
        finish_new = self.start_paused(self.fetch)
        finish_old()
        self.submit.assert_not_called()
        finish_new()
        self.submit.assert_called_once()
        self.assertEqual(self.submit.call_args.args[2:], ('2027', '12'))
        self.assertEqual(self.mgr.tasks['C1'].status, TaskStatus.SUCCESS)

    def test_stop_during_category_lookup_never_submits(self):
        self.mgr._course_category.clear()
        self.mgr._category_code = Mock(return_value='10')
        finish = self.start_paused(self.mgr._category_code)
        self.mgr.stop_task('C1')
        finish()
        self.submit.assert_not_called()

    def test_late_query_exception_does_not_change_restarted_task(self):
        finish_old = self.start_paused(self.fetch, error=RuntimeError('旧查询失败'))
        self.mgr.stop_task('C1')
        finish_new = self.start_paused(self.fetch)
        task = self.mgr.tasks['C1']
        running = deepcopy(task.to_dict())
        finish_old()
        self.assertEqual(task.to_dict(), running)
        finish_new()
        self.assertEqual(task.status, TaskStatus.SUCCESS)

    def check_late_submit(self, response):
        self.submit.return_value = response
        finish_old = self.start_paused(self.submit)
        old_event = self.mgr._stop_events['C1']
        self.assertIs(self.submit.call_args.kwargs['stop_event'], old_event)
        self.mgr.stop_task('C1')
        finish_new = self.start_paused(self.fetch)
        self.assertTrue(old_event.is_set())
        task = self.mgr.tasks['C1']
        running = deepcopy(task.to_dict())
        finish_old()
        self.assertEqual(task.to_dict(), running)
        self.assertIsNone(self.mgr.last_global_result)
        self.assertFalse(self.mgr._stop_events['C1'].is_set())
        self.submit.return_value = {'flag': '1'}
        finish_new()
        self.assertEqual(task.status, TaskStatus.SUCCESS)

    def test_late_success_does_not_overwrite_restarted_task(self):
        self.check_late_submit({'flag': '1'})

    def test_late_unknown_outcome_does_not_stop_restarted_task(self):
        self.check_late_submit({'outcome_unknown': True})

    def test_success_stops_other_tasks_before_their_queries_return(self):
        self.mgr.add_course('C2', kklxdm='10')
        finish_other = self.start_paused(self.fetch, 'C2')
        finish_winner = self.start_paused(self.fetch)
        finish_winner()
        self.assertEqual(self.mgr.tasks['C2'].status, TaskStatus.STOPPED)
        finish_other()
        self.submit.assert_called_once()
        self.assertEqual(self.submit.call_args.args[0], 'C1')
        self.assertEqual(self.mgr.status, 'grabbed')
        self.assertEqual(self.mgr.tasks['C1'].status, TaskStatus.SUCCESS)

    def test_unknown_outcome_stops_only_this_task_after_one_write(self):
        self.mgr.add_course('C2', kklxdm='10')
        finish_other = self.start_paused(self.fetch, 'C2')
        task = self.mgr.tasks['C1']
        task.interval = 0
        # 始终有余量，若错误地再试一次则会返回成功。
        self.submit.side_effect = [{'flag': '-1', 'outcome_unknown': True}, {'flag': '1'}]
        self.mgr.start_task('C1')
        self.addCleanup(self.mgr.stop_task, 'C1')
        self.wait_for_exit(self.mgr._threads['C1'])
        self.submit.assert_called_once()
        self.assertEqual(task.status, TaskStatus.STOPPED)
        self.assertIn('人工复核', task.last_message)
        self.assertIsNone(self.mgr.last_global_result)
        self.assertEqual(self.mgr.status, 'running')
        self.assertEqual(self.mgr.tasks['C2'].status, TaskStatus.RUNNING)
        finish_other()
        self.assertEqual(self.mgr.tasks['C2'].status, TaskStatus.SUCCESS)

    def test_last_unknown_outcome_leaves_monitor_idle(self):
        self.mgr._init_selection = Mock(return_value=(True, []))
        self.submit.return_value = {'outcome_unknown': True}
        self.addCleanup(self.mgr.stop_monitoring)
        self.mgr.start_monitoring()
        self.wait_for_exit(self.mgr._threads['C1'])
        self.assertEqual(self.mgr.status, 'idle')
        self.assertIn('人工复核', self.mgr.tasks['C1'].last_message)

    def test_manual_check_keeps_original_submit_arguments(self):
        self.assertTrue(self.mgr._check_course('C1')['grabbed'])
        self.submit.assert_called_once_with(
            'C1', self.fetch.return_value['classes'][0], '2026', '3', kklxdm='10',
        )
