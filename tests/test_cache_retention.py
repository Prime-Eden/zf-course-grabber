import copy
import unittest
from types import MappingProxyType

from course_grabber.cache_retention import select_evictions


class CacheRetentionTests(unittest.TestCase):
    def test_invalid_entries_precede_lru_among_each_validity_group(self):
        metadata = {
            'valid-old': {'last_used': 1, 'valid': True},
            'invalid-new': {'last_used': 100, 'valid': False},
            'invalid-old': {'last_used': 2, 'valid': False},
            'valid-new': {'last_used': 200, 'valid': True},
        }
        self.assertEqual(select_evictions(metadata, set(), 1),
                         (['invalid-old', 'invalid-new', 'valid-old'], 0))

    def test_invalid_pinned_fallback_survives_and_excess_is_reported(self):
        metadata = {
            'fallback': {'last_used': 0, 'valid': False},
            'inflight': {'last_used': 1, 'valid': True},
            'running': {'last_used': 2, 'valid': True},
            'browse': {'last_used': 3, 'valid': True},
        }
        self.assertEqual(select_evictions(metadata, {'fallback', 'inflight', 'running'}, 1),
                         (['browse'], 2))
        self.assertEqual(select_evictions(metadata, set(metadata), 0), ([], 4))

    def test_mixed_keys_and_tied_times_follow_input_order(self):
        keys = [('C1', '2026', '12', '01', 'browse'), 7, 'course', None]
        metadata = {key: {'last_used': 1, 'valid': True} for key in keys}
        self.assertEqual(select_evictions(metadata, set(), 1), (keys[:3], 0))
        self.assertEqual(select_evictions(metadata, {7}, 1), ([keys[0], 'course', None], 0))

    def test_selection_is_deterministic_without_mutating_metadata_or_pins(self):
        metadata = {
            ('class', 1): {'last_used': 3.5, 'valid': True},
            ('class', 2): {'last_used': 2, 'valid': False},
        }
        pinned = {('class', 1), ('not-present', 3)}
        before, pins_before = copy.deepcopy(metadata), pinned.copy()
        readonly = MappingProxyType(metadata)
        first = select_evictions(readonly, pinned, 1)
        self.assertEqual(first, ([('class', 2)], 0))
        self.assertEqual(select_evictions(readonly, pinned, 1), first)
        self.assertEqual(metadata, before)
        self.assertEqual(pinned, pins_before)
        remaining = {key: value for key, value in metadata.items() if key not in first[0]}
        self.assertEqual(select_evictions(remaining, pinned, 1), ([], 0))

    def test_empty_under_budget_and_zero_budget(self):
        self.assertEqual(select_evictions({}, {'absent'}, 0), ([], 0))
        metadata = {'a': {'last_used': -1, 'valid': False}}
        self.assertEqual(select_evictions(metadata, set(), 1), ([], 0))
        self.assertEqual(select_evictions(metadata, set(), 5), ([], 0))
        self.assertEqual(select_evictions(metadata, set(), 0), (['a'], 0))

    def test_short_synthetic_scope_churn_stays_bounded(self):
        metadata = {'fallback': {'last_used': 0, 'valid': False}}
        for generation in range(200):
            for index in range(10):
                metadata[(generation, index)] = {'last_used': generation, 'valid': True}
            evicted, excess = select_evictions(metadata, {'fallback'}, 32)
            for key in evicted:
                metadata.pop(key)
            self.assertLessEqual(len(metadata), 32)
            self.assertIn('fallback', metadata)
            self.assertEqual(excess, 0)

    def test_invalid_budget_and_metadata_are_rejected(self):
        for limit in (-1, True, 1.5):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                select_evictions({}, set(), limit)
        for used, valid in ((float('nan'), True), (float('inf'), True),
                            (True, True), ('1', True), (1, 'yes')):
            with self.subTest(last_used=used, valid=valid), self.assertRaises(ValueError):
                select_evictions({'a': {'last_used': used, 'valid': valid}}, set(), 0)
