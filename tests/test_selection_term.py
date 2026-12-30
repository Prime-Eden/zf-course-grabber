import json
import threading
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch, mock_open
from pathlib import Path

from course_grabber import courses


def inputs(**fields):
    return ''.join(f'<input type="hidden" name="{key}" value="{value}">' for key, value in fields.items())


def prime_context(manager, term=('2026', '3')):
    """Give legacy request-policy fixtures explicit fresh selection evidence, without IO."""
    if manager.session is None:
        manager.session = SimpleNamespace(student_info={})
    fields = manager.session.student_info
    categories = manager._categories or [{'kklxdm': '10', 'xkkz_id': 'round'}]
    index = inputs(xkxnm=term[0], xkxqm=term[1], iskxk='1')
    for cat in categories:
        index += f'<a role="tab" onclick="queryCourse(this,\'{cat["kklxdm"]}\',\'{cat.get("xkkz_id", "round")}\')">课程</a>'
    head = inputs(**{**fields, 'xkxnm': term[0], 'xkxqm': term[1], 'rwlx': fields.get('rwlx') or '2',
                     'xklc': fields.get('xklc') or '1', 'isinxksj': '1'})
    with patch.object(manager, '_xk_req', side_effect=[(True, index, ''), (True, head, '')]):
        manager._init_selection(force=True)


def prime_monitor(manager, term=('2026', '3')):
    if manager.session is None:
        manager.session = SimpleNamespace(student_info={})
    manager.session.username = 'offline'
    manager.risk_accepted = True
    manager.session.student_info.setdefault('xklcmc', '第二阶段')
    prime_context(manager, term)


class SelectionTermTests(unittest.TestCase):
    def setUp(self):
        self.index = inputs(xkxnm='2030', xkxqm='1', iskxk='1') + (
            '<a role="tab" onclick="queryCourse(this,\'10\',\'K30\',\'2025\',\'12\')">课程</a>')
        self.head = inputs(xkxnm='2030', xkxqm='3', rwlx='1', xklc='2', isinxksj='1')
        self.calls = []
        self.manager = courses.CourseManager(SimpleNamespace(student_info={}, _req=self.request))
        self.cache = SimpleNamespace(get_block=Mock(return_value=(None, None)), save_block=Mock())
        cache_patch = patch.dict(sys.modules, {'course_cache': self.cache})
        cache_patch.start()
        self.addCleanup(cache_patch.stop)
        gate = patch.object(courses, 'xk_gate')
        gate.start()
        self.addCleanup(gate.stop)

    def request(self, path, method='POST', data=None, expect_json=False):
        self.calls.append((path, dict(data or {})))
        if courses.XK_INDEX in path:
            return self.index
        if courses.XK_HEAD in path:
            if isinstance(self.head, Exception):
                raise self.head
            return self.head
        if 'ChoosedDisplay' in path:
            return []
        if courses.XK_CLASSES in path:
            return json.dumps([])
        return {'tmpList': []} if expect_json else '{"flag":"1"}'

    def test_entry_without_term_reports_the_actual_reason(self):
        for page, kind in [(courses.NODATA_MESSAGE, 'not_open'),
                           (inputs(iskxk='0'), 'not_open'),
                           ('<html></html>', 'not_ready'),
                           (inputs(iskxk='1'), 'confirmation_required')]:
            with self.subTest(kind=kind):
                self.index = page
                health = self.manager.health(force=True)
                self.assertFalse(health['ok'])
                self.assertEqual(health['error_kind'], kind)
                self.assertNotIn('网络', health['message'])
                self.assertNotIn('重新登录', health['message'])
                if kind == 'not_open':
                    with self.assertRaisesRegex(ValueError, '未开放'):
                        self.manager.get_selected_courses()

    def test_browsable_round_outside_selection_window(self):
        self.head = inputs(rwlx='1', xklc='2', xklcmc='第2轮', isinxksj='0',
                           xkkssj='2030-03-01 09:00:00', xkjssj='2030-03-02 17:00:00')
        health = self.manager.health()
        self.assertTrue(health['ok'] and health['categories'])
        self.assertFalse(health['selection']['open'])
        self.assertEqual(health['selection']['state'], 'not_open')
        for field in ('可浏览', '未开放', '第2轮', '2030-03-01 09:00:00', '2030-03-02 17:00:00'):
            self.assertIn(field, health['message'])
        context = self.manager._selection_context
        self.assertIsNone(context['phase'])
        self.assertFalse(self.manager._context_current(context, write=True))

    def test_missing_window_flag_does_not_authorize_writes(self):
        self.head = inputs(rwlx='1', xklc='2', xklcmc='第2轮')
        self.assertFalse(self.manager.health()['selection']['open'])
        self.assertFalse(self.manager._context_current(self.manager._selection_context, write=True))

    def test_fresh_fields_override_stale_tab_and_sync_never_writes(self):
        self.manager._init_selection(force=True)
        self.assertEqual((self.manager.xnm, self.manager.xqm), ('2030', '3'))
        self.manager.get_selected_courses()
        self.manager.search_courses(refresh=True)
        self.assertFalse(any('xkBc' in path or 'tuikBc' in path for path, _ in self.calls))
        for path, data in self.calls:
            if 'ChoosedDisplay' in path or courses.XK_DISPLAY in path:
                self.assertEqual((data['xkxnm'], data['xkxqm']), ('2030', '3'))

    def test_partial_evidence_requires_generation_bound_confirmation(self):
        self.head = inputs(xkxnm='2030', rwlx='1', xklc='2', isinxksj='1')
        self.manager._init_selection(force=True)
        self.assertFalse(self.manager.xnm)
        self.assertTrue(self.manager.confirm_term('2030', '1', self.manager._selection_generation)[0])
        self.assertEqual((self.manager.xnm, self.manager.xqm), ('2030', '3'))
        self.assertEqual(self.manager.get_status()['term']['source'], 'manual')
        self.assertEqual(self.manager.health(force=False)['term']['source'], 'manual')
        generation = self.manager._selection_generation
        with patch.object(self.manager, '_get_block_rows', return_value=([], '')) as fetch:
            self.manager.search_courses(refresh=True)
        self.assertTrue(fetch.call_args.kwargs['force'])
        self.assertEqual(self.manager._selection_generation, generation)

    def test_closed_catalog_does_not_fetch_old_tabs(self):
        self.index = inputs(iskxk='0') + self.index[self.index.index('<a '):]
        with patch.object(self.manager, '_get_block_rows') as fetch:
            with self.assertRaisesRegex(ValueError, '已有本地目录'):
                self.manager.snapshot_catalog()
        fetch.assert_not_called()

    def test_failed_refresh_cannot_use_old_rounds_for_write(self):
        self.manager._init_selection(force=True)
        self.head = TimeoutError()
        self.manager._init_selection(force=True)
        before = len(self.calls)
        result = self.manager._submit_select('C1', {'jxb_id': 'J1'})
        self.assertNotEqual(result.get('flag'), '1')
        self.assertEqual(len(self.calls), before)

    def join(self, thread):
        thread.join(3)
        self.assertFalse(thread.is_alive())

    def test_no_default_term_and_conflicting_evidence_cannot_write(self):
        self.assertEqual((self.manager.xnm, self.manager.xqm), ('', ''))
        self.head = inputs(xkxnm='2029', xkxqm='12', rwlx='1', xklc='2')
        self.manager._init_selection(force=True)
        self.assertEqual(self.manager.get_status()['term']['source'], 'confirmation_required')
        self.assertNotEqual(self.manager._submit_select('C1', {})['flag'], '1')
        self.assertFalse(any('xkBc' in path for path, _ in self.calls))

    def test_gate_switch_cancels_only_unsent_record(self):
        self.manager._init_selection(force=True)
        with patch.object(courses, 'xk_gate') as gate:
            gate.return_value.__enter__.side_effect = lambda: prime_context(self.manager, ('2031', '12'))
            result = self.manager._submit_select('C1', {'jxb_id': 'J1'})
        self.assertEqual(result['err'], 'cancelled')
        self.assertEqual(self.manager.get_status()['writes'], [])
        self.assertFalse(any('xkBc' in path for path, _ in self.calls))

    def test_committed_write_keeps_unknown_after_switch_and_uses_snapshot(self):
        self.manager._init_selection(force=True)
        def lose_receipt(path, **kwargs):
            self.calls.append((path, dict(kwargs['data'])))
            prime_context(self.manager, ('2031', '12'))
            raise TimeoutError()
        self.manager.session._req = lose_receipt
        result = self.manager._submit_select('C1', {'jxb_id': 'J1'})
        self.assertTrue(result['outcome_unknown'])
        record = self.manager.get_status()['writes'][0]
        self.assertEqual((record['xnm'], record['xqm'], record['state']), ('2030', '3', 'unknown'))
        data = self.calls[-1][1]
        self.assertEqual((data['xkxnm'], data['xkxqm'], data['xklc'], data['xkkz_id']), ('2030', '3', '2', 'K30'))

    def test_drop_gate_switch_is_unsent_but_committed_drop_unknown_is_retained(self):
        self.manager._init_selection(force=True)
        with patch.object(courses, 'xk_gate') as gate:
            gate.return_value.__enter__.side_effect = lambda: prime_context(self.manager, ('2031', '12'))
            self.assertEqual(self.manager.drop_course('J1', 'C1')['err'], 'cancelled')
        self.assertEqual(self.manager.get_status()['writes'], [])
        def lose_receipt(path, **kwargs):
            prime_context(self.manager, ('2032', '3'))
            raise TimeoutError()
        self.manager.session._req = lose_receipt
        self.assertTrue(self.manager.drop_course('J1', 'C1')['outcome_unknown'])
        record = self.manager.get_status()['writes'][0]
        self.assertEqual((record['operation'], record['xnm'], record['state']), ('drop', '2031', 'unknown'))

    def test_manual_confirmation_survives_late_refresh(self):
        entered, release = threading.Event(), threading.Event()
        old = None
        def request(path, **kwargs):
            if courses.XK_INDEX in path:
                return self.index
            if courses.XK_HEAD in path:
                if threading.current_thread() is old:
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError('old refresh not released')
                    return inputs(xkxnm='2030', xkxqm='3', rwlx='1', xklc='1')
                return inputs(xkxnm='2030', rwlx='1', xklc='2', isinxksj='1')
            raise AssertionError(path)
        self.manager.session._req = request
        old = threading.Thread(target=self.manager._init_selection, kwargs={'force': True})
        old.start()
        try:
            self.assertTrue(entered.wait(3))
            self.manager._init_selection(force=True)
            self.assertTrue(self.manager.confirm_term('2030', '3', self.manager._selection_generation)[0])
            context = self.manager._selection_context
        finally:
            release.set()
            self.join(old)
        self.assertIs(self.manager._selection_context, context)
        self.assertEqual((context['source'], context['fields']['xklc']), ('manual', '2'))

    def test_same_term_old_block_result_cannot_replace_current_cache(self):
        self.manager._init_selection(force=True)
        old_context = self.manager._selection_context
        entered, release = threading.Event(), threading.Event()
        old_rows = [{'course_id': 'OLD', 'class_id': 'OLD'}]
        new_rows = [{'course_id': 'NEW', 'class_id': 'NEW'}]
        def fetch(block, context):
            if context is old_context:
                entered.set()
                if not release.wait(3):
                    raise AssertionError('old block not released')
                return old_rows, ''
            return new_rows, ''
        with patch.object(self.manager, '_fetch_block_rows', side_effect=fetch):
            old = threading.Thread(target=self.manager._get_block_rows, args=('10',), kwargs={'force': True, 'context': old_context})
            old.start()
            try:
                self.assertTrue(entered.wait(3))
                self.manager._init_selection(force=True)
            finally:
                release.set()
                self.join(old)
            self.assertEqual(self.manager._get_block_rows('10', force=True)[0], new_rows)
        self.cache.save_block.assert_called_once_with('2030', '3', '10', new_rows)
        self.assertNotIn('OLD', str(self.manager._block_cache))

    def test_switch_stops_old_task_without_migration_and_rejects_old_term_write(self):
        self.manager._init_selection(force=True)
        self.manager.add_course('C1', kklxdm='10')
        old_task = self.manager.tasks['C1']
        event = threading.Event()
        self.manager._stop_events['C1'] = event
        old_task.status = courses.TaskStatus.RUNNING
        prime_context(self.manager, ('2031', '12'))
        self.assertTrue(event.is_set())
        self.assertEqual((old_task.xnm, old_task.xqm), ('2030', '3'))
        self.manager.start_task('C1')
        self.assertFalse(self.manager._threads)
        self.assertEqual(self.manager._submit_select('C1', {}, '2030', '3')['err'], 'cancelled')

    def test_mutating_student_info_cannot_change_request_snapshot(self):
        self.manager._init_selection(force=True)
        self.manager.session.student_info.update(xkxnm='2099', xkxqm='12', xklc='wrong', xkkz_id='wrong')
        result = self.manager._submit_select('C1', {'jxb_id': 'J1'})
        self.assertEqual(result['flag'], '1')
        self.assertEqual((self.calls[-1][1]['xkxnm'], self.calls[-1][1]['xklc']), ('2030', '2'))

    def test_confirmation_cannot_override_unambiguous_entry_term_or_round_authority(self):
        self.manager._init_selection(force=True)
        self.assertFalse(self.manager.confirm_term('2031', '12', self.manager._selection_generation)[0])
        self.head = inputs(xkxnm='2030', rwlx='', xklc='')
        self.manager._init_selection(force=True)
        self.assertTrue(self.manager.confirm_term('2030', '3', self.manager._selection_generation)[0])
        self.assertNotEqual(self.manager._submit_select('C1', {})['flag'], '1')
        self.assertFalse(any('xkBc' in path for path, _ in self.calls))

    def test_runtime_refresh_failure_retracts_old_write_authority(self):
        self.manager._init_selection(force=True)
        self.manager.add_course('C1', kklxdm='10')
        previous = self.manager._last_selection_refresh
        self.head = TimeoutError()
        with patch.object(self.manager, '_now', return_value=previous + 31), patch.object(courses.time, 'sleep'):
            result = self.manager._check_course('C1')
        self.assertFalse(result['grabbed'])
        self.assertFalse(self.manager.get_status()['term']['ready'])
        self.assertFalse(any('xkBc' in path for path, _ in self.calls))

    def test_dropping_new_term_cannot_clear_old_success_record(self):
        self.manager._init_selection(force=True)
        selected = self.manager._submit_select('C1', {'jxb_id': 'J1'})
        prime_context(self.manager, ('2031', '12'))
        self.manager.session._req = Mock(return_value='1')
        self.assertTrue(self.manager.drop_course('J1', 'C1')['ok'])
        record = self.manager.get_status()['writes'][0]
        self.assertEqual((record['write_id'], record['xnm'], record['state']),
                         (selected['write_id'], '2030', 'success'))

    def test_detail_uses_current_round_and_explicit_block(self):
        self.manager.session.student_info['xklc'] = '99'
        client = self.detail_client()
        self.index += """<a role="tab" onclick="queryCourse(this,'20','K20')">Other</a>"""
        for head, expected in ((self.head, '2'), (inputs(rwlx='1'), '')):
            self.head = head
            self.manager._init_selection(force=True)
            self.calls.clear()
            result = client.get('/api/course/C?kklxdm=20').get_json()
            self.assertTrue(result['ok'])
            self.assertEqual(len(self.calls), 1)
            path, form = self.calls[0]
            self.assertIn(courses.XK_CLASSES, path)
            self.assertEqual((form['kklxdm'], form['xkkz_id'], form['xklc']), ('20', 'K20', expected))

    def test_readers_share_an_inflight_entry_refresh(self):
        entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
        def request(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError('entry not released')
            return self.request(*args, **kwargs)
        self.manager.session._req = request
        ready = self.manager._entry_ready
        wait = ready.wait_for
        results = []
        writer = threading.Thread(target=self.manager._init_selection, kwargs={'force': True})
        reader = threading.Thread(target=lambda: results.append(self.manager._catalog_context(False)))
        def wait_for_entry(*args):
            waiting.set()
            return wait(*args)
        with patch.object(ready, 'wait_for', side_effect=wait_for_entry):
            writer.start()
            self.assertTrue(entered.wait(2))
            reader.start()
            try:
                self.assertTrue(waiting.wait(2))
            finally:
                release.set()
                self.join(writer)
                self.join(reader)
        self.assertEqual(sum(courses.XK_INDEX in path for path, _ in self.calls), 1)
        self.assertEqual(results, [self.manager._selection_context])

    def test_only_detail_can_follow_continuous_refresh_of_same_round(self):
        client = self.detail_client()
        self.manager._init_selection(force=True)
        old = self.manager._selection_generation
        browse = self.manager._selection_context['browse_id']
        url = f'/api/course/C?kklxdm=10&browse_id={browse}&xnm=2030&xqm=3'
        self.assertTrue(client.get(url).get_json()['ok'])
        self.manager._init_selection(force=True)
        self.calls.clear()
        result = client.get(url).get_json()
        self.assertTrue(result['ok'], result)
        self.assertFalse(self.calls)
        self.assertEqual(result['browse_id'], browse)
        self.assertNotEqual(result['generation'], old)
        self.assertFalse(client.get(url.replace('2030', '2029')).get_json()['ok'])
        self.head = inputs(xkxnm='2030', xkxqm='3', rwlx='1', xklc='3', isinxksj='1')
        self.manager._init_selection(force=True)
        self.assertFalse(client.get(url).get_json()['ok'])

    def test_detail_rejects_unknown_block_and_keeps_legacy_lookup(self):
        self.manager._init_selection(force=True)
        client = self.detail_client()
        self.calls.clear()
        with patch.object(self.manager, '_category_code', return_value='10') as lookup:
            self.assertFalse(client.get('/api/course/C?kklxdm=99').get_json()['ok'])
            self.assertFalse(self.calls)
            lookup.assert_not_called()
            self.assertTrue(client.get('/api/course/C').get_json()['ok'])
            lookup.assert_called_once()
            self.assertEqual(len(self.calls), 1)

    def test_invalid_detail_returns_visible_error_without_caching(self):
        self.manager._init_selection(force=True)
        client = self.detail_client()
        for body in ('null', '{}', '["unknown"]', '[[]]', '[{}]'):
            with self.subTest(body=body), patch.object(self.manager.session, '_req', return_value=body) as request:
                result = client.get('/api/course/C?kklxdm=10').get_json()
                self.assertFalse(result['ok'])
                self.assertIn('无法判断余量', result['error'])
                self.assertFalse(self.manager._class_cache)
                request.assert_called_once()

    def test_detail_does_not_send_after_round_refresh_in_queue(self):
        self.manager._init_selection(force=True)
        self.calls.clear()
        client = self.detail_client()
        with patch.object(courses, 'xk_gate') as gate:
            gate.return_value.__enter__.side_effect = lambda: prime_context(self.manager)
            result = client.get('/api/course/C?kklxdm=10').get_json()
        self.assertFalse(result['ok'])
        self.assertFalse(self.calls)

    def test_detail_denial_preserves_message_and_request_generation(self):
        self.manager._init_selection(force=True)
        generation = self.manager._term_info()['generation']
        client = self.detail_client()
        url = f'/api/course/C?kklxdm=10&generation={generation}'
        with patch.object(self.manager.session, '_req', return_value='"0"') as request:
            result = client.get(url).get_json()
            self.assertFalse(result['ok'])
            self.assertEqual(result['generation'], generation)
            self.assertEqual(result['error'], 'verification')
            self.assertIn('拒绝访问', result['message'])
            self.assertEqual(result['message'], self.manager.selection_message)
            self.assertNotEqual(self.manager._term_info()['generation'], generation)
            self.assertFalse(client.get(url).get_json()['ok'])
            request.assert_called_once()

    def detail_client(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app as app_module
        cm = patch.object(app_module, '_cm', return_value=(SimpleNamespace(), self.manager))
        cm.start()
        self.addCleanup(cm.stop)
        return app_module.app.test_client()

    def test_confirmation_requires_displayed_generation(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app as app_module
        client = app_module.app.test_client()
        complete = self.head
        self.head = inputs(xkxnm='2030', rwlx='1', xklc='2')
        self.manager._init_selection(force=True)
        old = self.manager.get_status()['term']['generation']
        with patch.object(app_module, '_cm', return_value=(SimpleNamespace(), self.manager)):
            for head in (complete, self.head):
                self.head = head
                self.manager._init_selection(force=True)
                current = self.manager.get_status()['term']
                for extra in ({}, {'generation': old}):
                    with self.subTest(source=current['source'], extra=extra):
                        payload = {'xnm': '2030', 'xqm': '1', **extra}
                        self.assertFalse(client.post('/api/selection/term', json=payload).get_json()['ok'])
                        self.assertEqual(self.manager.get_status()['term'], current)
            payload['generation'] = current['generation']
            self.assertTrue(client.post('/api/selection/term', json=payload).get_json()['ok'])

    def test_gate_expiry_before_and_after_commit(self):
        for drop in (False, True):
            for wait in (90, 29):
                with self.subTest(drop=drop, wait=wait), patch.object(self.manager, '_now', return_value=100) as clock:
                    prime_context(self.manager)
                    def send(*args, **kwargs):
                        clock.return_value = 200
                        raise TimeoutError()
                    request = self.manager.session._req = Mock(side_effect=send)
                    with patch.object(courses, 'xk_gate') as gate:
                        gate.return_value.__enter__.side_effect = lambda: setattr(clock, 'return_value', 100 + wait)
                        cid = f'C{drop}{wait}'
                        result = (self.manager.drop_course('J1', cid) if drop else
                                  self.manager._submit_select(cid, {'jxb_id': 'J1'}))
                    records = [r for r in self.manager.get_status()['writes'] if r['course_id'] == cid]
                    if wait == 90:
                        request.assert_not_called()
                        self.assertEqual(result['err'], 'cancelled')
                        self.assertEqual(records, [])
                    else:
                        request.assert_called_once()
                        self.assertEqual(records[0]['state'], 'unknown')
                        self.assertEqual(records[0]['write_id'], result['write_id'])

    def test_routes_reject_old_page_generation_without_writing(self):
        self.manager._init_selection(force=True)
        previous = self.manager._selection_context['generation']
        self.manager._init_selection(force=True)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'course_grabber'))
        self.addCleanup(sys.path.pop, 0)
        with patch('builtins.open', mock_open(read_data='offline-test-key')):
            import app as app_module
        client = app_module.app.test_client()
        payload = {'course_id': 'C1', 'jxb_id': 'J1', 'jxb_ids': 'J1',
                   'xnm': '2030', 'xqm': '3', 'generation': previous}
        before = len(self.calls)
        with patch.object(app_module, '_cm', return_value=(SimpleNamespace(), self.manager)):
            for endpoint in ('/api/tasks/add', '/api/course/select', '/api/course/drop'):
                self.assertFalse(client.post(endpoint, json=payload).get_json()['ok'])
        self.assertFalse(self.manager.tasks)
        self.assertEqual(len(self.calls), before)

    def test_late_success_after_same_term_refresh_only_settles_ledger(self):
        self.manager._init_selection(force=True)
        self.manager.add_course('C1', kklxdm='10')
        self.manager._fetch_class_list = Mock(return_value={
            'classes': [{'jxb_id': 'J1', 'remaining': 1, 'is_full': False}]})
        def send(path, **kwargs):
            prime_context(self.manager, ('2030', '3'))
            return '{"flag":"1"}'
        self.manager.session._req = send
        result = self.manager._check_course('C1')
        self.assertTrue(result['context_changed'])
        self.assertEqual(self.manager.get_status()['writes'][0]['state'], 'success')
        self.assertIsNone(self.manager.last_global_result)


if __name__ == '__main__':
    unittest.main()
