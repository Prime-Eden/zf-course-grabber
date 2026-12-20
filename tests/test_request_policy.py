import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from course_grabber import courses
from tests.test_selection_term import prime_context


class RequestPolicyTests(unittest.TestCase):
    def setUp(self):
        self.request = Mock()
        session = SimpleNamespace(student_info={}, _req=self.request)
        self.manager = courses.CourseManager(session)
        prime_context(self.manager)
        gate = patch.object(courses, 'xk_gate')
        sleep = patch.object(courses.time, 'sleep')
        self.gate = gate.start()
        self.sleep = sleep.start()
        self.addCleanup(gate.stop)
        self.addCleanup(sleep.stop)

    def test_post_query_retries_timeout_and_throttle_even_when_urgent(self):
        self.request.side_effect = [TimeoutError(), '访问过于频繁', '[]']
        with patch.object(courses.random, 'uniform', return_value=0):
            result = self.manager._xk_req(courses.XK_CLASSES, method='POST',
                                          expect_json=True, urgent=True)
        self.assertEqual(result, (True, [], ''))
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.gate.call_args_list, [call(urgent=True)] * 3)
        self.assertEqual(self.sleep.call_args_list, [call(0.5), call(2.0)])

    def test_query_backoff_is_bounded(self):
        for response, err in ((TimeoutError(), 'network'), ('系统繁忙', 'throttle')):
            with self.subTest(err=err):
                self.request.reset_mock()
                self.sleep.reset_mock()
                self.request.side_effect = [response] * (courses.XK_MAX_RETRY + 1)
                ok, _, reason = self.manager._xk_req(courses.XK_CLASSES)
                self.assertFalse(ok)
                self.assertEqual(reason, err)
                self.assertEqual(self.request.call_count, courses.XK_MAX_RETRY + 1)
                self.assertEqual(self.sleep.call_count, courses.XK_MAX_RETRY)

    def test_expired_session_is_not_retried(self):
        unauthorized = OSError()
        unauthorized.response = SimpleNamespace(status_code=401)
        for response in ('会话已过期，请重新登录', unauthorized):
            with self.subTest(response=response):
                self.request.reset_mock()
                self.request.side_effect = [response]
                ok, _, err = self.manager._xk_req(courses.XK_INDEX, method='GET')
                self.assertFalse(ok)
                self.assertEqual(err, 'session')
                self.request.assert_called_once()
                self.sleep.assert_not_called()

    def test_non_urgent_write_is_not_retried(self):
        self.request.side_effect = [TimeoutError(), '1']
        result = self.manager._xk_req(courses.XK_DROP, operation='write')
        self.assertEqual(result, (False, None, 'network'))
        self.gate.assert_called_once_with(urgent=False)
        self.request.assert_called_once()
        self.sleep.assert_not_called()

    def test_cancel_while_waiting_for_gate_sends_nothing(self):
        stop = Event()
        self.gate.return_value.__enter__.side_effect = stop.set
        result = self.manager._submit_select('C1', {'jxb_id': 'J1'}, stop_event=stop)
        self.gate.return_value.__exit__.assert_called_once()
        self.request.assert_not_called()
        self.assertEqual(result['err'], 'cancelled')
        self.assertIn('取消', result['msg'])
        self.assertFalse(result.get('outcome_unknown'))
        self.assertNotIn(result['flag'], ('1', 1))

    def test_stop_after_send_cannot_cancel_a_lost_reply(self):
        stop = Event()

        def lose_reply(*args, **kwargs):
            stop.set()
            raise TimeoutError()

        self.request.side_effect = lose_reply
        result = self.manager._submit_select('C1', {'jxb_id': 'J1'}, stop_event=stop)
        self.request.assert_called_once()
        self.assertEqual(result['err'], 'network')
        self.assertIs(result['outcome_unknown'], True)
        self.assertIn('复核', result['msg'])

    def _write_once(self, action, response):
        # Each receipt sample is an independent session; retained writes are tested separately.
        self.manager = courses.CourseManager(SimpleNamespace(student_info={}, _req=self.request))
        prime_context(self.manager)
        self.request.reset_mock()
        self.sleep.reset_mock()
        # 若误重发，第二次会收到成功回执，掩盖第一次的未知结果。
        self.request.side_effect = [response, '{"flag":"1"}' if action == 'select' else '1']
        if action == 'select':
            result = self.manager._submit_select('C1', {'jxb_id': 'J1'})
        else:
            result = self.manager.drop_course('J1', 'C1')
        self.assertEqual(self.request.call_count, 1)
        self.sleep.assert_not_called()
        return result

    def test_lost_reply_or_throttle_never_replays_writes(self):
        limited = OSError()
        limited.response = SimpleNamespace(status_code=429)
        for action in ('select', 'drop'):
            for response, err in ((TimeoutError(), 'network'), ('操作过于频繁', 'throttle'),
                                  (limited, 'throttle'), ('会话已过期', 'session')):
                with self.subTest(action=action, response=response):
                    result = self._write_once(action, response)
                    self.assertEqual(result['err'], err)
                    self.assertIs(result['outcome_unknown'], True)
                    self.assertIn('复核', result['msg'])
                    self.assertNotIn(result.get('flag'), ('1', 1))
                    self.assertFalse(result.get('ok'))

    def test_unrecognized_receipts_require_review(self):
        for action, responses in (
            ('select', ('{}', '1', 'null', '{"flag":true}', '<html>异常</html>',
                        '{"flag":"1","ok":false}')),
            ('drop', ('', '退课未成功', 'unsuccessful', '"1', '{}', '{"ok":true,"flag":"0"}')),
        ):
            for response in responses:
                with self.subTest(action=action, response=response):
                    result = self._write_once(action, response)
                    self.assertNotIn(result.get('flag'), ('1', 1))
                    self.assertFalse(result.get('ok'))
                    self.assertIs(result['outcome_unknown'], True)
                    self.assertIn('复核', result['msg'])

    def test_confirmed_success_and_rejection_are_final(self):
        for flag in ('1', '0'):
            with self.subTest(flag=flag):
                selected = self._write_once('select', '{"flag":"' + flag + '"}')
                self.assertEqual(selected['flag'], flag)
                self.assertFalse(selected.get('outcome_unknown'))
                dropped = self._write_once('drop', flag)
                self.assertIs(dropped['ok'], flag == '1')
                self.assertFalse(dropped.get('outcome_unknown'))
        denied = self._write_once('drop', '{"ok":false,"msg":"退课未成功"}')
        self.assertFalse(denied['ok'])
        self.assertEqual(denied['msg'], '退课未成功')
        self.assertFalse(denied.get('outcome_unknown'))
