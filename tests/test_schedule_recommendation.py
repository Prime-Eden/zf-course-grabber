"""合成课程样例验证纯本地推荐，不含个人课表。"""

import sys
import unittest
from unittest.mock import mock_open, patch

sys.path.insert(0, 'course_grabber')
from schedule_recommendation import recommend_schedule, RecommendationError

with patch('builtins.open', mock_open(read_data='offline-test-key')):
    import app as app_module


def cls(jid, time='星期一第3-4节{1-16周}', weeks=''):
    return {'jxb_id': jid, 'time': time, 'weeks': weeks}


def course(cid, *classes, preferred=()):
    return {'course_id': cid, 'name': '合成课程' + cid, 'kklxdm': '01',
            'classes': list(classes), 'preferred_class_ids': list(preferred)}


def choice(uid, *courses):
    return {'id': uid, 'courses': list(courses)}


class ScheduleRecommendationTests(unittest.TestCase):
    def test_joint_solution_avoids_greedy_first_class_conflict(self):
        data = {'choices': [choice('A', course('A', cls('A1'), cls('A2', '星期二第3-4节{1-16周}'))),
                            choice('B', course('B', cls('B1')))]}
        result = recommend_schedule(data)
        self.assertEqual(result['status'], 'feasible')
        self.assertEqual([c['jxb_id'] for c in result['recommendations'][0]['choices']], ['A2', 'B1'])
        self.assertTrue(result['conflicts'])

    def test_odd_even_and_nonoverlapping_weeks_can_share_period(self):
        for left, right in (('1-16周(单)', '1-16周(双)'), ('1-8周', '9-16周')):
            with self.subTest(weeks=(left, right)):
                result = recommend_schedule({'choices': [
                    choice('A', course('A', cls('A1', '星期一第3-4节{' + left + '}'))),
                    choice('B', course('B', cls('B1', '星期一第3-4节{' + right + '}')))]})
                self.assertEqual(result['status'], 'feasible')

    def test_selected_reserved_and_blocked_explain_no_solution(self):
        for constraint in (
                {'selected': [{'course_id': 'S', 'time': '星期一第3-4节{1-16周}'}]},
                {'reserved': [{'course_id': 'R', 'time': '星期一第3-4节{1-16周}'}]},
                {'blocked': [{'day': 1, 'periods': [3, 4]}]}):
            with self.subTest(constraint=constraint):
                result = recommend_schedule({'choices': [choice('A', course('A', cls('A1')))], **constraint})
                self.assertEqual(result['status'], 'no_solution')
                self.assertEqual(len(result['conflicts']), 1)
                self.assertTrue(result['conflicts'][0]['reason'])
        result = recommend_schedule({'choices': [choice('A', course('A', cls('A1')))],
            'blocked': [{'day': 1, 'periods': [3], 'weeks': [17]}]})
        self.assertEqual(result['status'], 'feasible')

    def test_priority_order_and_early_preference_are_explainable(self):
        data = {'choices': [choice('A', course('A',
            cls('early', '星期一第1-2节{1-16周}'), cls('late'), preferred=['early', 'late']))]}
        plan = recommend_schedule(data)['recommendations'][0]
        self.assertEqual(plan['choices'][0]['jxb_id'], 'early')
        self.assertEqual(plan['score'], {'priority_penalty': 0, 'early_eight': 32})
        self.assertTrue(plan['reasons'])
        data['choices'][0]['courses'][0]['preferred_class_ids'] = []
        self.assertEqual(recommend_schedule(data)['recommendations'][0]['choices'][0]['jxb_id'], 'late')
        data['preferences'] = {'avoid_early': False}
        self.assertEqual(recommend_schedule(data)['recommendations'][0]['choices'][0]['jxb_id'], 'early')

    def test_alternative_group_picks_one_course_and_cannot_duplicate_another(self):
        result = recommend_schedule({'choices': [
            choice('alternative', course('A', cls('A1')), course('B', cls('B1', '星期二第3-4节{1-16周}'))),
            choice('ordinary', course('A', cls('A1')))]})
        self.assertEqual(result['status'], 'feasible')
        self.assertEqual([c['course_id'] for c in result['recommendations'][0]['choices']], ['B', 'A'])

    def test_missing_or_unclear_time_never_claims_verified(self):
        for value in (None, '', '星期一第3-4节', '星期一第3-4节{待定}', '未知时间',
                      '星期一第3-4节{1-16周}<br/>时间待定'):
            with self.subTest(time=value):
                result = recommend_schedule({'choices': [choice('A', course('A', cls('A1', value)))]})
                self.assertEqual(result['status'], 'needs_review')
                self.assertTrue(result['recommendations'][0]['warnings'])
        result = recommend_schedule({'choices': [choice('A', course('A', cls('A1')))],
                                     'selected': [{'course_id': 'S', 'time': ''}]})
        self.assertEqual(result['status'], 'needs_review')
        result = recommend_schedule({'choices': [choice('A', course('A', cls('A1')))],
                                     'selected_complete': False})
        self.assertEqual(result['status'], 'needs_review')
        self.assertIn('尚未同步', result['recommendations'][0]['warnings'][0])
        result = recommend_schedule({'choices': [choice('A', course('A',
            cls('unknown', ''), cls('known'), preferred=['unknown']))]})
        self.assertEqual(result['status'], 'feasible')
        self.assertEqual(result['recommendations'][0]['choices'][0]['jxb_id'], 'known')
        result = recommend_schedule({'choices': [choice('A', course('A',
            cls('A1', '周一第3-4节', [1, 3, 5])))]})
        self.assertEqual(result['status'], 'feasible')

    def test_multiple_meetings_and_separate_weeks_are_checked(self):
        result = recommend_schedule({'choices': [choice('A', course('A', cls('A1',
            '星期一第3-4节{1-8周}<br/>星期二第1-2节{9-16周}')))],
            'blocked': [{'day': 2, 'periods': [1], 'weeks': [10]}]})
        self.assertEqual(result['status'], 'no_solution')
        result = recommend_schedule({'choices': [choice('A', course('A', cls('A1', '周一第3-4节', '1-8周')))]})
        self.assertEqual(result['status'], 'feasible')

    def test_existing_personal_schedule_event_structure(self):
        data = {'choices': [choice('A', course('A', cls('A1')))],
                'selected': [{'name': '合成已选课', 'day': '星期一', 'period_start': 3,
                              'period_end': 4, 'weeks': [1, 3], 'weeks_str': '1,3周'}]}
        self.assertEqual(recommend_schedule(data)['status'], 'no_solution')
        data['selected'][0]['weeks'] = [17]
        self.assertEqual(recommend_schedule(data)['status'], 'feasible')
        data['selected'][0].update(weeks=[], weeks_str='')
        self.assertEqual(recommend_schedule(data)['status'], 'needs_review')

    def test_same_selected_course_is_rejected_and_replaced_reserve_is_ignored(self):
        data = {'choices': [choice('A', course('A', cls('A1')))],
                'selected': [{'course_id': 'A', 'time': '星期二第1-2节{1-16周}'}]}
        self.assertEqual(recommend_schedule(data)['status'], 'no_solution')
        data['reserved'] = data.pop('selected')
        self.assertEqual(recommend_schedule(data)['status'], 'feasible')

    def test_limits_empty_candidates_and_invalid_constraints(self):
        self.assertEqual(recommend_schedule({'choices': [choice('A', course('A'))]})['status'], 'no_solution')
        for data in ({'choices': []}, {'choices': [choice(str(i), course('A', cls('A1'))) for i in range(4)]},
                     {'choices': [choice('A', course('A', *[cls(str(i)) for i in range(31)]))]},
                     {'choices': [choice('A', course('A', cls('A1')))], 'blocked': [{'day': 1, 'periods': [0]}]}):
            with self.subTest(data=data), self.assertRaises(RecommendationError):
                recommend_schedule(data)

    def test_route_is_pure_and_returns_timing(self):
        client = app_module.app.test_client()
        with patch.object(app_module, '_cm', side_effect=AssertionError('Must not access sessions')):
            result = client.post('/api/schedule/recommend', json={
                'choices': [choice('A', course('A', cls('A1')))]}).get_json()
            self.assertTrue(result['ok'])
            self.assertEqual(result['status'], 'feasible')
            self.assertGreaterEqual(result['elapsed_ms'], 0)
            invalid = client.post('/api/schedule/recommend', json=[]).get_json()
            self.assertFalse(invalid['ok'])
            self.assertEqual(invalid['error_kind'], 'invalid_request')
