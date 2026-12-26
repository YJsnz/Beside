"""Tests for ReadingFacts using only the Python standard library."""

import unittest

from device.reader.session.reading_facts import ReadingFacts

EMPTY_SNAPSHOT = {
    "effective_ms": 0,
    "repeated_source_ms": 0,
    "unique_source_ms": 0,
    "question_count": 0,
}


class ReadingFactsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.facts = ReadingFacts()

    def test_snapshot_starts_empty_and_returns_a_fresh_dict(self) -> None:
        first = self.facts.snapshot()
        second = self.facts.snapshot()

        self.assertEqual(first, EMPTY_SNAPSHOT)
        self.assertEqual(second, EMPTY_SNAPSHOT)
        self.assertIsNot(first, second)

    def test_single_reading_playback(self) -> None:
        self.facts.record_playback("seg-1", 0, 1000, 1000)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 1000,
                "repeated_source_ms": 0,
                "unique_source_ms": 1000,
                "question_count": 0,
            },
        )

    def test_actual_listened_time_is_independent_of_source_duration(self) -> None:
        # 2x speed: a 10s source interval is listened to in 5s.
        self.facts.record_playback("seg", 0, 10_000, 5_000)
        # 0.5x speed: a 5s source interval is listened to in 10s.
        self.facts.record_playback("seg", 10_000, 15_000, 10_000)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 15_000,
                "repeated_source_ms": 0,
                "unique_source_ms": 15_000,
                "question_count": 0,
            },
        )

        # Replaying source at another speed still repeats source milliseconds,
        # not listened milliseconds.
        self.facts.record_playback("seg", 0, 5_000, 2_500)
        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 17_500,
                "repeated_source_ms": 5_000,
                "unique_source_ms": 15_000,
                "question_count": 0,
            },
        )

    def test_overlapping_interval_is_counted_as_repeated_source_ms(self) -> None:
        self.facts.record_playback("seg", 0, 1000, 800)
        self.facts.record_playback("seg", 500, 1500, 900)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 1700,
                "repeated_source_ms": 500,
                "unique_source_ms": 1500,
                "question_count": 0,
            },
        )

    def test_fully_contained_interval_repeats_its_whole_source_duration(self) -> None:
        self.facts.record_playback("seg", 0, 2000, 2000)
        self.facts.record_playback("seg", 500, 1000, 250)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 2250,
                "repeated_source_ms": 500,
                "unique_source_ms": 2000,
                "question_count": 0,
            },
        )

    def test_three_overlapping_playbacks_accumulate_each_overlap(self) -> None:
        self.facts.record_playback("seg", 0, 1000, 1000)
        self.facts.record_playback("seg", 500, 1500, 1000)
        self.facts.record_playback("seg", 1200, 2000, 800)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 2800,
                "repeated_source_ms": 800,
                "unique_source_ms": 2000,
                "question_count": 0,
            },
        )

    def test_adjacent_intervals_merge_without_counting_repetition(self) -> None:
        self.facts.record_playback("seg", 0, 1000, 1000)
        self.facts.record_playback("seg", 1000, 2000, 1000)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 2000,
                "repeated_source_ms": 0,
                "unique_source_ms": 2000,
                "question_count": 0,
            },
        )

        # The two adjacent intervals now act as one merged union.
        self.facts.record_playback("seg", 500, 1500, 1000)
        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 3000,
                "repeated_source_ms": 1000,
                "unique_source_ms": 2000,
                "question_count": 0,
            },
        )

    def test_interval_bridging_two_gaps_merges_the_whole_union(self) -> None:
        self.facts.record_playback("seg", 0, 500, 500)
        self.facts.record_playback("seg", 1000, 1500, 500)
        self.facts.record_playback("seg", 500, 1000, 500)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 1500,
                "repeated_source_ms": 0,
                "unique_source_ms": 1500,
                "question_count": 0,
            },
        )

    def test_merge_handles_out_of_order_intervals_and_multiple_neighbors(self) -> None:
        self.facts.record_playback("seg", 0, 100, 100)
        self.facts.record_playback("seg", 300, 400, 100)
        self.facts.record_playback("seg", 700, 800, 100)
        # Overlaps the middle interval and is adjacent to the last one.
        self.facts.record_playback("seg", 200, 700, 500)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 800,
                "repeated_source_ms": 100,
                "unique_source_ms": 700,
                "question_count": 0,
            },
        )

    def test_separate_segments_keep_separate_source_unions(self) -> None:
        self.facts.record_playback("seg-a", 0, 1000, 1000)
        self.facts.record_playback("seg-b", 0, 1000, 1000)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 2000,
                "repeated_source_ms": 0,
                "unique_source_ms": 2000,
                "question_count": 0,
            },
        )

        self.facts.record_playback("seg-a", 0, 1000, 1000)
        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 3000,
                "repeated_source_ms": 1000,
                "unique_source_ms": 2000,
                "question_count": 0,
            },
        )

    def test_non_reading_modes_are_ignored_after_validation(self) -> None:
        for mode in ("paused", "waiting", "demo", "question"):
            with self.subTest(mode=mode):
                before = self.facts.snapshot()

                self.facts.record_playback("seg", 0, 1000, 500, mode=mode)
                self.facts.record_question("question-in-" + mode, mode=mode)

                self.assertEqual(self.facts.snapshot(), before)

        # An ignored play must not seed the source union.
        self.facts.record_playback("fresh-seg", 0, 1000, 500)

        # An ignored question must not reserve or count the event ID.
        self.facts.record_question("event-1", mode="paused")
        self.facts.record_question("event-1")

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 500,
                "repeated_source_ms": 0,
                "unique_source_ms": 1000,
                "question_count": 1,
            },
        )

    def test_non_reading_events_are_validated_before_being_ignored(self) -> None:
        for mode in ("paused", "waiting", "demo", "question"):
            with self.subTest(mode=mode):
                with self.assertRaises(ValueError):
                    self.facts.record_playback("", 0, 100, 100, mode=mode)
                with self.assertRaises(ValueError):
                    self.facts.record_playback("seg", 0, 0, 100, mode=mode)
                with self.assertRaises(ValueError):
                    self.facts.record_playback("seg", 0, 100, 0, mode=mode)
                with self.assertRaises(ValueError):
                    self.facts.record_question("", mode=mode)

        self.assertEqual(self.facts.snapshot(), EMPTY_SNAPSHOT)

    def test_questions_deduplicate_event_ids(self) -> None:
        self.facts.record_question("q-1")
        self.facts.record_question("q-1")
        self.facts.record_question("q-2")
        self.facts.record_question("q-1", mode="reading")

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 0,
                "repeated_source_ms": 0,
                "unique_source_ms": 0,
                "question_count": 2,
            },
        )

    def test_playback_rejects_invalid_ids(self) -> None:
        for bad_id in ("", "   ", "\t\n", None, 1, True, b"seg"):
            with self.subTest(segment_id=bad_id):
                with self.assertRaises(ValueError):
                    self.facts.record_playback(bad_id, 0, 100, 100)

        self.assertEqual(self.facts.snapshot(), EMPTY_SNAPSHOT)

    def test_playback_rejects_invalid_integer_fields(self) -> None:
        base = {
            "segment_id": "seg",
            "start_ms": 0,
            "end_ms": 100,
            "listened_ms": 100,
        }
        invalid_fields = [
            ("start_ms", True),
            ("start_ms", False),
            ("start_ms", -1),
            ("start_ms", 1.0),
            ("start_ms", "0"),
            ("start_ms", None),
            ("end_ms", True),
            ("end_ms", False),
            ("end_ms", 100.5),
            ("end_ms", "100"),
            ("end_ms", None),
            ("listened_ms", True),
            ("listened_ms", False),
            ("listened_ms", 0),
            ("listened_ms", -1),
            ("listened_ms", 1.0),
            ("listened_ms", "100"),
            ("listened_ms", None),
        ]

        for field, bad_value in invalid_fields:
            with self.subTest(field=field, value=bad_value):
                kwargs = dict(base)
                kwargs[field] = bad_value
                with self.assertRaises(ValueError):
                    self.facts.record_playback(**kwargs)

        self.assertEqual(self.facts.snapshot(), EMPTY_SNAPSHOT)

    def test_playback_rejects_end_not_greater_than_start(self) -> None:
        for start_ms, end_ms in ((0, 0), (100, 100), (101, 100), (0, -1)):
            with self.subTest(start_ms=start_ms, end_ms=end_ms):
                with self.assertRaises(ValueError):
                    self.facts.record_playback("seg", start_ms, end_ms, 100)

        self.assertEqual(self.facts.snapshot(), EMPTY_SNAPSHOT)

    def test_playback_rejects_unknown_modes(self) -> None:
        for bad_mode in ("", "idle", "READING", "Reading", None, 1):
            with self.subTest(mode=bad_mode):
                with self.assertRaises(ValueError):
                    self.facts.record_playback(
                        "seg", 0, 100, 100, mode=bad_mode
                    )

        self.assertEqual(self.facts.snapshot(), EMPTY_SNAPSHOT)

    def test_question_rejects_invalid_ids_and_modes(self) -> None:
        for bad_id in ("", "   ", None, 1, True, b"q"):
            with self.subTest(event_id=bad_id):
                with self.assertRaises(ValueError):
                    self.facts.record_question(bad_id)

        for bad_mode in ("", "idle", "READING", None, 1):
            with self.subTest(mode=bad_mode):
                with self.assertRaises(ValueError):
                    self.facts.record_question("q-1", mode=bad_mode)

        self.assertEqual(self.facts.snapshot(), EMPTY_SNAPSHOT)

    def test_snapshot_is_defensive_against_caller_mutation(self) -> None:
        self.facts.record_playback("seg", 0, 100, 50)
        self.facts.record_question("q-1")
        expected = {
            "effective_ms": 50,
            "repeated_source_ms": 0,
            "unique_source_ms": 100,
            "question_count": 1,
        }

        first = self.facts.snapshot()
        self.assertEqual(first, expected)

        first["effective_ms"] = 999_999
        first["question_count"] = 99
        first["extra"] = "mutation"
        del first["unique_source_ms"]

        second = self.facts.snapshot()
        self.assertEqual(second, expected)
        self.assertIsNot(first, second)

        second.clear()
        self.assertEqual(self.facts.snapshot(), expected)

        # Internal accounting still works correctly after snapshots are mutated.
        self.facts.record_playback("seg", 50, 150, 25)
        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 75,
                "repeated_source_ms": 50,
                "unique_source_ms": 150,
                "question_count": 1,
            },
        )

    def test_instances_do_not_share_state(self) -> None:
        other = ReadingFacts()
        self.facts.record_playback("seg", 0, 100, 100)
        self.facts.record_question("q-1")

        self.assertEqual(other.snapshot(), EMPTY_SNAPSHOT)

    def test_record_frames_uses_source_union_and_output_duration(self) -> None:
        # frame_rate=1000: 4 quarter-frames == 1 frame == 1 ms.
        self.facts.record_frames("seg", 0, 400, 100, 1000)
        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 100,
                "repeated_source_ms": 0,
                "unique_source_ms": 100,
                "question_count": 0,
            },
        )

        self.facts.record_frames("seg", 200, 600, 100, 1000)
        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 200,
                "repeated_source_ms": 50,
                "unique_source_ms": 150,
                "question_count": 0,
            },
        )

    def test_record_frames_preserves_fractional_ms_before_flooring(self) -> None:
        # Each quarter-frame at 1000 Hz is 0.25 ms. Four adjacent 0.25 ms
        # source intervals union to exactly 1 ms, not 4 * floor(0.25) == 0.
        for q4 in range(4):
            self.facts.record_frames("seg", q4, q4 + 1, 1, 1000)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 4,
                "repeated_source_ms": 0,
                "unique_source_ms": 1,
                "question_count": 0,
            },
        )

    def test_record_frames_floors_fractional_totals_not_per_event(self) -> None:
        # At 3 Hz one output frame is 1000/3 ms and a 4-quarter-frame source
        # interval is also 1000/3 ms. Three repeats accumulate exact fractions:
        # effective 1000 ms, unique 333.33 ms, repeated 666.67 ms.
        for _ in range(3):
            self.facts.record_frames("fractional", 0, 4, 1, 3)

        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 1000,
                "repeated_source_ms": 666,
                "unique_source_ms": 333,
                "question_count": 0,
            },
        )

    def test_record_frames_and_playback_share_the_same_union(self) -> None:
        self.facts.record_frames("seg", 0, 2, 1, 1000)
        self.facts.record_playback("seg", 0, 1, 1)
        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 2,
                "repeated_source_ms": 0,
                "unique_source_ms": 1,
                "question_count": 0,
            },
        )

        self.facts.record_playback("seg", 0, 2, 2)
        self.assertEqual(
            self.facts.snapshot(),
            {
                "effective_ms": 4,
                "repeated_source_ms": 1,
                "unique_source_ms": 2,
                "question_count": 0,
            },
        )

    def test_record_frames_rejects_invalid_fields(self) -> None:
        valid = {
            "segment_id": "seg",
            "start_q4": 0,
            "end_q4": 4,
            "output_frames": 1,
            "frame_rate": 1000,
        }
        invalid = [
            ("segment_id", ""),
            ("segment_id", "   "),
            ("segment_id", None),
            ("segment_id", 1),
            ("segment_id", True),
            ("start_q4", True),
            ("start_q4", False),
            ("start_q4", -1),
            ("start_q4", 1.0),
            ("start_q4", "0"),
            ("start_q4", None),
            ("end_q4", True),
            ("end_q4", False),
            ("end_q4", -1),
            ("end_q4", 4.0),
            ("end_q4", "4"),
            ("end_q4", None),
            ("output_frames", True),
            ("output_frames", False),
            ("output_frames", 0),
            ("output_frames", -1),
            ("output_frames", 1.0),
            ("output_frames", "1"),
            ("output_frames", None),
            ("frame_rate", True),
            ("frame_rate", False),
            ("frame_rate", 0),
            ("frame_rate", -1),
            ("frame_rate", 1000.0),
            ("frame_rate", "1000"),
            ("frame_rate", None),
        ]
        for field, bad_value in invalid:
            with self.subTest(field=field, value=bad_value):
                kwargs = dict(valid)
                kwargs[field] = bad_value
                with self.assertRaises(ValueError):
                    self.facts.record_frames(**kwargs)

        for start_q4, end_q4 in ((0, 0), (4, 4), (5, 4), (0, -1)):
            with self.subTest(start_q4=start_q4, end_q4=end_q4):
                with self.assertRaises(ValueError):
                    self.facts.record_frames(
                        "seg", start_q4, end_q4, 1, 1000
                    )

        self.assertEqual(self.facts.snapshot(), EMPTY_SNAPSHOT)


if __name__ == "__main__":
    unittest.main()
