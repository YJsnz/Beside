"""Allocate remaining source time across the remaining readable days."""
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class SegmentSpan:
    segment_id: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class DayAllocation:
    day: date
    spans: tuple[SegmentSpan, ...]


@dataclass(frozen=True)
class RemainingSchedule:
    days: tuple[DayAllocation, ...]
    overflow: tuple[SegmentSpan, ...]


def allocate_remaining(segments, completed_ids, readable_days, *, today, daily_limit_ms, completed_spans=()):
    """Split source intervals when needed. Completed segments are excluded once.

    Inputs are ordered (segment_id, duration_ms) pairs and calendar dates.
    Recompute from current completion facts after a missed day.
    """
    if type(today) is not date or type(daily_limit_ms) is not int or daily_limit_ms <= 0:
        raise ValueError("date and positive daily limit required")
    segments = tuple(segments)
    ids = []
    for key, duration in segments:
        if not isinstance(key, str) or not key.strip() or type(duration) is not int or duration <= 0:
            raise ValueError("invalid segment")
        ids.append(key)
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate segment")
    completed = set(completed_ids)
    if not completed <= set(ids):
        raise ValueError("unknown completed segment")
    days = tuple(readable_days)
    if any(type(day) is not date for day in days) or len(set(days)) != len(days):
        raise ValueError("invalid or duplicate readable day")
    days = sorted(day for day in days if day >= today)
    durations = dict(segments)
    covered = {key: [] for key in ids}
    for span in completed_spans:
        if (not isinstance(span, SegmentSpan) or span.segment_id not in durations
                or type(span.start_ms) is not int or type(span.end_ms) is not int
                or not 0 <= span.start_ms < span.end_ms <= durations[span.segment_id]):
            raise ValueError("invalid completed interval")
        covered[span.segment_id].append((span.start_ms, span.end_ms))
    remaining = []
    for key, duration in segments:
        if key in completed:
            continue
        cursor = 0
        for start, end in sorted(covered[key]):
            if start > cursor:
                remaining.append(SegmentSpan(key, cursor, start))
            cursor = max(cursor, end)
        if cursor < duration:
            remaining.append(SegmentSpan(key, cursor, duration))
    total = sum(span.end_ms - span.start_ms for span in remaining)
    index = 0
    offset = remaining[0].start_ms if remaining else 0

    def take(budget):
        nonlocal index, offset
        spans = []
        while budget and index < len(remaining):
            source = remaining[index]
            end = min(source.end_ms, offset + budget)
            spans.append(SegmentSpan(source.segment_id, offset, end))
            budget -= end - offset
            offset = end
            if offset == source.end_ms:
                index += 1
                offset = remaining[index].start_ms if index < len(remaining) else 0
        return tuple(spans)

    allocations = []
    for i, day in enumerate(days):
        count = len(days) - i
        budget = min(daily_limit_ms, (total + count - 1) // count)
        spans = take(budget)
        total -= sum(span.end_ms - span.start_ms for span in spans)
        allocations.append(DayAllocation(day, spans))
    return RemainingSchedule(tuple(allocations), take(total))
