"""Pure typed reading aggregation over multiple reading sessions.

This module is a deterministic projection only.  It performs no database or
HTTP access and grants no authorization: the caller must authorize the scope
and fetch only sessions that belong to it.  Aggregation re-verifies every
session's explicit scope, so a mixed batch -- including cross-child,
cross-pack, or cross-source sessions -- is rejected instead of contaminating
totals.

Public API
----------

``ReadingScope``
    Immutable scope with ``child_id``, ``pack_id`` and exactly one source:
    free (no source ids), assignment (``assignment_id``), or family plan
    (both ``family_plan_id`` and positive ``family_plan_revision``).

``ReadingSession``
    Explicit ``session_id``, the exact ``ReadingScope`` the session belongs
    to, its replay rows, and optional ``started_at`` expected by replay.

``ReadingSessionAggregate``
    Valid-prefix facts for one distinct session.

``ReadingAggregation``
    Aggregated valid-prefix totals, merged coverage intervals,
    selected/fully covered segment ids and bounded coverage ratio.

``aggregate_reading(sessions, scope, *, selected_segment_ids=None,
segment_durations_ms=None)``
    Aggregate sessions for one scope.  Events are replayed with the existing
    ``app.reading.summary.replay_events`` and ``replay_coverage`` functions,
    so only each session's valid contiguous prefix counts and malformed events
    never raise.  Identical duplicate session ids are counted once; a
    conflicting duplicate raises ``DuplicateReadingSession``.  Effective
    listening time and question count are summed once per distinct session,
    including legitimate rereads recorded by the session summary.  Coverage
    intervals are unioned per segment across sessions, so repeated coverage
    never inflates completion.

Metadata is explicit: ``selected_segment_ids`` and ``segment_durations_ms``
are supplied together.  A selected segment is fully covered only when the
cross-session union covers its entire ``[0, duration_ms]`` interval.  The
ratio is ``fully_covered_selected_count / selected_count`` in ``[0.0, 1.0]``
and is ``0.0`` when no segments are selected.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ..reading.summary import replay_coverage, replay_events

_MAX_INT = 2_147_483_647
_SAFE_ID = re.compile(r"^[\x21-\x7e]{1,128}$")


class ReadingAggregationError(ValueError):
    """Base class for invalid reading aggregation input."""


class InvalidReadingScope(ReadingAggregationError):
    """Raised when a reading scope is malformed."""


class InvalidReadingSession(ReadingAggregationError):
    """Raised when a session record or events container is malformed."""


class ReadingScopeMismatch(ReadingAggregationError):
    """Raised when a session does not belong to the requested scope."""


class DuplicateReadingSession(ReadingAggregationError):
    """Raised when one session id appears with conflicting content."""


class InvalidReadingMetadata(ReadingAggregationError):
    """Raised when selected segment metadata is invalid or incomplete."""


def _is_safe_id(value: Any) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


@dataclass(frozen=True)
class ReadingScope:
    """Immutable child, pack and reading-source scope.

    Exactly one source is expressed: free when every source id is ``None``,
    assignment when ``assignment_id`` is set, or family plan when both
    ``family_plan_id`` and ``family_plan_revision`` are set.
    """

    child_id: str
    pack_id: str
    assignment_id: str | None = None
    family_plan_id: str | None = None
    family_plan_revision: int | None = None

    def __post_init__(self) -> None:
        if not _is_safe_id(self.child_id):
            raise InvalidReadingScope("child_id is invalid")
        if not _is_safe_id(self.pack_id):
            raise InvalidReadingScope("pack_id is invalid")

        has_assignment = self.assignment_id is not None
        has_plan = self.family_plan_id is not None
        has_revision = self.family_plan_revision is not None
        if has_plan != has_revision:
            raise InvalidReadingScope(
                "family plan scope requires both id and revision"
            )
        if has_assignment and has_plan:
            raise InvalidReadingScope(
                "scope must be free, assignment, or family plan"
            )
        if has_assignment and not _is_safe_id(self.assignment_id):
            raise InvalidReadingScope("assignment_id is invalid")
        if has_plan:
            if not _is_safe_id(self.family_plan_id):
                raise InvalidReadingScope("family_plan_id is invalid")
            revision = self.family_plan_revision
            if (
                type(revision) is not int
                or revision < 1
                or revision > _MAX_INT
            ):
                raise InvalidReadingScope("family_plan_revision is invalid")

    @property
    def source_kind(self) -> str:
        if self.assignment_id is not None:
            return "assignment"
        if self.family_plan_id is not None:
            return "family"
        return "free"

    @classmethod
    def free(cls, child_id: str, pack_id: str) -> "ReadingScope":
        return cls(child_id=child_id, pack_id=pack_id)

    @classmethod
    def assignment(
        cls, child_id: str, pack_id: str, assignment_id: str
    ) -> "ReadingScope":
        return cls(
            child_id=child_id,
            pack_id=pack_id,
            assignment_id=assignment_id,
        )

    @classmethod
    def family(
        cls,
        child_id: str,
        pack_id: str,
        family_plan_id: str,
        family_plan_revision: int,
    ) -> "ReadingScope":
        return cls(
            child_id=child_id,
            pack_id=pack_id,
            family_plan_id=family_plan_id,
            family_plan_revision=family_plan_revision,
        )


@dataclass(frozen=True)
class ReadingSession:
    """One reading session input bound to an explicit scope."""

    session_id: str
    scope: ReadingScope
    events: Iterable[Any]
    started_at: datetime | str | None = None


@dataclass(frozen=True)
class ReadingSessionAggregate:
    """Valid-prefix totals for one distinct reading session."""

    session_id: str
    effective_ms: int
    question_count: int
    last_contiguous_seq: int
    ended: bool
    invalid_seq: int | None


@dataclass(frozen=True)
class ReadingAggregation:
    """Deterministic projection over a scoped set of sessions."""

    scope: ReadingScope
    sessions: tuple[ReadingSessionAggregate, ...]
    effective_ms: int
    question_count: int
    selected_segment_ids: tuple[str, ...]
    fully_covered_segment_ids: tuple[str, ...]
    coverage_ratio: float
    _coverage: tuple[
        tuple[str, tuple[tuple[int, int], ...]], ...
    ] = ()

    @property
    def session_count(self) -> int:
        return len(self.sessions)

    @property
    def selected_count(self) -> int:
        return len(self.selected_segment_ids)

    @property
    def fully_covered_count(self) -> int:
        return len(self.fully_covered_segment_ids)

    @property
    def coverage(self) -> dict[str, list[tuple[int, int]]]:
        """Merged cross-session intervals per segment as independent lists."""
        return {
            segment_id: list(intervals)
            for segment_id, intervals in self._coverage
        }


def _row_parts(row: Any) -> tuple[Any, Any, Any, Any]:
    if isinstance(row, Mapping):
        return (
            row.get("seq"),
            row.get("kind"),
            row.get("occurred_at"),
            row.get("payload"),
        )
    if isinstance(row, (tuple, list)) and len(row) >= 4:
        return row[0], row[1], row[2], row[3]
    return None, None, None, None


def _row_sort_key(row: Any) -> tuple[int, int]:
    seq = _row_parts(row)[0]
    if type(seq) is int and seq >= 1:
        return (0, seq)
    return (1, 0)


def _timestamp_token(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            try:
                return "t:" + value.astimezone(timezone.utc).isoformat()
            except (OverflowError, ValueError):
                pass
        return "d:" + repr(value)
    if type(value) is str:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return "s:" + value
        if parsed.tzinfo is not None and parsed.utcoffset() is not None:
            try:
                return "t:" + parsed.astimezone(timezone.utc).isoformat()
            except (OverflowError, ValueError):
                return "s:" + value
        return "s:" + value
    return "o:" + repr(value)


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        items = [(_freeze(key), _freeze(item)) for key, item in value.items()]
        items.sort(key=repr)
        return ("mapping", tuple(items))
    if isinstance(value, (list, tuple)):
        return ("sequence", tuple(_freeze(item) for item in value))
    if value is None or type(value) in (str, int, float, bool):
        return value
    return ("object", repr(value))


def _event_token(row: Any) -> str:
    seq, kind, occurred_at, payload = _row_parts(row)
    return repr(
        _freeze(
            (
                seq if type(seq) is int else ("seq", repr(seq)),
                kind if type(kind) is str else ("kind", repr(kind)),
                _timestamp_token(occurred_at),
                payload,
            )
        )
    )


def _canonical_events(events: tuple[Any, ...]) -> tuple[str, ...]:
    return tuple(sorted(_event_token(row) for row in events))


def _started_payload(events: tuple[Any, ...]) -> dict[str, Any] | None:
    for row in sorted(events, key=_row_sort_key):
        seq, kind, _occurred_at, payload = _row_parts(row)
        if type(seq) is int and seq == 1:
            if kind == "started" and isinstance(payload, dict):
                return payload
            return None
    return None


def _check_started_scope(payload: dict[str, Any], scope: ReadingScope) -> None:
    if payload.get("pack_id") != scope.pack_id:
        raise ReadingScopeMismatch("started event pack does not match scope")
    assignment_id = payload.get("assignment_id")
    family_delivery_id = payload.get("family_delivery_id")
    if scope.assignment_id is not None:
        if (
            assignment_id != scope.assignment_id
            or family_delivery_id is not None
        ):
            raise ReadingScopeMismatch(
                "started event does not match assignment scope"
            )
    elif scope.family_plan_id is not None:
        if assignment_id is not None or family_delivery_id is None:
            raise ReadingScopeMismatch(
                "started event does not match family plan scope"
            )
    elif assignment_id is not None or family_delivery_id is not None:
        raise ReadingScopeMismatch("started event does not match free scope")


@dataclass(frozen=True)
class _PreparedSession:
    session_id: str
    signature: tuple[Any, ...]
    state: Any
    coverage: dict[str, list[tuple[int, int]]]


def _prepare_session(session: Any, scope: ReadingScope) -> _PreparedSession:
    if not isinstance(session, ReadingSession):
        raise InvalidReadingSession(
            "sessions must be ReadingSession records"
        )
    if not _is_safe_id(session.session_id):
        raise InvalidReadingSession("session_id is invalid")
    if not isinstance(session.scope, ReadingScope):
        raise InvalidReadingSession("session scope must be a ReadingScope")
    if session.scope != scope:
        raise ReadingScopeMismatch(
            "session scope does not match aggregation scope"
        )

    events_value = session.events
    if events_value is None or isinstance(
        events_value, (str, bytes, bytearray, Mapping)
    ):
        raise InvalidReadingSession("session events are invalid")
    try:
        events = tuple(events_value)
    except TypeError:
        raise InvalidReadingSession(
            "session events must be an iterable of rows"
        ) from None

    state = replay_events(events, started_at=session.started_at)
    coverage = replay_coverage(events, started_at=session.started_at)
    if state.last_contiguous_seq >= 1:
        started = _started_payload(events)
        if started is not None:
            _check_started_scope(started, scope)

    signature = (
        session.session_id,
        _timestamp_token(session.started_at),
        _canonical_events(events),
    )
    return _PreparedSession(
        session_id=session.session_id,
        signature=signature,
        state=state,
        coverage=coverage,
    )


def _resolve_metadata(
    selected_segment_ids: Any,
    segment_durations_ms: Any,
) -> tuple[tuple[str, ...], dict[str, int]]:
    if selected_segment_ids is None and segment_durations_ms is None:
        return (), {}
    if selected_segment_ids is None or segment_durations_ms is None:
        raise InvalidReadingMetadata(
            "selected_segment_ids and segment_durations_ms are required together"
        )
    if not isinstance(segment_durations_ms, Mapping) or not segment_durations_ms:
        raise InvalidReadingMetadata(
            "segment_durations_ms must be a non-empty mapping"
        )
    durations: dict[str, int] = {}
    for segment_id, duration_ms in segment_durations_ms.items():
        if not _is_safe_id(segment_id):
            raise InvalidReadingMetadata("segment duration id is invalid")
        if (
            type(duration_ms) is not int
            or duration_ms <= 0
            or duration_ms > _MAX_INT
        ):
            raise InvalidReadingMetadata(
                "segment duration must be a positive integer"
            )
        durations[segment_id] = duration_ms
    if not isinstance(selected_segment_ids, (list, tuple)):
        raise InvalidReadingMetadata(
            "selected_segment_ids must be a list or tuple of ids"
        )
    if not selected_segment_ids:
        raise InvalidReadingMetadata("selected_segment_ids must not be empty")
    selected: list[str] = []
    seen: set[str] = set()
    for segment_id in selected_segment_ids:
        if not _is_safe_id(segment_id):
            raise InvalidReadingMetadata("selected segment id is invalid")
        if segment_id in seen:
            raise InvalidReadingMetadata(
                "selected_segment_ids must not contain duplicates"
            )
        if segment_id not in durations:
            raise InvalidReadingMetadata(
                "selected segment id is not in segment_durations_ms"
            )
        seen.add(segment_id)
        selected.append(segment_id)
    return tuple(selected), durations


def _merge_intervals(
    intervals: Iterable[tuple[int, int]],
) -> tuple[tuple[int, int], ...]:
    merged: list[tuple[int, int]] = []
    for start_ms, end_ms in sorted(intervals):
        if merged and start_ms <= merged[-1][1]:
            if end_ms > merged[-1][1]:
                merged[-1] = (merged[-1][0], end_ms)
        else:
            merged.append((start_ms, end_ms))
    return tuple(merged)


def aggregate_reading(
    sessions: Iterable[ReadingSession],
    scope: ReadingScope,
    *,
    selected_segment_ids: Sequence[str] | None = None,
    segment_durations_ms: Mapping[str, int] | None = None,
) -> ReadingAggregation:
    """Aggregate reading sessions for one explicitly supplied scope.

    The caller must already have authorized the scope and selected matching
    database rows.  Sessions are re-checked against ``scope`` here; any
    mismatch raises ``ReadingScopeMismatch``.  Duplicate session ids with
    identical scope, start timestamp and events are counted once, while
    conflicting duplicates raise ``DuplicateReadingSession``.
    """
    if not isinstance(scope, ReadingScope):
        raise InvalidReadingScope("scope must be a ReadingScope")
    selected, durations = _resolve_metadata(
        selected_segment_ids, segment_durations_ms
    )

    if sessions is None or isinstance(
        sessions, (str, bytes, bytearray, Mapping, ReadingSession)
    ):
        raise InvalidReadingSession(
            "sessions must be an iterable of ReadingSession records"
        )
    try:
        session_items = list(sessions)
    except TypeError:
        raise InvalidReadingSession(
            "sessions must be an iterable of ReadingSession records"
        ) from None

    prepared: list[_PreparedSession] = []
    seen: dict[str, _PreparedSession] = {}
    for raw in session_items:
        item = _prepare_session(raw, scope)
        existing = seen.get(item.session_id)
        if existing is not None:
            if existing.signature != item.signature:
                raise DuplicateReadingSession(
                    "duplicate session_id has conflicting content"
                )
            continue
        seen[item.session_id] = item
        prepared.append(item)

    effective_ms = 0
    question_count = 0
    session_results: list[ReadingSessionAggregate] = []
    raw_coverage: dict[str, list[tuple[int, int]]] = {}
    for item in prepared:
        state = item.state
        effective_ms += state.effective_ms
        question_count += state.question_count
        session_results.append(
            ReadingSessionAggregate(
                session_id=item.session_id,
                effective_ms=state.effective_ms,
                question_count=state.question_count,
                last_contiguous_seq=state.last_contiguous_seq,
                ended=state.ended,
                invalid_seq=state.invalid_seq,
            )
        )
        for segment_id, intervals in item.coverage.items():
            raw_coverage.setdefault(segment_id, []).extend(intervals)

    merged: dict[str, tuple[tuple[int, int], ...]] = {
        segment_id: _merge_intervals(raw_coverage[segment_id])
        for segment_id in sorted(raw_coverage)
    }

    fully_covered: list[str] = []
    for segment_id in selected:
        duration_ms = durations[segment_id]
        covered_ms = 0
        for start_ms, end_ms in merged.get(segment_id, ()):
            clipped_start = max(0, start_ms)
            clipped_end = min(duration_ms, end_ms)
            if clipped_end > clipped_start:
                covered_ms += clipped_end - clipped_start
        if covered_ms == duration_ms:
            fully_covered.append(segment_id)

    if selected:
        ratio = len(fully_covered) / len(selected)
        ratio = min(1.0, max(0.0, ratio))
    else:
        ratio = 0.0

    return ReadingAggregation(
        scope=scope,
        sessions=tuple(session_results),
        effective_ms=effective_ms,
        question_count=question_count,
        selected_segment_ids=selected,
        fully_covered_segment_ids=tuple(fully_covered),
        coverage_ratio=ratio,
        _coverage=tuple(
            (segment_id, merged[segment_id]) for segment_id in sorted(merged)
        ),
    )


__all__ = [
    "DuplicateReadingSession",
    "InvalidReadingMetadata",
    "InvalidReadingScope",
    "InvalidReadingSession",
    "ReadingAggregation",
    "ReadingAggregationError",
    "ReadingScope",
    "ReadingScopeMismatch",
    "ReadingSession",
    "ReadingSessionAggregate",
    "aggregate_reading",
]
