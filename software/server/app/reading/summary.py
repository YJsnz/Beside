"""SYNC-03 deterministic reading-session summary replay.

The summary is a pure projection of the stored events for one session.  Events
are replayed strictly in sequence order starting at seq 1 and only through the
first missing sequence.  A malformed event or a semantic violation marks
``invalid_seq`` and stops replay without applying that event or anything after
it.  All earlier valid state is retained.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

MAX_MS = 2_147_483_647
MAX_TIMESTAMP_LENGTH = 64

_KINDS = frozenset(("started", "progress", "ended", "question", "coverage"))
_STARTED_KEYS = frozenset(
    ("pack_id", "assignment_id", "family_delivery_id")
)
_PROGRESS_KEYS = frozenset(("segment_id", "offset_ms", "effective_ms"))
_COVERAGE_KEYS = frozenset(("segment_id", "start_ms", "end_ms"))
_SAFE_ID = re.compile(r"^[\x21-\x7e]{1,128}$")


@dataclass(frozen=True)
class SummaryState:
    """Valid contiguous prefix state for one reading session."""

    last_contiguous_seq: int = 0
    effective_ms: int = 0
    question_count: int = 0
    latest_segment_id: str | None = None
    latest_offset_ms: int | None = None
    ended: bool = False
    invalid_seq: int | None = None
    ended_at: datetime | None = None


SessionSummary = SummaryState


def _is_safe_id(value: Any) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


def _parse_timestamp(value: Any) -> datetime | None:
    """Return a timezone-aware UTC datetime, or None for malformed input."""
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return None
        try:
            return value.astimezone(timezone.utc)
        except (OverflowError, ValueError):
            return None
    if type(value) is not str:
        return None
    if not value or len(value) > MAX_TIMESTAMP_LENGTH:
        return None
    if value != value.strip():
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _validate_stored_event(seq: int, kind: Any, occurred_at: Any, payload: Any):
    """Validate a stored event row, returning normalized parts or None."""
    if type(seq) is not int or seq < 1:
        return None
    if type(kind) is not str or kind not in _KINDS:
        return None
    timestamp = _parse_timestamp(occurred_at)
    if timestamp is None:
        return None
    if not isinstance(payload, dict):
        return None

    if kind == "started":
        if seq != 1:
            return None
        keys = set(payload.keys())
        if not keys <= _STARTED_KEYS or "pack_id" not in keys:
            return None
        pack_id = payload["pack_id"]
        if not _is_safe_id(pack_id):
            return None
        has_assignment = "assignment_id" in payload
        has_family_delivery = "family_delivery_id" in payload
        if has_assignment and has_family_delivery:
            return None
        normalized = {"pack_id": pack_id}
        if has_assignment:
            assignment_id = payload["assignment_id"]
            if not _is_safe_id(assignment_id):
                return None
            normalized["assignment_id"] = assignment_id
        elif has_family_delivery:
            family_delivery_id = payload["family_delivery_id"]
            if not _is_safe_id(family_delivery_id):
                return None
            normalized["family_delivery_id"] = family_delivery_id
        return kind, timestamp, normalized

    if kind == "coverage":
        if seq <= 1:
            return None
        if set(payload.keys()) != _COVERAGE_KEYS:
            return None
        segment_id = payload["segment_id"]
        if not _is_safe_id(segment_id):
            return None
        start_ms = payload["start_ms"]
        end_ms = payload["end_ms"]
        if type(start_ms) is not int or type(end_ms) is not int:
            return None
        if start_ms < 0 or start_ms >= end_ms or end_ms > MAX_MS:
            return None
        return (
            kind,
            timestamp,
            {
                "segment_id": segment_id,
                "start_ms": start_ms,
                "end_ms": end_ms,
            },
        )

    if kind in ("progress", "ended"):
        if seq <= 1:
            return None
        if set(payload.keys()) != _PROGRESS_KEYS:
            return None
        segment_id = payload["segment_id"]
        if not _is_safe_id(segment_id):
            return None
        offset_ms = payload["offset_ms"]
        effective_ms = payload["effective_ms"]
        if type(offset_ms) is not int or type(effective_ms) is not int:
            return None
        if offset_ms < 0 or effective_ms < 0:
            return None
        if offset_ms > MAX_MS or effective_ms > MAX_MS:
            return None
        return (
            kind,
            timestamp,
            {
                "segment_id": segment_id,
                "offset_ms": offset_ms,
                "effective_ms": effective_ms,
            },
        )

    # question
    if seq <= 1:
        return None
    if payload != {}:
        return None
    return kind, timestamp, {}


def _row_parts(row: Any):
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


def _sort_key(row: Any):
    seq = _row_parts(row)[0]
    if type(seq) is int and seq >= 1:
        return (0, seq)
    return (1, 0)


def _replay_prefix(
    rows: Iterable[Any],
    *,
    started_at: datetime | str | None = None,
):
    """Replay the valid contiguous prefix and collect coverage intervals."""
    expected_started = (
        _parse_timestamp(started_at) if started_at is not None else None
    )
    if started_at is not None and expected_started is None:
        # A bad expected start means no event can safely be applied.
        return SummaryState(invalid_seq=1), {}

    ordered = sorted(rows, key=_sort_key)
    state = SummaryState()
    coverage: dict[str, list[tuple[int, int]]] = {}
    expected = 1
    session_started_at = expected_started

    for row in ordered:
        seq, kind, occurred_at, payload = _row_parts(row)
        if type(seq) is not int or seq < 1:
            # Cannot assign a meaningful sequence; stop safely.
            invalid_seq = state.invalid_seq if state.invalid_seq else expected
            state = _replace(state, invalid_seq=invalid_seq)
            break
        if seq < expected:
            continue
        if seq > expected:
            # First missing sequence: keep the valid prefix untouched.
            break

        validated = _validate_stored_event(seq, kind, occurred_at, payload)
        if validated is None:
            state = _replace(state, invalid_seq=seq)
            break
        normalized_kind, timestamp, normalized_payload = validated

        if normalized_kind == "started":
            if seq != 1:
                state = _replace(state, invalid_seq=seq)
                break
            if (
                expected_started is not None
                and timestamp != expected_started
            ):
                state = _replace(state, invalid_seq=seq)
                break
            session_started_at = timestamp
            coverage = {}
            state = SummaryState(
                last_contiguous_seq=seq,
                effective_ms=0,
                question_count=0,
                latest_segment_id=None,
                latest_offset_ms=None,
                ended=False,
                invalid_seq=None,
                ended_at=None,
            )
        elif normalized_kind == "question":
            if state.ended:
                state = _replace(state, invalid_seq=seq)
                break
            state = SummaryState(
                last_contiguous_seq=seq,
                effective_ms=state.effective_ms,
                question_count=state.question_count + 1,
                latest_segment_id=state.latest_segment_id,
                latest_offset_ms=state.latest_offset_ms,
                ended=False,
                invalid_seq=None,
                ended_at=None,
            )
        elif normalized_kind == "coverage":
            if state.ended:
                state = _replace(state, invalid_seq=seq)
                break
            # Coverage advances the sequence but never changes effective
            # listening time or the latest position.
            coverage.setdefault(
                normalized_payload["segment_id"], []
            ).append(
                (
                    normalized_payload["start_ms"],
                    normalized_payload["end_ms"],
                )
            )
            state = SummaryState(
                last_contiguous_seq=seq,
                effective_ms=state.effective_ms,
                question_count=state.question_count,
                latest_segment_id=state.latest_segment_id,
                latest_offset_ms=state.latest_offset_ms,
                ended=False,
                invalid_seq=None,
                ended_at=None,
            )
        else:  # progress or ended
            if state.ended:
                state = _replace(state, invalid_seq=seq)
                break
            effective_ms = normalized_payload["effective_ms"]
            if effective_ms < state.effective_ms:
                state = _replace(state, invalid_seq=seq)
                break
            if normalized_kind == "ended":
                if (
                    session_started_at is None
                    or timestamp < session_started_at
                ):
                    state = _replace(state, invalid_seq=seq)
                    break
                state = SummaryState(
                    last_contiguous_seq=seq,
                    effective_ms=effective_ms,
                    question_count=state.question_count,
                    latest_segment_id=normalized_payload["segment_id"],
                    latest_offset_ms=normalized_payload["offset_ms"],
                    ended=True,
                    invalid_seq=None,
                    ended_at=timestamp,
                )
            else:
                # Segment/offset moving backwards is legitimate rereading.
                state = SummaryState(
                    last_contiguous_seq=seq,
                    effective_ms=effective_ms,
                    question_count=state.question_count,
                    latest_segment_id=normalized_payload["segment_id"],
                    latest_offset_ms=normalized_payload["offset_ms"],
                    ended=False,
                    invalid_seq=None,
                    ended_at=None,
                )
        expected += 1

    return state, coverage


def replay_events(
    rows: Iterable[Any],
    *,
    started_at: datetime | str | None = None,
) -> SummaryState:
    """Replay stored session events from seq 1 through the first missing seq.

    Rows may be tuples ``(seq, kind, occurred_at, payload)`` or mappings with
    those keys.  Input ordering is not trusted; replay is always ordered by
    sequence.  Malformed or semantically invalid events never raise and never
    alter the previously valid summary; they set ``invalid_seq`` and stop.
    """
    state, _coverage = _replay_prefix(rows, started_at=started_at)
    return state


def replay_coverage(
    rows: Iterable[Any],
    started_at: datetime | str | None = None,
) -> dict[str, list[tuple[int, int]]]:
    """Return merged per-segment covered intervals from the valid prefix.

    Only coverage events inside the same strictly contiguous, semantically
    valid prefix accepted by :func:`replay_events` are considered.  Overlapping
    or repeated intervals are merged per segment; gaps remain separate.
    """
    _state, coverage = _replay_prefix(rows, started_at=started_at)
    result: dict[str, list[tuple[int, int]]] = {}
    for segment_id, intervals in coverage.items():
        merged: list[tuple[int, int]] = []
        for start_ms, end_ms in sorted(intervals):
            if merged and start_ms <= merged[-1][1]:
                if end_ms > merged[-1][1]:
                    merged[-1] = (merged[-1][0], end_ms)
            else:
                merged.append((start_ms, end_ms))
        result[segment_id] = merged
    return result


def _replace(state: SummaryState, **changes: Any) -> SummaryState:
    values = {
        "last_contiguous_seq": state.last_contiguous_seq,
        "effective_ms": state.effective_ms,
        "question_count": state.question_count,
        "latest_segment_id": state.latest_segment_id,
        "latest_offset_ms": state.latest_offset_ms,
        "ended": state.ended,
        "invalid_seq": state.invalid_seq,
        "ended_at": state.ended_at,
    }
    values.update(changes)
    return SummaryState(**values)
