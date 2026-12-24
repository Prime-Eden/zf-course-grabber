import json
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from course_grabber import courses
from tests.test_selection_term import prime_context, prime_monitor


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
        self.clock = 100.0
        timer = patch.object(courses.time, 'perf_counter', lambda: self.clock)
        timer.start()
        self.addCleanup(timer.stop)
        self.sleep.side_effect = self.advance
        self.addCleanup(gate.stop)
        self.addCleanup(sleep.stop)

    def advance(self, seconds):
        self.clock += seconds

    @staticmethod
    def limited(status=429, after='15'):
        exc = OSError()
        exc.response = SimpleNamespace(status_code=status, headers={'Retry-After': after})
        return exc

    def test_login_signals(self):
        script = '<SCRIPT>if (expired) alert("会话已过期，请重新登录");</SCRIPT>' * 4
        page = '<input name="xkxnm" value="2030">' + script
        course = {'kcmc': '用户登录与重新登录', 'note': '会话已过期'}
        for path, body, expect_json, expected in (
            (courses.XK_INDEX, page, False, ''),
            (courses.XK_HEAD, page, False, ''),
            (courses.XK_DISPLAY, json.dumps({'tmpList': [course]}, ensure_ascii=False), False, ''),
            (courses.XK_CLASSES, json.dumps([course], ensure_ascii=False), True, ''),
            (courses.XK_DISPLAY, '"0"', True, ''),
            (courses.XK_DISPLAY, '0', True, ''),
            (courses.XK_INDEX, '<td>用户登录与重新登录</td>', False, ''),
            (courses.XK_DISPLAY, '<td>会话已过期，请重新登录</td>', False, ''),
            (courses.XK_HEAD, '<form action="/xtgl/login_slogin.html"><input name="yhm"></form>', False, 'session'),
            (courses.XK_INDEX, '<form><input name="yhm"><input type="password" name="mm"></form>', False, 'session'),
            (courses.XK_CLASSES, '<title>用户登录</title>', True, 'session'),
            (courses.XK_INDEX, script + '<p>会话已过期，请重新登录</p>', False, 'session'),
            (courses.XK_CLASSES, json.dumps({'msg': '请重新登录'}), True, 'session'),
            (courses.XK_HEAD, script + '请完成安全验证', False, 'verification'),
            (courses.XK_HEAD, script + '访问过于频繁', False, 'throttle'),
        ):
            with self.subTest(path=path, expected=expected):
                self.request.return_value = body
                result, error, _ = self.manager._platform_response(path, 'GET', None, expect_json)
                self.assertEqual(error, expected)
                if not expected:
                    self.assertEqual(result, json.loads(body) if expect_json else body)

    def test_server_cooldown_covers_other_courses_catalog_and_unsent_writes(self):
        self.request.side_effect = [self.limited(), '[]']
        self.assertEqual(self.manager._fetch_class_list('A')['error'], 'throttle')
        self.advance(14)
        self.assertEqual(self.manager._fetch_class_list('B')['error'], 'throttle')
        self.assertTrue(self.manager.get_selected_courses()['error'])
        self.assertTrue(self.manager._fetch_block_rows('10')[1])
        for result in (self.manager._submit_select('B', {'jxb_id': 'J'}),
                       self.manager.drop_course('J', 'B')):
            self.assertIn('未发送', result['msg'])
            self.assertFalse(result.get('outcome_unknown'))
        self.assertFalse(self.manager.get_status()['writes'])
        self.request.assert_called_once()
        self.sleep.assert_not_called()
        self.advance(1)
        self.assertEqual(self.manager._fetch_class_list('B'), {'classes': []})
        self.assertEqual(self.request.call_count, 2)

    def test_retry_after_http_date_and_invalid_header(self):
        self.request.side_effect = [self.limited(503, 'Thu, 01 Jan 1970 00:02:00 GMT'),
                                    self.limited(429, 'invalid'), '[]']
        with patch.object(courses.time, 'time', return_value=100):
            self.assertEqual(self.manager._xk_req(courses.XK_INDEX)[2], 'throttle')
        self.advance(19)
        self.assertEqual(self.manager._xk_req(courses.XK_CLASSES)[2], 'throttle')
        self.request.assert_called_once()
        self.advance(1)
        self.assertTrue(self.manager._xk_req(courses.XK_CLASSES)[0])
        self.sleep.assert_called_once()

    def test_throttle_while_queued_cancels_write_before_commit(self):
        def other_request():
            self.gate.return_value.__enter__.side_effect = None
            self.manager._xk_req(courses.XK_CLASSES)

        self.request.side_effect = [self.limited(), '{"flag":"1"}']
        self.gate.return_value.__enter__.side_effect = other_request
        result = self.manager._submit_select('B', {'jxb_id': 'J'})
        self.request.assert_called_once()
        self.assertIn('未发送', result['msg'])
        self.assertFalse(self.manager.get_status()['writes'])

    def test_escaped_throttle_after_send_blocks_others_and_keeps_unknown(self):
        self.request.return_value = json.dumps({'flag': '0', 'msg': '提交过于频繁'})
        sent = self.manager._submit_select('A', {'jxb_id': 'J'})
        self.assertTrue(sent['outcome_unknown'])
        self.assertEqual(sent['err'], 'throttle')
        self.assertEqual(self.manager._submit_select('B', {'jxb_id': 'K'})['err'], 'cooldown')
        self.advance(30)
        self.assertTrue(self.manager._submit_select('A', {'jxb_id': 'J'})['outcome_unknown'])
        self.request.assert_called_once()

    def test_business_rejection_stops_only_affected_course(self):
        prime_monitor(self.manager)
        with patch.object(courses.threading.Thread, 'start'):
            for cid in ('A', 'B'):
                self.manager.add_course(cid, kklxdm='10')
                self.manager.start_task(cid)
        self.request.side_effect = [json.dumps([{'jxb_id': 'J', 'jxbrl': '1', 'yxzrs': '0'}]),
                                    '{"flag":"0","msg":"时间冲突"}']
        run = self.manager._stop_events['A']
        with patch.object(run, 'wait', side_effect=[False, True]):
            self.manager._watch_loop('A', run)
        self.assertTrue(run.is_set())
        self.assertFalse(self.manager._stop_events['B'].is_set())
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.manager.tasks['A'].last_message, '时间冲突')

    def test_server_wait_is_interruptible_by_monitor_stop(self):
        prime_monitor(self.manager)
        self.manager.add_course('A', kklxdm='10')
        with patch.object(courses.threading.Thread, 'start'):
            self.manager.start_task('A')
        self.request.side_effect = [self.limited(after='45')]
        run = self.manager._stop_events['A']
        with patch.object(run, 'wait', side_effect=[False, True]) as wait:
            self.manager._watch_loop('A', run)
        self.assertEqual(wait.call_args_list, [call(0), call(45)])
        self.request.assert_called_once()
        self.sleep.assert_not_called()

    def test_verification_or_access_denial_stops_all_monitors(self):
        denied = OSError()
        denied.response = SimpleNamespace(status_code=403)
        for response in (denied, '请完成人机验证', '会话已过期，请重新登录'):
            with self.subTest(response=response):
                prime_monitor(self.manager)
                self.request.reset_mock()
                self.request.side_effect = [response]
                with patch.object(courses.threading.Thread, 'start'):
                    for cid in ('A', 'B'):
                        if cid not in self.manager.tasks:
                            self.manager.add_course(cid, kklxdm='10')
                        self.manager.start_task(cid)
                self.manager._check_course('A', self.manager._stop_events['A'])
                self.request.assert_called_once()
                self.assertTrue(all(ev.is_set() for ev in self.manager._stop_events.values()))
                self.assertIn('教务', self.manager.tasks['B'].last_message)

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
