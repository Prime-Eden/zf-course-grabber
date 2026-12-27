"""全部为合成样例，不含真实考试、成绩或身份数据。"""

import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

import requests

sys.path.insert(0, 'course_grabber')
from academic_queries import query_academic
from auth import QueryError

with patch('builtins.open', mock_open(read_data='offline-test-key')):
    import app as app_module


class AcademicQueryTests(unittest.TestCase):
    def session(self, payload):
        return SimpleNamespace(logged_in=True, _req=Mock(return_value=json.dumps(payload)))

    def test_both_queries_are_term_scoped_and_keep_zero_without_identity(self):
        for kind in ('exams', 'scores'):
            with self.subTest(kind=kind):
                session = self.session({'items': [{'kcmc': '合成示例课程', 'xf': 0,
                    'cj': 0, 'zwh': 0, 'xh': 'PRIVATE', 'xm': 'PRIVATE', 'token': 'PRIVATE'}]})
                result = query_academic(session, kind, '2026', '2')
                self.assertEqual(result['term'], {'xnm': '2026', 'xqm': '12'})
                self.assertEqual(result[kind][0]['xf'], 0)
                self.assertEqual(result[kind][0]['zwh' if kind == 'exams' else 'cj'], 0)
                self.assertNotIn('PRIVATE', json.dumps(result))
                data = session._req.call_args.kwargs['data']
                self.assertEqual((data['xnm'], data['xqm']), ('2026', '12'))
                self.assertNotIn('xh', data)
                self.assertEqual(session._req.call_args.kwargs['method'], 'POST')

    def test_empty_items_are_success_only_with_valid_response(self):
        for kind in ('exams', 'scores'):
            self.assertEqual(query_academic(self.session({'items': []}), kind, 2025, 1)[kind], [])
        for payload in ({}, {'items': None}, [], {'items': [None]}, {'items': [{'xh': 'PRIVATE'}]}):
            with self.subTest(payload=payload), self.assertRaises(QueryError) as caught:
                query_academic(self.session(payload), 'scores', '2026', '3')
            self.assertEqual(caught.exception.code, 'invalid_response')

    def test_login_html_and_network_failures_are_distinct(self):
        for raw, expected in (
                ('<html><title>用户登录</title></html>', 'session'),
                (json.dumps({'message': '会话已过期'}), 'session'),
                ('<html>网关不可用</html>', 'invalid_response'),
                (json.dumps({'message': '系统繁忙'}), 'busy')):
            session = SimpleNamespace(logged_in=True, _req=Mock(return_value=raw))
            with self.subTest(expected=expected), self.assertRaises(QueryError) as caught:
                query_academic(session, 'exams', '2026', '3')
            self.assertEqual(caught.exception.code, expected)
        for failure, expected in ((requests.Timeout(), 'network'),
                (requests.HTTPError(response=SimpleNamespace(status_code=401)), 'session'),
                (requests.HTTPError(response=SimpleNamespace(status_code=403)), 'denied')):
            session = SimpleNamespace(logged_in=True, _req=Mock(side_effect=failure))
            with self.subTest(expected=expected), self.assertRaises(QueryError) as caught:
                query_academic(session, 'scores', '2026', '3')
            self.assertEqual(caught.exception.code, expected)
            self.assertEqual(session._req.call_count, 1)

    def test_invalid_term_and_expired_session_never_send_request(self):
        session = self.session({'items': []})
        for year, term in (('', '3'), ('2026', '16'), ('2026-2027', '3')):
            with self.assertRaises(QueryError) as caught:
                query_academic(session, 'scores', year, term)
            self.assertEqual(caught.exception.code, 'invalid_term')
        session.logged_in = False
        with self.assertRaises(QueryError) as caught:
            query_academic(session, 'scores', '2026', '3')
        self.assertEqual(caught.exception.code, 'session')
        session._req.assert_not_called()

    def test_paging_collects_full_result_and_repeated_page_is_an_error(self):
        session = self.session({})
        page = {'items': [{'kcmc': f'合成课程{i}'} for i in range(100)]}
        session._req.side_effect = [json.dumps(page), json.dumps({'items': []})]
        result = query_academic(session, 'scores', '2026', '3')
        self.assertEqual(len(result['scores']), 100)
        self.assertEqual([call.kwargs['data']['page'] for call in session._req.call_args_list], ['1', '2'])
        session._req.side_effect = [json.dumps(page), json.dumps(page)]
        with self.assertRaises(QueryError) as caught:
            query_academic(session, 'scores', '2026', '3')
        self.assertEqual(caught.exception.code, 'incomplete')


class AcademicRouteTests(unittest.TestCase):
    def setUp(self):
        self.session = SimpleNamespace(logged_in=True, _req=Mock(
            return_value=json.dumps({'items': [{'kcmc': '合成样例', 'cj': 0, 'zwh': 0}]})))
        self.client = app_module.app.test_client()
        current = patch.object(app_module, '_cm', return_value=(self.session, None))
        current.start()
        self.addCleanup(current.stop)

    def test_routes_return_expected_fields_and_elapsed_time(self):
        for kind in ('exams', 'scores'):
            result = self.client.post('/api/' + kind, json={
                'xnm': '2026', 'xqm': '3', 'username': 'IGNORED_OTHER_USER'}).get_json()
            self.assertTrue(result['ok'])
            self.assertEqual(result['term'], {'xnm': '2026', 'xqm': '3'})
            self.assertGreaterEqual(result['elapsed_ms'], 0)
            self.assertEqual(len(result[kind]), 1)
            self.assertNotIn('IGNORED', json.dumps(self.session._req.call_args.kwargs))

    def test_no_login_invalid_input_and_expiry_are_errors_not_empty_rows(self):
        with patch.object(app_module, '_cm', return_value=(None, None)):
            result = self.client.post('/api/exams', json={'xnm': '2026', 'xqm': '3'}).get_json()
        self.assertEqual(result['error_kind'], 'session')
        self.assertIn('elapsed_ms', result)
        self.session._req.return_value = '<title>用户登录</title>'
        for kind in ('exams', 'scores'):
            result = self.client.post('/api/' + kind, json={'xnm': '2026', 'xqm': '3'}).get_json()
            self.assertFalse(result['ok'])
            self.assertEqual(result['error_kind'], 'session')
            self.assertNotIn(kind, result)
        result = self.client.post('/api/scores', json=[]).get_json()
        self.assertEqual(result['error_kind'], 'invalid_term')

    def test_account_change_discards_pending_result(self):
        with patch.object(app_module, '_cm', side_effect=[(self.session, None), (None, None)]):
            result = self.client.post('/api/scores', json={'xnm': '2026', 'xqm': '3'}).get_json()
        self.assertEqual(result['error_kind'], 'session')
        self.assertNotIn('scores', result)
