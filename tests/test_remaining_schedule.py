from datetime import date
import unittest

from device.reader.planner.remaining_schedule import SegmentSpan, allocate_remaining


class RemainingScheduleTests(unittest.TestCase):
    def test_missed_day_replans_only_unfinished_segments(self):
        days = [date(2026, 12, d) for d in (21, 22, 23)]
        segments = [("a", 600), ("b", 600), ("c", 600)]
        initial = allocate_remaining(segments, [], days, today=days[0], daily_limit_ms=900)
        self.assertEqual(initial.days[0].spans, (SegmentSpan("a", 0, 600),))
        revised = allocate_remaining(segments, ["a"], days, today=days[2], daily_limit_ms=900)
        self.assertEqual(revised.days[0].spans, (SegmentSpan("b", 0, 600), SegmentSpan("c", 0, 300)))
        self.assertEqual(revised.overflow, (SegmentSpan("c", 300, 600),))

    def test_capacity_and_empty_days(self):
        days = [date(2026, 12, d) for d in (21, 22)]
        result = allocate_remaining([("a", 30)], [], days, today=days[0], daily_limit_ms=12)
        self.assertEqual([d.spans[0] for d in result.days], [SegmentSpan("a", 0, 12), SegmentSpan("a", 12, 24)])
        self.assertEqual(result.overflow, (SegmentSpan("a", 24, 30),))
        result = allocate_remaining([("a", 30)], [], [], today=days[0], daily_limit_ms=12)
        self.assertEqual(result.overflow, (SegmentSpan("a", 0, 30),))

    def test_rejects_unknown_and_duplicate_inputs(self):
        today = date(2026, 12, 21)
        for segments, completed, days in (([("a", 1), ("a", 2)], [], []),
                ([("a", 1)], ["other"], []), ([("a", 1)], [], [today, today])):
            with self.assertRaises(ValueError):
                allocate_remaining(segments, completed, days, today=today, daily_limit_ms=1)

    def test_overlapping_completed_intervals_are_not_allocated_twice(self):
        today = date(2026, 12, 21)
        result = allocate_remaining([("a", 100)], [], [today], today=today, daily_limit_ms=100,
            completed_spans=[SegmentSpan("a", 10, 40), SegmentSpan("a", 20, 60)])
        self.assertEqual(result.days[0].spans, (SegmentSpan("a", 0, 10), SegmentSpan("a", 60, 100)))
        self.assertFalse(result.overflow)
