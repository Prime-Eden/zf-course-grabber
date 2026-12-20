import sys
import threading
import unittest
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, 'course_grabber')
import app
from auth import JW_Session


class HeartbeatTests(unittest.TestCase):
    def setUp(self):
        self.workers = []

        def defer(target, args, daemon):
            self.workers.append(lambda: target(*args))
            return Mock()

        self.jw = self.login()
        threads = patch('auth.threading.Thread', side_effect=defer)
        threads.start()
        self.addCleanup(threads.stop)
        self.jw.start_heartbeat()

    def login(self):
        jw = JW_Session()
        jw.logged_in = True
        jw._req = Mock(return_value='menu')
        return jw

    def tick(self, worker):
        # 每个已创建的线程最多走完一个周期，不实际等待或联网。
        with patch.object(threading.Event, 'wait', side_effect=[False, True]):
            self.workers[worker]()

    def test_replace_login(self):
        new = self.login()
        new.start_heartbeat()
        with patch.dict(app.sessions, {}), app.app.test_request_context():
            app._install_manager(self.jw)
            app._install_manager(new)
            self.tick(0)
            self.tick(1)
            self.assertEqual((self.jw._req.call_count, new._req.call_count), (0, 1))

    def test_late_monitor_start_after_replacement(self):
        with patch.dict(app.sessions, {}), app.app.test_request_context(json={}):
            app._install_manager(self.jw)
            _, manager = app._cm()
            manager.risk_accepted = True

            def replace(*args, **kwargs):
                app._install_manager(self.login())
                return True, 'started'

            manager.start_monitoring = replace
            app.api_monitor_start()
            self.assertFalse(self.jw._heartbeat_running)
            self.assertEqual(len(self.workers), 1)

    def test_restart(self):
        self.jw.stop_heartbeat()
        self.jw.start_heartbeat()
        self.jw.start_heartbeat()
        self.assertEqual(len(self.workers), 2)
        self.tick(0)
        self.tick(1)
        self.assertEqual(self.jw._req.call_count, 1)

    def test_late_expiry_cannot_stop_restart(self):
        def restart(path):
            self.jw.stop_heartbeat()
            self.jw.start_heartbeat()
            return '用户登录'

        self.jw._req.side_effect = restart
        self.tick(0)
        self.assertTrue(self.jw.logged_in)
        self.assertTrue(self.jw._heartbeat_running)

    def test_expired_feedback_without_new_request(self):
        self.jw._req.return_value = '用户登录'
        self.tick(0)
        with patch.dict(app.sessions, {}), app.app.test_request_context():
            app._install_manager(self.jw)
            for route in (app.api_health, app.api_status):
                result = route().get_json()
                self.assertFalse(result['logged_in'])
                self.assertEqual(result['error_kind'], 'session')
            self.assertIn('writes', result)
        self.assertFalse(self.jw._heartbeat_running)
        self.assertEqual(self.jw._req.call_count, 1)

    def test_only_401_expires_session(self):
        def error(code):
            response = requests.Response()
            response.status_code = code
            return requests.HTTPError(response=response)

        self.jw._req.side_effect = [requests.Timeout(), error(429), error(401)]
        with patch.object(threading.Event, 'wait', side_effect=[False] * 3 + [True]):
            self.workers[0]()
        self.assertEqual(self.jw._req.call_count, 3)
        self.assertFalse(self.jw.logged_in)
        self.assertFalse(self.jw._heartbeat_running)
