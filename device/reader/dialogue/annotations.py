"""Locally save an explicitly confirmed question or idea with its book position."""

import json
import sqlite3
from dataclasses import dataclass

from .question_flow import QuestionFlowStateError, _assert_state_unchanged, _capture_reader_state


class LocationConfirmationRequired(ValueError):
    """The caller must confirm a page before saving the annotation."""


@dataclass(frozen=True)
class AnnotationLocation:
    snapshot: object
    page: int


def capture_annotation_location(reader):
    """Capture the exact position to present for confirmation."""
    snapshot = _capture_reader_state(reader)
    matches = [s for s in reader.manifest["segments"] if s["segmentId"] == snapshot.current_segment_id]
    if len(matches) != 1 or type(matches[0].get("page")) is not int or matches[0]["page"] < 1:
        raise LocationConfirmationRequired("current page is unavailable")
    _assert_state_unchanged(reader, snapshot)
    return AnnotationLocation(snapshot, matches[0]["page"])


class AnnotationStore:
    """Local-only text records. Sharing requires a separate consent flow."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS reading_annotations (event_id TEXT PRIMARY KEY, payload TEXT NOT NULL)")

    def save(self, reader, *, event_id, kind, text, confirmation):
        if not isinstance(confirmation, AnnotationLocation):
            raise LocationConfirmationRequired("confirm the current page before saving")
        if (kind not in ("question", "idea") or not isinstance(event_id, str) or not event_id.strip()
                or not isinstance(text, str) or not text.strip() or len(text) > 1000):
            raise ValueError("invalid annotation")
        snapshot = confirmation.snapshot
        try:
            _assert_state_unchanged(reader, snapshot)
            if capture_annotation_location(reader).page != confirmation.page:
                raise LocationConfirmationRequired("page changed")
        except QuestionFlowStateError:
            raise LocationConfirmationRequired("reading location changed; confirm again") from None
        payload = {"childId": snapshot.child_id, "sessionId": snapshot.session_id, "bookId": snapshot.book_id,
            "editionId": snapshot.edition_id, "packRevision": snapshot.pack_revision,
            "segmentId": snapshot.current_segment_id, "page": confirmation.page, "kind": kind, "text": text}
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        _assert_state_unchanged(reader, snapshot)
        with self.db:
            old = self.db.execute("SELECT payload FROM reading_annotations WHERE event_id=?", (event_id,)).fetchone()
            if old is not None:
                if old[0] != raw:
                    raise ValueError("annotation event id conflict")
                return payload
            self.db.execute("INSERT INTO reading_annotations VALUES (?, ?)", (event_id, raw))
        return payload

    def close(self):
        self.db.close()
