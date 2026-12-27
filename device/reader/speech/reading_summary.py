"""Descriptive reading metrics from alignment, without storing audio."""

from dataclasses import dataclass

from .reading_alignment import normalize


@dataclass(frozen=True)
class ReadingSummary:
    completion: float
    characters_per_minute: float | None
    covered_keywords: tuple[str, ...]
    uncertain_ranges: tuple[tuple[int, int], ...]
    repeat_count: int
    pause_count: int


def summarize_reading(target, alignment, *, keywords=()):
    """Report observable text coverage and pace, excluding uncertain matches.

    Pace is a descriptive text rate and does not measure pronunciation quality.
    """
    if not isinstance(target, str) or not normalize(target):
        raise ValueError("nonempty target required")
    text = normalize(target)
    alignment = tuple(alignment)
    covered, uncertain = set(), set()
    for span in alignment:
        if not 0 <= span.target_start <= span.target_end <= len(text):
            raise ValueError("alignment outside target")
        if span.kind == "match":
            covered.update(range(span.target_start, span.target_end))
        elif span.kind == "uncertain":
            uncertain.update(range(span.target_start, span.target_end))
    timed = [s for s in alignment if s.start_ms is not None and s.end_ms is not None]
    duration = max((s.end_ms for s in timed), default=0) - min((s.start_ms for s in timed), default=0)
    found = []
    for word in keywords:
        if not isinstance(word, str) or not normalize(word) or normalize(word) not in text:
            raise ValueError("keyword must occur in target")
        word_text = normalize(word)
        if any(all(i in covered for i in range(pos, pos + len(word_text)))
               for pos in range(len(text) - len(word_text) + 1) if text.startswith(word_text, pos)):
            if word not in found:
                found.append(word)
    ranges = []
    for i in sorted(uncertain - covered):
        if ranges and ranges[-1][1] == i:
            ranges[-1] = (ranges[-1][0], i + 1)
        else:
            ranges.append((i, i + 1))
    return ReadingSummary(len(covered) / len(text), len(covered) * 60000 / duration if duration > 0 else None,
        tuple(found), tuple(ranges), sum(s.kind == "repeat" for s in alignment), sum(s.kind == "pause" for s in alignment))
