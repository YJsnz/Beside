"""Tests for the device reading-event wire-protocol builder.

Run from the workspace root with either of::

    python -B -m unittest discover -s tests
    python -B tests/test_device_reading_events.py
"""

import ast
import json
import sys
import unittest
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.sync import reading_events
from device.reader.sync.reading_events import (
    MAX_ID_LENGTH,
    MAX_INT32,
    ReadingEventBuilder,
    ReadingEventStateError,
    ReadingEventValidationError,
)

UTC = timezone.utc
T0 = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
T0_ISO = "2026-01-02T03:04:05Z"
T1 = datetime(2026, 1, 2, 3, 4, 6, tzinfo=UTC)
T1_ISO = "2026-01-02T03:04:06Z"
T2 = datetime(2026, 1, 2, 3, 4, 7, tzinfo=UTC)
T2_ISO = "2026-01-02T03:04:07Z"

ENVELOPE_KEYS = [
    "event_id",
    "session_id",
    "profile_id",
    "seq",
    "kind",
    "occurred_at",
    "payload",
]

BAD_IDS = [
    "",
    " ",
    "has space",
    "tab\tid",
    "line\nbreak",
    "carriage\rreturn",
    "\x00",
    "\x1f",
    "\x7f",
    "caf\u00e9",
    "\u4e2d\u6587",
    "\U0001f642",
    "trailing ",
    " leading",
    "a" * (MAX_ID_LENGTH + 1),
]


class CountingIds:
    """Deterministic, always-valid identifier source."""

    def __init__(self, prefix="evt"):
        self.prefix = prefix
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return f"{self.prefix}-{self.calls}"


class ScriptedIds:
    """Identifier source returning scripted values or raising scripted errors."""

    def __init__(self, *items):
        self._items = list(items)
        self.calls = 0

    def __call__(self):
        index = self.calls
        self.calls += 1
        if index >= len(self._items):
            raise AssertionError(
                f"id_factory exhausted after {self.calls} call(s)"
            )
        item = self._items[index]
        if isinstance(item, BaseException):
            raise item
        return item


class FixedClock:
    def __init__(self, value):
        self.value = value
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.value


class ScriptedClock:
    """Clock returning scripted datetimes/values or raising scripted errors."""

    def __init__(self, *items):
        self._items = list(items)
        self.calls = 0

    def __call__(self):
        index = self.calls
        self.calls += 1
        if index >= len(self._items):
            raise AssertionError(f"clock exhausted after {self.calls} call(s)")
        item = self._items[index]
        if isinstance(item, BaseException):
            raise item
        return item


class _NoneOffsetTzinfo(tzinfo):
    """A tzinfo whose utcoffset reports None, i.e. effectively naive."""

    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return None


class ReadingEventTestCase(unittest.TestCase):
    def new_builder(self, ids=None, clock=None, profile_id="profile-1", session_id="session-1"):
        ids = CountingIds() if ids is None else ids
        clock = FixedClock(T0) if clock is None else clock
        builder = ReadingEventBuilder(
            profile_id,
            session_id,
            id_factory=ids,
            clock=clock,
        )
        return builder, ids, clock


class TestNormalOperation(ReadingEventTestCase):
    def test_full_lifecycle_emits_expected_envelopes(self):
        ids = CountingIds()
        clock = ScriptedClock(
            T0,
            datetime(
                2026,
                1,
                2,
                8,
                34,
                5,
                123456,
                tzinfo=timezone(timedelta(hours=5, minutes=30)),
            ),
            datetime(2026, 1, 1, 19, 4, 6, tzinfo=timezone(timedelta(hours=-8))),
            datetime(2026, 1, 2, 0, 0, 0, tzinfo=timezone(timedelta(hours=14))),
            datetime(2026, 1, 1, 23, 0, 0, tzinfo=timezone(timedelta(hours=-12))),
        )
        builder = ReadingEventBuilder(
            "profile-1", "session-1", id_factory=ids, clock=clock
        )

        events = [
            builder.started("pack-1", "assign-1"),
            builder.progress("seg-1", 1200, 1000),
            builder.question(),
            builder.progress("seg-0", 0, 1500),
            builder.ended("seg-1", 10, 1500),
        ]

        expected = [
            {
                "event_id": "evt-1",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 1,
                "kind": "started",
                "occurred_at": "2026-01-02T03:04:05Z",
                "payload": {"pack_id": "pack-1", "assignment_id": "assign-1"},
            },
            {
                "event_id": "evt-2",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 2,
                "kind": "progress",
                "occurred_at": "2026-01-02T03:04:05.123456Z",
                "payload": {
                    "segment_id": "seg-1",
                    "offset_ms": 1200,
                    "effective_ms": 1000,
                },
            },
            {
                "event_id": "evt-3",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 3,
                "kind": "question",
                "occurred_at": "2026-01-02T03:04:06Z",
                "payload": {},
            },
            {
                "event_id": "evt-4",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 4,
                "kind": "progress",
                "occurred_at": "2026-01-01T10:00:00Z",
                "payload": {
                    "segment_id": "seg-0",
                    "offset_ms": 0,
                    "effective_ms": 1500,
                },
            },
            {
                "event_id": "evt-5",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 5,
                "kind": "ended",
                "occurred_at": "2026-01-02T11:00:00Z",
                "payload": {
                    "segment_id": "seg-1",
                    "offset_ms": 10,
                    "effective_ms": 1500,
                },
            },
        ]
        self.assertEqual(events, expected)
        self.assertEqual([event["seq"] for event in events], [1, 2, 3, 4, 5])
        self.assertEqual(ids.calls, 5)
        self.assertEqual(clock.calls, 5)

        for event in events:
            self.assertEqual(list(event.keys()), ENVELOPE_KEYS)
            self.assertTrue(event["occurred_at"].endswith("Z"))
            self.assertNotIn("+00:00", event["occurred_at"])
        self.assertEqual(
            list(events[0]["payload"].keys()), ["pack_id", "assignment_id"]
        )
        self.assertEqual(
            list(events[1]["payload"].keys()),
            ["segment_id", "offset_ms", "effective_ms"],
        )
        self.assertEqual(events[2]["payload"], {})
        self.assertEqual(
            list(events[4]["payload"].keys()),
            ["segment_id", "offset_ms", "effective_ms"],
        )

        # Envelopes are plain JSON-ready wire data.
        self.assertEqual(json.loads(json.dumps(events)), events)

    def test_started_omits_assignment_when_not_supplied(self):
        for args in (("pack-1",), ("pack-1", None)):
            with self.subTest(args=args):
                builder, ids, clock = self.new_builder()
                event = builder.started(*args)
                self.assertEqual(event["payload"], {"pack_id": "pack-1"})
                self.assertEqual(list(event["payload"].keys()), ["pack_id"])
                self.assertEqual(list(event.keys()), ENVELOPE_KEYS)
                self.assertEqual(ids.calls, 1)
                self.assertEqual(clock.calls, 1)

    def test_started_family_delivery_source_is_exclusive_and_ordered(self):
        builder, ids, clock = self.new_builder()
        event = builder.started(
            "pack-1", family_delivery_id="family-delivery-1"
        )
        self.assertEqual(
            event["payload"],
            {"pack_id": "pack-1", "family_delivery_id": "family-delivery-1"},
        )
        self.assertEqual(
            list(event["payload"].keys()), ["pack_id", "family_delivery_id"]
        )
        self.assertEqual(list(event.keys()), ENVELOPE_KEYS)
        self.assertEqual(ids.calls, 1)
        self.assertEqual(clock.calls, 1)

        # Explicit None keeps the legacy free/assignment shapes unchanged.
        for kwargs in (
            {"assignment_id": "assign-1", "family_delivery_id": None},
            {"assignment_id": None, "family_delivery_id": None},
        ):
            with self.subTest(kwargs=kwargs):
                builder2, _, _ = self.new_builder()
                event2 = builder2.started("pack-1", **kwargs)
                if kwargs["assignment_id"] is None:
                    self.assertEqual(event2["payload"], {"pack_id": "pack-1"})
                else:
                    self.assertEqual(
                        event2["payload"],
                        {"pack_id": "pack-1", "assignment_id": "assign-1"},
                    )

    def test_started_mutual_exclusion_and_invalid_source_do_not_advance(self):
        builder, ids, clock = self.new_builder()
        both_cases = [
            ("assign-1", "family-delivery-1"),
            ("", "family-delivery-1"),
            ("assign-1", ""),
            ("", ""),
        ]
        for assignment_id, family_delivery_id in both_cases:
            with self.subTest(
                assignment_id=assignment_id,
                family_delivery_id=family_delivery_id,
            ):
                with self.assertRaises(ReadingEventValidationError):
                    builder.started(
                        "pack-1",
                        assignment_id,
                        family_delivery_id=family_delivery_id,
                    )
        for bad in BAD_IDS + [42, True, b"family", ["family"]]:
            with self.subTest(family_delivery_id=bad):
                with self.assertRaises((ValueError, TypeError)):
                    builder.started("pack-1", family_delivery_id=bad)
        self.assertEqual((ids.calls, clock.calls), (0, 0))

        # Still unstarted, so a valid family start succeeds.
        started = builder.started(
            "pack-1", family_delivery_id="family-delivery-1"
        )
        self.assertEqual((started["event_id"], started["seq"]), ("evt-1", 1))
        self.assertEqual((ids.calls, clock.calls), (1, 1))

        # Source cannot change because started is emitted at most once.
        before = (ids.calls, clock.calls)
        for args, kwargs in (
            (("pack-2", "assign-2"), {}),
            (
                ("pack-2",),
                {"family_delivery_id": "family-delivery-2"},
            ),
        ):
            with self.subTest(args=args, kwargs=kwargs):
                with self.assertRaises(ReadingEventStateError):
                    builder.started(*args, **kwargs)
        self.assertEqual((ids.calls, clock.calls), before)

    def test_question_payload_is_empty_and_accepts_no_text(self):
        builder, ids, clock = self.new_builder()
        builder.started("pack-1")

        question = builder.question()
        self.assertEqual(question["kind"], "question")
        self.assertEqual(question["payload"], {})
        self.assertEqual(list(question["payload"].keys()), [])
        self.assertEqual(question["seq"], 2)
        self.assertEqual(list(question.keys()), ENVELOPE_KEYS)

        calls_before = (ids.calls, clock.calls)
        with self.assertRaises(TypeError):
            builder.question("secret raw transcript")
        with self.assertRaises(TypeError):
            builder.question(text="secret raw transcript")
        self.assertEqual((ids.calls, clock.calls), calls_before)

        second = builder.question()
        self.assertEqual(second["seq"], 3)
        self.assertEqual(second["payload"], {})

        serialized = json.dumps([question, second])
        self.assertNotIn("secret", serialized)
        self.assertNotIn("raw transcript", serialized)
        self.assertNotIn("\"text\"", serialized)

    def test_identifier_boundaries_are_inclusive(self):
        max_id = "a" * MAX_ID_LENGTH
        punctuation_id = "!~AZaz09_-.:/"
        ids = ScriptedIds(max_id, punctuation_id, "z" * MAX_ID_LENGTH)
        builder, _, _ = self.new_builder(
            ids=ids, profile_id=max_id, session_id=punctuation_id
        )

        started = builder.started(max_id, punctuation_id)
        self.assertEqual(started["event_id"], max_id)
        self.assertEqual(started["profile_id"], max_id)
        self.assertEqual(started["session_id"], punctuation_id)
        self.assertEqual(
            started["payload"], {"pack_id": max_id, "assignment_id": punctuation_id}
        )
        progress = builder.progress(max_id, 0, 0)
        self.assertEqual(progress["event_id"], punctuation_id)
        self.assertEqual(progress["payload"]["segment_id"], max_id)
        ended = builder.ended(punctuation_id, 1, 1)
        self.assertEqual(ended["payload"]["segment_id"], punctuation_id)

    def test_millisecond_boundaries_are_inclusive(self):
        builder, _, _ = self.new_builder()
        builder.started("pack-1")

        first = builder.progress("seg-1", 0, 0)
        self.assertEqual(
            first["payload"],
            {"segment_id": "seg-1", "offset_ms": 0, "effective_ms": 0},
        )
        peak = builder.progress("seg-2", MAX_INT32, MAX_INT32)
        self.assertEqual(
            peak["payload"],
            {"segment_id": "seg-2", "offset_ms": MAX_INT32, "effective_ms": MAX_INT32},
        )
        ended = builder.ended("seg-1", 0, MAX_INT32)
        self.assertEqual(
            ended["payload"],
            {"segment_id": "seg-1", "offset_ms": 0, "effective_ms": MAX_INT32},
        )
        self.assertEqual((first["seq"], peak["seq"], ended["seq"]), (2, 3, 4))


class TestValidation(ReadingEventTestCase):
    def test_invalid_profile_id_is_rejected(self):
        for bad in BAD_IDS + [None, 42, True, b"profile", ["profile"]]:
            with self.subTest(profile_id=bad):
                ids = CountingIds()
                clock = FixedClock(T0)
                with self.assertRaises((ValueError, TypeError)):
                    ReadingEventBuilder(
                        bad, "session-1", id_factory=ids, clock=clock
                    )
                self.assertEqual(ids.calls, 0)
                self.assertEqual(clock.calls, 0)

    def test_invalid_session_id_is_rejected(self):
        for bad in BAD_IDS + [None, 42, True, b"session", ["session"]]:
            with self.subTest(session_id=bad):
                ids = CountingIds()
                clock = FixedClock(T0)
                with self.assertRaises((ValueError, TypeError)):
                    ReadingEventBuilder(
                        "profile-1", bad, id_factory=ids, clock=clock
                    )
                self.assertEqual(ids.calls, 0)
                self.assertEqual(clock.calls, 0)

    def test_non_callable_factory_or_clock_is_rejected(self):
        for bad in (None, 42, "callable", object()):
            with self.subTest(id_factory=bad):
                with self.assertRaises((ValueError, TypeError)):
                    ReadingEventBuilder(
                        "profile-1",
                        "session-1",
                        id_factory=bad,
                        clock=FixedClock(T0),
                    )
            with self.subTest(clock=bad):
                with self.assertRaises((ValueError, TypeError)):
                    ReadingEventBuilder(
                        "profile-1",
                        "session-1",
                        id_factory=CountingIds(),
                        clock=bad,
                    )

    def test_started_invalid_identifiers_do_not_advance_state(self):
        builder, ids, clock = self.new_builder()
        for bad in BAD_IDS + [None, 42, True, b"pack"]:
            with self.subTest(pack_id=bad):
                with self.assertRaises((ValueError, TypeError)):
                    builder.started(bad)
        for bad in BAD_IDS + [42, True, b"assignment"]:
            with self.subTest(assignment_id=bad):
                with self.assertRaises((ValueError, TypeError)):
                    builder.started("pack-1", bad)

        self.assertEqual(ids.calls, 0)
        self.assertEqual(clock.calls, 0)

        first = builder.started("pack-1", "assign-1")
        self.assertEqual(first["event_id"], "evt-1")
        self.assertEqual(first["seq"], 1)
        self.assertEqual((ids.calls, clock.calls), (1, 1))

    def test_progress_and_ended_invalid_inputs_do_not_advance_state(self):
        builder, ids, clock = self.new_builder()
        builder.started("pack-1")
        base_calls = (ids.calls, clock.calls)

        bad_segments = BAD_IDS + [None, 42, True, b"segment"]
        for bad in bad_segments:
            with self.subTest(field="segment_id", value=bad):
                with self.assertRaises((ValueError, TypeError)):
                    builder.progress(bad, 0, 0)
                with self.assertRaises((ValueError, TypeError)):
                    builder.ended(bad, 0, 0)

        bad_milliseconds = [
            -1,
            -MAX_INT32,
            MAX_INT32 + 1,
            1 << 31,
            1 << 63,
            True,
            False,
            0.0,
            1.0,
            1.5,
            "0",
            None,
            [0],
            {"value": 0},
        ]
        for bad in bad_milliseconds:
            with self.subTest(field="offset_ms", value=bad):
                with self.assertRaises((ValueError, TypeError)):
                    builder.progress("seg-1", bad, 0)
                with self.assertRaises((ValueError, TypeError)):
                    builder.ended("seg-1", bad, 0)
            with self.subTest(field="effective_ms", value=bad):
                with self.assertRaises((ValueError, TypeError)):
                    builder.progress("seg-1", 0, bad)
                with self.assertRaises((ValueError, TypeError)):
                    builder.ended("seg-1", 0, bad)

        self.assertEqual((ids.calls, clock.calls), base_calls)

        progress = builder.progress("seg-1", 5, 7)
        self.assertEqual(progress["event_id"], "evt-2")
        self.assertEqual(progress["seq"], 2)
        self.assertEqual(progress["payload"]["effective_ms"], 7)
        self.assertEqual((ids.calls, clock.calls), (2, 2))

        # Comparing against the committed effective_ms rejects regressions,
        # wrong types, and out-of-range values without advancing anything.
        for bad in (0, 6, -1, True, MAX_INT32 + 1, 1.0, "7", None):
            with self.subTest(field="effective_ms regression", value=bad):
                with self.assertRaises((ValueError, TypeError, RuntimeError)):
                    builder.progress("seg-1", 0, bad)
                with self.assertRaises((ValueError, TypeError, RuntimeError)):
                    builder.ended("seg-1", 0, bad)

        self.assertEqual((ids.calls, clock.calls), (2, 2))

        equal_progress = builder.progress("seg-1", 0, 7)
        self.assertEqual(equal_progress["event_id"], "evt-3")
        self.assertEqual(equal_progress["seq"], 3)
        equal_end = builder.ended("seg-1", 0, 7)
        self.assertEqual(equal_end["event_id"], "evt-4")
        self.assertEqual(equal_end["seq"], 4)

    def test_bool_is_rejected_even_though_it_is_an_int_subclass(self):
        builder, ids, clock = self.new_builder()
        builder.started("pack-1")
        calls_before = (ids.calls, clock.calls)

        for method, args in (
            (builder.progress, ("seg-1", True, 0)),
            (builder.progress, ("seg-1", 0, True)),
            (builder.progress, ("seg-1", False, False)),
            (builder.ended, ("seg-1", True, 0)),
            (builder.ended, ("seg-1", 0, True)),
            (builder.ended, ("seg-1", False, False)),
        ):
            with self.subTest(method=method.__name__, args=args):
                with self.assertRaises(TypeError):
                    method(*args)

        self.assertEqual((ids.calls, clock.calls), calls_before)
        event = builder.question()
        self.assertEqual(event["event_id"], "evt-2")
        self.assertEqual(event["seq"], 2)


class TestOrderingAndLifecycle(ReadingEventTestCase):
    def test_operations_before_started_are_rejected_without_state_change(self):
        builder, ids, clock = self.new_builder()
        calls = (
            lambda: builder.progress("seg-1", 0, 0),
            lambda: builder.question(),
            lambda: builder.ended("seg-1", 0, 0),
        )
        for call in calls:
            with self.assertRaises((ValueError, RuntimeError)):
                call()
        self.assertEqual(ids.calls, 0)
        self.assertEqual(clock.calls, 0)

        started = builder.started("pack-1")
        self.assertEqual(started["event_id"], "evt-1")
        self.assertEqual(started["seq"], 1)
        self.assertEqual((ids.calls, clock.calls), (1, 1))

    def test_started_may_only_be_emitted_once(self):
        builder, ids, clock = self.new_builder()
        builder.started("pack-1")
        calls_before = (ids.calls, clock.calls)

        with self.assertRaises((ValueError, RuntimeError)):
            builder.started("pack-2")
        with self.assertRaises((ValueError, RuntimeError)):
            builder.started("pack-2", "assign-2")
        self.assertEqual((ids.calls, clock.calls), calls_before)

        progress = builder.progress("seg-1", 0, 0)
        self.assertEqual(progress["event_id"], "evt-2")
        self.assertEqual(progress["seq"], 2)
        self.assertEqual((ids.calls, clock.calls), (2, 2))

    def test_ended_is_terminal(self):
        builder, ids, clock = self.new_builder()
        builder.started("pack-1")
        builder.progress("seg-1", 0, 100)
        ended = builder.ended("seg-1", 10, 100)
        self.assertEqual(ended["seq"], 3)
        calls_before = (ids.calls, clock.calls)

        terminal_calls = (
            lambda: builder.started("pack-2"),
            lambda: builder.progress("seg-1", 0, 100),
            lambda: builder.progress("seg-1", 0, 200),
            lambda: builder.question(),
            lambda: builder.ended("seg-1", 0, 100),
            lambda: builder.ended("seg-1", 0, 200),
        )
        for call in terminal_calls:
            with self.assertRaises((ValueError, RuntimeError)):
                call()
        self.assertEqual((ids.calls, clock.calls), calls_before)

    def test_ended_rejects_lower_effective_ms_without_terminating(self):
        builder, ids, clock = self.new_builder()
        builder.started("pack-1")
        builder.progress("seg-1", 100, 100)
        calls_before = (ids.calls, clock.calls)

        with self.assertRaises((ValueError, RuntimeError)):
            builder.ended("seg-1", 50, 99)
        self.assertEqual((ids.calls, clock.calls), calls_before)

        # Still open, so a question and a valid ended event both work.
        question = builder.question()
        self.assertEqual(question["seq"], 3)
        ended = builder.ended("seg-1", 50, 100)
        self.assertEqual(ended["seq"], 4)
        self.assertEqual(ended["kind"], "ended")

        with self.assertRaises((ValueError, RuntimeError)):
            builder.progress("seg-1", 60, 200)

    def test_effective_ms_is_nondecreasing_across_all_progress_and_ended(self):
        builder, ids, clock = self.new_builder()
        builder.started("pack-1")
        first = builder.progress("seg-1", 0, 100)
        self.assertEqual(first["seq"], 2)
        calls_before = (ids.calls, clock.calls)

        for lower in (0, 99):
            with self.subTest(lower=lower):
                with self.assertRaises((ValueError, RuntimeError)):
                    builder.progress("seg-1", 500, lower)
                with self.assertRaises((ValueError, RuntimeError)):
                    builder.ended("seg-1", 500, lower)
        self.assertEqual((ids.calls, clock.calls), calls_before)

        equal = builder.progress("seg-2", 0, 100)
        self.assertEqual(equal["event_id"], "evt-3")
        self.assertEqual(equal["seq"], 3)
        higher = builder.progress("seg-1", 10, 101)
        self.assertEqual(higher["event_id"], "evt-4")
        self.assertEqual(higher["seq"], 4)

        with self.assertRaises((ValueError, RuntimeError)):
            builder.ended("seg-1", 10, 100)
        self.assertEqual((ids.calls, clock.calls), (4, 4))
        ended = builder.ended("seg-1", 10, 101)
        self.assertEqual(ended["event_id"], "evt-5")
        self.assertEqual(ended["seq"], 5)

    def test_backward_offsets_are_allowed(self):
        builder, _, _ = self.new_builder()
        events = [
            builder.started("pack-1"),
            builder.progress("seg-a", 500, 100),
            builder.progress("seg-b", 0, 100),
            builder.progress("seg-a", 250, 200),
            builder.progress("seg-a", 10, 200),
            builder.ended("seg-a", 5, 200),
        ]
        self.assertEqual([event["seq"] for event in events], [1, 2, 3, 4, 5, 6])
        progress_events = events[1:5]
        self.assertEqual(
            [event["payload"]["offset_ms"] for event in progress_events],
            [500, 0, 250, 10],
        )
        self.assertEqual(
            [event["payload"]["effective_ms"] for event in progress_events],
            [100, 100, 200, 200],
        )
        self.assertEqual(
            [event["payload"]["segment_id"] for event in progress_events],
            ["seg-a", "seg-b", "seg-a", "seg-a"],
        )
        self.assertEqual(
            events[-1]["payload"],
            {"segment_id": "seg-a", "offset_ms": 5, "effective_ms": 200},
        )


class TestTimestampsAndCallbacks(ReadingEventTestCase):
    def test_timezone_offsets_are_converted_to_utc_and_end_with_z(self):
        local_times = [
            T0,
            datetime(
                2026,
                1,
                2,
                8,
                34,
                5,
                123456,
                tzinfo=timezone(timedelta(hours=5, minutes=30)),
            ),
            datetime(2026, 1, 1, 19, 4, 6, tzinfo=timezone(timedelta(hours=-8))),
            datetime(2026, 1, 2, 0, 0, 0, 500000, tzinfo=timezone(timedelta(hours=14))),
            datetime(2026, 1, 1, 23, 0, 0, tzinfo=timezone(timedelta(hours=-12))),
        ]
        expected = [
            "2026-01-02T03:04:05Z",
            "2026-01-02T03:04:05.123456Z",
            "2026-01-02T03:04:06Z",
            "2026-01-01T10:00:00.500000Z",
            "2026-01-02T11:00:00Z",
        ]
        clock = ScriptedClock(*local_times)
        builder, _, _ = self.new_builder(clock=clock)

        events = [
            builder.started("pack-1"),
            builder.question(),
            builder.progress("seg-1", 0, 100),
            builder.progress("seg-2", 0, 200),
            builder.ended("seg-2", 0, 200),
        ]
        self.assertEqual([event["occurred_at"] for event in events], expected)
        for timestamp in expected:
            self.assertTrue(timestamp.endswith("Z"))
            self.assertNotIn("+", timestamp)
        self.assertEqual(clock.calls, 5)

    def test_clock_exception_does_not_advance_state_or_reserve_id(self):
        clock_error = RuntimeError("clock offline")
        times = [
            clock_error,
            T0,
            RuntimeError("progress clock offline"),
            T1,
            RuntimeError("ended clock offline"),
            T1,
            T2,
        ]
        ids = ScriptedIds(
            "evt-1",
            "evt-1",
            "evt-2",
            "evt-2",
            "evt-3",
            "evt-3",
            "evt-4",
        )
        clock = ScriptedClock(*times)
        builder, _, _ = self.new_builder(ids=ids, clock=clock)

        with self.assertRaises(RuntimeError) as caught:
            builder.started("pack-1")
        self.assertIs(caught.exception, clock_error)
        self.assertEqual((ids.calls, clock.calls), (1, 1))
        # Not started yet, and the failed event_id was not recorded as used.
        started = builder.started("pack-1")
        self.assertEqual(started["event_id"], "evt-1")
        self.assertEqual(started["seq"], 1)
        self.assertEqual((ids.calls, clock.calls), (2, 2))

        # A clock failure in progress leaves seq, effective_ms, and id free.
        with self.assertRaises(RuntimeError):
            builder.progress("seg-1", 10, 500)
        self.assertEqual((ids.calls, clock.calls), (3, 3))
        progress = builder.progress("seg-1", 10, 0)
        self.assertEqual(progress["event_id"], "evt-2")
        self.assertEqual(progress["seq"], 2)
        self.assertEqual(progress["payload"]["effective_ms"], 0)
        self.assertEqual((ids.calls, clock.calls), (4, 4))

        # A clock failure in ended leaves the reading open and not terminal.
        with self.assertRaises(RuntimeError):
            builder.ended("seg-1", 0, 100)
        self.assertEqual((ids.calls, clock.calls), (5, 5))
        question = builder.question()
        self.assertEqual(question["event_id"], "evt-3")
        self.assertEqual(question["seq"], 3)
        ended = builder.ended("seg-1", 0, 0)
        self.assertEqual(ended["event_id"], "evt-4")
        self.assertEqual(ended["seq"], 4)
        self.assertEqual(ended["occurred_at"], T2_ISO)
        self.assertEqual((ids.calls, clock.calls), (7, 7))

        with self.assertRaises((ValueError, RuntimeError)):
            builder.question()
        self.assertEqual((ids.calls, clock.calls), (7, 7))

    def test_invalid_clock_results_are_rejected_without_advancing_state(self):
        bad_values = [
            datetime(2026, 1, 2, 3, 4, 5),  # naive
            datetime(2026, 1, 2, 3, 4, 5, tzinfo=_NoneOffsetTzinfo()),
            "2026-01-02T03:04:05Z",
            123,
            None,
            date(2026, 1, 2),
            [T0],
        ]
        for bad in bad_values:
            with self.subTest(clock_value=bad):
                ids = ScriptedIds("evt-1", "evt-1")
                clock = ScriptedClock(bad, T0)
                builder, _, _ = self.new_builder(ids=ids, clock=clock)

                with self.assertRaises((ValueError, TypeError)):
                    builder.started("pack-1")
                self.assertEqual((ids.calls, clock.calls), (1, 1))

                started = builder.started("pack-1")
                self.assertEqual(started["event_id"], "evt-1")
                self.assertEqual(started["seq"], 1)
                self.assertEqual(started["occurred_at"], T0_ISO)
                self.assertEqual((ids.calls, clock.calls), (2, 2))

    def test_invalid_clock_results_in_progress_and_ended_preserve_open_state(self):
        ids = CountingIds()
        clock = ScriptedClock(
            T0,
            datetime(2026, 1, 2, 3, 4, 5),  # naive: rejected progress
            "not a datetime",  # rejected ended
            T1,
            T1,
        )
        builder, _, _ = self.new_builder(ids=ids, clock=clock)

        started = builder.started("pack-1")
        self.assertEqual((started["event_id"], started["seq"]), ("evt-1", 1))

        with self.assertRaises((ValueError, TypeError)):
            builder.progress("seg-1", 0, 100)
        with self.assertRaises((ValueError, TypeError)):
            builder.ended("seg-1", 0, 100)
        self.assertEqual((ids.calls, clock.calls), (3, 3))

        # The failed progress did not commit effective_ms=100.
        progress = builder.progress("seg-1", 0, 0)
        self.assertEqual((progress["event_id"], progress["seq"]), ("evt-4", 2))
        self.assertEqual(progress["occurred_at"], T1_ISO)
        ended = builder.ended("seg-1", 0, 0)
        self.assertEqual((ended["event_id"], ended["seq"]), ("evt-5", 3))
        self.assertEqual((ids.calls, clock.calls), (5, 5))

    def test_factory_exception_does_not_advance_state(self):
        first_error = RuntimeError("id service unavailable")
        second_error = RuntimeError("id service still unavailable")
        ids = ScriptedIds(first_error, "evt-1", second_error, "evt-2", "evt-3")
        clock = FixedClock(T0)
        builder, _, _ = self.new_builder(ids=ids, clock=clock)

        with self.assertRaises(RuntimeError) as caught:
            builder.started("pack-1")
        self.assertIs(caught.exception, first_error)
        self.assertEqual(ids.calls, 1)
        self.assertEqual(clock.calls, 0)

        started = builder.started("pack-1")
        self.assertEqual((started["event_id"], started["seq"]), ("evt-1", 1))
        self.assertEqual(clock.calls, 1)

        with self.assertRaises(RuntimeError) as caught:
            builder.progress("seg-1", 0, 123)
        self.assertIs(caught.exception, second_error)
        self.assertEqual((ids.calls, clock.calls), (3, 1))

        # Neither the failed candidate's effective_ms nor its seq committed.
        progress = builder.progress("seg-1", 0, 0)
        self.assertEqual((progress["event_id"], progress["seq"]), ("evt-2", 2))
        ended = builder.ended("seg-1", 0, 0)
        self.assertEqual((ended["event_id"], ended["seq"]), ("evt-3", 3))
        self.assertEqual((ids.calls, clock.calls), (5, 3))

    def test_invalid_generated_ids_are_rejected_without_advancing_state(self):
        bad_ids = [
            None,
            42,
            True,
            "",
            "has space",
            "tab\tid",
            "caf\u00e9",
            "a" * (MAX_ID_LENGTH + 1),
            b"evt-bytes",
            ["evt"],
        ]
        for bad in bad_ids:
            with self.subTest(generated_id=bad):
                ids = ScriptedIds(bad, "evt-1")
                clock = FixedClock(T0)
                builder, _, _ = self.new_builder(ids=ids, clock=clock)

                with self.assertRaises((ValueError, TypeError)):
                    builder.started("pack-1")
                self.assertEqual((ids.calls, clock.calls), (1, 0))

                started = builder.started("pack-1")
                self.assertEqual((started["event_id"], started["seq"]), ("evt-1", 1))
                self.assertEqual((ids.calls, clock.calls), (2, 1))

    def test_invalid_generated_id_during_progress_preserves_state(self):
        ids = ScriptedIds("evt-1", None, "evt-2")
        clock = FixedClock(T0)
        builder, _, _ = self.new_builder(ids=ids, clock=clock)
        builder.started("pack-1")

        with self.assertRaises((ValueError, TypeError)):
            builder.progress("seg-1", 0, 50)
        self.assertEqual((ids.calls, clock.calls), (2, 1))

        progress = builder.progress("seg-1", 0, 0)
        self.assertEqual((progress["event_id"], progress["seq"]), ("evt-2", 2))
        self.assertEqual((ids.calls, clock.calls), (3, 2))


class TestGeneratedIdsAndSnapshots(ReadingEventTestCase):
    def test_duplicate_generated_ids_are_rejected_without_state_advance(self):
        ids = ScriptedIds(
            "evt-1",  # started
            "evt-1",  # duplicate of started -> rejected
            "evt-2",  # progress
            "evt-2",  # duplicate of progress -> rejected
            "evt-3",  # question
            "evt-3",  # duplicate of question -> rejected ended
            "evt-4",  # ended after retry
        )
        clock = FixedClock(T0)
        builder, _, _ = self.new_builder(ids=ids, clock=clock)

        started = builder.started("pack-1")
        self.assertEqual((started["event_id"], started["seq"]), ("evt-1", 1))
        self.assertEqual((ids.calls, clock.calls), (1, 1))

        with self.assertRaises((ValueError, RuntimeError)):
            builder.progress("seg-1", 0, 0)
        self.assertEqual((ids.calls, clock.calls), (2, 1))

        progress = builder.progress("seg-1", 0, 0)
        self.assertEqual((progress["event_id"], progress["seq"]), ("evt-2", 2))
        self.assertEqual((ids.calls, clock.calls), (3, 2))

        with self.assertRaises((ValueError, RuntimeError)):
            builder.question()
        self.assertEqual((ids.calls, clock.calls), (4, 2))

        question = builder.question()
        self.assertEqual((question["event_id"], question["seq"]), ("evt-3", 3))
        self.assertEqual((ids.calls, clock.calls), (5, 3))

        with self.assertRaises((ValueError, RuntimeError)):
            builder.ended("seg-1", 0, 0)
        self.assertEqual((ids.calls, clock.calls), (6, 3))

        # The rejected ended event did not make the reading terminal.
        ended = builder.ended("seg-1", 0, 0)
        self.assertEqual((ended["event_id"], ended["seq"]), ("evt-4", 4))
        self.assertEqual((ids.calls, clock.calls), (7, 4))
        self.assertEqual(
            [started["seq"], progress["seq"], question["seq"], ended["seq"]],
            [1, 2, 3, 4],
        )

    def test_generated_id_matching_profile_or_session_is_not_a_duplicate(self):
        ids = ScriptedIds("profile-1", "session-1")
        builder, _, _ = self.new_builder(
            ids=ids, profile_id="profile-1", session_id="session-1"
        )
        started = builder.started("pack-1")
        self.assertEqual(started["event_id"], "profile-1")
        question = builder.question()
        self.assertEqual(question["event_id"], "session-1")
        self.assertEqual([started["seq"], question["seq"]], [1, 2])

    def test_returned_envelopes_are_fresh_and_defensively_snapshotted(self):
        ids = CountingIds()
        clock = ScriptedClock(T0, T1, T2, T0, T1)
        builder, _, _ = self.new_builder(ids=ids, clock=clock)

        started = builder.started("pack-1", "assign-1")
        started["event_id"] = "evt-2"
        started["session_id"] = "tampered-session"
        started["profile_id"] = "tampered-profile"
        started["seq"] = 99
        started["kind"] = "ended"
        started["occurred_at"] = "not-a-timestamp"
        started["payload"]["pack_id"] = "tampered-pack"
        started["payload"]["assignment_id"] = "tampered-assignment"
        started["payload"]["raw_text"] = "should not leak"

        # The tampered evt-2 was not recorded internally, and none of the
        # tampered values affect the next event or builder properties.
        first_question = builder.question()
        self.assertEqual(
            first_question,
            {
                "event_id": "evt-2",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 2,
                "kind": "question",
                "occurred_at": T1_ISO,
                "payload": {},
            },
        )
        self.assertIsNot(first_question, started)
        self.assertIsNot(first_question["payload"], started["payload"])

        first_question["payload"]["text"] = "raw text must not persist"
        first_question["event_id"] = "evt-3"
        first_question["seq"] = 100
        first_question["session_id"] = "tampered-again"

        second_question = builder.question()
        self.assertEqual(
            (second_question["event_id"], second_question["seq"]),
            ("evt-3", 3),
        )
        self.assertEqual(second_question["payload"], {})
        self.assertEqual(second_question["session_id"], "session-1")
        self.assertIsNot(second_question, first_question)
        self.assertIsNot(second_question["payload"], first_question["payload"])

        progress = builder.progress("seg-1", 10, 20)
        progress_payload_ref = progress["payload"]
        progress["payload"]["segment_id"] = "tampered-segment"
        progress["payload"]["offset_ms"] = MAX_INT32
        progress["payload"]["effective_ms"] = MAX_INT32
        progress["payload"]["raw_text"] = "should not leak"
        self.assertEqual(
            builder.ended("seg-1", 5, 20)["payload"],
            {"segment_id": "seg-1", "offset_ms": 5, "effective_ms": 20},
        )

        # Each call creates new dictionaries; the builder keeps no shared
        # payload reference that callers could mutate.
        self.assertEqual(
            builder.profile_id, "profile-1", "profile id must stay immutable"
        )
        self.assertEqual(
            builder.session_id, "session-1", "session id must stay immutable"
        )
        self.assertEqual(progress_payload_ref["segment_id"], "tampered-segment")

        events = [started, first_question, second_question, progress]
        self.assertEqual(len({id(event) for event in events}), len(events))
        self.assertEqual(
            len({id(event["payload"]) for event in events}), len(events)
        )

    def test_repeated_question_calls_have_distinct_payload_objects(self):
        builder, _, _ = self.new_builder()
        builder.started("pack-1")
        q1 = builder.question()
        q2 = builder.question()
        self.assertIsNot(q1, q2)
        self.assertIsNot(q1["payload"], q2["payload"])
        self.assertEqual(q1["payload"], {})
        self.assertEqual(q2["payload"], {})
        q1["payload"]["text"] = "leak"
        self.assertEqual(q2["payload"], {})
        q3 = builder.question()
        self.assertEqual(q3["payload"], {})
        self.assertEqual([q1["seq"], q2["seq"], q3["seq"]], [2, 3, 4])


class TestLimits(ReadingEventTestCase):
    def test_sequence_increments_by_one_per_emitted_event(self):
        builder, _, _ = self.new_builder()
        events = [
            builder.started("pack-1"),
            builder.progress("seg-1", 0, 0),
            builder.question(),
            builder.question(),
            builder.progress("seg-2", 0, 1),
            builder.ended("seg-2", 0, 1),
        ]
        self.assertEqual([event["seq"] for event in events], [1, 2, 3, 4, 5, 6])
        self.assertEqual(
            [event["kind"] for event in events],
            ["started", "progress", "question", "question", "progress", "ended"],
        )

    def test_sequence_boundary_at_max_signed_int32(self):
        ids = CountingIds()
        clock = FixedClock(T0)
        builder, _, _ = self.new_builder(ids=ids, clock=clock)
        # White-box setup: jump to the final representable sequence number
        # rather than emitting 2**31 - 1 events.
        builder._next_seq = MAX_INT32

        last = builder.started("pack-1")
        self.assertEqual(last["seq"], MAX_INT32)
        self.assertEqual(last["event_id"], "evt-1")
        self.assertEqual((ids.calls, clock.calls), (1, 1))

        for call in (
            lambda: builder.progress("seg-1", 0, 0),
            lambda: builder.question(),
            lambda: builder.ended("seg-1", 0, 0),
        ):
            with self.assertRaises((ValueError, RuntimeError)):
                call()
        self.assertEqual((ids.calls, clock.calls), (1, 1))

    def test_sequence_above_max_signed_int32_is_unavailable(self):
        ids = CountingIds()
        clock = FixedClock(T0)
        builder, _, _ = self.new_builder(ids=ids, clock=clock)
        builder._next_seq = MAX_INT32 + 1
        with self.assertRaises((ValueError, RuntimeError)):
            builder.started("pack-1")
        self.assertEqual((ids.calls, clock.calls), (0, 0))


class TestErrorTypesAndIsolation(ReadingEventTestCase):
    def test_validation_errors_behave_as_value_and_type_errors(self):
        builder, _, _ = self.new_builder()
        with self.assertRaises(ReadingEventValidationError) as caught:
            builder.started("bad pack id")
        self.assertIsInstance(caught.exception, ValueError)
        self.assertIsInstance(caught.exception, TypeError)

    def test_state_errors_behave_as_value_and_runtime_errors(self):
        builder, _, _ = self.new_builder()
        with self.assertRaises(ReadingEventStateError) as caught:
            builder.question()
        self.assertIsInstance(caught.exception, ValueError)
        self.assertIsInstance(caught.exception, RuntimeError)

    def test_module_imports_only_standard_library_without_io_modules(self):
        tree = ast.parse(
            Path(reading_events.__file__).read_text(encoding="utf-8")
        )
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

        forbidden = {
            "socket",
            "ssl",
            "http",
            "urllib",
            "ftplib",
            "smtplib",
            "telnetlib",
            "xmlrpc",
            "asyncio",
            "serial",
            "usb",
            "ble",
            "bleak",
            "requests",
            "aiohttp",
            "websockets",
            "grpc",
        }
        for module in imported:
            self.assertIn(module, sys.stdlib_module_names)
            self.assertNotIn(module, forbidden)


if __name__ == "__main__":
    unittest.main()
