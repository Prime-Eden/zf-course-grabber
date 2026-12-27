import unittest

from course_grabber import courses, selection_context as selection


class SelectionContextTests(unittest.TestCase):
    def parse(self, index=None, head=None, head_ok=True):
        return selection.parse_context('', index or {}, head or {}, [],
                                       {'rwlx': 'old', 'xklc': 'old'}, head_ok)

    def test_entry_categories_do_not_supply_term(self):
        fields, categories = selection.parse_entry(
            '<a role="tab" onclick="queryCourse(this,\'10\',\'K\',\'2025\',\'12\')">Arts</a>')
        self.assertEqual(categories, [{'kklxdm': '10', 'xkkz_id': 'K', 'name': 'Arts'}])
        self.assertIsNone(selection.evidence_term(fields))

    def test_partial_or_conflicting_term_requires_confirmation(self):
        index = {'xkxnm': '2030', 'xkxqm': '1'}
        for head in ({'xkxnm': '2030'}, {'xkxnm': '2029', 'xkxqm': '12'}):
            with self.subTest(head=head):
                self.assertIsNone(self.parse(index, head)['term'])
        self.assertEqual(self.parse(index, {'xkxnm': '2030', 'xkxqm': '3'})['term'],
                         ('2030', '3'))

    def test_old_authority_is_not_reused(self):
        context = self.parse({'xkxnm': '2030', 'xkxqm': '3', 'iskxk': '1'}, head_ok=False)
        self.assertNotIn('rwlx', context['fields'])
        self.assertNotIn('xklc', context['fields'])
        self.assertFalse(context['ready'])
        self.assertTrue(context['phase_error'])

    def test_phase_conflict_and_closed_browsing_remain_distinct(self):
        index = {'xkxnm': '2030', 'xkxqm': '3', 'iskxk': '1', 'xklcmc': '第一阶段'}
        head = {'isinxksj': '0', 'xklcmc': '第二阶段', 'rwlx': '1', 'xklc': '2'}
        context = self.parse(index, head)
        self.assertTrue(context['phase_error'])
        self.assertTrue(context['browse_only'])
        self.assertFalse(context['open'])
        self.assertFalse(context['ready'])

    def test_legacy_imports_share_rules(self):
        self.assertIs(courses._hidden_inputs, selection.hidden_inputs)
        self.assertIs(courses.CourseManager._evidence_term, selection.evidence_term)
        self.assertEqual(courses.NODATA_MESSAGE, selection.NODATA_MESSAGE)


if __name__ == '__main__':
    unittest.main()
