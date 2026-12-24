import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, 'course_grabber')

import auth
from auth import JW_Session
from courses import XK_INDEX, XK_HEAD, XK_DISPLAY, XK_CLASSES, XK_SELECT_CANDIDATES, XK_DROP


class FakeResponse:
    def __init__(self, text='ok'):
        self.text = text

    def raise_for_status(self):
        pass


class RecordingSession:
    def __init__(self):
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({'method': 'GET', 'url': url, 'params': params, 'data': None, 'timeout': timeout})
        return FakeResponse()

    def post(self, url, data=None, timeout=None):
        self.calls.append({'method': 'POST', 'url': url, 'params': None, 'data': data, 'timeout': timeout})
        return FakeResponse()


class JWSessionReqTests(unittest.TestCase):
    def test_post_keeps_query_in_url_and_data_in_body(self):
        jw = JW_Session()
        recorder = RecordingSession()
        jw.sess = recorder

        path = '/xsxk/zzxkyzb_cxJxbWithKchZzxkYzb.html?gnmkdm=N253512&kch_id=1'
        jw._req(path, method='POST', data={'kch_id': '1'})

        self.assertEqual(len(recorder.calls), 1)
        call = recorder.calls[0]
        self.assertEqual(call['method'], 'POST')
        self.assertIn('gnmkdm=N253512', call['url'])
        self.assertIn('kch_id=1', call['url'])
        self.assertEqual(call['data'], {'kch_id': '1'})
        self.assertNotIn('gnmkdm=N253512', call.get('params') or {})

    def test_get_uses_params(self):
        jw = JW_Session()
        recorder = RecordingSession()
        jw.sess = recorder

        jw._req('/xtgl/index_initMenu.html', method='GET', data={'time': '1'})

        self.assertEqual(len(recorder.calls), 1)
        call = recorder.calls[0]
        self.assertEqual(call['method'], 'GET')
        self.assertEqual(call['params'], {'time': '1'})


class TimingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / 'record'
        self.log = self.folder / 'timing.jsonl'
        switch = patch.object(auth, '_RECORD_DIR', self.folder)
        switch.start()
        self.addCleanup(switch.stop)
        self.jw = JW_Session()
        self.jw.sess = RecordingSession()

    def rows(self, path):
        return [json.loads(line) for line in path.read_text('ascii').splitlines()]

    def test_off_and_exact_allowlist(self):
        self.jw._req(XK_INDEX)
        self.assertFalse(self.folder.exists())
        self.folder.mkdir()
        for path in ('/xtgl/login_slogin.html', '/xtgl/index_initMenu.html', XK_INDEX + '.extra'):
            self.jw._req(path)
        self.assertFalse(list(self.folder.iterdir()))
        paths = [XK_INDEX, XK_HEAD, XK_DISPLAY, XK_CLASSES,
                 '/xsxk/zzxkyzb_cxZzxkYzbChoosedDisplay.html', *XK_SELECT_CANDIDATES, XK_DROP]
        with patch.object(auth.time, 'time_ns', return_value=1234567890), \
             patch.object(auth.time, 'perf_counter_ns', side_effect=[100, 1250100] * len(paths)):
            for path in paths:
                self.jw._req(path + '?private=query', 'POST', {'secret': 'private'})
        self.assertEqual(len(self.jw.sess.calls), 4 + len(paths))
        self.assertEqual(self.rows(self.log), [
            dict(route=route, start_ms=1234, elapsed_ms=1.25, result='ok')
            for route in ('index', 'head', 'list', 'classes', 'selected', 'select', 'select', 'drop')
        ])

    def test_errors_and_failed_logging_preserve_outcome(self):
        self.folder.mkdir()
        response = requests.Response()
        response.status_code = 429
        errors = [requests.HTTPError('private', response=response), requests.Timeout('private')]
        self.jw.sess.get = Mock(side_effect=[*errors, FakeResponse('private'), errors[1]])
        for error in errors:
            with self.assertRaises(type(error)) as raised:
                self.jw._req(XK_CLASSES)
            self.assertIs(raised.exception, error)
        with patch.object(Path, 'open', side_effect=PermissionError):
            self.assertEqual(self.jw._req(XK_CLASSES), 'private')
            with self.assertRaises(requests.Timeout) as raised:
                self.jw._req(XK_CLASSES)
            self.assertIs(raised.exception, errors[1])
        self.assertEqual(self.jw.sess.get.call_count, 4)
        self.assertEqual([r['result'] for r in self.rows(self.log)], ['429', 'timeout'])
        self.assertNotIn('private', self.log.read_text('ascii'))

    def test_passive_response_signals(self):
        cases = [
            (429, 'private', '429'), (401, '', '401'), (403, '', '403'), (503, '', '5xx'),
            (200, '访问过于频繁，请稍后再试', 'frequent'),
            (200, '{"msg":"操作过频","id":"private"}', 'frequent'),
            (200, '系统繁忙', 'busy'), (200, '<p>请稍后再试</p>', 'busy'),
            (200, '<title>用户登录</title>' + 'x' * 9000, 'session'),
            (200, '{"tmpList":[{"name":"操作过于频繁，请稍后再试"}]}', 'ok'),
            (200, '<td>访问过于频繁，请稍后再试</td>', 'ok'),
        ]
        self.jw.sess.post = Mock()
        self.folder.mkdir()
        for code, body, expected in cases:
            with self.subTest(expected=expected):
                response = requests.Response()
                response.status_code = code
                response.encoding = 'utf-8'
                response._content = body.encode()
                response.headers['Retry-After'] = ' 12 ' if code == 429 else 'private'
                self.jw.sess.post.return_value = response
                if code >= 400:
                    with self.assertRaises(requests.HTTPError):
                        self.jw._req(XK_DISPLAY, 'POST')
                else:
                    self.assertEqual(self.jw._req(XK_DISPLAY, 'POST'), body)
                row = self.rows(self.log)[-1]
                self.assertEqual(row['result'], expected)
                if code == 429:
                    self.assertEqual(row['retry_after_s'], 12)
                else:
                    self.assertNotIn('retry_after_s', row)
        self.assertEqual(self.jw.sess.post.call_count, len(cases))
        self.assertEqual(len(self.rows(self.log)), len(cases))
        self.assertNotIn('private', self.log.read_text('ascii'))

    def test_class_shapes_only_for_class_requests(self):
        self.folder.mkdir()
        self.jw.sess.post = Mock()
        cases = [
            (XK_CLASSES, ' 0 ', 'denied'), (XK_CLASSES, '"0"', 'denied'),
            (XK_CLASSES, '[ ]', 'classes_empty'),
            (XK_CLASSES, '[{"name":"private"}]', 'classes_nonempty'),
            (XK_CLASSES, 'false', 'ok'), (XK_CLASSES, '"[]"', 'ok'),
            (XK_CLASSES, '"<p>0</p>"', 'ok'),
            (XK_CLASSES, '{"msg":"系统繁忙"}', 'busy'),
            (XK_DISPLAY, '0', 'ok'), (XK_DISPLAY, '[]', 'ok'),
        ]
        for parsed in (False, True):
            for route, body, expected in cases:
                response = requests.Response()
                response.status_code = 200
                response.encoding = 'utf-8'
                response._content = body.encode()
                self.jw.sess.post.return_value = response
                value = self.jw._req(route, 'POST', expect_json=parsed)
                self.assertEqual(value, json.loads(body) if parsed else body)
                self.assertEqual(self.rows(self.log)[-1]['result'], expected)
        self.assertEqual(self.jw.sess.post.call_count, 2 * len(cases))
        self.assertEqual(len(self.rows(self.log)), 2 * len(cases))
        self.assertNotIn('private', self.log.read_text('ascii'))

    def test_rotation_keeps_one_backup(self):
        self.folder.mkdir()
        with patch.object(auth, '_TIMING_LIMIT', 140):
            for path in (XK_INDEX, XK_HEAD, XK_DROP):
                self.jw._req(path)
        self.assertEqual(len(list(self.folder.iterdir())), 2)
        self.assertEqual(self.rows(self.folder / 'timing.1.jsonl')[0]['route'], 'head')
        self.assertEqual(self.rows(self.log)[0]['route'], 'drop')


if __name__ == '__main__':
    unittest.main()
