import unittest
from unittest.mock import Mock, patch

import run


class DesktopLauncherTests(unittest.TestCase):
    def setUp(self):
        probe = patch.object(run.socket, 'socket')
        self.bind = probe.start().return_value.__enter__.return_value.bind
        self.bind.side_effect = OSError()
        self.addCleanup(probe.stop)
        connection = patch.object(run, 'HTTPConnection')
        self.conn = connection.start().return_value
        self.addCleanup(connection.stop)
        self.response = self.conn.getresponse.return_value
        self.response.status = 200

    def test_already_running_opens_browser_only(self):
        self.response.read.return_value = '<title>课序 · 选课助手</title>'.encode()
        with patch.object(run.webbrowser, 'open', return_value=True) as browser:
            run.desktop(Mock(), Mock())
            browser.assert_called_once_with(run.URL)
        self.conn.close.assert_called_once()

    def test_rejects_unrelated_service(self):
        self.response.read.return_value = b'<title>Another app</title>'
        with patch.object(run.webbrowser, 'open') as browser:
            with self.assertRaisesRegex(RuntimeError, '端口'):
                run.desktop(Mock(), Mock())
            browser.assert_not_called()

    def test_no_listener_and_unresponsive_listener(self):
        self.bind.side_effect = None
        self.assertFalse(run.existing_service())
        self.conn.request.assert_not_called()
        self.bind.side_effect = OSError()
        self.conn.request.side_effect = TimeoutError()
        with self.assertRaisesRegex(RuntimeError, '响应'):
            run.existing_service()

    def test_browser_failure_shows_manual_url(self):
        with patch.object(run.webbrowser, 'open', return_value=False):
            with self.assertRaisesRegex(RuntimeError, '127.0.0.1'):
                run.open_page()
