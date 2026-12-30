import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

from course_grabber import auth


class PortalLoginTests(unittest.TestCase):
    def setUp(self):
        self.jw = auth.JW_Session()
        self.jw._save_session = Mock()
        self.jw.start_heartbeat = Mock()
        self.portal = auth.requests.Session()
        session = patch.object(auth.requests, 'Session', return_value=self.portal)
        session.start()
        self.addCleanup(session.stop)
        self.entry = Mock(status_code=302, headers={'Location': 'https://ca.hzcu.edu.cn/cas/login'})
        self.form = Mock(status_code=200, text='统一身份认证<form id="fm1" action="/cas/login">')
        self.portal.get = Mock(side_effect=[self.entry, self.form, Mock(
            status_code=200, is_redirect=False, url=auth.BASE_URL + '/index', text='教务首页')])
        self.portal.post = Mock(return_value=Mock(
            status_code=302, headers={'Location': auth.BASE_URL + '/sso/ddlogin?ticket=demo'}))

    def test_portal_only_transfers_academic_cookies(self):
        self.portal.cookies.set('JSESSIONID', 'sample', domain='ijw.hzcu.edu.cn')
        self.portal.cookies.set('portal', 'sample', domain='.hzcu.edu.cn')
        self.assertTrue(self.jw.login_by_cas('demo', 'sample'), self.jw._login_error)
        self.assertEqual(list(self.jw.sess.cookies.keys()), ['JSESSIONID'])
        self.assertEqual(len(self.jw._save_session.call_args.args[0]), 1)
        self.assertNotEqual(self.portal.post.call_args.kwargs['data']['password'], 'sample')
        self.jw.start_heartbeat.assert_called_once()

    def test_routes_do_not_fall_back_to_another_login(self):
        sys.path.insert(0, str(Path(auth.__file__).parent))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app
        client = app.app.test_client()
        with patch.object(app, 'JW_Session') as factory, patch.object(app, '_install_manager') as install:
            jw = factory.return_value
            jw.login_by_cas.return_value = False
            jw._login_error = '统一身份认证拒绝登录'
            body = dict(username='demo', password='sample')
            self.assertFalse(client.post('/api/login/cas', json=body).get_json()['ok'])
            jw.login_by_requests.assert_not_called()
            install.assert_not_called()
            self.assertTrue(client.post('/api/login', json=body).get_json()['ok'])
            jw.login_by_cas.assert_called_once()
            jw.login_by_requests.assert_called_once()
            install.assert_called_once_with(jw)

    def test_rejects_external_form_before_submission(self):
        self.form.text = self.form.text.replace('/cas/login', 'https://example.invalid/cas/login')
        self.assertFalse(self.jw.login_by_cas('demo', 'sample'))
        self.portal.post.assert_not_called()
        self.jw._save_session.assert_not_called()

    def test_rejects_external_callback(self):
        self.portal.post.return_value.headers['Location'] = 'https://example.invalid/?ticket=demo'
        self.assertFalse(self.jw.login_by_cas('demo', 'sample'))
        self.assertEqual(self.portal.get.call_count, 2)
        self.jw.start_heartbeat.assert_not_called()
