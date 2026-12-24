import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, 'course_grabber')
import course_cache
import courses


class BrowseSampleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.switch = Path(temporary.name) / 'record'
        isolated = patch.multiple(course_cache, SAMPLE_SWITCH=str(self.switch),
                                  CACHE_FILE=str(Path(temporary.name) / 'cache.json'),
                                  _cache=None, DISABLED=False)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.secret = 'PRIVATE_SENTINEL'
        hidden = lambda fields: ''.join(
            f'<input type="hidden" name="{key}" value="{value}">' for key, value in fields.items())
        self.index = hidden({'xkxnm': '2026', 'xkxqm': '3', 'iskxk': '1',
                             'token': self.secret}) + (
            '<a role="tab" onclick="queryCourse(this,\'01\',\'ROUND_PRIVATE\')">PRIVATE_SENTINEL</a>')
        self.head = hidden({'xkxnm': '2026', 'xkxqm': '3', 'rwlx': '1', 'xklc': '1',
                            'isinxksj': '1', 'username': self.secret})
        self.listing = {'flag': '1', 'tmpList': [
            {'kch_id': 'ORIGINAL_COURSE', 'jxb_id': f'ORIGINAL_CLASS{i}',
             'kcmc': self.secret, 'student': self.secret} for i in range(5)],
            'token': self.secret}
        self.classes = [{'do_jxb_id': f'ORIGINAL_CLASS{i}', 'jxbrl': '20',
                         'yxzrs': '5', 'jsxx': self.secret, 'xkbz': self.secret}
                        for i in range(5)]
        self.calls = []

        def request(path, data=None, **kwargs):
            self.calls.append(path)
            if courses.XK_INDEX in path:
                return self.index
            if courses.XK_HEAD in path:
                return self.head
            if courses.XK_DISPLAY in path:
                return self.listing if data['kspage'] == '1' else {'flag': '1', 'tmpList': []}
            if courses.XK_CLASSES in path:
                return self.classes
            raise AssertionError(path)

        self.manager = courses.CourseManager(SimpleNamespace(student_info={}, _req=request))
        self.manager._xk_req = lambda path, **kwargs: (True, request(path, **kwargs), '')

    def browse(self):
        result = self.manager.search_courses(category_kklxdm='01', refresh=True)
        detail = self.manager.get_course_detail('ORIGINAL_COURSE', kklxdm='01')
        self.assertEqual(result['total'], 1)
        self.assertEqual(len(detail['classes']), 5)
        return result, detail

    def test_disabled_creates_no_switch_or_samples(self):
        self.browse()
        self.assertFalse(self.switch.exists())

    def test_sample_is_bounded_linked_and_parseable(self):
        self.switch.mkdir()
        self.browse()
        sample_path, = (self.switch / 'samples').glob('*.json')
        text = sample_path.read_text(encoding='utf-8')
        for excluded in (self.secret, 'ORIGINAL_', 'ROUND_PRIVATE', '<input', 'token', 'username'):
            self.assertNotIn(excluded, text)
        sample = json.loads(text)
        self.assertEqual(sample['term'], ['2026', '3'])
        for values in sample['entry'].values():
            self.assertEqual(self.manager._evidence_term(values), ('2026', '3'))
        rows = self.manager._parse_list(sample['list'])['courses']
        classes = self.manager._parse_classes(sample['classes'])['classes']
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(classes), 3)
        self.assertEqual({r['class_id'] for r in rows}, {c['jxb_id'] for c in classes})
        self.assertEqual(classes[0]['remaining'], 15)
        self.browse()
        self.assertEqual(sample_path.read_text(encoding='utf-8'), text)
        self.assertEqual(len(self.calls), 10)  # 每次刷新入口、补头、两个列表窗口及班级
        context = self.manager._read_context()
        for block in ('02', '03', '04'):
            course_cache.record_sample(context, block, 'list', self.listing)
        self.assertEqual(len(list((self.switch / 'samples').glob('*.json'))), 3)

    def test_monitor_reads_and_wrong_course_do_not_add_samples(self):
        self.switch.mkdir()
        self.manager._init_selection()
        context = self.manager._read_context()
        self.manager._fetch_block_rows('01', context=context)
        self.manager._fetch_class_list('ORIGINAL_COURSE', kklxdm='01', context=context)
        self.assertFalse((self.switch / 'samples').exists())
        self.manager.search_courses(category_kklxdm='01', refresh=True)
        course_cache.record_sample(context, '01', 'classes', ('OTHER', self.classes))
        sample_path, = (self.switch / 'samples').glob('*.json')
        self.assertNotIn('classes', json.loads(sample_path.read_text(encoding='utf-8')))

    def test_recording_failure_preserves_browse_behavior(self):
        self.switch.mkdir()
        with patch.object(course_cache.os, 'mkdir', side_effect=PermissionError):
            self.browse()
        self.assertFalse((self.switch / 'samples').exists())
        with patch.object(course_cache, 'record_sample', side_effect=RuntimeError):
            self.browse()
