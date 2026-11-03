import sys
import unittest

sys.path.insert(0, 'course_grabber')

from auth import JW_Session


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


if __name__ == '__main__':
    unittest.main()
