import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
import auth
import diagnostics


class BrowserDiagnosticsTests(unittest.TestCase):
    def test_disabled_does_not_create_switch(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'record'
            with patch.object(auth, '_RECORD_DIR', folder):
                diagnostics.record_browser_timing('queue', 1)
            self.assertFalse(folder.exists())

    def test_fixed_stages_and_shared_rotation(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            with patch.object(auth, '_RECORD_DIR', folder), \
                    patch.object(diagnostics.time, 'monotonic', return_value=12.5), \
                    patch.object(diagnostics.time, 'time_ns', return_value=20000000000):
                for stage in ('queue', 'classes', 'detect_click', 'receipt'):
                    diagnostics.record_browser_timing(stage, 12)
                diagnostics.record_browser_timing('private-url', 12)
                diagnostics.record_browser_timing('queue', float('nan'))
                diagnostics.record_browser_timing('queue', 13)
                diagnostics.record_browser_timing('receipt', 12, 'private-error')
            rows = [json.loads(line) for line in (folder / 'timing.jsonl').read_text().splitlines()]
            self.assertEqual(len(rows), 5)
            self.assertEqual([r['route'] for r in rows[:4]],
                             ['browser_queue', 'browser_classes', 'browser_detect_click', 'browser_receipt'])
            self.assertTrue(all(r['elapsed_ms'] == 500 and r['start_ms'] == 19500 for r in rows))
            self.assertEqual(rows[-1]['result'], 'error')
            self.assertNotIn('private', (folder / 'timing.jsonl').read_text())
            with patch.object(auth, '_RECORD_DIR', folder), patch.object(auth, '_TIMING_LIMIT', 1):
                diagnostics.record_browser_timing('queue', 0)
            self.assertTrue((folder / 'timing.1.jsonl').exists())

    def test_record_failure_does_not_escape(self):
        with patch.object(auth, '_RECORD_DIR') as directory:
            directory.is_dir.side_effect = OSError('private-error')
            self.assertIsNone(diagnostics.record_browser_timing('queue', 0))

    def test_startup_checks_only_local_dependencies_and_state(self):
        session = auth.JW_Session()
        with patch.object(diagnostics.importlib.util, 'find_spec', return_value=None), \
                patch.object(diagnostics.shutil, 'which', return_value=None), \
                patch.dict(diagnostics.os.environ, {}, clear=True), \
                patch.object(session.sess, 'get') as get, patch.object(session.sess, 'post') as post:
            self.assertEqual(session.browser_startup_check(),
                             dict(session_ready=False, playwright=False, edge=False))
            session.logged_in = True
            with patch.object(diagnostics.importlib.util, 'find_spec', return_value=object()), \
                    patch.object(diagnostics.shutil, 'which', return_value='local-edge'):
                self.assertEqual(session.browser_startup_check(),
                                 dict(session_ready=True, playwright=True, edge=True))
            get.assert_not_called()
            post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
