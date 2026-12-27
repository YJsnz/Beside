"""In-memory accounting for reading-session facts.

This module is pure Python: it stores only identifiers, millisecond totals,
source intervals, and question IDs. It performs no I/O, retains no raw text,
and has no hardware or network dependencies.
"""

from __future__ import annotations

import math
from fractions import Fraction

_ALLOWED_MODES = frozenset({"reading", "paused", "waiting", "demo", "question"})


def _validate_id(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")


def _validate_time(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be nonnegative")


def _validate_listened_ms(value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("listened_ms must be an integer")
    if value <= 0:
        raise ValueError("listened_ms must be greater than zero")


def _validate_positive_int(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")


def _validate_mode(mode: object) -> None:
    if not isinstance(mode, str) or mode not in _ALLOWED_MODES:
        raise ValueError(f"mode must be one of {sorted(_ALLOWED_MODES)}")


def _merge_and_measure_overlap(
    intervals: list[tuple[int, int]], start_ms: int, end_ms: int
) -> int:
    """Merge ``[start_ms, end_ms)`` into a sorted disjoint interval union.

    Adjacent intervals are merged as well as overlapping ones. The return
    value is the amount of the incoming interval already covered by the
    previous union. ``intervals`` is updated in place.
    """
    lo = 0
    hi = len(intervals)

    # Find the first interval whose end is at or after the new start.
    # Using ``< start_ms`` keeps a left-adjacent interval in the merge range.
    while lo < hi:
        mid = (lo + hi) // 2
        if intervals[mid][1] < start_ms:
            lo = mid + 1
        else:
            hi = mid

    index = lo
    if index < len(intervals) and intervals[index][0] <= end_ms:
        merged_start = min(start_ms, intervals[index][0])
        merged_end = end_ms
        overlap_ms = 0
        cursor = index

        # Keep merging while the next interval starts at or before the
        # growing merged end, which handles chains of overlaps and adjacency.
        while cursor < len(intervals) and intervals[cursor][0] <= merged_end:
            existing_start, existing_end = intervals[cursor]
            if existing_end > merged_end:
                merged_end = existing_end

            overlap_start = max(start_ms, existing_start)
            overlap_end = min(end_ms, existing_end)
            if overlap_end > overlap_start:
                overlap_ms += overlap_end - overlap_start

            cursor += 1

        intervals[index:cursor] = [(merged_start, merged_end)]
        return overlap_ms

    intervals.insert(index, (start_ms, end_ms))
    return 0


class _CoverageIntervals(dict):
    """A fresh dict of segment coverage that also supports direct calling."""

    def __call__(self) -> dict[str, list[tuple[int, int]]]:
        return {
            segment_id: list(intervals)
            for segment_id, intervals in self.items()
        }


class ReadingFacts:
    """Accumulate validated reading playback and question facts."""

    def __init__(self) -> None:
        self._effective_ms = Fraction(0)
        self._repeated_source_ms = Fraction(0)
        self._unique_source_ms = Fraction(0)
        self._question_ids: set[str] = set()
        self._segment_intervals: dict[
            str, list[tuple[Fraction, Fraction]]
        ] = {}

    def _record_interval(
        self,
        segment_id: str,
        start_ms: Fraction,
        end_ms: Fraction,
        effective_ms: Fraction,
    ) -> None:
        intervals = self._segment_intervals.get(segment_id)
        if intervals is None:
            intervals = []
            self._segment_intervals[segment_id] = intervals

        overlap_ms = _merge_and_measure_overlap(intervals, start_ms, end_ms)
        duration_ms = end_ms - start_ms

        self._effective_ms += effective_ms
        self._repeated_source_ms += overlap_ms
        self._unique_source_ms += duration_ms - overlap_ms

    def record_playback(
        self,
        segment_id: str,
        start_ms: int,
        end_ms: int,
        listened_ms: int,
        *,
        mode: str = "reading",
    ) -> None:
        """Record a playback event, ignoring validated non-reading modes."""
        _validate_id(segment_id, "segment_id")
        _validate_time(start_ms, "start_ms")
        _validate_time(end_ms, "end_ms")
        if end_ms <= start_ms:
            raise ValueError("end_ms must be greater than start_ms")
        _validate_listened_ms(listened_ms)
        _validate_mode(mode)

        if mode != "reading":
            return

        self._record_interval(
            segment_id,
            Fraction(start_ms),
            Fraction(end_ms),
            Fraction(listened_ms),
        )

    def record_frames(
        self,
        segment_id: str,
        start_q4: int,
        end_q4: int,
        output_frames: int,
        frame_rate: int,
        *,
        mode: str = "reading",
    ) -> None:
        """Record output frames sourced from a quarter-frame interval."""
        _validate_id(segment_id, "segment_id")
        _validate_time(start_q4, "start_q4")
        _validate_time(end_q4, "end_q4")
        if end_q4 <= start_q4:
            raise ValueError("end_q4 must be greater than start_q4")
        _validate_positive_int(output_frames, "output_frames")
        _validate_positive_int(frame_rate, "frame_rate")
        _validate_mode(mode)

        if mode != "reading":
            return

        source_scale = Fraction(1000, 4 * frame_rate)
        self._record_interval(
            segment_id,
            Fraction(start_q4) * source_scale,
            Fraction(end_q4) * source_scale,
            Fraction(output_frames * 1000, frame_rate),
        )

    def record_question(self, event_id: str, *, mode: str = "reading") -> None:
        """Record a question event, deduplicating by event ID in reading mode."""
        _validate_id(event_id, "event_id")
        _validate_mode(mode)

        if mode != "reading":
            return

        self._question_ids.add(event_id)

    def snapshot(self, include_coverage: bool = False) -> dict:
        """Return a fresh snapshot dictionary of all accumulated facts.

        The legacy keys are always present.  ``include_coverage=True`` adds a
        defensive copy of the conservative segment coverage unions without
        changing the default legacy snapshot shape.
        """
        result = {
            "effective_ms": math.floor(self._effective_ms),
            "repeated_source_ms": math.floor(self._repeated_source_ms),
            "unique_source_ms": math.floor(self._unique_source_ms),
            "question_count": len(self._question_ids),
        }
        if include_coverage:
            result["coverage"] = self._coverage_snapshot()
        return result

    def _coverage_snapshot(self) -> dict[str, list[tuple[int, int]]]:
        """Return conservative integer-ms unions per segment.

        Intervals are kept as exact fractions while merged, so adjacent
        sub-millisecond fragments combine before rounding.  Rounding is
        conservative: the start is rounded up and the end is rounded down so
        every emitted integer interval is fully backed by recorded frames.
        """
        result: dict[str, list[tuple[int, int]]] = {}
        for segment_id, intervals in self._segment_intervals.items():
            converted: list[tuple[int, int]] = []
            for start_ms, end_ms in intervals:
                start_int = math.ceil(start_ms)
                end_int = math.floor(end_ms)
                if end_int > start_int:
                    converted.append((start_int, end_int))
            if converted:
                result[segment_id] = converted
        return result

    @property
    def coverage(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def coverage_intervals(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def covered_intervals(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def segment_coverage(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def coverage_ranges(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def covered_ranges(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def coverage_union(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def coverage_unions(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def coverage_by_segment(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    @property
    def segment_coverage_ms(self) -> _CoverageIntervals:
        return _CoverageIntervals(self._coverage_snapshot())

    def get_coverage(self) -> dict[str, list[tuple[int, int]]]:
        return self._coverage_snapshot()

    def get_coverage_intervals(self) -> dict[str, list[tuple[int, int]]]:
        return self._coverage_snapshot()

    def coverage_snapshot(self) -> dict[str, list[tuple[int, int]]]:
        return self._coverage_snapshot()
