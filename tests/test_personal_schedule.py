"""Synthetic timetable and browser objects only, with no live session files."""
import json
import shutil
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, mock_open, patch

sys.path.insert(0, 'course_grabber')
from auth import JW_Session, ScheduleError, BASE_URL, _schedule_grid
with patch('builtins.open', mock_open(read_data='offline-test-key')):
    import app as app_module


DAYS = ['星期' + day for day in '一二三四五六日']
TABLE = [['合成课表'], ['时间段', '节次'] + DAYS,
         ['上午', '1-2节', '合成数学 1-15周(单) 示例楼 必修', '', '', '', '', '', '']]


class PersonalScheduleTests(unittest.TestCase):
    def setUp(self):
        self.jw = JW_Session()
        self.jw.logged_in = True
        self.jw.username = 'synthetic'

    def test_closed_selection_uses_only_personal_term(self):
        with patch.object(self.jw, '_schedule_tables', return_value=[TABLE]) as query:
            result = self.jw.get_schedule('2026', '12')
        query.assert_called_once_with('2026', '12')
        event = result['courses'][0]
        self.assertEqual((event['name'], event['day'], event['period_start'], event['period_end']),
                         ('合成数学', '星期一', 1, 2))
        self.assertEqual(event['weeks_str'], '1-15周(单)')
        self.assertEqual(event['weeks'], list(range(1, 16, 2)))
        self.assertEqual(result['term'], dict(xnm='2026', xqm='12'))

    def test_empty_grid_and_missing_data_differ(self):
        empty = [TABLE[0], TABLE[1], ['上午', '1-2节'] + [''] * 7]
        with patch.object(self.jw, '_schedule_tables', return_value=[empty]):
            self.assertEqual(self.jw.get_schedule('2026', '3')['courses'], [])
        for tables in ([], [[]], [[TABLE[1]]], [[TABLE[0], TABLE[1], ['上午']]]):
            with self.subTest(tables=tables), patch.object(self.jw, '_schedule_tables', return_value=tables):
                with self.assertRaises(ScheduleError) as caught:
                    self.jw.get_schedule('2026', '3')
                self.assertEqual(caught.exception.code, 'data_missing')

    def test_merged_periods_preserve_weekday_and_do_not_duplicate_courses(self):
        empty = ('', 1, 1)
        grid = _schedule_grid([
            [('上午', 2, 1), ('1', 1, 1), empty, empty, ('合成数学 1-15周', 2, 1)] + [empty]*4,
            [('2', 1, 1), empty, empty, ('合成物理 1-8周', 1, 1)] + [empty]*3,
        ])
        with patch.object(self.jw, '_schedule_tables', return_value=[grid]):
            events = self.jw.get_schedule('2026', '3')['courses']
        self.assertEqual([(x['day'], x['period_start'], x['period_end']) for x in events],
                         [('星期三', 1, 2), ('星期四', 2, 2)])
        with self.assertRaises(ScheduleError):
            _schedule_grid([[('上午', 2, 1)]])

    def test_invalid_term_and_logged_out_send_nothing(self):
        with patch.object(self.jw, '_schedule_tables') as query:
            for year, term in ((None, '3'), ('2026', '16'), ('2026', '1')):
                with self.assertRaises(ScheduleError):
                    self.jw.get_schedule(year, term)
            self.jw.logged_in = False
            with self.assertRaises(ScheduleError) as caught:
                self.jw.get_schedule('2026', '3')
            self.assertEqual(caught.exception.code, 'session')
            query.assert_not_called()

    def test_compact_courses_and_practice_note(self):
        first = '合成数学(Ⅰ)(1-2节)1-5周,7-9周浙大城市学院教七110尚甲(2026-2027-1)-A-1考试必修'
        second = '合成体育(1-2节)2-8周(双)浙大城市学院风雨操场主馆杭小乙(2026-2027-1)-B-2选修'
        body = [[(x, 1, 1) for x in ['上午', '1-2节', first+second] + ['']*6],
                [('实践课程：合成实践（共16周）/1-16周', 1, 9)]]
        with patch.object(self.jw, '_schedule_tables', return_value=[_schedule_grid(body)]):
            a, b = self.jw.get_schedule('2026', '3')['courses']
        self.assertEqual((a['name'], a['teacher'], a['location'], a['nature']),
                         ('合成数学(Ⅰ)', '尚甲', '教七110', '必修'))
        self.assertEqual(a['weeks'], [1, 2, 3, 4, 5, 7, 8, 9])
        self.assertEqual((b['name'], b['teacher'], b['location'], b['nature']),
                         ('合成体育', '杭小乙', '风雨操场主馆', '选修'))
        self.assertEqual(b['weeks'], [2, 4, 6, 8])
        with self.assertRaises(ScheduleError):
            _schedule_grid([[('合成实践(3-4节)1-16周', 1, 9)]])

    def test_account_change_discards_result(self):
        def change(*args):
            self.jw.username = 'another-synthetic'
            return [TABLE]
        with patch.object(self.jw, '_schedule_tables', side_effect=change):
            with self.assertRaises(ScheduleError) as caught:
                self.jw.get_schedule('2026', '3')
        self.assertEqual(caught.exception.code, 'session')

    def _mock_browser(self):
        driver = Mock()
        browser = driver.chromium.launch.return_value
        page = browser.new_context.return_value.new_page.return_value
        page.url = BASE_URL + '/kbcx/xskbcx_cxXskbcxIndex.html'
        page.goto.return_value.status = 200
        page.content.return_value = '<html></html>'
        page.evaluate.return_value = [[[(text, 1, 1) for text in TABLE[2]]]]
        module = SimpleNamespace(sync_playwright=Mock())
        module.sync_playwright.return_value.__enter__ = Mock(return_value=driver)
        module.sync_playwright.return_value.__exit__ = Mock(return_value=False)
        return module, browser, page

    @unittest.skipUnless(shutil.which('node'), 'Node is needed for page extraction')
    def test_page_with_reversed_array_callback_arguments(self):
        module, _, page = self._mock_browser()
        with patch.dict(sys.modules, {'playwright.sync_api': module}):
            self.jw.get_schedule('2026', '3')
        extract = page.evaluate.call_args.args[0]
        script = r"""
const assert = require('node:assert/strict');
const rows = SOURCE.map(values => ({
    textContent:values.join(''),
    cells:values.map(textContent=>({textContent,innerText:textContent,rowSpan:1,colSpan:1}))
}));
const document = {
    getElementById:id=>({value:id==='xnm'?'2026':'3'}),
    getElementsByTagName:()=>[{rows}]
};
for(const name of ['filter','some','every']){
    const original=Array.prototype[name];
    Array.prototype[name]=function(fn){return original.call(this,(item,index)=>fn(index,item,this))};
}
const before={cells:new WeakMap(),titles:new WeakMap()};
const extract=EXTRACT;
assert.equal(extract([before,'2026','3',false]).length,1);
for(const c of rows[2].cells)before.cells.set(c,c.textContent);
assert.equal(extract([before,'2026','3',false]).length,0);
"""
        subprocess.run(['node', '-'], input=script.replace('SOURCE', json.dumps(TABLE))
                       .replace('EXTRACT', extract).encode(), check=True)

    def test_page_flow_reuses_history_without_session_file(self):
        module, browser, page = self._mock_browser()
        with patch.dict(sys.modules, {'playwright.sync_api': module}):
            result = self.jw.get_schedule('2026', '3')
            self.assertEqual(len(result['courses']), 1)
            page.select_option.assert_any_call('#xqm', '3', force=True)
            page.evaluate.assert_any_call('cxKbContent(paramMap(),xszd)')
            browser.close.assert_called_once()
            for value, reason in ((None, '学期已变化'), ([], 'KB06')):
                page.evaluate.return_value = value
                with self.assertRaises(ScheduleError) as caught:
                    self.jw.get_schedule('2026', '3')
                self.assertIn(reason, str(caught.exception))
            for method, preceding, reason in (
                    (page.select_option, 1, '学期'),
                    (page.evaluate, 0, 'KB01'),
                    (page.wait_for_function, 0, 'KB02'),
                    (page.evaluate_handle, 0, 'KB04'),
                    (page.evaluate, 2, 'KB05'),
                    (page.evaluate, 1, '课表查询功能')):
                with self.subTest(reason=reason):
                    method.side_effect = [None] * preceding + [RuntimeError('private browser details')]
                    with self.assertRaises(ScheduleError) as caught:
                        self.jw.get_schedule('2026', '12')
                    self.assertEqual(caught.exception.code, 'query_failed')
                    self.assertIn(reason, str(caught.exception))
                    self.assertNotIn('private', str(caught.exception))
                    self.assertIsInstance(caught.exception.__cause__, RuntimeError)
                    method.side_effect = None
            page.goto.return_value.status = 401
            with self.assertRaises(ScheduleError) as caught:
                self.jw.get_schedule('2026', '3')
            self.assertEqual(caught.exception.code, 'session')


class PersonalScheduleRouteTests(unittest.TestCase):
    def setUp(self):
        self.jw = SimpleNamespace(logged_in=True, get_schedule=Mock(return_value={
            'courses': [], 'term': {'xnm': '2026', 'xqm': '3'}}))
        self.client = app_module.app.test_client()

    def post(self, data):
        return self.client.post('/api/schedule', json=data).get_json()

    def test_term_contract_and_empty_success_without_manager(self):
        with patch.object(app_module, '_cm', return_value=(self.jw, None)):
            result = self.post(dict(xnm='2026', xqm='3'))
        self.assertTrue(result['ok'])
        self.assertEqual(result['courses'], [])
        self.jw.get_schedule.assert_called_once_with('2026', '3')

    def test_identity_injection_and_account_switch_discard(self):
        with patch.object(app_module, '_cm', return_value=(self.jw, None)):
            self.assertEqual(self.post(dict(xnm='2026', xqm='3', xh='other'))['code'], 'invalid_term')
            self.jw.get_schedule.assert_not_called()
        with patch.object(app_module, '_cm', side_effect=[(self.jw, None), (None, None)]):
            result = self.post(dict(xnm='2026', xqm='3'))
        self.assertEqual(result['code'], 'session')
        self.assertNotIn('courses', result)

    def test_errors_are_distinct_and_do_not_leak_exception(self):
        with patch.object(app_module, '_cm', return_value=(self.jw, None)):
            for code in ('session', 'query_failed', 'data_missing', 'dependency_missing'):
                self.jw.get_schedule.side_effect = ScheduleError('合成错误', code=code)
                result = self.post(dict(xnm='2026', xqm='3'))
                self.assertFalse(result['ok'])
                self.assertEqual(result['error_kind'], code)
                self.assertNotIn('courses', result)
            self.jw.get_schedule.side_effect = ValueError('PRIVATE')
            self.assertNotIn('PRIVATE', str(self.post(dict(xnm='2026', xqm='3'))))


if __name__ == '__main__':
    unittest.main()
