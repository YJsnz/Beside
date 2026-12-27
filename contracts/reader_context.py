"""Bounded, versioned context for a reading question. Contains no child identity."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import re

_SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]?")


def source_sentences(text):
    """Return complete source sentences for conservative answer validation."""
    return tuple(part.strip() for part in _SENTENCE.findall(text) if part.strip())


@dataclass(frozen=True)
class ReaderEvidence:
    segment_id: str
    text: str


@dataclass(frozen=True)
class ReaderContext:
    book_id: str
    edition_id: str
    pack_revision: int
    current_segment_id: str
    question: str
    evidence: tuple[ReaderEvidence, ...]

    def prompt_data(self):
        """Only send story text and question to the model."""
        return {"question": self.question, "currentSegmentId": self.current_segment_id,
                "evidence": [{"id": e.segment_id, "text": e.text} for e in self.evidence]}


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{name} must be a nonempty string")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError(f"{name} must be valid UTF-8") from None
    return value


def build_reader_context(manifest, *, current_segment_id, read_segment_ids, question, max_chars=2400):
    """Build from an authorized, verified manifest and explicitly read segment IDs.

    The caller must authorize the pack. Read IDs restrict context and never grant access.
    Current text is always included in full. Other read segments are included whole
    while space remains, nearest to the current position first.
    """
    if not isinstance(manifest, Mapping):
        raise ValueError("manifest must be an object")
    book = _text(manifest.get("bookId"), "bookId")
    edition = _text(manifest.get("editionId"), "editionId")
    revision = manifest.get("packRevision")
    if type(revision) is not int or revision < 1:
        raise ValueError("packRevision must be a positive integer")
    current = _text(current_segment_id, "current_segment_id")
    question = _text(question, "question")
    if len(question) > 500 or type(max_chars) is not int or not 1 <= max_chars <= 12000:
        raise ValueError("question or context limit exceeded")
    raw_segments = manifest.get("segments")
    if not isinstance(raw_segments, Sequence) or isinstance(raw_segments, (str, bytes)):
        raise ValueError("segments must be a sequence")
    segments = []
    ids = set()
    for item in raw_segments:
        if not isinstance(item, Mapping):
            raise ValueError("invalid segment")
        sid, text = _text(item.get("segmentId"), "segmentId"), _text(item.get("text"), "segment text")
        if sid in ids:
            raise ValueError("duplicate segmentId")
        ids.add(sid)
        segments.append(ReaderEvidence(sid, text))
    if not isinstance(read_segment_ids, (list, tuple, set, frozenset)):
        raise ValueError("read_segment_ids must be a collection")
    read = {_text(sid, "read segmentId") for sid in read_segment_ids}
    if current not in ids or not read <= ids:
        raise ValueError("unknown segment in reading context")
    position = next(i for i, item in enumerate(segments) if item.segment_id == current)
    first = segments[position]
    remaining = max_chars - len(first.text)
    if remaining < 0:
        raise ValueError("current segment exceeds context limit")
    evidence = [first]
    for i in sorted(range(len(segments)), key=lambda i: (abs(i - position), i)):
        item = segments[i]
        if i != position and item.segment_id in read and len(item.text) <= remaining:
            evidence.append(item)
            remaining -= len(item.text)
    return ReaderContext(book, edition, revision, current, question, tuple(evidence))
