import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, 'course_grabber')
import course_cache
import courses
from tests.test_selection_term import prime_context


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

    def detail_flags(self, cid='C0', block='10'):
        with patch.object(self.manager, '_xk_req', return_value=(True, [], '')) as request:
            self.manager._fetch_class_list(cid, kklxdm=block)
        request.assert_called_once()
        form = request.call_args.kwargs['data']
        return {key: form[key] for key in ('cxbj', 'fxbj') if key in form}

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
