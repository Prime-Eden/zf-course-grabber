import unittest

from course_grabber.course_directory import CourseDirectory


class CourseDirectoryTests(unittest.TestCase):
    def test_payload_uses_captured_term_and_whitelisted_block_fields(self):
        directory = CourseDirectory()
        context = dict(term=('2030', '12'), fields={'rwlx': 'old'},
                       block_fields={'20': {'rwlx': '7', 'xklc': '2',
                                            'xkxnm': '2025', 'private': 'exclude'}})
        payload = directory._list_payload('20', 11, 20, context)
        self.assertEqual((payload['xkxnm'], payload['xkxqm'], payload['kklxdm']),
                         ('2030', '12', '20'))
        self.assertEqual((payload['rwlx'], payload['xklc']), ('7', '2'))
        self.assertEqual((payload['kspage'], payload['jspage']), ('11', '20'))
        self.assertNotIn('private', payload)
        self.assertNotIn('filter_list[0]', payload)

    def test_conflicting_flags_stay_unusable_after_later_matching_rows(self):
        flags = {}
        row = {'kch_id': 'C', 'cxbj': '0', 'fxbj': '1'}
        CourseDirectory._collect_class_flags(
            flags, [row, dict(row, fxbj='0'), row], '20', ('2030', '12'),
            {'xklc': '2', 'rwlx': '7'})
        self.assertIsNone(flags['C'])

    def test_wrong_term_rows_cannot_supply_live_flags(self):
        with self.assertRaises(ValueError):
            CourseDirectory._collect_class_flags(
                {}, [{'kch_id': 'C', 'xkxnm': '2025', 'cxbj': '0', 'fxbj': '1'}],
                '20', ('2030', '12'), {'xklc': '2', 'rwlx': '7'})


if __name__ == '__main__':
    unittest.main()
