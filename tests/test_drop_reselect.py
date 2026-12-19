import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from course_grabber import courses


class DropReselectTests(unittest.TestCase):
    def setUp(self):
        self.request = Mock()
        self.fresh_manager()
        self.gate = patch.object(courses, 'xk_gate')
        self.gate.start()
        self.addCleanup(self.gate.stop)

    def fresh_manager(self):
        self.manager = courses.CourseManager(SimpleNamespace(student_info={}, _req=self.request))

    def select(self, cls='J1', xqm='3', stop_event=None):
        return self.manager._submit_select('C1', {'jxb_id': cls}, '2026', xqm,
                                           stop_event=stop_event)

    def join(self, thread):
        thread.join(3)
        self.assertFalse(thread.is_alive())

    def add_course(self):
        self.manager._categories = [{'kklxdm': '10'}]
        self.manager.add_course('C1', kklxdm='10')

    def test_successful_drop_allows_new_manual_selection(self):
        self.request.side_effect = ['{"flag":"1"}', '1', '{"flag":"1"}']
        first = self.select(xqm='1')
        self.assertTrue(self.manager.drop_course('J1', 'C1')['ok'])
        second = self.select()
        self.assertEqual(second['flag'], '1')
        self.assertNotEqual(first['write_id'], second['write_id'])
        self.assertEqual(self.request.call_count, 3)

    def test_unknown_and_unsuccessful_drop_never_release(self):
        for select_reply, drop_reply in (
            (TimeoutError(), '1'),
            ('{"flag":"1"}', '0'),
            ('{"flag":"1"}', TimeoutError()),
            ('{"flag":"1"}', '{}'),
        ):
            with self.subTest(select_reply=select_reply, drop_reply=drop_reply):
                self.fresh_manager()
                self.request.reset_mock()
                self.request.side_effect = [select_reply, drop_reply]
                self.select()
                self.manager.drop_course('J1', 'C1')
                self.assertTrue(self.select()['outcome_unknown'])
                self.assertEqual(self.request.call_count, 2)

    def test_wrong_or_missing_identity_never_releases(self):
        for selected_class, dropped_class, info, course in (
            ('J1', 'J2', {}, 'C1'),
            ('J1', '', {}, 'C1'),
            ('', '', {}, 'C1'),
            ('J1', ['J1'], {}, 'C1'),
            ('J1,J2', 'J1,J2', {}, 'C1'),
            ('J1', 'J1', {'xkxnm': '2027'}, 'C1'),
            ('J1', 'J1', {'xkxqm': '12'}, 'C1'),
            ('J1', 'J1', {'xkxqm': '1'}, 'C1'),
            ('J1', 'J1', {'xkxqm': None}, 'C1'),
            ('J1', 'J1', {}, 'C2'),
        ):
            with self.subTest(selected_class=selected_class, dropped_class=dropped_class, info=info):
                self.fresh_manager()
                self.manager.session.student_info = info
                self.request.reset_mock()
                self.request.side_effect = ['{"flag":"1"}', '1']
                self.select(cls=selected_class)
                self.assertTrue(self.manager.drop_course(dropped_class, course)['ok'])
                self.assertTrue(self.select()['outcome_unknown'])
                self.assertEqual(self.request.call_count, 2)

    def test_drop_during_pending_or_sent_selection_cannot_release(self):
        for state in ('pending', 'sent'):
            with self.subTest(state=state):
                self.fresh_manager()
                self.request.reset_mock()
                entered, release = threading.Event(), threading.Event()
                original = self.manager._send_select
                def wait():
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError('selection not released')
                def send(*args, **kwargs):
                    if state == 'pending':
                        wait()
                    return original(*args, **kwargs)
                def request(path, **kwargs):
                    if path == self.manager._select_url:
                        if state == 'sent':
                            wait()
                        return '{"flag":"1"}'
                    return '1'
                self.request.side_effect = request
                with patch.object(self.manager, '_send_select', side_effect=send):
                    thread = threading.Thread(target=self.select)
                    self.addCleanup(release.set)
                    thread.start()
                    self.assertTrue(entered.wait(3))
                    self.assertEqual(self.manager.get_status()['writes'][0]['state'], state)
                    self.assertTrue(self.manager.drop_course('J1', 'C1')['ok'])
                    release.set()
                    self.join(thread)
                self.assertTrue(self.select()['outcome_unknown'])
                self.assertEqual(self.request.call_count, 2)

    def test_late_drop_receipt_cannot_release_new_write(self):
        entered, release = threading.Event(), threading.Event()
        self.request.return_value = '{"flag":"1"}'
        self.select()
        def request(path, **kwargs):
            if path != self.manager._select_url and threading.current_thread() is old:
                entered.set()
                if not release.wait(3):
                    raise AssertionError('drop not released')
            return '{"flag":"1"}' if path == self.manager._select_url else '1'
        self.request.side_effect = request
        old = threading.Thread(target=self.manager.drop_course, args=('J1', 'C1'))
        self.addCleanup(release.set)
        old.start()
        self.assertTrue(entered.wait(3))
        self.assertTrue(self.manager.drop_course('J1', 'C1')['ok'])
        new_write = self.select()
        self.assertEqual(new_write['flag'], '1')
        release.set()
        self.join(old)
        self.assertEqual(self.manager.get_status()['writes'][0]['write_id'], new_write['write_id'])
        self.assertTrue(self.select()['outcome_unknown'])
        self.assertEqual(self.request.call_count, 4)

    def test_old_auto_query_cannot_reselect_until_explicit_start(self):
        self.add_course()
        self.request.side_effect = ['{"flag":"1"}', '1', '{"flag":"1"}']
        self.select()
        entered, release = threading.Event(), threading.Event()
        classes = {'classes': [{'jxb_id': 'J1', 'remaining': 1, 'is_full': False}]}
        def fetch(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError('query not released')
            return classes
        self.manager._fetch_class_list = Mock(side_effect=fetch)
        with patch.object(courses.random, 'uniform', return_value=0):
            self.manager.start_task('C1')
            old = self.manager._threads['C1']
            self.addCleanup(release.set)
            self.assertTrue(entered.wait(3))
            old_event = self.manager._stop_events['C1']
            self.assertTrue(self.manager.drop_course('J1', 'C1')['ok'])
            self.assertTrue(old_event.is_set())
            release.set()
            self.join(old)
            self.assertEqual(self.request.call_count, 2)
            self.manager._fetch_class_list.side_effect = None
            self.manager._fetch_class_list.return_value = classes
            self.manager.start_task('C1')
            self.join(self.manager._threads['C1'])
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.manager.tasks['C1'].status, courses.TaskStatus.SUCCESS)

    def test_drop_invalidates_start_still_initializing(self):
        self.add_course()
        self.request.side_effect = ['{"flag":"1"}', '1']
        self.select()
        self.manager._init_selection = Mock(side_effect=lambda: self.manager.drop_course('J1', 'C1'))
        self.assertFalse(self.manager.start_monitoring()[0])
        self.assertEqual(self.manager._threads, {})
        self.assertEqual(self.request.call_count, 2)

    def test_status_does_not_expose_teaching_class(self):
        self.request.return_value = '{"flag":"1"}'
        self.select(cls='private-class-identity')
        self.assertNotIn('private-class-identity', str(self.manager.get_status()))


if __name__ == '__main__':
    unittest.main()
