import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from course_grabber import courses
from tests.test_selection_term import prime_context


class MonitorPlanTests(unittest.TestCase):
    def setUp(self):
        self.session = SimpleNamespace(student_info={}, _req=Mock(return_value='{"flag":"1"}'))
        self.m = courses.CourseManager(self.session)
        self.refresh('第一阶段')
        self.m.add_course('C', kklxdm='10', choices=['B', 'A'])
        self.m._fetch_class_list = Mock(return_value={'classes': [
            {'jxb_id': cid, 'remaining': 1} for cid in ['X', 'A', 'B']
        ]})
        # Drive one poll at a time without starting background threads.
        threads = patch.object(courses.threading.Thread, 'start')
        threads.start()
        self.addCleanup(threads.stop)

    def refresh(self, label, number='1', opened=True):
        self.session.student_info.update(xklcmc=label, xklc=number)
        prime_context(self.m)
        if not opened:
            with self.m._task_lock:
                self.m._publish_selection(dict(self.m._selection_context, ready=False, open=False))

    def start(self, **kwargs):
        with patch.object(self.m, '_init_selection'):
            return self.m.start_monitoring(**kwargs)[0]

    def poll(self):
        return self.m._check_course('C', self.m._stop_events['C'])

    def test_wait_then_choose_in_user_order(self):
        self.assertTrue(self.start())
        self.poll()
        self.m._fetch_class_list.assert_not_called()
        self.session._req.assert_not_called()
        self.refresh('第二阶段', '2', opened=False)
        self.poll()
        self.m._fetch_class_list.assert_not_called()
        self.refresh('第二阶段', '2')
        self.assertTrue(self.poll()['grabbed'])
        self.m._fetch_class_list.assert_called_once()
        self.assertEqual(self.m._fetch_class_list.call_args.kwargs['kklxdm'], '10')
        self.session._req.assert_called_once()
        self.assertEqual(self.session._req.call_args.kwargs['data']['jxb_ids'], 'B')

    def test_no_unselected_class_or_empty_list_fallback(self):
        self.refresh('第二阶段')
        self.assertTrue(self.start())
        self.m._fetch_class_list.return_value['classes'][1]['remaining'] = 0
        self.m._fetch_class_list.return_value['classes'].pop()
        self.poll()
        self.session._req.assert_not_called()
        for choices in ([], [''], ['A', 'A'], 'A'):
            self.assertFalse(self.m.add_course('other', choices=choices)[0])

    def test_round_changes_during_query(self):
        self.refresh('第二阶段')
        self.assertTrue(self.start())

        def change(*args, **kwargs):
            self.refresh('第二阶段', '3')
            return {'classes': [{'jxb_id': 'A', 'remaining': 1}]}

        self.m._fetch_class_list.side_effect = change
        self.poll()
        self.session._req.assert_not_called()
        self.assertTrue(self.m._stop_events['C'].is_set())

    def test_gate_rechecks_authority(self):
        def fail():
            with patch.object(self.m, '_xk_req', return_value=(False, None, 'network')):
                self.m._init_selection(force=True)

        for invalidate in (lambda: self.refresh('第二阶段', '3'),
                           lambda: self.refresh('第二阶段', opened=False),
                           lambda: setattr(self.session, 'username', 'other'), fail):
            with self.subTest(invalidate=invalidate):
                self.refresh('第二阶段')
                self.assertTrue(self.start())
                with patch.object(courses, 'xk_gate') as gate:
                    gate.return_value.__enter__.side_effect = invalidate
                    self.poll()
                    gate.assert_called_once_with(urgent=True)
                self.session._req.assert_not_called()
                self.assertFalse(self.m._writes)
                self.m.stop_monitoring()

    def test_confirmation_expires_and_is_consumed_once(self):
        self.refresh('不明轮次')
        self.assertFalse(self.start())
        gen = self.m._selection_generation
        with patch.object(self.m, '_now', return_value=self.m._selection_context['started'] + 30):
            self.assertFalse(self.start(confirmation=gen))
        self.assertFalse(self.start(confirmation=gen))
        self.refresh('不明轮次')
        self.assertFalse(self.start())
        gen = self.m._selection_generation
        self.assertTrue(self.start(confirmation=gen))
        self.assertFalse(self.start(confirmation=gen))
        self.assertTrue(self.poll()['grabbed'])
        self.session._req.assert_called_once()
