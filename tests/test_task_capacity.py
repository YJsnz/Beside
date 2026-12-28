import unittest
from datetime import date

from app.assignments.capacity import allocate


class CapacityTests(unittest.TestCase):
    def test_overflow_and_partial_coverage(self):
        days = [date(2030, 1, 1), date(2030, 1, 2)]
        result = allocate([('s1', 1800000)], {}, days, 720000)
        self.assertEqual(result['overflowMs'], 360000)
        self.assertEqual(result['overflow'], [{'segmentId': 's1', 'startMs': 1440000, 'endMs': 1800000}])
        result = allocate([('s1', 1800000)], {'s1': [(0, 300000), (200000, 600000)]}, days, 720000)
        self.assertEqual(result['overflowMs'], 0)
        self.assertEqual(result['days'][0]['spans'][0]['startMs'], 600000)
        self.assertEqual(sum(s['endMs'] - s['startMs'] for d in result['days'] for s in d['spans']), 1200000)

    def test_gaps_no_days_and_invalid_coverage(self):
        result = allocate([('a', 10), ('b', 10)], {'a': [(2, 5), (7, 10)]}, [], 5)
        self.assertEqual(result['overflowMs'], 14)
        self.assertEqual([(s['segmentId'], s['startMs'], s['endMs']) for s in result['overflow']],
                         [('a', 0, 2), ('a', 5, 7), ('b', 0, 10)])
        with self.assertRaises(ValueError):
            allocate([('a', 10)], {'a': [(0, 11)]}, [], 5)
        with self.assertRaises(ValueError):
            allocate([('a', 10), ('a', 10)], {}, [], 5)
