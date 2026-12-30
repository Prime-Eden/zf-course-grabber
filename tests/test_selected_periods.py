import copy
import unittest

from course_grabber.course_catalog import supplement_selected


class SelectedPeriodsTests(unittest.TestCase):
    def selected(self, name='FPGA', time='星期一第1-2节{1-16周}', **extra):
        return dict(name=name, course_id='C', class_id='MAIN', do_id='DO', time=time, **extra)

    def event(self, name='FPGA', start=3, end=4, **extra):
        return dict(name=name, day='星期一', period_start=start, period_end=end,
                    weeks=list(range(1, 17)), weeks_str='1-16周', **extra)

    def test_actual_source_gap_only_returns_missing_personal_slot(self):
        selected = [self.selected()]
        main, lab = self.event(start=1, end=2), self.event()
        result = supplement_selected(selected, [main, lab])
        self.assertEqual(result, [lab])
        self.assertNotIn('course_id', result[0])
        self.assertNotIn('do_id', result[0])

    def test_no_substring_matching_or_optional_children_promoted(self):
        selected = [self.selected(children=[self.event(name='OTHER')])]
        self.assertEqual(supplement_selected(selected, [
            self.event(name='FPGA实验'), self.event(name='OTHER')]), [])

    def test_duplicate_name_with_different_selected_courses_is_ambiguous(self):
        one = self.selected()
        other = dict(one, course_id='OTHER')
        self.assertEqual(supplement_selected([one, other], [self.event()]), [])

    def test_same_course_multiple_selected_rows_share_coverage(self):
        selected = [self.selected(), self.selected(time='星期一第3-4节{1-16周}')]
        self.assertEqual(supplement_selected(selected, [self.event()]), [])

    def test_multiple_periods_in_selected_source_are_all_covered(self):
        selected = [self.selected(time='星期一第1-2节{1-16周}星期一第3-4节{1-16周}')]
        self.assertEqual(supplement_selected(selected, [self.event()]), [])

    def test_week_parity_is_part_of_coverage(self):
        selected = [self.selected(time='星期一第3-4节{1-15周(单)}')]
        even = dict(self.event(), weeks=list(range(2, 17, 2)), weeks_str='2-16周(双)')
        self.assertEqual(supplement_selected(selected, [even]), [even])

    def test_partial_overlap_is_not_split_or_duplicated(self):
        self.assertEqual(supplement_selected([self.selected()], [self.event(start=1, end=4)]), [])

    def test_uncertain_time_or_weeks_does_not_create_supplement(self):
        for selected in ([self.selected(time='--')], [self.selected(time='星期一第1-2节')]):
            self.assertEqual(supplement_selected(selected, [self.event()]), [])
        for change in (dict(day=None), dict(weeks=[], weeks_str=''), dict(period_start=None)):
            self.assertEqual(supplement_selected([self.selected()], [dict(self.event(), **change)]), [])

    def test_numeric_day_and_duplicate_personal_rows(self):
        lab = dict(self.event(), day=1)
        self.assertEqual(supplement_selected([self.selected()], [lab, lab.copy()]), [lab])

    def test_input_not_mutated_and_output_cannot_gain_action_ids(self):
        selected = [self.selected()]
        personal = [dict(self.event(), id='NO-ID', course_id='DO-NOT-ACT', do_id='DO-NOT-DROP')]
        before = copy.deepcopy((selected, personal))
        result = supplement_selected(selected, personal)
        self.assertEqual((selected, personal), before)
        self.assertEqual(result, [self.event()])

    def test_empty_inputs_and_whitespace_name(self):
        self.assertEqual(supplement_selected([], [self.event()]), [])
        self.assertEqual(supplement_selected([self.selected()], []), [])
        lab = self.event(name='  FPGA  ')
        self.assertEqual(supplement_selected([self.selected()], [lab]), [lab])


if __name__ == '__main__':
    unittest.main()
