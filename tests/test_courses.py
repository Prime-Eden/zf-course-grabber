import sys
import json
import base64
import os
import types
import unittest
import tempfile

import time as _time

sys.path.insert(0, 'course_grabber')

# ⚠️ 测试隔离：course_cache 模块默认写项目内的 course_cache.json。
# 若测试读到真实缓存，「抓取报错必须如实报错」等断言会被"磁盘回落"掩盖
# （表现为返回旧数据而不是 error）。统一重定向到临时文件并清空惰性缓存。
import course_cache as _cc  # noqa: E402

_cc.CACHE_FILE = os.path.join(tempfile.mkdtemp(prefix='cc_test_'), 'course_cache.json')
_cc._cache = {}
_cc.DISABLED = True     # 默认全局禁用；要测磁盘缓存的用例自行开启（见 DiskCacheTests）

from courses import (
    SELECT_DEFAULTS, DROP_DEFAULTS, XK_MIN_INTERVAL, XK_MAX_RETRY,
    CourseManager as RawCourseManager, CourseInfo, GrabTask, parse_weeks, xk_gate,
)

from tests.test_selection_term import prime_context, inputs


def CourseManager(session):
    manager = RawCourseManager(session)
    manager._categories = [{'kklxdm': session.student_info.get('kklxdm') or '01',
                            'xkkz_id': session.student_info.get('xkkz_id') or 'round'}]
    prime_context(manager)
    return manager


class FakeSession:
    def __init__(self, student_info):
        self.student_info = student_info
        self.calls = []
        self.chosen_fixture = []
        # 教务退课接口返回纯文本数字，默认给 JSON 形态以便既有断言继续成立
        self.drop_text = '{"ok":true,"msg":"退课成功","raw":{}}'
        # 课程列表（XK_DISPLAY）响应，按需覆盖；默认 -1 表示无数据
        self.list_json = {'flag': '-1', 'tmpList': []}
        # 窗口化课程列表：{(kklxdm, kspage): tmpList}；'*' 通配任意板块。
        # 命中窗口键时返回 {'flag':'1','tmpList':...}，否则回落 list_json。
        self.list_windows = {}

    def _req(self, path, method='GET', data=None, expect_json=False):
        recorded = {'path': path, 'method': method, 'data': dict(data or {})}
        self.calls.append(recorded)
        if 'cxZzxkYzbIndex' in path:
            block = self.student_info.get('kklxdm') or '01'
            return inputs(xkxnm='2026', xkxqm='3', iskxk='1') + f'<a role="tab" onclick="queryCourse(this,\'{block}\',\'round\')">课程</a>'
        if 'cxZzxkYzbDisplay' in path:
            return inputs(xkxnm='2026', xkxqm='3', rwlx=self.student_info.get('rwlx') or '2',
                          xklc=self.student_info.get('xklc') or '1', isinxksj='1')
        text = '{"flag":"-1","msg":"unknown"}'
        if 'xkBcZyZzxkYzb.html' in path:
            text = '{"flag":"1"}'
        elif 'tuikBcZzxkYzb.html' in path:
            text = self.drop_text
        elif 'ChoosedDisplay' in path:
            text = json.dumps(self.chosen_fixture)
        elif 'cxZzxkYzbPartDisplay' in path:
            kk = (data or {}).get('kklxdm') or ''
            try:
                ks = int((data or {}).get('kspage') or 0)
            except (TypeError, ValueError):
                ks = 0
            hit = None
            for key in ((kk, ks), ('*', ks)):
                if key in self.list_windows:
                    hit = self.list_windows[key]
                    break
            text = json.dumps({'flag': '1', 'tmpList': hit}) if hit is not None \
                else json.dumps(self.list_json)
        elif 'cxJxbWithKchZzxkYzb' in path:
            cid = str((data or {}).get('kch_id') or '')
            text = json.dumps(self.class_by_cid[cid]) if cid in self.class_by_cid \
                else self.class_text
        return json.loads(text) if expect_json else text


class CourseManagerTaskTests(unittest.TestCase):
    def setUp(self):
        self.chosen_fixture = [
            {
                'kch': 'D70031',
                'kch_id': 'X1',
                'kcmc': '乒乓球Ⅰ',
                'jxb_id': 'J1',
                'do_jxb_id': 'D1',
                'jxbmc': '(2025-2026-2)-D70031-C25123-6',
                'jsxx': 'C25123/李昕怡/无',
                'xf': '1.0',
                'kklxmc': '体育分项',
                'jxbrs': '34',
                'yxzrs': '30',
                'jxdd': '体育馆乒乓球房',
                'sksj': '星期三第1-2节{1-16周}',
                'zixf': '0',
                'sxbj': '1',
            }
        ]

    def test_task_has_independent_xnm_xqm_defaults(self):
        task = GrabTask('task_1', CourseInfo('C1'))
        self.assertEqual(task.xnm, '')
        self.assertEqual(task.xqm, '')

    def test_add_course_does_not_mutate_manager_xnm_xqm(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '10'})
        mgr = CourseManager(sess)
        mgr.tasks = {}
        # 不写死年份：默认学期会随选课阶段演进，这里只断言 add_course 不回写 manager
        base_xnm, base_xqm = mgr.xnm, mgr.xqm
        self.assertEqual((base_xnm, base_xqm), ('2026', '3'))

        mgr.add_course('C1', xnm='2026', xqm='1')
        mgr.add_course('C2', xnm='2027', xqm='2')

        self.assertEqual(mgr.xnm, base_xnm)
        self.assertEqual(mgr.xqm, base_xqm)
        self.assertEqual(mgr.tasks['C1'].xnm, '2026')
        self.assertEqual(mgr.tasks['C1'].xqm, '3')
        self.assertEqual(mgr.tasks['C2'].xnm, '2027')
        self.assertEqual(mgr.tasks['C2'].xqm, '12')

    def test_monitor_respects_target_class(self):
        for target, available, full, expected in [
            ('A', ['B'], None, []),
            ('A', ['B', 'A'], 'A', []),
            ('A', ['B', 'A'], None, ['A']),
            ('', ['B', 'A'], None, ['B']),
        ]:
            with self.subTest(target=target, available=available, full=full):
                sess = FakeSession({})
                mgr = CourseManager(sess)
                mgr._categories = [{'kklxdm': '10', 'xkkz_id': 'round'}]
                prime_context(mgr)
                mgr.add_course('C1', target_jxb_id=target, kklxdm='10')
                mgr._fetch_class_list = lambda *args, **kwargs: {
                    'classes': [{'jxb_id': cid, 'remaining': 0 if cid == full else 1,
                                 'is_full': cid == full}
                                for cid in available]
                }
                result = mgr._check_course('C1')
                submits = [c['data']['jxb_ids'] for c in sess.calls
                           if 'xkBcZyZzxkYzb.html' in c['path']]
                self.assertEqual(submits, expected)
                self.assertEqual(result['grabbed'], bool(expected))

    def test_check_course_uses_task_level_xnm_xqm(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '10'})
        mgr = CourseManager(sess)
        mgr.tasks = {}
        mgr.add_course('C1', xnm='2026', xqm='1')
        mgr.add_course('C2', xnm='2027', xqm='2')

        seen = []

        def fake_fetch(course_id, xnm=None, xqm=None, **kwargs):
            seen.append((course_id, xnm, xqm))
            return {
                'classes': [{
                    'jxb_id': 'jb1',
                    'teacher': '',
                    'time': '',
                    'location': '',
                    'weeks': '',
                    'capacity': '1',
                    'selected': '0',
                    'remaining': 1,
                    'is_full': False,
                    'extra': {},
                }],
            }
        mgr._fetch_class_list = fake_fetch

        mgr._check_course('C1')
        blocked = mgr._check_course('C2')
        self.assertFalse(blocked['grabbed'])

        # 查询与提交必须用同一个 task 级学期（此前查询走 manager 级默认值）
        self.assertEqual(seen[0][1:], ('2026', '3'))
        self.assertEqual(len(seen), 1, '其他学期任务不得使用当前上下文查询')

        # 断言「提交」请求，而不是按 calls 下标硬取 —— 板块解析会先在
        # add_course 阶段发一次选课首页请求，索引会漂移。
        submits = [c for c in sess.calls if 'xkBcZyZzxkYzb.html' in c['path']]
        self.assertEqual(len(submits), 1, '只有当前学期任务可以提交')
        self.assertEqual(submits[0]['data']['xkxnm'], '2026')
        self.assertEqual(submits[0]['data']['xkxqm'], '3')

    def test_submit_select_sends_paired_kklxdm_and_xkkz_id(self):
        """提交必须带配对的 kklxdm + xkkz_id。

        2026-09-11 实测认定：缺 xkkz_id 时教务回 {"msg":"不在选课时间内！"}，
        文案完全误导（教务自己 hidden 里 isinxksj=1、时段也开放）。
        带上配对的 xkkz_id 后返回 {}（校验层通过）。
        """
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2'})
        mgr = CourseManager(sess)
        mgr._categories = [
            {'kklxdm': '01', 'xkkz_id': 'XKZ_01', 'name': '主修课程'},
            {'kklxdm': '10', 'xkkz_id': 'XKZ_10', 'name': '通识选修课'},
        ]
        prime_context(mgr)
        cls = {'jxb_id': 'JB1'}

        mgr._submit_select('C1', cls, '2026', '3', kklxdm='10')

        body = sess.calls[-1]['data']
        self.assertEqual(body['kklxdm'], '10')
        self.assertEqual(body['xkkz_id'], 'XKZ_10', 'xkkz_id 必须与 kklxdm 同板块配对')
        self.assertTrue(body.get('xkkz_id'), 'xkkz_id 不可为空')

    def test_submit_select_empty_response_is_not_success(self):
        """教务返回空对象 {} 不是成功（校验通过但未处理），必须标记失败。"""
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2'})
        mgr = CourseManager(sess)
        mgr._categories = [{'kklxdm': '01', 'xkkz_id': 'X', 'name': '主修'}]
        prime_context(mgr)

        original = sess._req

        def empty_req(path, method='GET', data=None, expect_json=False):
            if 'xkBcZyZzxkYzb.html' in path:
                return {}
            return original(path, method=method, data=data, expect_json=expect_json)

        sess._req = empty_req
        payload = mgr._submit_select('C1', {'jxb_id': 'JB1'}, '2026', '3')

        self.assertNotEqual(payload.get('flag'), '1', '空响应不得当成功')
        self.assertTrue(payload.get('raw_empty'))

    def test_submit_select_includes_select_defaults(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '10'})
        mgr = CourseManager(sess)
        cls = type('Cls', (), {'get': lambda self, key, default='': 'x' if key == 'jxb_id' else (default or '')})()
        payload = mgr._submit_select('C1', cls, '2026', '1')

        self.assertEqual(payload['flag'], '1')
        # 必须带 gnmkdm：2026-09-11 选课期实测，缺它教务回误导性的「无操作权限！」
        self.assertEqual(sess.calls[0]['path'],
                         '/xsxk/zzxkyzb_xkBcZyZzxkYzb.html?gnmkdm=N253512')
        body = sess.calls[0]['data']
        for key in SELECT_DEFAULTS:
            self.assertIn(key, body)
        self.assertEqual(body['rwlx'], SELECT_DEFAULTS['rwlx'])

    def test_drop_course_includes_drop_defaults_and_context(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '10'})
        mgr = CourseManager(sess)
        result = mgr.drop_course('x', 'C1')

        self.assertTrue(result.get('ok'))
        # 同 _submit_select：退课接口也必须带 gnmkdm，否则回「无操作权限！」
        self.assertEqual(sess.calls[0]['path'],
                         '/xsxk/zzxkyzb_tuikBcZzxkYzb.html?gnmkdm=N253512')
        body = sess.calls[0]['data']
        for key in DROP_DEFAULTS:
            self.assertIn(key, body)
        self.assertEqual(body['txbsfrl'], DROP_DEFAULTS['txbsfrl'])
        self.assertEqual(body['njdm_id'], '1')
        self.assertEqual(body['zyh_id'], '2')
        self.assertEqual(body['kklxdm'], '10')

    def test_get_selected_courses_parses_real_keys(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '10'})
        sess.chosen_fixture = self.chosen_fixture
        mgr = CourseManager(sess)
        prime_context(mgr, ('2025', '12'))
        result = mgr.get_selected_courses('2025', '12')

        self.assertEqual(result['total'], 1)
        course = result['courses'][0]
        self.assertEqual(course['course_id'], 'D70031')
        self.assertEqual(course['name'], '乒乓球Ⅰ')
        self.assertEqual(course['class_id'], 'J1')
        self.assertEqual(course['do_id'], 'D1')
        self.assertEqual(course['class_name'], '(2025-2026-2)-D70031-C25123-6')
        self.assertEqual(course['teacher'], 'C25123/李昕怡/无')
        self.assertEqual(course['credit'], '1.0')
        self.assertEqual(course['category'], '体育分项')
        self.assertEqual(course['capacity'], '34')
        self.assertEqual(course['selected'], '30')
        self.assertEqual(course['place'], '体育馆乒乓球房')
        self.assertEqual(course['time'], '星期三第1-2节{1-16周}')
        self.assertEqual(course['optional'], '0')
        self.assertEqual(course['waiting'], '1')
        self.assertEqual(sess.calls[0]['data'], {'xkxnm': '2025', 'xkxqm': '12'})

    def test_parse_list_reads_real_keys(self):
        """课程列表解析：字段集以 2026-09-11 真实抓包为准。

        真实 tmpList 单条**只有 34 个字段**，且**不含**教师(jsxx)/时间(sksj)/
        地点(jxdd)/容量(jxbrl)/课程性质(kcxzmc)/学院(kkxymc) —— 那些只在
        班级列表接口有（见 test_parse_classes_* 与 _fetch_class_list）。

        旧测试用臆造的 payload（自己塞进 jsxx/jxbrs/kcxzmc）去断言「解析真实
        键名」，与本接口的真实字段集不符，属于自我实现的假测试，已替换。
        """
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        mgr = CourseManager(sess)
        # 与实测字段集一致（取自 2026-09-11 真实响应）
        payload = {
            'tmpList': [{
                'kch_id': '101177',
                'kch': '101177',
                'kcmc': '线性代数',
                'xf': '3.0',
                'jxb_id': '4EFE0378B18A82CBE063BDB73D0A7D46',
                'jxbmc': '(2026-2027-1)-101177-P07067-3',
                'jxbxf': '3.0',
                'kklxdm': '01',
                'yxzrs': '68',
            }],
            'flag': '1',
        }
        result = mgr._parse_list(payload)

        self.assertEqual(result['total'], 1)
        course = result['courses'][0]
        # 统一后的键名：course_id 与 id 同值，便于配合已选列表的前端
        self.assertEqual(course['course_id'], '101177')
        self.assertEqual(course['id'], '101177')
        self.assertEqual(course['name'], '线性代数')
        self.assertEqual(course['credit'], '3.0')
        self.assertEqual(course['class_id'], '4EFE0378B18A82CBE063BDB73D0A7D46')
        self.assertEqual(course['class_name'], '(2026-2027-1)-101177-P07067-3')
        self.assertEqual(course['kklxdm'], '01')
        self.assertEqual(course['selected'], '68')
        self.assertFalse(course['detail_loaded'])

    def test_parse_list_does_not_invent_class_level_fields(self):
        """课程列表解析不得臆造班级级字段（教师/时间/地点/容量/性质）。

        这些字段在本接口不存在，此前代码去取它们，导致返回空串、
        前端渲染出「教师/时间/地点全空、余量已满」。此处锁死该行为。
        """
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        mgr = CourseManager(sess)
        payload = {'tmpList': [{'kch_id': 'A1', 'kcmc': '线性代数', 'xf': '3.0'}]}
        course = mgr._parse_list(payload)['courses'][0]
        for k in ('teacher', 'time', 'location', 'weeks',
                  'capacity', 'remaining', 'nature', 'college', 'campus', 'mode'):
            self.assertEqual(course[k], '', f'{k} 应为空（需查班级列表接口）')

    def test_group_by_course_dedups_teaching_classes(self):
        """接口返回的是教学班列表（59 条 = 10 门课），需按课程号聚合。"""
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        mgr = CourseManager(sess)
        rows = [
            {'course_id': '101177', 'name': '线性代数', 'credit': '3.0',
             'class_id': 'J1', 'class_name': 'a', 'selected': '60'},
            {'course_id': '101177', 'name': '线性代数', 'credit': '3.0',
             'class_id': 'J2', 'class_name': 'b', 'selected': '68'},
            {'course_id': '101247', 'name': '概率统计A', 'credit': '3.0',
             'class_id': 'J3', 'class_name': 'c', 'selected': '80'},
        ]
        prime_context(mgr)
        grouped = mgr._group_by_course(rows)
        self.assertEqual(len(grouped), 2)
        self.assertEqual(grouped[0]['course_id'], '101177')
        self.assertEqual(grouped[0]['class_count'], 2)
        self.assertEqual(len(grouped[0]['classes']), 2)
        self.assertEqual(grouped[1]['course_id'], '101247')
        self.assertEqual(grouped[1]['class_count'], 1)

    def test_public_codes_are_searchable_without_replacing_course_identity(self):
        rows = RawCourseManager._parse_list({'tmpList': [
            {'kch_id': 'course-a', 'kch': 'F08072', 'jxb_id': 'J1'},
            {'kch_id': 'course-a', 'jxbmc': '(2026-2027-2)-A08081-X-1', 'jxb_id': 'J2'},
            {'kch_id': 'course-b', 'kch': 'A08081', 'jxb_id': 'J3'},
        ]})['courses']
        search = RawCourseManager._filter_courses_by_keyword
        self.assertEqual(search(rows, ' f08072 '), rows[:1])
        grouped = RawCourseManager._group_by_course(rows)
        self.assertEqual(grouped[0]['course_code'], 'F08072,A08081')
        self.assertEqual([r['id'] for r in search(grouped, 'a08081')], ['course-a', 'course-b'])
        mgr = CourseManager(FakeSession({}))
        mgr._get_block_rows = lambda *a, **kw: (rows, '')
        result = mgr.search_courses(keyword='F08072')
        self.assertEqual(result['filtered_total'], 1)
        self.assertEqual(result['courses'][0]['class_count'], 2)

    def test_enrich_courses_picks_class_with_most_remaining(self):
        """补齐时取「余量最多的班」作为课程汇总，并透出全部班级。"""
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        mgr = CourseManager(sess)
        mgr._fetch_class_list = lambda cid, xnm=None, xqm=None, use_cache=False, kklxdm=None, context=None: {'classes': [
            {'jxb_id': 'J1', 'teacher': 'A', 'time': 't1', 'location': 'L1',
             'capacity': '100', 'selected': '99', 'remaining': 1, 'is_full': False,
             'extra': {}},
            {'jxb_id': 'J2', 'teacher': 'B', 'time': 't2', 'location': 'L2',
             'capacity': '60', 'selected': '40', 'remaining': 20, 'is_full': False,
             'extra': {}},
        ]}
        out = mgr.enrich_courses(['101177'], max_courses=1)
        d = out['101177']
        self.assertEqual(d['teacher'], 'B')
        self.assertEqual(d['remaining'], 20)
        self.assertEqual(d['location'], 'L2')
        self.assertEqual(len(d['classes']), 2)

    def test_enrich_courses_failure_does_not_abort_others(self):
        """单门课补齐失败不影响其余课程。"""
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        mgr = CourseManager(sess)

        def fake(cid, xnm=None, xqm=None, use_cache=False, kklxdm=None, context=None):
            if cid == 'BAD':
                raise RuntimeError('boom')
            return {'classes': [{'jxb_id': 'J', 'teacher': 'T', 'time': '', 'location': '',
                                 'capacity': '10', 'selected': '1', 'remaining': 9,
                                 'is_full': False, 'extra': {}}]}

        mgr._fetch_class_list = fake
        out = mgr.enrich_courses(['BAD', 'OK'], max_courses=2)
        self.assertIn('error', out['BAD'])
        self.assertEqual(out['OK']['remaining'], 9)

    def test_parse_classes_reads_extended_real_keys(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '10'})
        mgr = CourseManager(sess)
        payload = [{
            'do_jxb_id': 'J1',
            'jxbmc': '大学物理实验-0001',
            'jxbrl': '30',
            'yxzrs': '15',
            'jxbxf': '1.5',
            'jxbzls': '1-9周',
            'kcxzmc': '必修',
            'kkxymc': '医学院',
            'xqumc': '主校区',
            'jxms': '实验',
        }]
        result = mgr._parse_classes(payload)

        cls = result['classes'][0]
        self.assertEqual(cls['extra']['jxbxf'], '1.5')
        self.assertEqual(cls['extra']['jxbzls'], '1-9周')
        self.assertEqual(cls['extra']['kcxzmc'], '必修')
        self.assertEqual(cls['extra']['kkxymc'], '医学院')
        self.assertEqual(cls['extra']['xqumc'], '主校区')
        self.assertEqual(cls['extra']['jxms'], '实验')

    def test_weeks_parsed_from_sksj_not_zcm(self):
        """2026/1 真实数据中 zcm/kcxqz/kssjd 均不存在，周次只在 sksj 的 {..} 内。"""
        self.assertEqual(parse_weeks('星期四第6-8节{1-17周}'), '1-17周')
        self.assertEqual(parse_weeks(''), '')
        # 官网真实样例（2026-08-28 已选课程接口）：多时间段以 <br/> 分隔，
        # 且末段缺右括号，必须全部保留而不是只取第一段
        real = ('星期三第8-9节{17周}<br/>星期四第8-9节{17周}'
                '<br/>星期五第8-9节{1-8周,10-12周,14周')
        self.assertEqual(parse_weeks(real), '17周、1-8周,10-12周,14周')
        mgr = CourseManager(FakeSession({}))
        item = mgr._class_item({
            'sksj': '星期三第3-4节{1-9周}', 'jxbrl': '41', 'yxzrs': '12',
            'do_jxb_id': 'D1', 'jsxx': 'C23032/程瑜瑶/助理研究员',
        })
        self.assertEqual(item['weeks'], '1-9周')
        self.assertEqual(item['remaining'], 29)
        self.assertEqual(item['jxb_id'], 'D1')

    def test_drop_course_accepts_plain_text_status(self):
        """退课接口返回纯文本数字，不能被 json 解析失败误判为失败。"""
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '10'})
        sess.drop_text = '1'
        self.assertTrue(CourseManager(sess).drop_course('jb1', 'C1')['ok'])

        sess.drop_text = '0'
        self.assertFalse(CourseManager(sess).drop_course('jb1', 'C1')['ok'])

    def test_xk_gate_urgent_skips_queue(self):
        """发现余量后的提交请求不排队，保证抢课响应速度。"""
        t0 = _time.time()
        with xk_gate(urgent=True):
            pass
        with xk_gate(urgent=True):
            pass
        self.assertLess(_time.time() - t0, XK_MIN_INTERVAL)

    def test_local_keyword_filter_actually_filters(self):
        """关键词过滤必须在本地区生效 —— 教务侧过滤实测无效（2026-09-11）。

        背景：XK_DISPLAY 对 kcm/kch/kcmc/keyword/searchKey 全部不响应
        （实测传 kcm='线性代数' 与不传结果完全一致：59 条、head/tail 相同）。
        因此过滤只能靠 _filter_courses_by_keyword，本测试锁住这个契约。
        """
        rows = [
            {'course_id': '101177', 'name': '线性代数'},
            {'course_id': '101247', 'name': '概率统计A'},
            {'course_id': '109007', 'name': '马克思主义基本原理'},
            {'course_id': 'C15012', 'name': '中国经济史',
             'teacher': 'C24123/线性/教授'},
        ]
        mgr = CourseManager(FakeSession({}))

        # 子串匹配（用户习惯输「线性」找「线性代数」）
        got = mgr._filter_courses_by_keyword(rows, '线性')
        self.assertEqual([r['course_id'] for r in got], ['101177', 'C15012'],
                         '应同时命中课程名与教师名中的「线性」')

        # 课程号匹配
        got = mgr._filter_courses_by_keyword(rows, '101247')
        self.assertEqual([r['course_id'] for r in got], ['101247'])

        # 大小写不敏感 + 首尾空白
        got = mgr._filter_courses_by_keyword(rows, '  c15012  ')
        self.assertEqual([r['course_id'] for r in got], ['C15012'])

        # 空关键词/纯空白 → 原样返回（不能把列表清空）
        self.assertEqual(len(mgr._filter_courses_by_keyword(rows, '')), 4)
        self.assertEqual(len(mgr._filter_courses_by_keyword(rows, '   ')), 4)
        self.assertEqual(len(mgr._filter_courses_by_keyword(rows, '\u3000')), 4)

        # 全角空格也要能吃掉
        got = mgr._filter_courses_by_keyword(rows, '\u3000线性代数')
        self.assertEqual([r['course_id'] for r in got], ['101177'])

        # 无命中 → 空列表（不是原样返回）
        self.assertEqual(mgr._filter_courses_by_keyword(rows, '不存在的课'), [])

    def test_search_courses_applies_local_keyword_filter(self):
        """search_courses 把本地过滤接进主链路（regression：曾只传给教务就当作过滤了）。"""
        sess = FakeSession({
            'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01',
            'rwlx': '1', 'xklc': '3',
        })
        sess.list_json = {
            'flag': '1',
            'tmpList': [
                {'kch_id': '101177', 'kch': '101177', 'kcmc': '线性代数',
                 'jxb_id': 'J1', 'jxbmc': '班1', 'xf': '3.0', 'kklxdm': '01'},
                {'kch_id': '101247', 'kch': '101247', 'kcmc': '概率统计A',
                 'jxb_id': 'J2', 'jxbmc': '班2', 'xf': '3.0', 'kklxdm': '01'},
            ],
        }
        mgr = CourseManager(sess)
        r = mgr.search_courses(keyword='线性', category_kklxdm='01',
                               distinct=True, enrich=False)
        self.assertEqual(len(r.get('courses') or []), 1)
        self.assertEqual(r['courses'][0]['course_id'], '101177')
        # 过滤前后条数都要留痕，便于前端显示「59 → 1」
        self.assertEqual(r.get('raw_total'), 2)
        self.assertEqual(r.get('filtered_total'), 1)
        self.assertEqual(r.get('keyword'), '线性')


class XkUrlGnmkdmTests(unittest.TestCase):
    """回归：所有选课族端点必须带 gnmkdm。

    2026-09-11 选课期实测：XK_SELECT / XK_DROP 漏 gnmkdm 时教务回
    「无操作权限！」——文案完全指向权限问题，实际只是少了功能模块码。
    这类坑排查成本极高（会误判为账号没资格 / 不在选课名单），
    故用测试锁死，防止未来被「简化」掉。
    """

    def test_xk_url_appends_gnmkdm(self):
        from courses import _xk_url, GNMKDM
        self.assertEqual(_xk_url('/a/b.html'), f'/a/b.html?gnmkdm={GNMKDM}')

    def test_xk_url_uses_ampersand_when_query_exists(self):
        from courses import _xk_url, GNMKDM
        self.assertEqual(_xk_url('/a/b.html?x=1'), f'/a/b.html?x=1&gnmkdm={GNMKDM}')

    def test_select_url_carries_gnmkdm(self):
        mgr = CourseManager(FakeSession({}))
        self.assertIn('gnmkdm=', mgr._select_url)

    def test_class_list_request_carries_gnmkdm(self):
        from courses import XK_CLASS_FIELDS
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        sess.calls = []
        mgr = CourseManager(sess)
        mgr._fetch_class_list('101177')
        self.assertIn('gnmkdm=', sess.calls[0]['path'])


class ContextFieldsKklxdmTests(unittest.TestCase):
    """回归：_context_fields 的 kklxdm 必须能按课程板块覆盖（B4）。

    2026-09-11 实测：同一门板块 10 的课（kch_id=201237），
    kklxdm='10' 返回 1 个班、kklxdm='01' 返回 0 个班。
    此前该字段固定回落 _categories[0]（板块 01），导致非 01 板块的课程
    在前端永远显示「没有教学班」。
    """

    def _mgr_with_categories(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2'})
        mgr = CourseManager(sess)
        mgr._categories = [
            {'kklxdm': '01', 'xkkz_id': 'KZ01', 'name': '主修课程'},
            {'kklxdm': '10', 'xkkz_id': 'KZ10', 'name': '通识选修课'},
        ]
        prime_context(mgr)
        return mgr

    def test_explicit_kklxdm_overrides_default(self):
        mgr = self._mgr_with_categories()
        ctx = mgr._context_fields(kklxdm='10')
        self.assertEqual(ctx['kklxdm'], '10')
        # xkkz_id 必须与 kklxdm 配对，否则提交/查询会被拒
        self.assertEqual(ctx['xkkz_id'], 'KZ10')

    def test_default_falls_back_to_first_category(self):
        mgr = self._mgr_with_categories()
        ctx = mgr._context_fields()
        self.assertEqual(ctx['kklxdm'], '01')

    def test_unknown_kklxdm_still_uses_given_code(self):
        mgr = self._mgr_with_categories()
        ctx = mgr._context_fields(kklxdm='05')
        # 找不到配对 tab 时也不能悄悄换成板块 01，宁可带上调用方给的值
        self.assertEqual(ctx['kklxdm'], '05')

    def test_drop_course_accepts_kklxdm(self):
        mgr = self._mgr_with_categories()
        mgr.drop_course('jxb', 'C1', kklxdm='10')
        self.assertEqual(mgr.session.calls[0]['data']['kklxdm'], '10')


class DropCourseResultTests(unittest.TestCase):
    """回归：退课成功判定必须容忍双层引号。

    2026-09-11 实测：教务返回 '"1"'（JSON 字符串），已成功退课但旧代码
    返回 ok=False，前端显示"退课失败"而课表实际已变。
    """

    def _mgr(self, drop_text):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        sess.drop_text = drop_text
        return CourseManager(sess)

    def test_plain_1_is_success(self):
        self.assertTrue(self._mgr('1').drop_course('jxb', 'C1').get('ok'))

    def test_quoted_1_is_success(self):
        # _xk_req 解析后常见形态
        self.assertTrue(self._mgr('"1"').drop_course('jxb', 'C1').get('ok'))

    def test_whitespace_quoted_1_is_success(self):
        self.assertTrue(self._mgr(' "1" ').drop_course('jxb', 'C1').get('ok'))

    def test_zero_is_failure(self):
        self.assertFalse(self._mgr('0').drop_course('jxb', 'C1').get('ok'))


def _tmp_rows(cid, name, count, kklxdm='01'):
    """构造 tmpList 教学班行：同一门课 count 个教学班。"""
    return [{'kch_id': cid, 'kch': cid, 'kcmc': name,
             'jxb_id': f'J{cid}-{i}', 'jxbmc': f'({cid})班{i}',
             'xf': '3.0', 'kklxdm': kklxdm} for i in range(count)]


class BlockCachePaginationTests(unittest.TestCase):
    """2026-09-11 升级：整板块抓取 + 块缓存 + 自研分页（借鉴 cookie9 形态）。

    背景：kspage/jspage 是「10 门课一个窗口」，旧实现只查第一窗，板块里
    第 11 门之后的课全部漏掉（数据结构系列在板块 01 的第 2/3 窗，搜索恒 0 条）。
    教务不回真实总数（totalResult 恒 0），分页只能在本地做。
    """

    def _mgr(self, windows):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01',
                            'rwlx': '1', 'xklc': '3'})
        sess.list_windows = windows
        return CourseManager(sess)

    @staticmethod
    def _part_calls(mgr):
        return [c for c in mgr.session.calls
                if 'cxZzxkYzbPartDisplay' in c['path']]

    def test_full_block_fetch_unions_all_windows(self):
        windows = {
            ('*', 1): _tmp_rows('A', '课程甲', 1),
            ('*', 11): _tmp_rows('B', '数据结构基础', 1),
        }
        mgr = self._mgr(windows)
        r = mgr.search_courses(category_kklxdm='01', distinct=True, enrich=False)
        self.assertEqual([c['course_id'] for c in r['courses']], ['A', 'B'])
        self.assertEqual(r['raw_total'], 2)
        # 窗口2为空（回落 list_json）后停住，不能继续打窗口3
        self.assertEqual(len(self._part_calls(mgr)), 3)

    def test_stop_on_duplicate_window(self):
        rows = _tmp_rows('A', '课程甲', 2)
        windows = {('*', 1): rows, ('*', 11): rows}
        mgr = self._mgr(windows)
        r = mgr.search_courses(category_kklxdm='01', distinct=True, enrich=False)
        self.assertEqual(len(self._part_calls(mgr)), 2, '窗口全重复时立即停')
        self.assertEqual(r['raw_total'], 2)

    def test_block_cache_serves_repeat_searches(self):
        windows = {('*', 1): _tmp_rows('A', '课程甲', 1)}
        mgr = self._mgr(windows)
        r1 = mgr.search_courses(category_kklxdm='01', enrich=False)
        n1 = len(self._part_calls(mgr))
        r2 = mgr.search_courses(category_kklxdm='01', enrich=False)
        self.assertEqual(len(self._part_calls(mgr)), n1, 'TTL 内重复搜索不得再打教务')
        self.assertEqual(r2['total'], r1['total'])

    def test_force_refresh_bypasses_cache(self):
        windows = {('*', 1): _tmp_rows('A', '课程甲', 1)}
        mgr = self._mgr(windows)
        mgr.search_courses(category_kklxdm='01', enrich=False)
        windows[('*', 1)] = _tmp_rows('A', '课程甲', 1) + _tmp_rows('B', '课程乙', 1)
        r = mgr.search_courses(category_kklxdm='01', enrich=False, refresh=True)
        self.assertEqual(r['total'], 2, 'refresh=True 必须绕过缓存重新抓取')

    def test_pagination_meta_and_slicing(self):
        rows = []
        for i in range(12):
            rows += _tmp_rows(f'C{i:02d}', f'课程{i:02d}', 1)
        windows = {('*', 1): rows}
        mgr = self._mgr(windows)
        p1 = mgr.search_courses(category_kklxdm='01', page=1, page_size=10, enrich=False)
        self.assertEqual(p1['total'], 12)
        self.assertEqual(p1['pages'], 2)
        self.assertTrue(p1['has_more'])
        self.assertEqual(len(p1['courses']), 10)
        p2 = mgr.search_courses(category_kklxdm='01', page=2, page_size=10, enrich=False)
        self.assertFalse(p2['has_more'])
        self.assertEqual(len(p2['courses']), 2)
        self.assertEqual([c['course_id'] for c in p2['courses']], ['C10', 'C11'])

    def test_keyword_hits_course_beyond_first_window(self):
        """隐藏缺陷回归：目标课在窗口 2，关键词搜索必须能找到。"""
        windows = {
            ('*', 1): _tmp_rows('A', '课程甲', 1),
            ('*', 11): _tmp_rows('B', '数据结构基础', 1),
        }
        mgr = self._mgr(windows)
        r = mgr.search_courses(keyword='数据结构', category_kklxdm='01', enrich=False)
        self.assertEqual(r['filtered_total'], 1)
        self.assertEqual(r['courses'][0]['course_id'], 'B')
        # 窗口2空（list_json 回落）后再停
        self.assertLessEqual(len(self._part_calls(mgr)), 3)

    def test_all_blocks_union_when_kklxdm_empty(self):
        """「全部」tab 显式传空串 -> 全板块并集，而非静默回落板块 01。"""
        windows = {
            ('01', 1): _tmp_rows('A', '课程甲', 1, kklxdm='01'),
            ('10', 1): _tmp_rows('Z', '数据结构基础', 1, kklxdm='10'),
            ('05', 1): _tmp_rows('T', '体育分项课', 1, kklxdm='05'),
        }
        mgr = self._mgr(windows)
        mgr._categories = [
            {'kklxdm': '01', 'xkkz_id': 'KZ01', 'name': '主修'},
            {'kklxdm': '10', 'xkkz_id': 'KZ10', 'name': '通识'},
            {'kklxdm': '05', 'xkkz_id': 'KZ05', 'name': '体育'},
        ]
        prime_context(mgr)
        # 假首页没有 tab：预置已初始化，防止 _init_selection 重置 _categories
        mgr._initialized = True
        r = mgr.search_courses(category_kklxdm='', distinct=True, enrich=False)
        self.assertEqual(sorted(c['course_id'] for c in r['courses']),
                         ['A', 'T', 'Z'], '空串板块码必须聚合全部板块')

    def test_kklxdm_none_falls_back_to_default(self):
        """不传板块（None 哨兵）才回落默认板块 01。"""
        windows = {('01', 1): _tmp_rows('A', '课程甲', 1)}
        mgr = self._mgr(windows)
        r = mgr.search_courses(distinct=True, enrich=False)
        self.assertEqual(r['kklxdm'], '01')

    def test_page_size_zero_means_all(self):
        """page_size=0 必须原样表示「全部」，不能被 `or` 吞成默认分页。

        2026-09-14 实测踩坑：app.py 曾写 `d.get('page_size') or None`，
        0 被吞成 None → 退化为默认分页，前端"一次取全 + 本地翻页"失效。
        """
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        sess.list_windows = {('01', 1): []}
        mgr = CourseManager(sess)
        r = mgr.search_courses(category_kklxdm='01', enrich=False, page_size=0)
        self.assertEqual(r['page_size'], 0, 'page_size=0 必须原样透传（0 表示全部）')
        self.assertEqual(r['pages'], 1)

    def test_page_size_default_unchanged(self):
        """不传 page_size 时仍是默认分页（向后兼容）。"""
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        sess.list_windows = {('01', 1): []}
        mgr = CourseManager(sess)
        r = mgr.search_courses(category_kklxdm='01', enrich=False)
        self.assertEqual(r['page_size'], 10)

    def test_fetch_error_not_cached(self):
        """抓取报错（会话/限流/网络）时不得把空结果缓存 60s。"""
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01',
                            'rwlx': '1', 'xklc': '3'})
        sess.list_windows = {('*', 1): _tmp_rows('A', '课程甲', 1)}
        orig = sess._req
        part_calls = {'n': 0}

        def flaky(path, **kw):
            if 'cxZzxkYzbPartDisplay' in path:
                part_calls['n'] += 1
                if part_calls['n'] == 1:
                    raise RuntimeError('boom')
            return orig(path, **kw)

        sess._req = flaky
        mgr = CourseManager(sess)
        r1 = mgr.search_courses(category_kklxdm='01', enrich=False)
        self.assertIn('error', r1, '无数据且有错误时必须如实报错')
        r2 = mgr.search_courses(category_kklxdm='01', enrich=False)
        self.assertNotIn('error', r2, '错误结果不进缓存，下次调用应重试')
        self.assertEqual(r2['total'], 1)


class CourseGroupTests(unittest.TestCase):
    """课程组标注：数据来自教务处「通识类目录」公告 PDF，
    经 work/extract_pdf_text.py + work/parse_course_groups.py 生成 course_groups.json。
    """

    def test_group_lookup_by_name(self):
        from courses import course_group_of
        self.assertEqual(course_group_of('影视艺术鉴赏'), '美育类')
        self.assertEqual(course_group_of('创新创业基础'), '创新创业类')
        self.assertEqual(course_group_of('精读《未来简史》'), '经典精读模块')
        self.assertEqual(course_group_of('统计思维与数据分析基础'), '英才精练模块')
        self.assertEqual(course_group_of('Python数据分析基础'), '英才精练模块')

    def test_group_lookup_tolerates_paren_suffix(self):
        """教务课程名常带括号后缀（双语/全英），去括号后仍要能匹配。"""
        from courses import course_group_of
        self.assertEqual(course_group_of('音乐欣赏（双语）'), '美育类')
        self.assertEqual(course_group_of('影视艺术鉴赏(全英)'), '美育类')
        self.assertEqual(course_group_of('中国古代文学（二）'), '')

    def test_group_lookup_unknown_returns_empty(self):
        from courses import course_group_of
        self.assertEqual(course_group_of('这门课肯定不在目录里xyz'), '')
        self.assertEqual(course_group_of(''), '')
        self.assertEqual(course_group_of(None), '')


class DiskCacheTests(unittest.TestCase):
    """选课列表**磁盘**长期缓存（course_cache）。

    目的：选课期结束后列表接口关闭，仍能浏览课程、预先勾选期望课程，
    等开放后由监控线程自动批量提交。内存块缓存（TTL 300s）不能满足跨期需求。
    """

    def setUp(self):
        _cc._cache = {}        # 每个用例独立（CACHE_FILE 已在模块顶部重定向到临时目录）
        _cc.DISABLED = False   # 本类显式启用磁盘缓存，其余用例默认禁用
        self.addCleanup(lambda: setattr(_cc, 'DISABLED', True))

    def test_save_and_get_roundtrip(self):
        rows = [{'class_id': 'J1', 'course_id': 'C1', 'name': '课程甲', 'kklxdm': '01'}]
        self.assertTrue(_cc.save_block('2026', '3', '01', rows))
        got, ent = _cc.get_block('2026', '3', '01')
        self.assertEqual(got, rows)
        self.assertIn('ts', ent)

    def test_empty_rows_do_not_overwrite(self):
        """空行不得覆盖已有缓存 —— 否则一次失败抓取会把好数据擦掉。"""
        _cc.save_block('2026', '3', '01', [{'class_id': 'J1', 'course_id': 'C1'}])
        self.assertFalse(_cc.save_block('2026', '3', '01', []))
        got, _ = _cc.get_block('2026', '3', '01')
        self.assertEqual(len(got), 1)

    def test_offline_fallback_returns_rows_with_flag(self):
        """抓取失败时回落磁盘缓存，并标记 from_disk / cache_ts；不当作错误。"""
        rows = [{'class_id': 'J%d' % i, 'course_id': 'C%02d' % i,
                 'name': '课%d' % i, 'kklxdm': '01'} for i in range(3)]
        _cc.save_block('2026', '3', '01', rows)
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        mgr = CourseManager(sess)
        mgr._fetch_block_rows = lambda kk, max_windows=10: (
            [], 'ConnectionError: simulated offline')
        r = mgr.search_courses(category_kklxdm='01', enrich=False)
        self.assertTrue(r.get('from_disk'), '离线时必须标记数据来源')
        self.assertEqual(r['total'], 3)
        self.assertNotIn('error', r, '有磁盘缓存兜底时不应报错')
        self.assertIsNotNone(r.get('cache_ts'))

    def test_merge_dump_prefers_newer(self):
        """导入合并：同键取 ts 较新者，旧数据不得覆盖新数据。"""
        old = {'rows': [{'class_id': 'Jold'}], 'ts': 100, 'count': 1}
        new = {'rows': [{'class_id': 'Jnew'}], 'ts': 200, 'count': 1}
        _cc._cache = {'2026|3|01': dict(old)}
        self.assertEqual(_cc.merge_dump({'2026|3|01': dict(new)}), 1)
        self.assertEqual(_cc.get_block('2026', '3', '01')[0][0]['class_id'], 'Jnew')
        # 更旧的一份不应覆盖
        self.assertEqual(_cc.merge_dump({'2026|3|01': dict(old, ts=50)}), 0)
        self.assertEqual(_cc.get_block('2026', '3', '01')[0][0]['class_id'], 'Jnew')

    def test_status_and_clear(self):
        _cc.save_block('2026', '3', '01', [{'class_id': 'J1'}])
        st = _cc.status('2026', '3')
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0]['block'], '01')
        self.assertEqual(_cc.clear('2026', '3'), 1)
        self.assertEqual(_cc.status('2026', '3'), [])


class EnrichKklxdmTests(unittest.TestCase):
    """补齐班级必须用**每门课自己的板块码**。

    2026-09-14：通识选修课在板块 10，用默认板块 01 查班级列表返回 0 条，
    前端表现为「余量待查」——而官网能看到余量。kklxdm 取自课程行（零额外请求）。
    """

    @staticmethod
    def _cls(jxb='J1'):
        return {'do_jxb_id': jxb, 'jxb_id': jxb, 'jsxx': 'T/X', 'sksj': '星期四第6-8节',
                'jxdd': 'd', 'jxbrl': '50', 'yxzrs': '10'}

    def _mgr_with_spy(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01'})
        seen = []
        orig = sess._req

        def spy(path, **kw):
            if 'cxJxbWithKchZzxkYzb' in path:
                seen.append((kw.get('data') or {}).get('kklxdm'))
            return orig(path, **kw)

        sess._req = spy
        return sess, CourseManager(sess), seen

    def test_enrich_uses_per_course_kklxdm(self):
        sess, mgr, seen = self._mgr_with_spy()
        sess.class_by_cid = {'C10': [self._cls()]}
        out = mgr.enrich_courses(['C10'], kklxdm_map={'C10': '10'})
        self.assertIn('teacher', out['C10'])
        self.assertIn('10', seen, '通识课必须用板块 10 查班级列表')
        self.assertNotIn('01', seen)

    def test_enrich_without_map_falls_back(self):
        """不传 map 时保持旧行为（回落默认板块），保证向后兼容。"""
        sess, mgr, seen = self._mgr_with_spy()
        sess.class_by_cid = {'C1': [self._cls()]}
        mgr.enrich_courses(['C1'])
        self.assertIn('01', seen, '未指定板块时回落 student_info 的默认板块')


class ClassCacheEnrichTests(unittest.TestCase):
    """班级列表 30s 缓存和补齐遇限流早停。"""

    def _cls(self, jxb='J1', sel=50, cap=85):
        return {'do_jxb_id': jxb, 'jxb_id': jxb, 'jsxx': 'P07067/何延/无',
                'sksj': '星期四第6-8节{1-2周,4-17周}', 'jxdd': '教五205',
                'jxbrl': str(cap), 'yxzrs': str(sel), 'jxbmc': jxb + '-01'}

    def _cm(self):
        sess = FakeSession({'njdm_id': '1', 'zyh_id': '2', 'kklxdm': '01',
                            'rwlx': '1', 'xklc': '3'})
        return sess, CourseManager(sess)

    @staticmethod
    def _class_calls(sess):
        return [c for c in sess.calls if 'cxJxbWithKchZzxkYzb' in c['path']]

    def _age_cache(self, mgr):
        """把班级缓存时间戳拨老（超过 30s TTL），强制后续走真实请求。"""
        with mgr._block_cache_lock:
            for v in mgr._class_cache.values():
                v['ts'] = _time.time() - 999

    def test_class_cache_hit_within_ttl(self):
        """use_cache=True 时 30s 内重复取同一门课零新请求。"""
        sess, mgr = self._cm()
        sess.class_by_cid = {'C1': [self._cls()]}
        r1 = mgr._fetch_class_list('C1', kklxdm='01', use_cache=True)
        r2 = mgr._fetch_class_list('C1', kklxdm='01', use_cache=True)
        self.assertEqual(len(self._class_calls(sess)), 1, '第二次必须命中缓存')
        self.assertEqual(len(r1['classes']), 1)
        self.assertEqual(r2['classes'], r1['classes'])
        self.assertNotIn('stale', r2)

    def test_hot_path_ignores_cache(self):
        """默认 use_cache=False（监控热路径）：每次都真实请求，余量必须实时。"""
        sess, mgr = self._cm()
        sess.class_by_cid = {'C1': [self._cls()]}
        mgr._fetch_class_list('C1', kklxdm='01')
        mgr._fetch_class_list('C1', kklxdm='01')
        self.assertEqual(len(self._class_calls(sess)), 2)

    def test_invalidate_class_cache(self):
        """选/退课成功后失效钩子：下次查询必须重新请求。"""
        sess, mgr = self._cm()
        sess.class_by_cid = {'C1': [self._cls()]}
        mgr._fetch_class_list('C1', kklxdm='01', use_cache=True)
        mgr._invalidate_class_cache('C1')
        mgr._fetch_class_list('C1', kklxdm='01', use_cache=True)
        self.assertEqual(len(self._class_calls(sess)), 2, '失效后必须重新请求')

    def test_enrich_early_stop_on_throttle(self):
        """限流一旦出现，剩余课程不再发请求（此前 10 门连发必被拒）。"""
        sess, mgr = self._cm()
        sess.class_by_cid = {'C1': [self._cls()]}
        sess.class_text = '访问过于频繁，请稍后再试'  # C2 起命中（class_by_cid 优先级更高）
        out = mgr.enrich_courses(['C1', 'C2', 'C3'])
        self.assertIn('teacher', out['C1'])
        self.assertEqual(out['C2'].get('error'), 'throttle')
        self.assertEqual(out['C3'].get('error'), 'throttle',
                         '早停后 C3 必须直接标记，不再发请求')
        # C1 正常 1 次 + C2 限流退避重试（初始 1 次 + XK_MAX_RETRY 次重试）；
        # C3 必须零请求
        self.assertEqual(len(self._class_calls(sess)), 2 + XK_MAX_RETRY)

    def test_enrich_uses_cache(self):
        """enrich 走班级缓存：翻页回来 / 重复补齐不重复打教务。"""
        sess, mgr = self._cm()
        sess.class_by_cid = {'C1': [self._cls()]}
        mgr.enrich_courses(['C1'])
        mgr.enrich_courses(['C1'])
        self.assertEqual(len(self._class_calls(sess)), 1)

    def test_stale_fallback_on_throttle(self):
        """缓存过期后遇限流：回落旧值并标 stale，而不是空手而归。"""
        sess, mgr = self._cm()
        sess.class_by_cid = {'C1': [self._cls()]}
        r1 = mgr._fetch_class_list('C1', kklxdm='01', use_cache=True)
        self._age_cache(mgr)
        # class_by_cid 优先级高于 class_text：清掉 C1 的正常数据，让限流文本生效
        sess.class_by_cid.clear()
        sess.class_text = '访问过于频繁，请稍后再试'
        sess.calls.clear()
        r2 = mgr._fetch_class_list('C1', kklxdm='01', use_cache=True)
        self.assertTrue(r2.get('stale'), '限流时必须回落旧缓存并标 stale')
        self.assertEqual(r2['classes'], r1['classes'])
        # 限流走退避重试：初始 1 次 + XK_MAX_RETRY 次重试
        self.assertEqual(len(self._class_calls(sess)), 1 + XK_MAX_RETRY)

    def test_session_error_no_stale_fallback(self):
        """会话失效不救缓存 —— 必须让上层明确知道要重登。"""
        sess, mgr = self._cm()
        sess.class_by_cid = {'C1': [self._cls()]}
        mgr._fetch_class_list('C1', kklxdm='01', use_cache=True)
        self._age_cache(mgr)
        sess.class_by_cid.clear()  # class_by_cid 优先级更高，清掉才轮到错误文本
        sess.class_text = '会话已过期'
        sess.calls.clear()
        r2 = mgr._fetch_class_list('C1', kklxdm='01', use_cache=True)
        self.assertEqual(r2.get('error'), 'session')
        self.assertNotIn('stale', r2)
        self.assertEqual(len(self._class_calls(sess)), 1, '会话失效立即返回，不重试')


class LocalCatalogTests(unittest.TestCase):
    def test_workspace_renders_without_login(self):
        import app
        client = app.app.test_client()
        for path in ('/', '/?offline=1'):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, 'text/html')

    def test_offline_catalog_only_serves_public_course_fields(self):
        from pathlib import Path
        from unittest.mock import patch
        import app
        client = app.app.test_client()
        url = '/api/local-catalog'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, 'preselect_catalog.json')
            with patch.object(app, 'LOCAL_CATALOG', path):
                self.assertEqual(client.get(url).status_code, 404)
                row = dict(course_id='cid', name='Demo', block='10', class_count=2,
                           selected=23, teacher='hidden', extra={'detail': 'private'})
                path.write_text(json.dumps(dict(total=2, rows=[row])), encoding='utf-8')
                self.assertEqual(client.get(url).status_code, 422)
                path.write_text(json.dumps(dict(total=1, rows=[row])), encoding='utf-8')
                response = client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json['rows'][0], dict(course_id='cid', name='Demo',
                                 block='10', class_count=2, block_name='', course_codes='', group=''))
                self.assertTrue(response.cache_control.no_store)
                self.assertNotIn('Set-Cookie', response.headers)
                row.update(class_count=1, classes=[dict(jxb_id='J', class_name='A',
                           teacher='示例教师', time='星期一第1-2节', remaining=3, extra='private')])
                path.write_text(json.dumps(dict(total=1, rows=[row])), encoding='utf-8')
                self.assertEqual(client.get(url).json['rows'][0]['classes'], [
                    dict(jxb_id='J', class_name='A', teacher='示例教师', time='星期一第1-2节')])
                self.assertEqual(client.get(url, environ_base={'REMOTE_ADDR': '192.0.2.1'}).status_code, 403)


class RiskGateTests(unittest.TestCase):
    """借鉴 cookie9 accept-risk：/api/monitor/start 必须先过风险确认门。"""

    UID = 'risk-gate-test-uid'

    def setUp(self):
        import types
        from app import app as flask_app
        self.app_mod = __import__('app')
        self.client = flask_app.test_client()
        with self.client.session_transaction() as s:
            s['uid'] = self.UID
        self.jw = types.SimpleNamespace(
            start_heartbeat=lambda *a: None,
            _heartbeat_running=False,
            username='tester',
        )

    def tearDown(self):
        self.app_mod.sessions.pop(self.UID, None)

    def test_monitor_start_requires_risk_accept(self):
        cm = CourseManager(FakeSession({'kklxdm': '01'}))
        self.assertFalse(cm.risk_accepted, 'risk_accepted 默认必须为 False')
        self.app_mod.sessions[self.UID] = (self.jw, cm)
        d = self.client.post('/api/monitor/start').get_json()
        self.assertFalse(d['ok'])
        self.assertEqual(d.get('error'), 'risk_not_accepted')

    def test_accept_risk_then_start_passes_gate(self):
        cm = CourseManager(FakeSession({'kklxdm': '01'}))
        self.app_mod.sessions[self.UID] = (self.jw, cm)
        d1 = self.client.post('/api/grab/accept-risk').get_json()
        self.assertTrue(d1['ok'])
        self.assertTrue(cm.risk_accepted)
        d2 = self.client.post('/api/monitor/start').get_json()
        # 无监控任务时 start_monitoring 返回业务失败，但不再是风险门拦截
        self.assertNotEqual(d2.get('error'), 'risk_not_accepted')
        self.assertEqual(d2.get('message'), '没有可监控的任务')


class DirectLoginTests(unittest.TestCase):
    def session(self):
        from auth import JW_Session
        from unittest.mock import Mock
        jw = JW_Session()
        jw.start_heartbeat = Mock()
        jw._save_session = Mock()
        jw._get_public_key = Mock()
        jw._encrypt_password = Mock(return_value='encoded')
        jw.sess.post = Mock(return_value=types.SimpleNamespace(
            url='https://ijw.hzcu.edu.cn/xtgl/index_initMenu.html', status_code=200, text='menu'))
        return jw

    def test_current_form_controls_password_mode(self):
        from unittest.mock import Mock
        for switch, count in (('<input type=hidden id="mmsfjm" value= 0>', 0),
                              ('<input name=mmsfjm value="0">', 0),
                              ('<input id=mmsfjm value=1>', 1), ('', 1)):
            with self.subTest(switch=switch):
                jw = self.session()
                jw._req = Mock(return_value=(
                    '<form><input name=csrftoken value=other></form>'
                    '<form><input value="abc&amp;123" type=hidden name=csrftoken>'
                    '<input name=yhm><input type=hidden name=mm id=hidMm>'
                    '<input name=mm disabled><input name=other type=checkbox>'
                    + switch + '</form>'))
                self.assertTrue(jw.login_by_requests('student', ' test+密码 '), jw._login_error)
                self.assertEqual(jw._get_public_key.call_count, count)
                self.assertEqual(jw._encrypt_password.call_count, count)
                jw.sess.post.assert_called_once()
                args, kw = jw.sess.post.call_args
                self.assertEqual(args[0], 'https://ijw.hzcu.edu.cn' + jw._req.call_args.args[0])
                self.assertEqual(kw['headers']['Referer'], args[0])
                self.assertEqual(kw['data']['csrftoken'], 'abc&123')
                self.assertEqual(kw['data']['mm'], 'encoded' if count else ' test+密码 ')
                self.assertNotIn('other', kw['data'])

    def test_untrusted_transport_never_submits_original_password(self):
        jw = self.session()
        jw._req = lambda *_: '<input name=csrftoken value=x><input id=mmsfjm value=0>'
        jw.sess.verify = False
        self.assertFalse(jw.login_by_requests('student', 'sample'))
        jw.sess.post.assert_not_called()

    def test_redirect_cannot_forward_login_to_other_origin_or_http(self):
        jw = self.session()
        for target in ('https://other.invalid/portal', 'http://ijw.hzcu.edu.cn/index'):
            response = types.SimpleNamespace(is_redirect=True, url=jw.base_url + '/xtgl/login_slogin.html',
                                             headers={'Location': target})
            with self.assertRaises(ValueError):
                jw.sess.hooks['response'][0](response)

    def test_rejection_does_not_retry_with_another_password_mode(self):
        jw = self.session()
        jw._req = lambda *_: '<input name=csrftoken value=x><input id=mmsfjm value=0>'
        jw.sess.post.return_value = types.SimpleNamespace(
            url=jw.base_url + '/xtgl/login_slogin.html', status_code=200,
            text='<p id="tips">用户名或密码不正确，请重新输入！</p>')
        self.assertFalse(jw.login_by_requests('student', 'sample'))
        self.assertIn('用户名或密码不正确', jw._login_error)
        jw.sess.post.assert_called_once()
        jw._get_public_key.assert_not_called()
        jw._save_session.assert_not_called()

    def test_portal_is_not_login_success(self):
        jw = self.session()
        jw._req = lambda *_: '<input name=csrftoken value=x><input id=mmsfjm value=0>'
        jw.sess.post.return_value = types.SimpleNamespace(
            url='https://other.invalid/portal/shortcut.html', status_code=200, text='x' * 4522)
        self.assertFalse(jw.login_by_requests('student', 'sample'))
        jw.sess.post.assert_called_once()
        jw.start_heartbeat.assert_not_called()
        jw._save_session.assert_not_called()

    def test_restore_uses_only_direct_https(self):
        from unittest.mock import Mock, mock_open, patch
        for origin, requests_expected in (('https://other.invalid', 0), ('http://ijw.hzcu.edu.cn', 1)):
            jw = self.session()
            data = {'base_url': origin, 'cookies': [
                {'name': 'sample', 'value': 'x', 'domain': 'ijw.hzcu.edu.cn'}]}
            jw.sess.get = Mock(return_value=types.SimpleNamespace(
                url='https://other.invalid/portal/shortcut.html', status_code=200, text='x' * 4522))
            with patch('builtins.open', mock_open(read_data=json.dumps(data))):
                self.assertFalse(jw.restore_from_session_file())
            self.assertEqual(jw.sess.get.call_count, requests_expected)
            if requests_expected:
                self.assertTrue(jw.sess.get.call_args.args[0].startswith('https://ijw.hzcu.edu.cn/'))
            jw.start_heartbeat.assert_not_called()


class EncryptPasswordTests(unittest.TestCase):
    """RSA 密文应定长输出（= modulus 有效字节数），与官网 JSEncrypt 行为对齐。

    2026-09-12 核查：原实现用 `(c.bit_length() + 7) // 8` 由密文自身位长推导长度，
    密文高位为 0 时会少 1 字节。⚠️ 该长度差异**不会**导致解密失败（教务按
    BigInteger 解析，前导零无意义；官网 jsbn 的 hex2b64 同样可能输出短密文），
    故它不是登录失败的原因。本测试锁的是「定长」这个不变量，防止无谓漂移。
    """

    def _jw(self):
        import base64
        from auth import JW_Session
        jw = JW_Session(base_url='http://test.local')
        # 真实教务公钥形态：base64 解码 129 字节、首字节 0x00（BigInteger.toByteArray）
        core = os.urandom(128)
        core = bytes([core[0] | 0x80]) + core[1:]   # RSA 模数最高位为 1
        jw.modulus = base64.b64encode(b'\x00' + core).decode()
        jw.exponent = base64.b64encode(b'\x01\x00\x01').decode()   # 65537
        jw._get_public_key = lambda: None            # 测试不打教务
        return jw

    def test_ciphertext_length_is_always_key_len(self):
        jw = self._jw()
        lens = {len(base64.b64decode(jw._encrypt_password('testpassword123')))
                for _ in range(200)}
        self.assertEqual(lens, {128},
                         '密文长度必须恒为 modulus 有效长度，否则教务解密失败')

    def test_password_too_long_rejected(self):
        jw = self._jw()
        with self.assertRaises(ValueError):
            jw._encrypt_password('x' * 200)


class LoginRequestHeaderTests(unittest.TestCase):
    """登录 POST 必须携带浏览器表单会带的完整请求头。

    2026-09-12：凭据经官网验证正确，工具直连却被判「用户名或密码不正确」。
    在有客观抓包证据前，请求头不完整（缺 Origin/Accept 等）是首要嫌疑。
    """

    def _jw(self):
        from auth import JW_Session
        # session_file 指向临时文件 + stub _save_session：确保测试绝不写真实 session.json
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        jw = JW_Session(base_url='http://test.local',
                        session_file=os.path.join(tmp.name, 'session.json'))
        jw._req = lambda path, method='GET', data=None, expect_json=False: (
            {'modulus': 'AQAB', 'exponent': 'AQAB'}
            if expect_json else '<input name="csrftoken" value="abc">')
        jw._encrypt_password = lambda pw: 'ENCRYPTED'
        jw._save_session = lambda *a, **kw: None
        jw.start_heartbeat = lambda *a: None
        return jw

    def test_post_carries_browser_headers(self):
        jw = self._jw()
        seen = {}

        def fake_post(url, data=None, headers=None, **kw):
            seen['headers'] = dict(headers or {})
            seen['data'] = dict(data or {})
            return types.SimpleNamespace(url='http://test.local/index',
                                         text='x' * 2000, status_code=200)

        jw.sess = types.SimpleNamespace(post=fake_post, cookies=[])
        self.assertTrue(jw.login_by_requests('32502018', 'pw'))
        for h in ('Origin', 'Accept', 'Accept-Language', 'Referer', 'Content-Type'):
            self.assertIn(h, seen['headers'], f'登录 POST 必须带 {h} 头')
        self.assertEqual(seen['data'].get('yhm'), '32502018')
        self.assertEqual(seen['data'].get('mm'), 'ENCRYPTED')
        self.assertEqual(seen['data'].get('csrftoken'), 'abc')
        self.assertEqual(seen['data'].get('language'), 'zh_CN')


    def test_post_includes_all_form_fields(self):
        """与官网原生表单提交等价：值为空的上下文字段也必须带上。

        2026-09-12 依据官网 login.js 的 `document.forms[0].submit()`：
        浏览器会把表单内全部 input（xxdm/scene_id 等）一起发出。
        """
        jw = self._jw()
        page = ('<input type="hidden" name="xxdm" value="">'
                '<input type="hidden" name="scene_id" value="">'
                '<input type="hidden" name="csrftoken" value="tok">'
                '<input name="mm" type="password" value="">'
                '<input name="yhm" type="text" value="">')
        jw._req = lambda path, method='GET', data=None, expect_json=False: (
            {'modulus': 'AQAB', 'exponent': 'AQAB'} if expect_json else page)
        seen = {}
        jw.sess = types.SimpleNamespace(
            post=lambda url, data=None, headers=None, **kw: (
                seen.update(data=dict(data or {})),
                types.SimpleNamespace(url='http://test.local/index',
                                      text='x' * 2000, status_code=200))[1],
            cookies=[])
        self.assertTrue(jw.login_by_requests('32502018', 'pw'))
        self.assertIn('xxdm', seen['data'], '空值上下文字段必须提交')
        self.assertIn('scene_id', seen['data'])
        self.assertEqual(seen['data'].get('csrftoken'), 'tok')
        self.assertEqual(seen['data'].get('yhm'), '32502018')
        self.assertEqual(seen['data'].get('mm'), 'ENCRYPTED', '密文必须覆盖空值 mm')

    def test_public_key_fetched_once_per_login(self):
        """公钥每次请求都会变，登录全程只能取一次。

        2026-09-14 实测：同一 session 连续两次 GET login_getPublicKey 得到的
        modulus 都不同 → 密钥对按下发次数轮换，只有最后一次有效。旧实现
        （_encrypt_password 内部再取一次）会刷新教务侧密钥，使提交的密文与
        私钥不匹配 → 被判「用户名或密码不正确」。
        """
        from auth import JW_Session
        # 真实教务公钥（2026-09-12 抓取），保证 _encrypt_password 能真实加密
        real_mod = ('AJyI795kKE3E6ZQWsJvGulYcaSsd7qYgrPHavD/DNBTsvmL1oh5b6MQW+IFQU'
                    'ruuuIpR4HEqya8wErmiyqQNCtcaFFg/vMhtWJ6S6w7SsB2aq8Wl5p7XBfcpC0'
                    'jrtG5HH8zsSoeinwnot20CrJOTyZ9GiZQqCMhrfq5z7IgHAA3P')
        pk = {'n': 0}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        jw = JW_Session(base_url='http://test.local',
                        session_file=os.path.join(tmp.name, 'session.json'))
        jw._save_session = lambda *a, **kw: None
        jw.start_heartbeat = lambda *a: None

        def fake_get_key():
            pk['n'] += 1
            jw.modulus = real_mod
            jw.exponent = 'AQAB'

        jw._get_public_key = fake_get_key
        jw._req = lambda path, method='GET', data=None, expect_json=False: \
            '<input name="csrftoken" value="tok">'
        jw.sess = types.SimpleNamespace(
            post=lambda url, data=None, headers=None, **kw: types.SimpleNamespace(
                url='http://test.local/index', text='x' * 2000, status_code=200),
            cookies=[])
        jw.login_by_requests('32502018', 'pw')
        self.assertEqual(pk['n'], 1, '登录全程只应取一次公钥')

    def test_extract_form_fields_first_value_wins(self):
        """同名 mm 取首值（隐藏防填充框），由调用方用密文覆盖。"""
        from auth import JW_Session
        html = ('<input name="mm" type="password" value="">'
                '<input name="mm" type="text" value="">')
        self.assertEqual(JW_Session._extract_form_fields(html), {'mm': ''})


class LoginHintTests(unittest.TestCase):
    """2026-09-12：教务对错误凭据会返回 200 + 登录页并给出原始文案
    （实测 `<div class="bg_danger sl_danger"> 用户名或密码不正确，请重新输入！</div>`）。
    必须把教务原话透传给用户，而不是只报「被弹回登录页」。
    """

    # 真实形态（2026-09-12 从教务响应中逐字抓取）：
    # <p id="tips" class="bg_danger sl_danger"><span class="glyphicon ..."/>用户名或密码不正确，请重新输入！</p>
    JW_HINT_HTML = ('<div class="form-group">\n'
                    '\t<p id="tips" class="bg_danger sl_danger">\n'
                    '\t\t<span class="glyphicon glyphicon-minus-sign"></span>'
                    '用户名或密码不正确，请重新输入！\n\t</p>\n</div>')

    def test_extract_hint_from_real_markup(self):
        from auth import JW_Session
        hint = JW_Session._extract_login_hint(self.JW_HINT_HTML)
        self.assertEqual(hint, '教务提示：用户名或密码不正确，请重新输入！')

    def test_extract_hint_returns_empty_when_absent(self):
        from auth import JW_Session
        self.assertEqual(JW_Session._extract_login_hint('<html>正常页面</html>'), '')
        self.assertEqual(JW_Session._extract_login_hint(None), '')

    def test_login_failure_surfaces_jw_hint(self):
        from auth import JW_Session
        jw = JW_Session(base_url='http://test.local')
        jw._req = lambda path, method='GET', data=None, expect_json=False: (
            {'modulus': 'AQAB', 'exponent': 'AQAB'}
            if expect_json else '<input name="csrftoken" value="abc">')
        jw._encrypt_password = lambda pw: 'ENCRYPTED'
        jw.sess = types.SimpleNamespace(post=lambda *a, **kw: types.SimpleNamespace(
            url='http://test.local/xtgl/login_slogin.html?time=1',
            text=self.JW_HINT_HTML, status_code=200))

        ok = jw.login_by_requests('32502018', 'wrongpw')
        self.assertFalse(ok)
        self.assertIn('用户名或密码不正确', jw._login_error,
                      '必须透传教务原话，便于用户判断是密码错还是账号被锁')


class LoginPageRetryTests(unittest.TestCase):
    """2026-09-11 21:04 晚高峰实测：教务会**间歇性**对登录页回 HTTP 404。

    _fetch_login_page 必须重试，并把失败翻译成可读文案
    （不能把原始 HTTPError 直接抛给用户 —— 用户无从判断该等还是该改密码）。
    """

    def setUp(self):
        import auth as auth_mod
        from auth import JW_Session
        self.mod = auth_mod
        self.orig_time = auth_mod.time
        # 屏蔽真实退避睡眠，但保留 time()（_fetch_login_page 用它生成时间戳）
        auth_mod.time = types.SimpleNamespace(
            sleep=lambda *_: None, time=self.orig_time.time)
        self.addCleanup(lambda: setattr(auth_mod, 'time', self.orig_time))
        self.jw = JW_Session(base_url='http://test.local')

    @staticmethod
    def _http_error(code):
        return __import__('requests').HTTPError(
            response=types.SimpleNamespace(status_code=code))

    def test_retries_on_404_then_succeeds(self):
        calls = {'n': 0}

        def fake(path, **kw):
            calls['n'] += 1
            if calls['n'] == 1:
                raise self._http_error(404)
            return '<input name="csrftoken" value="abc">'

        self.jw._req = fake
        page, err = self.jw._fetch_login_page()
        self.assertIn('csrftoken', page)
        self.assertEqual(err, '')
        self.assertEqual(calls['n'], 2, '404 应重试一次后成功')

    def test_exhausted_404_gives_readable_error(self):
        self.jw._req = lambda path, **kw: (_ for _ in ()).throw(self._http_error(404))
        page, err = self.jw._fetch_login_page()
        self.assertIsNone(page)
        self.assertIn('404', err)
        self.assertIn('30 秒', err)
        self.assertNotIn('HTTPError', err, '不应把原始异常名抛给用户')

    def test_no_retry_on_non_transient_status(self):
        calls = {'n': 0}

        def fake(path, **kw):
            calls['n'] += 1
            raise self._http_error(403)

        self.jw._req = fake
        page, err = self.jw._fetch_login_page()
        self.assertIsNone(page)
        self.assertIn('403', err)
        self.assertEqual(calls['n'], 1, '403 非瞬时故障，不重试')

    def test_retries_on_network_error(self):
        calls = {'n': 0}

        def fake(path, **kw):
            calls['n'] += 1
            if calls['n'] < 3:
                raise RuntimeError('boom')
            return '<html>ok</html>'

        self.jw._req = fake
        page, err = self.jw._fetch_login_page()
        self.assertEqual(page, '<html>ok</html>')
        self.assertEqual(calls['n'], 3)

    def test_login_by_requests_surfaces_readable_page_error(self):
        self.jw._req = lambda path, **kw: (_ for _ in ()).throw(self._http_error(404))
        ok = self.jw.login_by_requests('32502018', 'pw')
        self.assertFalse(ok)
        self.assertIn('404', self.jw._login_error)
        self.assertNotIn('HTTPError', self.jw._login_error)


class RestoreSessionTests(unittest.TestCase):
    """2026-09-11 高峰修复：session.json cookie 免密恢复（restore_from_session_file）。

    背景：Flask 重启后内存会话清空，前端掉登录页；磁盘 cookie 实测仍有效
    （选课首页 200/34KB 未弹回），且登录页有「输错5次出验证码」控制
    （yzcskz=5），反复重登有触发风险。
    """

    def _jw(self, cookies, page_text, landing_url, network_error=None):
        from auth import JW_Session
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sf = os.path.join(tmp.name, 'session.json')
        with open(sf, 'w', encoding='utf-8') as f:
            json.dump({'username': '32502018', 'cookies': cookies}, f, ensure_ascii=False)
        jw = JW_Session(base_url='http://test.local', session_file=sf)
        jw.start_heartbeat = lambda *a: None   # 测试不启动真实心跳线程

        class FakeJar:
            def set(self, *a, **kw):
                pass

        def fake_get(url, timeout=None, allow_redirects=True):
            if network_error:
                raise network_error
            return types.SimpleNamespace(url=landing_url, text=page_text, status_code=200)

        jw.sess = types.SimpleNamespace(cookies=FakeJar(), get=fake_get)
        return jw

    XKK_PAGE = '<input name="iskxk" value="1">queryCourse(...)'

    def test_restore_requires_selection_controls_and_no_login_form(self):
        from unittest.mock import Mock
        url = 'https://ijw.hzcu.edu.cn/xsxk/zzxkyzb_cxZzxkYzbIndex.html'
        for label, body, valid in (
            ('script', '<script>var s=\'<input name="iskxk" value="1">\'</script>', False),
            ('term', '<input name="xkxnm" value="2030"><input name="xkxqm" value="3">', False),
            ('login', self.XKK_PAGE + ' ' * 9000 + '<form action="/xtgl/login_slogin.html"></form>', False),
            ('password', self.XKK_PAGE + '<form><input type=password name=mm></form>', False),
            ('closed', '<script>alert("请重新登录")</script><input id=iskxk value=0>', True),
            ('block', '<input id="firstXkkzId" value="sample">', True),
        ):
            with self.subTest(label=label):
                jw = self._jw([dict(name='sample', value='x', domain='ijw.hzcu.edu.cn')], body, url)
                jw.start_heartbeat = Mock()
                jw.sess.get = Mock(wraps=jw.sess.get)
                self.assertEqual(jw.restore_from_session_file(), valid)
                self.assertEqual(jw.logged_in, valid)
                self.assertEqual(jw.start_heartbeat.call_count, int(valid))
                jw.sess.get.assert_called_once()

    def test_restore_does_not_follow_redirect(self):
        from unittest.mock import Mock
        url = 'https://ijw.hzcu.edu.cn/xsxk/zzxkyzb_cxZzxkYzbIndex.html'
        jw = self._jw([dict(name='sample', value='x', domain='ijw.hzcu.edu.cn')], self.XKK_PAGE, url)
        jw.sess.get = Mock(return_value=types.SimpleNamespace(status_code=302, url=url, text=self.XKK_PAGE))
        self.assertFalse(jw.restore_from_session_file())
        self.assertIs(jw.sess.get.call_args.kwargs.get('allow_redirects'), False)

    def test_restore_success(self):
        jw = self._jw(
            [{'name': 'JSESSIONID', 'value': 'X', 'domain': 'ijw.hzcu.edu.cn', 'path': '/'}],
            self.XKK_PAGE,
            'https://ijw.hzcu.edu.cn/xsxk/zzxkyzb_cxZzxkYzbIndex.html?gnmkdm=N253512')
        self.assertTrue(jw.restore_from_session_file())
        self.assertTrue(jw.logged_in)
        self.assertEqual(jw.username, '32502018')

    def test_restore_bounced_to_login(self):
        jw = self._jw(
            [{'name': 'JSESSIONID', 'value': 'X', 'domain': 'ijw.hzcu.edu.cn', 'path': '/'}],
            '<html>用户登录</html>',
            'https://ijw.hzcu.edu.cn/xtgl/login_slogin.html')
        self.assertFalse(jw.restore_from_session_file())
        self.assertFalse(jw.logged_in)
        self.assertIn('失效', jw._login_error)

    def test_restore_no_valid_cookies(self):
        jw = self._jw(
            [{'name': 'BING', 'value': 'X', 'domain': 'www.bing.com', 'path': '/'}],
            self.XKK_PAGE, 'http://test.local/ok')
        self.assertFalse(jw.restore_from_session_file())
        self.assertIn('cookie', jw._login_error)

    def test_restore_missing_file(self):
        from auth import JW_Session
        jw = JW_Session(base_url='http://test.local',
                        session_file=os.path.join(tempfile.gettempdir(),
                                                  'no_such_session_file.json'))
        jw.start_heartbeat = lambda *a: None
        self.assertFalse(jw.restore_from_session_file())

    def test_restore_network_error_recorded(self):
        jw = self._jw(
            [{'name': 'JSESSIONID', 'value': 'X', 'domain': 'ijw.hzcu.edu.cn', 'path': '/'}],
            '', '', network_error=ConnectionError('timed out'))
        self.assertFalse(jw.restore_from_session_file())
        self.assertIn('ConnectionError', jw._login_error, '网络错误必须留痕，不能吞掉')


class RestoreRouteTests(RiskGateTests):
    """POST /api/login/restore 路由：成功建立会话 / 失败返回原因。"""

    def test_restore_route_success(self):
        class FakeJW:
            def __init__(self):
                self._login_error = ''
                self.username = '32502018'
                self.logged_in = False
                self.student_info = {}

            def restore_from_session_file(self):
                self.logged_in = True
                return True

        orig = self.app_mod.JW_Session
        self.app_mod.JW_Session = FakeJW
        try:
            d = self.client.post('/api/login/restore').get_json()
            self.assertTrue(d['ok'])
            self.assertEqual(d.get('username'), '32502018')
            jw, cm = self.app_mod.sessions[self.UID]
            self.assertEqual(jw.username, '32502018')
        finally:
            self.app_mod.sessions.pop(self.UID, None)
            self.app_mod.JW_Session = orig

    def test_restore_route_failure_reports_reason(self):
        class FakeJW:
            def __init__(self):
                self._login_error = '本地会话已失效（被弹回登录页）'
                self.username = None
                self.logged_in = False
                self.student_info = {}

            def restore_from_session_file(self):
                return False

        orig = self.app_mod.JW_Session
        self.app_mod.JW_Session = FakeJW
        try:
            d = self.client.post('/api/login/restore').get_json()
            self.assertFalse(d['ok'])
            self.assertIn('弹回登录页', d.get('error', ''), '失败必须带原因')
        finally:
            self.app_mod.sessions.pop(self.UID, None)
            self.app_mod.JW_Session = orig


if __name__ == '__main__':
    unittest.main()
