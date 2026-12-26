import os
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, 'course_grabber')
import course_cache
import courses
from tests.test_selection_term import inputs, prime_context


class ExtendedBlockPaginationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        isolated = patch.multiple(course_cache, DISABLED=False, _cache={},
                                  CACHE_FILE=os.path.join(directory.name, 'cache.json'))
        isolated.start()
        self.addCleanup(isolated.stop)
        self.manager = courses.CourseManager(SimpleNamespace(student_info={}))
        prime_context(self.manager, ('2026', '12'))
        self.context = self.manager._read_context()
        self.windows = {}
        for index in range(260):
            rows = self.windows.setdefault(index // 10 * 10 + 1, [])
            for number in range(3 if index < 49 else 2):
                rows.append({'kch_id': f'C{index}', 'kcmc': f'课程{index}',
                             'jxb_id': f'J{index}-{number}', 'kklxdm': '10'})
        self.starts = []

        def request(path, data, **kwargs):
            self.assertIn(courses.XK_DISPLAY, path)
            self.starts.append(int(data['kspage']))
            return True, {'flag': '1', 'tmpList': self.windows.get(int(data['kspage']), [])}, ''

        self.request = request
        self.manager._xk_req = request

    def search(self, keyword='', refresh=False):
        with patch.object(self.manager, '_init_selection', return_value=(True, [])):
            return self.manager.search_courses(keyword, category_kklxdm='10',
                                               enrich=False, refresh=refresh, page_size=0)

    def test_offline_catalog_round_trip_and_interrupted_refresh(self):
        import app
        client = app.app.test_client()
        self.manager.session.logged_in = True
        self.windows[1][0].update(jxbmc='测试班', kch='D01234', yxzrs=18, private='exclude')
        path = Path(course_cache.CACHE_FILE).parent / 'exports' / 'preselect_catalog.json'
        url = '/api/local-catalog'
        with patch.object(app, 'LOCAL_CATALOG', path), patch.object(self.manager, '_init_selection'), \
                patch.object(app, '_cm', return_value=(self.manager.session, self.manager)):
            result = client.post(url, json={})
            self.assertEqual(result.status_code, 200, result.json.get('error'))
            self.assertEqual(len(self.starts), 27)
            self.assertEqual(result.json['term'], '2026-12')
            rows = result.json['rows']
            self.assertEqual((len(rows), sum(x['class_count'] for x in rows)), (260, 569))
            self.assertEqual(rows[0]['classes'][0], dict(jxb_id='J0-0', class_name='测试班'))
            self.assertEqual(rows[0]['course_codes'], 'D01234')
            self.assertNotIn('selected', result.get_data(as_text=True))
            self.assertNotIn('exclude', result.get_data(as_text=True))
            saved = path.with_name('courses-2026-12.json')
            self.assertEqual(json.loads(saved.read_text(encoding='utf8')), result.json)
            with patch.object(self.manager, '_xk_req', return_value=(False, None, 'throttle')):
                self.assertEqual(client.post(url, json={}).status_code, 422)
            self.assertEqual(client.get(url).json['rows'], rows)
            self.assertEqual(client.get(url+'?term=../').status_code, 404)
            with patch.object(app, '_cm', return_value=(None, None)):
                self.assertEqual(client.post(url, json={}).status_code, 401)
                self.assertEqual(client.get(url+'?term=2026-12').json['rows'], rows)

    def detail_flags(self, cid='C0', block='10'):
        with patch.object(self.manager, '_xk_req', return_value=(True, [], '')) as request:
            self.manager._fetch_class_list(cid, kklxdm=block)
        request.assert_called_once()
        form = request.call_args.kwargs['data']
        return {key: form[key] for key in ('cxbj', 'fxbj') if key in form}

    def second_block(self, **head):
        if len(self.manager._categories) == 1:
            self.manager._categories.append({'kklxdm': '20', 'xkkz_id': 'other'})
        self.requests = []
        def request(path, data, **kwargs):
            self.requests.append((path, data))
            if courses.XK_HEAD in path:
                return True, inputs(**dict({'rwlx': '7', 'xklc': '1'}, **head)), ''
            if courses.XK_CLASSES in path:
                return True, [], ''
            rows = [{'kch_id': 'C', 'jxb_id': 'J', 'rwlx': '7', 'cxbj': 0, 'fxbj': '1'}]
            return True, {'flag': '1', 'tmpList': rows if data['kspage'] == '1' else []}, ''
        self.manager._xk_req = request

    def test_block_head_is_local_and_default_search_has_no_filter(self):
        self.second_block()
        rows, error = self.manager._get_block_rows('20')
        self.assertFalse(error)
        self.assertEqual(rows[0]['kklxdm'], '20')
        self.assertEqual(self.requests[0][1]['xkkz_id'], 'other')
        self.assertEqual(len(self.requests), 3)
        for _, data in self.requests[1:]:
            self.assertNotIn('filter_list[0]', data)
            self.assertEqual((data['rwlx'], data['xklc']), ('7', '1'))
        self.manager._fetch_class_list('C', kklxdm='20')
        self.assertEqual(self.requests[-1][1]['rwlx'], '7')
        self.assertEqual(self.requests[-1][1]['cxbj'], 0)
        self.assertEqual(self.manager._list_payload('10', 1, 10)['rwlx'], '2')
        self.assertNotIn('filter_list[0]', self.manager._list_payload('10', 1, 10))
        prime_context(self.manager, self.context['term'])
        self.assertEqual(self.manager._get_block_rows('20')[0], rows)
        self.assertEqual(self.manager._context_fields(kklxdm='20')['rwlx'], '7')
        self.assertEqual(len(self.requests), 4)

    def test_failed_head_marks_previous_rows_stale_and_skips_new_list(self):
        self.second_block()
        rows, error = self.manager._get_block_rows('20')
        self.assertFalse(error)
        before = course_cache.raw_dump()
        self.second_block(xklc='9')
        with patch.object(self.manager, '_init_selection'):
            result = self.manager.search_courses(category_kklxdm='20', refresh=True)
        self.assertTrue(result['stale'])
        self.assertEqual(result['raw_total'], len(rows))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(course_cache.raw_dump(), before)

    def test_late_head_cannot_publish_or_request_another_round(self):
        self.second_block()
        def switch(path, data, **kwargs):
            self.assertIn(courses.XK_HEAD, path)
            self.manager.session.student_info['xklc'] = '2'
            prime_context(self.manager, self.context['term'])
            return True, inputs(xklc='1', rwlx='7'), ''
        self.manager._xk_req = switch
        rows, error = self.manager._get_block_rows('20')
        self.assertTrue(error)
        self.assertFalse(rows)
        self.assertFalse(course_cache.raw_dump())
        self.assertNotIn('20', self.manager._read_context()['block_fields'])

    def test_incompatible_block_head_never_fetches_list(self):
        for bad in (dict(xkxnm='2030'), dict(xkxqm='3'), dict(xklc='2'), dict(rwlx=''),
                    dict(kklxdm='05'), dict(xkkz_id='wrong')):
            with self.subTest(bad=bad):
                self.second_block(**bad)
                rows, error = self.manager._get_block_rows('20', force=True)
                self.assertTrue(error)
                self.assertEqual(rows, [])
                self.assertEqual(len(self.requests), 1)
        self.assertEqual(course_cache.raw_dump(), {})

    def test_bad_second_window_does_not_publish_partial_cache(self):
        for bad in ({}, {'tmpList': None}, {'flag': '0', 'tmpList': []},
                    {'tmpList': [{}]}, {'tmpList': self.windows[1]}):
            with self.subTest(bad=bad):
                self.manager._xk_req = lambda path, data, **kw: (
                    self.request(path, data) if data['kspage'] == '1' else (True, bad, ''))
                result = self.search(refresh=True)
                self.assertTrue(result.get('error'))
                self.assertFalse(course_cache.raw_dump())

    def test_round_change_does_not_reuse_previous_block(self):
        self.search()
        self.manager.session.student_info['xklc'] = '2'
        prime_context(self.manager, self.context['term'])
        self.windows = {}
        self.assertEqual(self.search()['total'], 0)

    def test_live_flags_survive_same_round_only_and_never_reach_disk(self):
        self.windows = {1: self.windows[1][:3]}
        flags = {'cxbj': 0, 'fxbj': '1'}
        for row in self.windows[1]:
            row.update(flags)
        self.manager.session.student_info.update(cxbj='old', fxbj='old')
        self.search()
        self.assertEqual(self.starts, [1, 11])
        self.assertEqual(self.detail_flags(), flags)
        self.assertEqual(self.detail_flags('C1'), {})
        self.assertEqual(self.detail_flags(block='20'), {})
        self.assertEqual(self.detail_flags(block=None), {})
        for key in flags:
            self.assertNotIn(key, str(course_cache.raw_dump()))
        prime_context(self.manager, self.context['term'])
        self.assertEqual(self.detail_flags(), flags)
        self.manager.session.student_info['xklc'] = '2'
        prime_context(self.manager, self.context['term'])
        self.assertEqual(self.detail_flags(), {})
        self.search(refresh=True)
        self.assertEqual(self.detail_flags(), flags)
        prime_context(self.manager, ('2030', '3'))
        self.assertEqual(self.detail_flags(), {})

    def test_flags_require_consistent_live_rows(self):
        self.windows = {1: self.windows[1][:3]}
        for row in self.windows[1]:
            row.update(cxbj='1', fxbj=0)
        self.search()
        self.assertEqual(self.detail_flags(), {'cxbj': '1', 'fxbj': 0})
        self.manager.clear_block_cache()
        self.search()
        self.assertEqual(self.starts, [1, 11])
        self.assertEqual(self.detail_flags(), {})
        for change in (dict(cxbj='0'), dict(fxbj=''), dict(cxbj=[]),
                       dict(kklxdm='20'), dict(xklc='2'), dict(xkxnm='2030')):
            with self.subTest(change=change), patch.dict(self.windows[1][1], change):
                self.search(refresh=True)
                self.assertEqual(self.detail_flags(), {})

    def test_partial_refresh_and_import_cannot_supply_flags(self):
        self.windows = {1: self.windows[1][:3]}
        for row in self.windows[1]:
            row.update(cxbj='1', fxbj='0')
        self.search()
        self.assertEqual(self.detail_flags(), {'cxbj': '1', 'fxbj': '0'})
        _, error = self.manager._fetch_block_rows('10', max_windows=1)
        self.assertTrue(error)
        self.assertEqual(self.detail_flags(), {})
        self.manager.clear_block_cache()
        rows, entry = course_cache.get_block(*self.context['term'], '10')
        for row in rows:
            row.update(cxbj='imported', fxbj='imported')
        with patch.object(course_cache, 'get_block', return_value=(rows, entry)):
            self.assertEqual(self.search()['total'], 1)
            self.assertEqual(self.detail_flags(), {})
        self.assertEqual(self.starts, [1, 11, 1])

    def test_default_reaches_tail_and_cache_search_adds_no_requests(self):
        result = self.search()
        self.assertEqual((result['total'], result['raw_total']), (260, 569))
        self.assertNotIn('error', result)
        self.assertEqual(self.starts, list(range(1, 262, 10)))
        saved = course_cache.raw_dump('2026', '12')['2026|12|10']
        self.assertEqual(saved['count'], 569)
        for keyword in ('课程259', 'C259'):
            result = self.search(keyword)
            self.assertEqual([row['course_id'] for row in result['courses']], ['C259'])
        self.assertEqual(len(self.starts), 27)

    def test_explicit_limit_reports_partial_and_does_not_record_sample(self):
        with patch.object(self.manager, '_record_browse_sample') as record:
            rows, error = self.manager._fetch_block_rows('10', max_windows=10,
                                                       context=self.context, sample=True)
        self.assertEqual((len(courses.catalog.group_by_course(rows)), len(rows)), (100, 249))
        self.assertTrue(error)
        self.assertEqual(len(self.starts), 10)
        record.assert_not_called()
        self.assertEqual(course_cache.raw_dump(), {})

    def test_cap_or_failure_preserves_complete_memory_and_disk(self):
        self.search()
        before = course_cache.raw_dump()
        original_fetch = self.manager._fetch_block_rows
        with patch.object(self.manager, '_fetch_block_rows',
                          side_effect=lambda kk, **kwargs: original_fetch(kk, max_windows=2, **kwargs)):
            result = self.search(refresh=True)
        self.assertTrue(result['stale'])
        self.assertEqual(result['raw_total'], 569)
        self.assertEqual(course_cache.raw_dump(), before)
        self.manager.clear_block_cache()
        calls = 0

        def failed(path, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                return False, None, 'network'
            return self.request(path, **kwargs)

        self.manager._xk_req = failed
        result = self.search(refresh=True)
        self.assertTrue(result['stale'])
        self.assertEqual(result['raw_total'], 569)
        self.assertEqual(course_cache.raw_dump(), before)

    def test_unbounded_new_rows_hit_safety_cap_without_caching_partial(self):
        def endless(path, data, **kwargs):
            start = data['kspage']
            return True, {'tmpList': [{'kch_id': start, 'jxb_id': start}]}, ''

        self.manager._xk_req = endless
        result = self.search()
        self.assertTrue(result['stale'])
        self.assertIn('上限', result['error'])
        self.assertEqual(result['raw_total'], courses.BLOCK_MAX_WINDOWS)
        self.assertEqual(self.manager._block_cache, {})
        self.assertEqual(course_cache.raw_dump(), {})
