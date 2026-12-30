import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

from course_grabber import courses
from tests.test_selection_term import inputs, prime_monitor


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.request = Mock(return_value='{"flag":"1"}')
        self.m = courses.CourseManager(SimpleNamespace(student_info={}, _req=self.request))
        prime_monitor(self.m)
        self.available = {'classes': [dict(jxb_id='J', remaining=1)]}
        self.m._fetch_class_list = Mock(return_value=self.available)
        gate = patch.object(courses, 'xk_gate')
        gate.start()
        self.addCleanup(gate.stop)

    def add(self, ids, limit=1, group='G'):
        for cid in ids:
            self.assertTrue(self.m.add_course(cid, kklxdm='10', group_id=group, group_limit=limit)[0])
            self.m.tasks[cid].status = courses.TaskStatus.RUNNING
            self.m._stop_events[cid] = courses.MonitorRun('offline', '2', None)

    def poll(self, cid):
        return self.m._check_course(cid, self.m._stop_events[cid])

    def test_three_choose_one_and_five_choose_two(self):
        for ids, limit in [('ABC', 1), ('DEFGH', 2)]:
            self.add(ids, limit, ids)
            barrier = threading.Barrier(len(ids))
            def read(*args, **kwargs):
                barrier.wait(3)
                return self.available
            self.m._fetch_class_list.side_effect = read
            with ThreadPoolExecutor(len(ids)) as pool:
                results = list(pool.map(self.poll, ids))
            self.assertEqual(sum(r['grabbed'] for r in results), limit)
            self.assertEqual(sum(self.m._stop_events[i].is_set() for i in ids), len(ids) - limit)
            self.assertEqual(self.request.call_count, limit)
            self.request.reset_mock()

    def test_pending_unknown_restart_and_independent_courses(self):
        self.add('ABC')
        self.add('D', group='other')
        self.add('E', 0, '')
        entered, release = threading.Event(), threading.Event()
        def send(*args, **kwargs):
            entered.set()
            release.wait(3)
            raise TimeoutError
        self.request.side_effect = send
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.poll, 'A')
            try:
                self.assertTrue(entered.wait(1))
                self.m.remove_course('A')
                self.assertFalse(self.m.add_course('A', group_id='other', group_limit=1)[0])
                self.assertFalse(self.poll('B')['grabbed'])
                self.assertEqual(self.request.call_count, 1)
            finally:
                release.set()
            pending.result(2)
        self.assertTrue(self.m._stop_events['C'].is_set())
        self.request.side_effect = None
        self.assertTrue(self.poll('D')['grabbed'])
        self.assertTrue(self.poll('E')['grabbed'])
        self.m.stop_monitoring()
        items = [dict(course_id='B', kklxdm='10', group_id='G', group_limit=1)]
        self.assertTrue(self.m.restore_plan(self.m._selection_context, items)[0])
        self.assertFalse(self.m.start_task('B'))
        self.assertEqual(self.m._submit_select('B', {'jxb_id': 'J'})['err'], 'group')
        self.assertEqual(self.request.call_count, 3)

    def test_cancel_before_send_releases_only_this_reservation(self):
        self.add('AB')
        def cancel():
            self.assertEqual(self.m._submit_select('B', {'jxb_id': 'J'})['err'], 'group')
            self.m.stop_task('A')
        with patch.object(courses, 'xk_gate') as gate:
            gate.return_value.__enter__.side_effect = cancel
            self.assertFalse(self.poll('A')['grabbed'])
        self.request.assert_not_called()
        self.assertFalse(self.m._writes)
        self.assertTrue(self.poll('B')['grabbed'])
        self.request.assert_called_once()

    def test_success_survives_removal_but_not_term_change(self):
        self.add('AB')
        self.assertTrue(self.poll('A')['grabbed'])
        self.m.remove_course('A')
        self.assertFalse(self.m.start_task('B'))
        self.assertFalse(self.m.add_course('A', group_id='G', group_limit=2)[0])
        self.m.remove_course('B')
        prime_monitor(self.m, ('2026', '12'))
        self.add('B')
        self.assertTrue(self.poll('B')['grabbed'])
        self.assertEqual(self.request.call_count, 2)

    def test_ready_priority_and_definite_failure(self):
        self.add('ABC')
        self.request.side_effect = ['{"flag":"0"}', '{"flag":"1"}']
        submit = self.m._submit_select
        def race(cid, *args, **kwargs):
            if cid == 'A':
                self.assertFalse(self.poll('B')['grabbed'])
                self.request.assert_not_called()
            return submit(cid, *args, **kwargs)
        with patch.object(self.m, '_submit_select', side_effect=race):
            self.assertFalse(self.poll('A')['grabbed'])
        self.assertTrue(self.poll('C')['grabbed'])
        self.assertEqual([c.kwargs['data']['kch_id'] for c in self.request.call_args_list], ['A', 'C'])


class MonitorPlanTests(unittest.TestCase):
    def setUp(self):
        self.session = SimpleNamespace(username='offline', student_info={}, _req=Mock(return_value='{"flag":"1"}'))
        self.m = courses.CourseManager(self.session)
        self.m.risk_accepted = True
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
        index = inputs(xkxnm='2026', xkxqm='3', iskxk='1') + (
            """<a role="tab" onclick="queryCourse(this,'10','K')">Test</a>""")
        head = inputs(xklcmc=label, xklc=number, rwlx='1', isinxksj='1' if opened else '0')
        with patch.object(self.m, '_xk_req', side_effect=[(True, index, ''), (True, head, '')]):
            self.m._init_selection(force=True)

    def start(self, **kwargs):
        with patch.object(self.m, '_init_selection'):
            return self.m.start_monitoring(**kwargs)[0]

    def poll(self):
        return self.m._check_course('C', self.m._stop_events['C'])

    def closed_entry(self):
        with patch.object(self.m, '_xk_req', return_value=(True, courses.NODATA_MESSAGE, '')):
            self.m._init_selection(force=True)

    def prepare_closed(self):
        self.m.remove_course('C')
        self.m.xnm = self.m.xqm = ''
        self.closed_entry()
        self.m.risk_accepted = False
        self.session.logged_in = True
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app
        client = app.app.test_client()
        with patch.object(app, '_cm', return_value=(self.session, self.m)):
            owner = client.get('/api/tasks').get_json()['owner']
            item = dict(course_id='C', mode='ordered', kklxdm='10', choices=['B', 'A'])
            plan = dict(owner=owner, xnm='2026', xqm='3', task_ids=[], items=[item])
            def prepare(**updates):
                return client.post('/api/tasks/prepare', json={**plan, **updates}).get_json()['ok']
            self.assertFalse(prepare(owner='other'))
            self.assertFalse(prepare(items=[item, dict(course_id='D', mode='any', kklxdm='10')]))
            self.assertFalse(self.m.tasks)
            self.assertTrue(prepare())
            self.assertFalse(prepare())
            self.assertTrue(client.get('/api/tasks').get_json()['tasks'][0]['prepared'])
        self.assertFalse(self.m._threads)
        self.assertFalse(self.start())
        self.m.risk_accepted = True
        with patch.object(self.m, '_xk_req', return_value=(True, courses.NODATA_MESSAGE, '')):
            ok, msg = self.m.start_monitoring('2', displayed=('2026', '3', [self.m.tasks['C'].task_id]))
            self.assertTrue(ok, msg)
        self.closed_entry()
        self.assertEqual(self.m.get_status()['tasks'][0]['waiting_phase'], '2')
        self.poll()
        self.m._fetch_class_list.assert_not_called()
        self.session._req.assert_not_called()

    def test_confirmed_append_preserves_original_run(self):
        self.refresh('第二阶段', '2')
        self.assertTrue(self.start())
        original = self.m._stop_events['C']
        self.m.add_course('D', kklxdm='10')
        ids = [t.task_id for t in self.m.tasks.values()]
        displayed = ('2026','3',ids)
        self.assertFalse(self.m.append_monitor(ids[-1], '3', displayed)[0])
        self.assertFalse(self.m.append_monitor(ids[-1], '2', ('2026','3',ids[:1]))[0])
        self.assertTrue(self.m.append_monitor(ids[-1], '2', displayed)[0])
        self.assertIs(self.m._stop_events['C'], original)
        self.assertFalse(original.is_set())
        self.assertFalse(self.m.append_monitor(ids[-1], '2', displayed)[0])

    def test_prepare_appends_without_replacing_existing_task(self):
        before = self.m.tasks['C']
        item = dict(course_id='D', kklxdm='10', target_jxb_id='J')
        self.assertFalse(self.m.prepare_plan(('2026', '3'), [item], [999])[0])
        self.assertTrue(self.m.prepare_plan(('2026', '3'), [item], [before.task_id])[0])
        self.assertIs(self.m.tasks['C'], before)
        self.assertEqual(self.m.tasks['D'].target_jxb_id, 'J')
        self.assertFalse(self.m._threads)

    def test_prepared_waits_for_matching_opening(self):
        self.prepare_closed()
        self.refresh('第二阶段', '2')
        self.assertTrue(self.poll()['grabbed'])
        self.assertEqual(self.session._req.call_args.kwargs['data']['jxb_ids'], 'B')

    def test_prepared_stop_cancels_wait(self):
        self.prepare_closed()
        self.m.stop_monitoring()
        self.refresh('第二阶段', '2')
        self.assertFalse(self.poll()['grabbed'])
        self.session._req.assert_not_called()

    def test_prepared_wrong_semester_cancels_wait(self):
        self.prepare_closed()
        with patch.object(self.m, '_xk_req', return_value=(True, inputs(xkxnm='2026', xkxqm='12', iskxk='0'), '')):
            self.m._init_selection(force=True)
        self.assertTrue(self.m._stop_events['C'].is_set())
        self.session._req.assert_not_called()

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

    def test_closure_revokes_active_run_even_if_same_round_reopens(self):
        self.refresh('第二阶段')
        self.assertTrue(self.start())
        self.refresh('第二阶段', opened=False)
        self.refresh('第二阶段')
        self.poll()
        self.assertTrue(self.m._stop_events['C'].is_set())
        self.m._fetch_class_list.assert_not_called()
        self.session._req.assert_not_called()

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

    def test_atomic_group_restore_and_order(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app
        client = app.app.test_client()
        with patch.object(app, '_cm', return_value=(self.session, self.m)):
            snapshot = client.get('/api/tasks').get_json()
            base = dict(owner=snapshot['owner'], xnm='2026', xqm='3', generation=snapshot['term']['generation'])
            items = [dict(course_id=cid, mode='any', group_id='G', group_limit=2) for cid in 'BAC']
            self.assertTrue(client.post('/api/tasks/restore', json=dict(base, items=items)).get_json()['ok'])
            saved = client.get('/api/tasks').get_json()['tasks']
            self.assertEqual([(t['course_id'], t['group_id'], t['group_limit']) for t in saved],
                             [(cid, 'G', 2) for cid in 'BAC'])
            self.assertFalse(self.m._threads)
            for change in [dict(group_limit=v) for v in (1, True, 0, 11, '2', 2.0)] + [
                    dict(group_id=''), dict(group_id=[]), dict(group_id='x'*33)]:
                bad = items[:2] + [{**items[2], **change}]
                self.assertFalse(client.post('/api/tasks/restore', json=dict(base, items=bad)).get_json()['ok'])
                self.assertEqual(client.get('/api/tasks').get_json()['tasks'], saved)
            self.assertFalse(client.post('/api/tasks/add', json=dict(base, course_id='D', mode='any',
                                                                     group_id='G', group_limit=1)).get_json()['ok'])
            self.session._req.assert_not_called()

    def test_restore_is_scoped_and_cannot_import_authority(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app
        client = app.app.test_client()
        with patch.object(app, '_cm', return_value=(self.session, self.m)):
            self.m.risk_accepted = False
            self.m._writes[('2026', '3', 'C')] = {'state': 'unknown', 'write_id': 1}
            snapshot = client.get('/api/tasks').get_json()
            plan = dict(owner=snapshot['owner'], xnm='2026', xqm='3',
                        generation=snapshot['term']['generation'],
                        items=[dict(course_id='C', mode='ordered', choices=['B', 'A'], interval=3,
                                    status='running', risk_accepted=True, kklxdm='10')])
            for change in (dict(owner='other'), dict(xqm='12'), dict(generation=0),
                           dict(items=[dict(course_id='C', mode='ordered', choices=[])]),
                           dict(items=[dict(course_id='C', mode='any', interval=-1)]),
                           dict(items=[dict(course_id='C')])):
                self.assertFalse(client.post('/api/tasks/restore', json={**plan, **change}).get_json()['ok'])
            self.assertTrue(client.post('/api/tasks/restore', json=plan).get_json()['ok'])
            self.assertEqual(self.m.tasks['C'].choices, ('B', 'A'))
            self.assertEqual(self.m.tasks['C'].interval, 3)
            self.assertEqual(self.m.tasks['C'].status, courses.TaskStatus.IDLE)
            self.assertFalse(self.m.risk_accepted)
            self.assertFalse(self.m._threads)
            self.m.risk_accepted = True
            self.session.start_heartbeat = Mock()
            start = dict(owner=plan['owner'], xnm='2026', xqm='3', phase='2',
                         task_ids=[snapshot['tasks'][0]['task_id']])
            self.assertFalse(client.post('/api/monitor/start', json=start).get_json()['ok'])
            start['task_ids'] = [self.m.tasks['C'].task_id]
            with patch.object(self.m, '_init_selection'):
                self.assertTrue(client.post('/api/monitor/start', json=start).get_json()['ok'])
            self.poll()
            self.m._fetch_class_list.assert_not_called()
            self.assertTrue(self.m._submit_select('C', {'jxb_id': 'B'})['outcome_unknown'])
            self.session._req.assert_not_called()

    def test_phase_suggestion_does_not_authorize_submission(self):
        for label, number, expected in [('第二阶段', '1', '2'), ('第3轮', '3', '3'),
                                        ('第2轮', '3', None), ('未知', '2', None)]:
            self.refresh(label, number)
            self.assertEqual(self.m._term_info()['suggested_phase'], expected)
        self.refresh('第2轮', '2')
        self.assertEqual(self.m._term_info()['suggested_phase'], '2')
        self.m.risk_accepted = False
        plan = ('2026', '3', [self.m.tasks['C'].task_id])
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app
        with patch.object(app, '_cm', return_value=(self.session, self.m)):
            client = app.app.test_client()
            body = dict(owner=app._plan_owner(self.m), xnm=plan[0], xqm=plan[1], task_ids=plan[2], phase='2')
            preview = client.post('/api/monitor/review', json=body).get_json()
        self.assertIn('第2轮', preview['round_hint'])
        self.assertFalse(self.m.risk_accepted)
        self.assertFalse(self.m._stop_events)
        self.session._req.assert_not_called()
        self.m.risk_accepted = True
        self.assertTrue(self.start(confirmation=preview['confirmation'], displayed=plan))
        self.assertTrue(self.poll()['grabbed'])

    def test_review_cannot_authorize_a_new_round(self):
        self.refresh('第2轮', '2')
        plan = ('2026', '3', [self.m.tasks['C'].task_id])
        preview = self.m.review_monitor('2', plan)
        self.refresh('第3轮', '3')
        self.assertFalse(self.start(confirmation=preview['confirmation'], displayed=plan))
        self.assertFalse(self.m._stop_events)

    def test_confirmation_expires_and_is_consumed_once(self):
        self.refresh('不明轮次')
        self.assertFalse(self.start())
        gen = self.m._phase_prompt[3]
        with patch.object(self.m, '_now', return_value=self.m._selection_context['started'] + 30):
            self.assertFalse(self.start(confirmation=gen))
        self.assertFalse(self.start(confirmation=gen))
        self.refresh('不明轮次')
        self.assertFalse(self.start())
        gen = self.m._phase_prompt[3]
        self.assertTrue(self.start(confirmation=gen))
        self.assertFalse(self.start(confirmation=gen))
        self.assertTrue(self.poll()['grabbed'])
        self.session._req.assert_called_once()

    def test_confirmed_round_continues_after_full_class_and_entry_refresh(self):
        self.refresh('第2轮', '2')
        self.assertFalse(self.start())
        self.assertTrue(self.start(confirmation=self.m._phase_prompt[3]))
        run = self.m._stop_events['C']
        classes = self.m._fetch_class_list.return_value['classes']
        for row in classes:
            row['remaining'] = 0

        def wait(_):
            if self.m.tasks['C'].attempt_count == 1:
                self.refresh('第2轮', '2')
                classes[2]['remaining'] = 1
            return run.is_set() or self.m.tasks['C'].attempt_count >= 2

        run.wait = wait
        self.m._watch_loop('C', run)
        self.assertEqual(self.m.tasks['C'].attempt_count, 2)
        self.session._req.assert_called_once()
        self.assertEqual(self.session._req.call_args.kwargs['data']['jxb_ids'], 'B')

    def test_confirmation_ends_on_round_closure_or_change(self):
        for label, number, opened in [('第2轮','2',False), ('第3轮','3',True), ('第一阶段','2',True)]:
            with self.subTest(label=label):
                self.refresh('第2轮', '2')
                self.assertFalse(self.start())
                self.assertTrue(self.start(confirmation=self.m._phase_prompt[3]))
                run = self.m._stop_events['C']
                self.refresh(label, number, opened)
                self.assertTrue(run.is_set())
                self.assertIn('C', self.m.tasks)
        self.session._req.assert_not_called()

    def test_unknown_closed_round_waits_then_requires_confirmation(self):
        self.refresh('第2轮', '2', opened=False)
        self.assertTrue(self.start())
        self.poll()
        self.refresh('第2轮', '2', opened=False)
        self.assertFalse(self.m._stop_events['C'].is_set())
        self.refresh('第2轮', '2')
        self.assertTrue(self.m._stop_events['C'].is_set())
        self.m._fetch_class_list.assert_not_called()
        self.assertFalse(self.start())
        self.assertIsNotNone(self.m._phase_prompt)
