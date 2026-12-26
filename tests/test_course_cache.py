import json
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, 'course_grabber')

import course_cache as cache
from courses import CourseManager, XK_DISPLAY, XK_HEAD


class CourseCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = os.path.join(directory.name, 'course_cache.json')
        isolated = patch.multiple(cache, CACHE_FILE=path, _cache=None, DISABLED=False)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.row = {'course_id': 'C1', 'class_id': 'J1', 'name': '课程甲'}

    def test_refresh_partial_failure_and_cold_start(self):
        page = """
            <input type="hidden" name="xkxnm" value="2026">
            <input type="hidden" name="xkxqm" value="3">
            <a role="tab" onclick="queryCourse(this,'01','B','2026','3')">板块</a>
        """
        window = {'tmpList': [{'kch_id': 'C1', 'jxb_id': 'J1', 'kcmc': '原名',
                               'kklxdm': '01'}], 'flag': '1'}
        windows = Mock(side_effect=[window, {'tmpList': [], 'flag': '1'}])

        def request(path, **kwargs):
            if path.startswith(XK_HEAD):
                return ('<input type="hidden" name="rwlx" value="1">'
                        '<input type="hidden" name="xklc" value="1">')
            return windows() if path.startswith(XK_DISPLAY) else page

        session = Mock(student_info={})
        session._req.side_effect = request
        manager = CourseManager(session)
        manager.search_courses(category_kklxdm='01', refresh=True)
        entry = cache.raw_dump('2026', '3')['2026|3|01']
        self.assertEqual(entry['source'], 'selection')
        self.assertGreater(entry['ts'], 0)

        windows.side_effect = [{'tmpList': [{'kch_id': 'C2', 'jxb_id': 'J2'}],
                                'flag': '1'}, ConnectionError('offline')]
        manager.search_courses(category_kklxdm='01', refresh=True)
        self.assertEqual(windows.call_count, 4)
        cache._cache = None
        result = CourseManager(session).search_courses(category_kklxdm='01')
        self.assertTrue(result['from_disk'])
        self.assertEqual(result['cache_ts'], entry['ts'])
        self.assertEqual([c['name'] for c in result['courses']], ['原名'])
        self.assertEqual(windows.call_count, 4)

    def test_term_scoped_export_and_renamed_courses(self):
        cache.save_block('2026', '3', '01', [self.row])
        current = [dict(self.row, name='课程甲（上）'),
                   dict(self.row, course_id='C2', class_id='J2', name='课程甲（下）')]
        cache.save_block('2026', '12', '01', current)
        blocks = cache.raw_dump('2026', '12')
        self.assertEqual(list(blocks), ['2026|12|01'])
        exported = json.loads(json.dumps({'version': 1, 'term': '2026-12', 'blocks': blocks}))
        cache.clear('2026', '12')
        self.assertEqual(cache.merge_dump(exported['blocks']), 1)
        cache._cache = None
        self.assertEqual(cache.get_any_block('2026', '3')[0], [self.row])
        self.assertEqual(cache.get_any_block('2026', '12')[0], current)
        status, = cache.status('2026', '12')
        self.assertEqual(status['source'], 'import')
        self.assertEqual(status['ts'], blocks['2026|12|01']['ts'])

    def test_legacy_import_preserves_snapshot_but_not_live_availability(self):
        row = dict(self.row, capacity=45, selected=41, remaining=4, is_full=False,
                   detail_loaded=True)
        block = {'term': '2026-3', 'block': '01', 'ts': 100, 'count': 1, 'rows': [row]}
        self.assertEqual(cache.merge_dump({'2026|3|01': block}), 1)
        rows, entry = cache.get_block('2026', '3', '01')
        self.assertEqual(rows, cache.get_any_block('2026', '3')[0])
        self.assertEqual(entry['rows'], rows)
        for field in ('capacity', 'selected', 'remaining', 'is_full'):
            self.assertIn(rows[0].get(field), (None, ''))
        self.assertFalse(rows[0]['detail_loaded'])
        self.assertEqual(cache.raw_dump()['2026|3|01']['rows'][0]['remaining'], 4)

    def test_old_local_queries_remain_exportable_but_are_not_read(self):
        entries = {
            '2026|3|01': {'rows': [self.row], 'ts': 100, 'source': 'selection'},
            '2026|3|10': {'rows': [dict(self.row, class_id='J2')], 'ts': 100},
        }
        with open(cache.CACHE_FILE, 'w', encoding='utf-8') as file:
            json.dump(entries, file)
        self.assertEqual(cache.get_block('2026', '3', '01'), (None, None))
        self.assertEqual(cache.get_block('2026', '3', '10'), (None, None))
        self.assertEqual(cache.get_any_block('2026', '3'), (None, []))
        exported = cache.raw_dump('2026', '3')
        self.assertEqual(len(exported), 2)
        self.assertEqual(exported['2026|3|01']['rows'], [self.row])
        self.assertTrue(all(not entry['readable'] for entry in cache.status('2026', '3')))
        self.assertEqual(cache.merge_dump(exported), 2)
        cache._cache = None
        self.assertEqual(len(cache.get_any_block('2026', '3')[0]), 2)
        self.assertNotIn('query_version', cache.raw_dump()['2026|3|01'])

    def test_current_query_replaces_old_local_data_and_survives_restart(self):
        cache._cache = {
            '2026|3|01': {'rows': [dict(self.row, name='旧名')], 'ts': 100,
                          'source': 'selection', 'query_version': 1},
            '2026|3|10': {'rows': [dict(self.row, class_id='J2')], 'ts': 100,
                          'source': 'legacy'},
        }
        self.assertTrue(cache.save_block('2026', '3', '01', [self.row]))
        cache._cache = None
        rows, entry = cache.get_block('2026', '3', '01')
        self.assertEqual(rows, [self.row])
        self.assertEqual(entry['query_version'], cache.QUERY_VERSION)
        self.assertEqual(cache.get_any_block('2026', '3')[0], [self.row])
        self.assertTrue(cache.status('2026', '3')[0]['readable'])
        exported = cache.raw_dump()
        cache.clear()
        self.assertEqual(cache.merge_dump(exported), 2)
        self.assertEqual(cache.get_block('2026', '3', '01')[1]['query_version'],
                         cache.QUERY_VERSION)

    def test_older_or_invalid_import_cannot_replace_a_good_block(self):
        key = '2026|3|01'
        cache.save_block('2026', '3', '01', [self.row])
        entry = cache.raw_dump()[key]
        newer = dict(entry, ts=entry['ts'] + 1, rows=[dict(self.row, name='错误数据')])
        for change in ({'ts': 1}, {'ts': entry['ts']}, {'ts': 'invalid'},
                       {'ts': float('nan')}, {'term': '2026-12'}, {'block': '10'},
                       {'count': 2}, {'rows': [None]}, {'rows': [{}]},
                       {'rows': [dict(self.row, course_id=['C1'])]}):
            with self.subTest(change=change):
                self.assertEqual(cache.merge_dump({key: dict(newer, **change)}), 0)
        cache._cache = None
        self.assertEqual(cache.raw_dump()[key], entry)

    def test_failed_replace_leaves_memory_and_disk_unchanged(self):
        cache.save_block('2026', '3', '01', [self.row])
        changed = dict(self.row, name='未写入')
        with patch.object(cache.os, 'replace', side_effect=PermissionError):
            self.assertFalse(cache.save_block('2026', '3', '01', [changed]))
            with self.assertRaises(PermissionError):
                cache.merge_dump({'2026|12|01': {'ts': 100, 'rows': [changed]}})
        self.assertEqual(cache.raw_dump('2026', '12'), {})
        self.assertEqual(cache.get_block('2026', '3', '01')[0], [self.row])
        cache._cache = None
        self.assertEqual(cache.get_block('2026', '3', '01')[0], [self.row])

    def test_unreadable_cache_is_not_replaced_with_an_empty_cache(self):
        with open(cache.CACHE_FILE, 'w', encoding='utf-8') as file:
            file.write('{')
        with self.assertRaises(json.JSONDecodeError):
            cache.save_block('2026', '3', '01', [self.row])
        with open(cache.CACHE_FILE, encoding='utf-8') as file:
            self.assertEqual(file.read(), '{')
