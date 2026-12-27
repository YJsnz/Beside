"""R30-02 typed reading aggregation projection tests."""

from __future__ import annotations

import sys
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.reports.reading import (  # noqa: E402
    DuplicateReadingSession,
    InvalidReadingMetadata,
    InvalidReadingScope,
    InvalidReadingSession,
    ReadingAggregationError,
    ReadingScope,
    ReadingScopeMismatch,
    ReadingSession,
    ReadingSessionAggregate,
    aggregate_reading,
)

T0 = datetime(2026, 4, 1, 9, 0, 0, tzinfo=timezone.utc)


def started(seq=1, *, pack_id="pack-1", assignment_id=None,
            family_delivery_id=None, occurred_at=None, payload=None):
    if payload is None:
        payload = {"pack_id": pack_id}
        if assignment_id is not None:
            payload["assignment_id"] = assignment_id
        if family_delivery_id is not None:
            payload["family_delivery_id"] = family_delivery_id
    return (seq, "started", occurred_at or T0, payload)


def progress(seq, effective_ms, *, segment_id="seg-1", offset_ms=0,
             kind="progress", occurred_at=None):
    return (
        seq,
        kind,
        occurred_at or (T0 + timedelta(seconds=seq)),
        {
            "segment_id": segment_id,
            "offset_ms": offset_ms,
            "effective_ms": effective_ms,
        },
    )


def question(seq, *, occurred_at=None):
    return (seq, "question", occurred_at or (T0 + timedelta(seconds=seq)), {})


def coverage(seq, segment_id, start_ms, end_ms, *, occurred_at=None):
    return (
        seq,
        "coverage",
        occurred_at or (T0 + timedelta(seconds=seq)),
        {
            "segment_id": segment_id,
            "start_ms": start_ms,
            "end_ms": end_ms,
        },
    )


def free_scope(child_id="child-1", pack_id="pack-1"):
    return ReadingScope.free(child_id, pack_id)


def make_session(session_id, rows, scope=None, *, started_at=T0):
    return ReadingSession(
        session_id=session_id,
        scope=scope if scope is not None else free_scope(),
        events=rows,
        started_at=started_at,
    )


class ScopeTests(unittest.TestCase):
    def test_scope_forms_and_immutability(self):
        free = ReadingScope.free("child-1", "pack-1")
        self.assertEqual(free.child_id, "child-1")
        self.assertEqual(free.pack_id, "pack-1")
        self.assertEqual(free.source_kind, "free")
        self.assertIsNone(free.assignment_id)
        self.assertIsNone(free.family_plan_id)
        self.assertIsNone(free.family_plan_revision)

        assigned = ReadingScope.assignment("child-1", "pack-1", "assign-1")
        self.assertEqual(assigned.source_kind, "assignment")
        self.assertEqual(assigned.assignment_id, "assign-1")

        family = ReadingScope.family("child-1", "pack-1", "plan-1", 2)
        self.assertEqual(family.source_kind, "family")
        self.assertEqual(family.family_plan_id, "plan-1")
        self.assertEqual(family.family_plan_revision, 2)

        direct = ReadingScope("child-1", "pack-1", assignment_id="assign-1")
        self.assertEqual(direct, assigned)

        with self.assertRaises(FrozenInstanceError):
            free.child_id = "child-2"  # type: ignore[misc]

    def test_scope_rejects_invalid_or_ambiguous_sources(self):
        bad_scopes = [
            {"child_id": "", "pack_id": "pack-1"},
            {"child_id": "child-1", "pack_id": ""},
            {"child_id": "bad id", "pack_id": "pack-1"},
            {
                "child_id": "child-1",
                "pack_id": "pack-1",
                "assignment_id": "a",
                "family_plan_id": "p",
                "family_plan_revision": 1,
            },
            {
                "child_id": "child-1",
                "pack_id": "pack-1",
                "family_plan_id": "p",
            },
            {
                "child_id": "child-1",
                "pack_id": "pack-1",
                "family_plan_revision": 1,
            },
            {
                "child_id": "child-1",
                "pack_id": "pack-1",
                "assignment_id": "bad id",
            },
            {
                "child_id": "child-1",
                "pack_id": "pack-1",
                "family_plan_id": "bad id",
                "family_plan_revision": 1,
            },
            {
                "child_id": "child-1",
                "pack_id": "pack-1",
                "family_plan_id": "p",
                "family_plan_revision": 0,
            },
            {
                "child_id": "child-1",
                "pack_id": "pack-1",
                "family_plan_id": "p",
                "family_plan_revision": True,
            },
            {
                "child_id": "child-1",
                "pack_id": "pack-1",
                "family_plan_id": "p",
                "family_plan_revision": 2_147_483_648,
            },
        ]
        for kwargs in bad_scopes:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(InvalidReadingScope):
                    ReadingScope(**kwargs)


class BasicAggregationTests(unittest.TestCase):
    def test_empty_input_is_zero_projection(self):
        scope = free_scope()
        result = aggregate_reading([], scope)
        self.assertEqual(result.scope, scope)
        self.assertEqual(result.sessions, ())
        self.assertEqual(result.session_count, 0)
        self.assertEqual(result.effective_ms, 0)
        self.assertEqual(result.question_count, 0)
        self.assertEqual(result.coverage, {})
        self.assertEqual(result.selected_segment_ids, ())
        self.assertEqual(result.fully_covered_segment_ids, ())
        self.assertEqual(result.selected_count, 0)
        self.assertEqual(result.fully_covered_count, 0)
        self.assertEqual(result.coverage_ratio, 0.0)

        with_metadata = aggregate_reading(
            [],
            scope,
            selected_segment_ids=["seg-1"],
            segment_durations_ms={"seg-1": 1000},
        )
        self.assertEqual(with_metadata.selected_segment_ids, ("seg-1",))
        self.assertEqual(with_metadata.selected_count, 1)
        self.assertEqual(with_metadata.fully_covered_count, 0)
        self.assertEqual(with_metadata.coverage_ratio, 0.0)
        self.assertEqual(with_metadata.coverage, {})

    def test_sums_valid_prefix_totals_and_keeps_per_session_results(self):
        scope = free_scope()
        session_a = make_session(
            "sess-a",
            [
                started(),
                progress(2, 500),
                # Legitimate reread: offset moves backwards while cumulative
                # effective time increases.
                progress(3, 900, offset_ms=0),
                question(4),
            ],
        )
        session_b = make_session(
            "sess-b",
            [
                started(),
                progress(2, 400),
                progress(3, 600),
                question(4),
                question(5),
            ],
        )
        result = aggregate_reading([session_a, session_b], scope)
        self.assertEqual(result.session_count, 2)
        self.assertEqual(result.effective_ms, 1500)
        self.assertEqual(result.question_count, 3)
        self.assertEqual(
            result.sessions,
            (
                ReadingSessionAggregate(
                    session_id="sess-a",
                    effective_ms=900,
                    question_count=1,
                    last_contiguous_seq=4,
                    ended=False,
                    invalid_seq=None,
                ),
                ReadingSessionAggregate(
                    session_id="sess-b",
                    effective_ms=600,
                    question_count=2,
                    last_contiguous_seq=5,
                    ended=False,
                    invalid_seq=None,
                ),
            ),
        )

    def test_rows_are_replayed_in_sequence_order(self):
        session = make_session(
            "sess-1",
            [
                question(4),
                progress(2, 300),
                started(),
                coverage(3, "seg-1", 0, 100),
            ],
        )
        result = aggregate_reading([session], free_scope())
        self.assertEqual(result.effective_ms, 300)
        self.assertEqual(result.question_count, 1)
        self.assertEqual(result.coverage, {"seg-1": [(0, 100)]})
        self.assertEqual(result.sessions[0].last_contiguous_seq, 4)
        self.assertIsNone(result.sessions[0].invalid_seq)


class DuplicateSessionTests(unittest.TestCase):
    def test_identical_duplicate_session_is_deduplicated(self):
        rows = [started(), progress(2, 700), question(3), progress(4, 900)]
        first = make_session("sess-1", rows)
        # Reordered rows carry the same session events and are identical.
        second = make_session("sess-1", list(reversed(rows)))
        result = aggregate_reading(
            [first, second, first], free_scope()
        )
        self.assertEqual(result.session_count, 1)
        self.assertEqual(len(result.sessions), 1)
        self.assertEqual(result.sessions[0].session_id, "sess-1")
        self.assertEqual(result.effective_ms, 900)
        self.assertEqual(result.question_count, 1)

        reverse = aggregate_reading([second, first], free_scope())
        self.assertEqual(reverse.effective_ms, 900)
        self.assertEqual(reverse.question_count, 1)

    def test_conflicting_duplicate_session_id_is_rejected(self):
        scope = free_scope()
        first = make_session(
            "sess-1", [started(), progress(2, 500)]
        )
        conflicting_events = make_session(
            "sess-1", [started(), progress(2, 800)]
        )
        with self.assertRaises(DuplicateReadingSession) as caught:
            aggregate_reading([first, conflicting_events], scope)
        self.assertIsInstance(caught.exception, ReadingAggregationError)
        self.assertIsInstance(caught.exception, ValueError)

        conflicting_start = make_session(
            "sess-1",
            [started(), progress(2, 500)],
            scope=scope,
            started_at=T0 + timedelta(seconds=1),
        )
        with self.assertRaises(DuplicateReadingSession):
            aggregate_reading([first, conflicting_start], scope)


class ScopeIsolationTests(unittest.TestCase):
    def test_cross_child_sessions_are_rejected_for_all_sources(self):
        cases = [
            (
                ReadingScope.free("child-1", "pack-1"),
                ReadingScope.free("child-2", "pack-1"),
                [started(), progress(2, 500)],
            ),
            (
                ReadingScope.assignment("child-1", "pack-1", "assign-1"),
                ReadingScope.assignment("child-2", "pack-1", "assign-1"),
                [started(assignment_id="assign-1"), progress(2, 500)],
            ),
            (
                ReadingScope.family("child-1", "pack-1", "plan-1", 2),
                ReadingScope.family("child-2", "pack-1", "plan-1", 2),
                [
                    started(family_delivery_id="delivery-1"),
                    progress(2, 500),
                ],
            ),
        ]
        for scope, other_scope, rows in cases:
            with self.subTest(source=scope.source_kind):
                good = make_session("sess-good", rows, scope=scope)
                other_child = make_session(
                    "sess-other-child", rows, scope=other_scope
                )
                self.assertEqual(
                    aggregate_reading([good], scope).effective_ms, 500
                )
                with self.assertRaises(ReadingScopeMismatch):
                    aggregate_reading([other_child], scope)
                # A mixed batch is rejected as a whole, so rows from another
                # child can never be included or partially counted.
                with self.assertRaises(ReadingScopeMismatch):
                    aggregate_reading([good, other_child], scope)

    def test_cross_pack_and_cross_source_scopes_are_rejected(self):
        free = ReadingScope.free("child-1", "pack-1")
        other_pack = ReadingScope.free("child-1", "pack-2")
        assigned = ReadingScope.assignment("child-1", "pack-1", "assign-1")
        other_assignment = ReadingScope.assignment(
            "child-1", "pack-1", "assign-2"
        )
        family = ReadingScope.family("child-1", "pack-1", "plan-1", 2)
        other_plan = ReadingScope.family("child-1", "pack-1", "plan-2", 2)
        other_revision = ReadingScope.family(
            "child-1", "pack-1", "plan-1", 3
        )

        free_rows = [started(), progress(2, 100)]
        assignment_rows = [
            started(assignment_id="assign-1"),
            progress(2, 100),
        ]
        family_rows = [
            started(family_delivery_id="delivery-1"),
            progress(2, 100),
        ]

        cases = [
            (free, make_session("s-pack", free_rows, other_pack)),
            (free, make_session("s-assign", assignment_rows, assigned)),
            (free, make_session("s-family", family_rows, family)),
            (assigned, make_session("s-free", free_rows, free)),
            (
                assigned,
                make_session(
                    "s-other-assign", assignment_rows, other_assignment
                ),
            ),
            (assigned, make_session("s-family2", family_rows, family)),
            (family, make_session("s-free2", free_rows, free)),
            (family, make_session("s-assign2", assignment_rows, assigned)),
            (family, make_session("s-plan", family_rows, other_plan)),
            (
                family,
                make_session("s-rev", family_rows, other_revision),
            ),
        ]
        for scope, session in cases:
            with self.subTest(
                scope=scope, session_id=session.session_id
            ):
                with self.assertRaises(ReadingScopeMismatch):
                    aggregate_reading([session], scope)

    def test_started_event_must_match_session_scope(self):
        free = free_scope()
        assigned = ReadingScope.assignment("child-1", "pack-1", "assign-1")
        family = ReadingScope.family("child-1", "pack-1", "plan-1", 2)

        cases = [
            (
                free,
                [started(assignment_id="assign-1"), progress(2, 100)],
            ),
            (
                free,
                [
                    started(family_delivery_id="delivery-1"),
                    progress(2, 100),
                ],
            ),
            (free, [started(pack_id="pack-2"), progress(2, 100)]),
            (
                assigned,
                [started(assignment_id="assign-2"), progress(2, 100)],
            ),
            (assigned, [started(), progress(2, 100)]),
            (
                assigned,
                [
                    started(
                        pack_id="pack-2",
                        assignment_id="assign-1",
                    ),
                    progress(2, 100),
                ],
            ),
            (
                assigned,
                [
                    started(family_delivery_id="delivery-1"),
                    progress(2, 100),
                ],
            ),
            (family, [started(), progress(2, 100)]),
            (
                family,
                [started(assignment_id="assign-1"), progress(2, 100)],
            ),
            (
                family,
                [started(pack_id="pack-2"), progress(2, 100)],
            ),
        ]
        for scope, rows in cases:
            with self.subTest(scope=scope, rows=rows):
                session = make_session("sess-1", rows, scope=scope)
                with self.assertRaises(ReadingScopeMismatch):
                    aggregate_reading([session], scope)

    def test_session_id_reuse_across_children_is_scope_mismatch(self):
        scope = free_scope("child-1")
        good = make_session("same-id", [started(), progress(2, 100)])
        other_child = make_session(
            "same-id",
            [started(), progress(2, 100)],
            scope=free_scope("child-2"),
        )
        with self.assertRaises(ReadingScopeMismatch):
            aggregate_reading([good, other_child], scope)


class ValidPrefixTests(unittest.TestCase):
    def test_gap_stops_valid_prefix(self):
        rows = [
            started(),
            progress(2, 400),
            # seq 3 is missing
            coverage(4, "seg-1", 0, 100),
            question(5),
        ]
        result = aggregate_reading(
            [make_session("sess-gap", rows)], free_scope()
        )
        self.assertEqual(result.effective_ms, 400)
        self.assertEqual(result.question_count, 0)
        self.assertEqual(result.coverage, {})
        self.assertEqual(result.sessions[0].last_contiguous_seq, 2)
        self.assertIsNone(result.sessions[0].invalid_seq)

    def test_malformed_and_semantic_errors_stop_prefix(self):
        malformed_rows = [
            started(),
            coverage(2, "seg-1", 0, 100),
            (3, "question", T0 + timedelta(seconds=3), {"extra": 1}),
            coverage(4, "seg-1", 100, 200),
            progress(5, 900),
        ]
        malformed = aggregate_reading(
            [make_session("sess-bad", malformed_rows)], free_scope()
        )
        self.assertEqual(malformed.effective_ms, 0)
        self.assertEqual(malformed.question_count, 0)
        self.assertEqual(malformed.coverage, {"seg-1": [(0, 100)]})
        self.assertEqual(malformed.sessions[0].last_contiguous_seq, 2)
        self.assertEqual(malformed.sessions[0].invalid_seq, 3)

        semantic_rows = [
            started(),
            progress(2, 500),
            coverage(3, "seg-1", 0, 100),
            progress(4, 400),  # cumulative effective_ms moved backwards
            question(5),
            coverage(6, "seg-1", 100, 200),
        ]
        semantic = aggregate_reading(
            [make_session("sess-semantic", semantic_rows)], free_scope()
        )
        self.assertEqual(semantic.effective_ms, 500)
        self.assertEqual(semantic.question_count, 0)
        self.assertEqual(semantic.coverage, {"seg-1": [(0, 100)]})
        self.assertEqual(semantic.sessions[0].last_contiguous_seq, 3)
        self.assertEqual(semantic.sessions[0].invalid_seq, 4)

    def test_invalid_start_and_started_at_count_zero(self):
        bad_start = aggregate_reading(
            [
                make_session(
                    "sess-bad-start",
                    [(1, "started", T0, {"pack_id": "pack-1", "extra": 1})],
                )
            ],
            free_scope(),
        )
        self.assertEqual(bad_start.effective_ms, 0)
        self.assertEqual(bad_start.question_count, 0)
        self.assertEqual(bad_start.sessions[0].invalid_seq, 1)
        self.assertEqual(bad_start.sessions[0].last_contiguous_seq, 0)

        bad_started_at = aggregate_reading(
            [
                make_session(
                    "sess-bad-time",
                    [started(), progress(2, 500)],
                    started_at="not-a-timestamp",
                )
            ],
            free_scope(),
        )
        self.assertEqual(bad_started_at.effective_ms, 0)
        self.assertEqual(bad_started_at.question_count, 0)
        self.assertEqual(bad_started_at.sessions[0].invalid_seq, 1)


class CoverageAggregationTests(unittest.TestCase):
    def test_cross_session_union_and_repeats_do_not_inflate(self):
        session_a = make_session(
            "sess-a",
            [
                started(),
                coverage(2, "seg-1", 0, 400),
                coverage(3, "seg-1", 0, 400),
                coverage(4, "seg-2", 0, 200),
                progress(5, 500, offset_ms=400),
            ],
        )
        session_b = make_session(
            "sess-b",
            [
                started(),
                coverage(2, "seg-1", 400, 1000),
                coverage(3, "seg-2", 0, 200),
                coverage(4, "seg-1", 200, 600),
                progress(5, 300, offset_ms=1000),
            ],
        )
        result = aggregate_reading(
            [session_a, session_b],
            free_scope(),
            selected_segment_ids=["seg-1", "seg-2"],
            segment_durations_ms={"seg-1": 1000, "seg-2": 1000},
        )
        self.assertEqual(result.coverage["seg-1"], [(0, 1000)])
        self.assertEqual(result.coverage["seg-2"], [(0, 200)])
        self.assertEqual(result.selected_segment_ids, ("seg-1", "seg-2"))
        self.assertEqual(result.selected_count, 2)
        self.assertEqual(result.fully_covered_segment_ids, ("seg-1",))
        self.assertEqual(result.fully_covered_count, 1)
        self.assertEqual(result.coverage_ratio, 0.5)
        self.assertGreaterEqual(result.coverage_ratio, 0.0)
        self.assertLessEqual(result.coverage_ratio, 1.0)
        self.assertEqual(result.effective_ms, 800)

    def test_gap_and_partial_segments_are_not_fully_covered(self):
        rows = [
            started(),
            coverage(2, "seg-1", 0, 400),
            coverage(3, "seg-1", 600, 1000),
            coverage(4, "seg-2", 0, 1000),
            coverage(5, "seg-3", 0, 100),
        ]
        result = aggregate_reading(
            [make_session("sess-1", rows)],
            free_scope(),
            selected_segment_ids=["seg-1", "seg-2", "seg-3"],
            segment_durations_ms={
                "seg-1": 1000,
                "seg-2": 1000,
                "seg-3": 500,
            },
        )
        self.assertEqual(result.coverage["seg-1"], [(0, 400), (600, 1000)])
        self.assertEqual(result.fully_covered_segment_ids, ("seg-2",))
        self.assertEqual(result.fully_covered_count, 1)
        self.assertEqual(result.selected_count, 3)
        self.assertAlmostEqual(result.coverage_ratio, 1 / 3)

    def test_coverage_past_duration_is_clipped_for_full_coverage(self):
        rows = [started(), coverage(2, "seg-1", 0, 1500)]
        result = aggregate_reading(
            [make_session("sess-1", rows)],
            free_scope(),
            selected_segment_ids=["seg-1"],
            segment_durations_ms={"seg-1": 1000},
        )
        self.assertEqual(result.coverage["seg-1"], [(0, 1500)])
        self.assertEqual(result.fully_covered_segment_ids, ("seg-1",))
        self.assertEqual(result.coverage_ratio, 1.0)

    def test_selected_subset_controls_ratio_and_count(self):
        rows = [
            started(),
            coverage(2, "seg-1", 0, 1000),
            coverage(3, "seg-2", 0, 400),
        ]
        durations = {"seg-1": 1000, "seg-2": 1000}

        first = aggregate_reading(
            [make_session("sess-1", rows)],
            free_scope(),
            selected_segment_ids=["seg-1"],
            segment_durations_ms=durations,
        )
        self.assertEqual(first.selected_segment_ids, ("seg-1",))
        self.assertEqual(first.fully_covered_segment_ids, ("seg-1",))
        self.assertEqual(first.selected_count, 1)
        self.assertEqual(first.fully_covered_count, 1)
        self.assertEqual(first.coverage_ratio, 1.0)

        second = aggregate_reading(
            [make_session("sess-1", rows)],
            free_scope(),
            selected_segment_ids=["seg-2"],
            segment_durations_ms=durations,
        )
        self.assertEqual(second.selected_segment_ids, ("seg-2",))
        self.assertEqual(second.fully_covered_segment_ids, ())
        self.assertEqual(second.coverage_ratio, 0.0)

    def test_without_metadata_coverage_is_union_with_zero_selection(self):
        rows = [started(), coverage(2, "seg-1", 100, 300)]
        result = aggregate_reading(
            [make_session("sess-1", rows)], free_scope()
        )
        self.assertEqual(result.coverage, {"seg-1": [(100, 300)]})
        self.assertEqual(result.selected_segment_ids, ())
        self.assertEqual(result.fully_covered_segment_ids, ())
        self.assertEqual(result.selected_count, 0)
        self.assertEqual(result.fully_covered_count, 0)
        self.assertEqual(result.coverage_ratio, 0.0)


class MetadataValidationTests(unittest.TestCase):
    def test_incomplete_or_invalid_metadata_is_rejected(self):
        scope = free_scope()
        session = make_session(
            "sess-1",
            [started(), coverage(2, "seg-1", 0, 100)],
        )
        bad_calls = [
            dict(selected_segment_ids=["seg-1"]),
            dict(segment_durations_ms={"seg-1": 100}),
            dict(
                selected_segment_ids=[],
                segment_durations_ms={"seg-1": 100},
            ),
            dict(
                selected_segment_ids="seg-1",
                segment_durations_ms={"seg-1": 100},
            ),
            dict(
                selected_segment_ids={"seg-1"},
                segment_durations_ms={"seg-1": 100},
            ),
            dict(
                selected_segment_ids=["seg-1", "seg-1"],
                segment_durations_ms={"seg-1": 100},
            ),
            dict(
                selected_segment_ids=["missing"],
                segment_durations_ms={"seg-1": 100},
            ),
            dict(
                selected_segment_ids=[1],
                segment_durations_ms={"seg-1": 100},
            ),
            dict(
                selected_segment_ids=["bad id"],
                segment_durations_ms={"seg-1": 100},
            ),
            dict(
                selected_segment_ids=["seg-1"],
                segment_durations_ms={"seg-1": 0},
            ),
            dict(
                selected_segment_ids=["seg-1"],
                segment_durations_ms={"seg-1": True},
            ),
            dict(
                selected_segment_ids=["seg-1"],
                segment_durations_ms={"seg-1": "100"},
            ),
            dict(
                selected_segment_ids=["seg-1"],
                segment_durations_ms={"seg-1": 2_147_483_648},
            ),
            dict(
                selected_segment_ids=["seg-1"],
                segment_durations_ms={},
            ),
            dict(
                selected_segment_ids=["seg-1"],
                segment_durations_ms={"bad id": 100},
            ),
            dict(
                selected_segment_ids=["seg-1"],
                segment_durations_ms="not-a-map",
            ),
        ]
        for kwargs in bad_calls:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(InvalidReadingMetadata):
                    aggregate_reading([session], scope, **kwargs)

    def test_manifest_parameter_is_not_supported(self):
        session = make_session(
            "sess-1",
            [started(), coverage(2, "seg-1", 0, 100)],
        )
        with self.assertRaises(TypeError):
            aggregate_reading(
                [session],
                free_scope(),
                manifest={"segments": []},
            )


class InputValidationTests(unittest.TestCase):
    def test_scope_must_be_typed_reading_scope(self):
        with self.assertRaises(InvalidReadingScope):
            aggregate_reading([], {"child_id": "child-1", "pack_id": "pack-1"})
        with self.assertRaises(InvalidReadingScope):
            aggregate_reading([], "pack-1")

    def test_sessions_must_be_typed_records(self):
        scope = free_scope()
        for sessions in (
            "not-sessions",
            None,
            {"session_id": "sess-1", "pack_id": "pack-1", "events": []},
            [{"session_id": "sess-1", "pack_id": "pack-1", "events": []}],
        ):
            with self.subTest(sessions=sessions):
                with self.assertRaises(InvalidReadingSession):
                    aggregate_reading(sessions, scope)

    def test_session_id_and_events_are_validated(self):
        scope = free_scope()
        with self.assertRaises(InvalidReadingSession):
            aggregate_reading(
                [ReadingSession("", scope, [started()])], scope
            )
        with self.assertRaises(InvalidReadingSession):
            aggregate_reading(
                [ReadingSession("sess-1", {"pack_id": "pack-1"}, [])],  # type: ignore[arg-type]
                scope,
            )
        for events in ("bad-events", b"bad-events", {"seq": 1}, None):
            with self.subTest(events=events):
                session = ReadingSession("sess-1", scope, events)  # type: ignore[arg-type]
                with self.assertRaises(InvalidReadingSession):
                    aggregate_reading([session], scope)


if __name__ == "__main__":
    unittest.main()
