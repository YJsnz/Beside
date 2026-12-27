"""Align timestamped recognition text to an authorized reading passage.

Offsets refer to normalized alphanumeric characters. Times within a recognized
span are interpolated estimates, and do not provide pronunciation scores.
"""

from dataclasses import dataclass
from difflib import SequenceMatcher
import math


def normalize(text):
    return "".join(c.casefold() for c in text if c.isalnum())


@dataclass(frozen=True)
class TimedText:
    text: str
    start_ms: int
    end_ms: int
    confidence: float | None


@dataclass(frozen=True)
class AlignmentSpan:
    kind: str
    target_start: int
    target_end: int
    start_ms: int | None
    end_ms: int | None


def align_reading(target, spans, *, min_confidence=0.65, pause_ms=800):
    """Return monotonic text matches, repeats, gaps, omissions and uncertainty."""
    if not isinstance(target, str) or not 1 <= len(normalize(target)) <= 1000:
        raise ValueError("target must contain 1 to 1000 normalized characters")
    if not 0 <= min_confidence <= 1 or type(pause_ms) is not int or pause_ms < 1:
        raise ValueError("invalid alignment thresholds")
    observed, times, certain = "", [], []
    previous = 0
    for span in spans:
        if (not isinstance(span, TimedText) or not isinstance(span.text, str)
                or type(span.start_ms) is not int or type(span.end_ms) is not int
                or span.start_ms < previous or span.end_ms <= span.start_ms
                or (span.confidence is not None and (isinstance(span.confidence, bool)
                    or not isinstance(span.confidence, (int, float)) or not math.isfinite(span.confidence)
                    or not 0 <= span.confidence <= 1))):
            raise ValueError("invalid or overlapping recognition span")
        previous = span.end_ms
        text = normalize(span.text)
        for i in range(len(text)):
            duration = span.end_ms - span.start_ms
            times.append((span.start_ms + duration * i // len(text), span.start_ms + duration * (i + 1) // len(text)))
            certain.append(span.confidence is not None and span.confidence >= min_confidence)
        observed += text
        if len(observed) > 2000:
            raise ValueError("recognition text exceeds limit")
    target = normalize(target)
    result = []
    def add(kind, a, b, start=None, end=None):
        result.append(AlignmentSpan(kind, a, b, start, end))
    matcher = SequenceMatcher(None, target, observed, autojunk=False)
    for op, a, b, x, y in matcher.get_opcodes():
        if op in ("delete", "replace") and b > a:
            add("omission", a, b)
        if y <= x:
            continue
        if op == "equal":
            for i in range(y - x):
                add("match" if certain[x + i] else "uncertain", a + i, a + i + 1, *times[x + i])
        else:
            text = observed[x:y]
            prior_repeat = len(text) >= 2 and target[:a].endswith(text)
            early_repeat = len(text) >= 2 and target[a:].startswith(text) and observed[y:].startswith(text)
            repeat = prior_repeat or early_repeat
            kind = "repeat" if repeat and all(certain[x:y]) else "uncertain" if not all(certain[x:y]) else "insert"
            start = a - len(text) if prior_repeat else a
            end = a if prior_repeat else a + len(text) if early_repeat else a
            add(kind, start, end, times[x][0], times[y - 1][1])
    for i in range(1, len(times)):
        if times[i][0] - times[i - 1][1] >= pause_ms:
            add("pause", 0, 0, times[i - 1][1], times[i][0])
    return tuple(result)
