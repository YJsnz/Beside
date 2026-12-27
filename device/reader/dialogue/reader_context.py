"""Capture only the current reading context for a dynamic question."""

from collections.abc import Mapping

from contracts.reader_context import build_reader_context
from .question_flow import _assert_state_unchanged, _capture_reader_state


def capture_reader_context(reader, question, *, max_chars=2400):
    """Capture a version-bound context; caller must authorize the installed pack."""
    snapshot = _capture_reader_state(reader)
    manifest = reader.manifest
    if (manifest.get("bookId"), manifest.get("editionId"), manifest.get("packRevision")) != (
            snapshot.book_id, snapshot.edition_id, snapshot.pack_revision):
        raise ValueError("reader manifest identity mismatch")
    coverage = reader.coverage
    if not isinstance(coverage, Mapping):
        raise ValueError("reader coverage must be a mapping")
    read_ids = tuple(sid for sid, intervals in coverage.items() if intervals)
    context = build_reader_context(manifest, current_segment_id=snapshot.current_segment_id,
                                   read_segment_ids=read_ids, question=question, max_chars=max_chars)
    _assert_state_unchanged(reader, snapshot)
    return context
