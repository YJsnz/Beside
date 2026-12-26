"""SYNC-01: persistent, transactional reading-progress storage.

The store is backed by a single SQLite file.  A checkpoint is keyed by
``(child_id, book_id, edition_id)``.  Events are deduplicated by their
``event_id`` and by ``(session_id, seq)``.  An event's identity includes the
canonical checkpoint that was saved with it, so replaying the same event id
with a different checkpoint is a conflict even after acknowledgement.
Acknowledging an event only marks it as acknowledged; its deduplication
identity remains stored forever.

When an existing checkpoint for a key is updated in the same session, an event
whose ``seq`` is older than the sequence that last wrote that checkpoint is
rejected so progress cannot regress.  Advancing with a higher ``seq`` may move
the offset backwards or to an earlier segment, which preserves legitimate
backward page navigation.

Public API::

    store = ProgressStore(path)
    store.save(checkpoint, event)          # atomic checkpoint + event write
    store.get_checkpoint(child, book, edition)  # -> dict | None
    store.pending_events()                 # ordered, unacknowledged events
    store.ack(event_id)                    # -> True if the event exists
    store.close()

``Checkpoint`` may be a mapping or an object exposing ``child_id``,
``book_id``, ``edition_id``, ``session_id``, ``segment_id`` and
``offset_ms``.  ``Event`` may be a mapping or an object exposing ``event_id``,
``session_id``, ``seq`` and ``payload``.  Returned values are fresh plain
dictionaries; payloads are decoded from the stored JSON snapshot on every
read, so mutating a returned payload can never mutate the store.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
from collections.abc import Mapping
from typing import Any

__all__ = [
    "ConflictError",
    "ProgressConflictError",
    "ProgressStore",
    "ProgressValidationError",
    "ValidationError",
]


class ProgressValidationError(ValueError):
    """Raised when checkpoint or event data violates the SYNC-01 schema."""


class ProgressConflictError(ValueError):
    """Raised when an event id or a session sequence conflicts with stored data."""


# Short aliases for callers that prefer the generic names.
ValidationError = ProgressValidationError
ConflictError = ProgressConflictError


_CHECKPOINT_FIELDS = (
    "child_id",
    "book_id",
    "edition_id",
    "session_id",
    "segment_id",
    "offset_ms",
)
_EVENT_FIELDS = ("event_id", "session_id", "seq", "payload")
_SQLITE_INT_MAX = 2**63 - 1

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS checkpoints (
    child_id    TEXT NOT NULL,
    book_id     TEXT NOT NULL,
    edition_id  TEXT NOT NULL,
    session_id  TEXT NOT NULL,
    segment_id  TEXT NOT NULL,
    offset_ms   INTEGER NOT NULL CHECK (offset_ms >= 0),
    seq         INTEGER NOT NULL DEFAULT 0 CHECK (seq >= 0),
    PRIMARY KEY (child_id, book_id, edition_id)
);

CREATE TABLE IF NOT EXISTS events (
    event_id        TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL,
    seq             INTEGER NOT NULL CHECK (seq > 0),
    payload_json    TEXT NOT NULL,
    checkpoint_json TEXT NOT NULL,
    acknowledged    INTEGER NOT NULL DEFAULT 0 CHECK (acknowledged IN (0, 1)),
    UNIQUE (session_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_events_pending
    ON events (acknowledged, session_id, seq);
"""


def _initialize_schema(connection: sqlite3.Connection) -> None:
    """Create the schema and upgrade databases created by older revisions."""
    connection.executescript(_SCHEMA_SQL)

    checkpoint_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(checkpoints)")
    }
    if "seq" not in checkpoint_columns:
        connection.execute(
            "ALTER TABLE checkpoints ADD COLUMN seq INTEGER NOT NULL DEFAULT 0"
        )

    event_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(events)")
    }
    if "checkpoint_json" not in event_columns:
        connection.execute("ALTER TABLE events ADD COLUMN checkpoint_json TEXT")

    # Backfill the checkpoint sequence for databases upgraded from the old
    # schema so stale-seq protection applies to already-stored checkpoints.
    connection.execute(
        """
        UPDATE checkpoints
        SET seq = COALESCE(
            (
                SELECT MAX(events.seq)
                FROM events
                WHERE events.session_id = checkpoints.session_id
            ),
            0
        )
        WHERE seq = 0
        """
    )


def _require_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProgressValidationError(f"{field} must be a non-empty string")
    return value


def _require_int(value: Any, field: str, minimum: int) -> int:
    # bool is a subclass of int, but True/False are not valid progress values.
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        comparator = "nonnegative" if minimum == 0 else f">= {minimum}"
        raise ProgressValidationError(f"{field} must be an integer {comparator}")
    if value > _SQLITE_INT_MAX:
        raise ProgressValidationError(
            f"{field} must be at most {_SQLITE_INT_MAX} (SQLite INTEGER range)"
        )
    return value


def _read_fields(source: Any, fields: tuple[str, ...], label: str) -> dict[str, Any]:
    """Read exactly ``fields`` from a mapping or an attribute-bearing object."""
    if isinstance(source, Mapping):
        missing = [field for field in fields if field not in source]
        if missing:
            raise ProgressValidationError(
                f"{label} is missing field(s): {', '.join(missing)}"
            )
        extra = [key for key in source.keys() if key not in fields]
        if extra:
            rendered = ", ".join(repr(key) for key in extra)
            raise ProgressValidationError(f"{label} has unexpected field(s): {rendered}")
        return {field: source[field] for field in fields}

    if source is None:
        raise ProgressValidationError(
            f"{label} must be a mapping or an object with fields: {', '.join(fields)}"
        )

    missing = [field for field in fields if not hasattr(source, field)]
    if missing:
        raise ProgressValidationError(
            f"{label} is missing field(s): {', '.join(missing)}"
        )
    return {field: getattr(source, field) for field in fields}


def _normalize_checkpoint(source: Any) -> dict[str, Any]:
    raw = _read_fields(source, _CHECKPOINT_FIELDS, "checkpoint")
    for field in ("child_id", "book_id", "edition_id", "session_id", "segment_id"):
        _require_string(raw[field], field)
    _require_int(raw["offset_ms"], "offset_ms", 0)
    return {
        "child_id": raw["child_id"],
        "book_id": raw["book_id"],
        "edition_id": raw["edition_id"],
        "session_id": raw["session_id"],
        "segment_id": raw["segment_id"],
        "offset_ms": raw["offset_ms"],
    }


def _validate_json_value(value: Any, active: set[int]) -> None:
    """Reject values that are not strict JSON data (or are cyclic)."""
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ProgressValidationError("payload contains a non-finite number")
        return

    if isinstance(value, list):
        marker = id(value)
        if marker in active:
            raise ProgressValidationError("payload contains a cyclic list")
        active.add(marker)
        try:
            for item in value:
                _validate_json_value(item, active)
        finally:
            active.remove(marker)
        return

    if isinstance(value, dict):
        marker = id(value)
        if marker in active:
            raise ProgressValidationError("payload contains a cyclic object")
        active.add(marker)
        try:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise ProgressValidationError(
                        "payload object keys must be strings"
                    )
                _validate_json_value(item, active)
        finally:
            active.remove(marker)
        return

    raise ProgressValidationError(
        f"payload contains a non-JSON value of type {type(value).__name__}"
    )


def _canonical_payload_json(payload: Any) -> str:
    active: set[int] = set()
    try:
        _validate_json_value(payload, active)
    except RecursionError as exc:
        raise ProgressValidationError("payload is too deeply nested") from exc

    try:
        return json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ProgressValidationError(f"payload must be JSON-serializable: {exc}") from exc


def _normalize_event(source: Any) -> tuple[dict[str, Any], str]:
    raw = _read_fields(source, _EVENT_FIELDS, "event")
    event_id = _require_string(raw["event_id"], "event_id")
    session_id = _require_string(raw["session_id"], "session_id")
    seq = _require_int(raw["seq"], "seq", 1)
    payload_json = _canonical_payload_json(raw["payload"])
    event = {
        "event_id": event_id,
        "session_id": session_id,
        "seq": seq,
        "payload": raw["payload"],
    }
    return event, payload_json


def _canonical_checkpoint_json(checkpoint: dict[str, Any]) -> str:
    return json.dumps(
        {field: checkpoint[field] for field in _CHECKPOINT_FIELDS},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _event_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "event_id": row["event_id"],
        "session_id": row["session_id"],
        "seq": row["seq"],
        "payload": json.loads(row["payload_json"]),
    }


class ProgressStore:
    """SQLite-backed reading progress and event outbox.

    A new connection is opened for each file-backed operation, so a store may
    be reopened from another instance (or another process) after every
    committed call.  Transactions use ``BEGIN IMMEDIATE`` and are explicitly
    committed or rolled back.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        try:
            raw_path = os.fspath(path)
        except TypeError as exc:
            raise ValueError("path must be a filesystem path") from exc
        if isinstance(raw_path, bytes):
            raw_path = os.fsdecode(raw_path)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("path must be a non-empty filesystem path")

        self.path = raw_path
        self._anchor: sqlite3.Connection | None = None
        self._database = raw_path

        if raw_path == ":memory:":
            # An in-memory database disappears when its last connection closes,
            # so keep one anchor connection alive for the lifetime of the store.
            self._anchor = self._new_connection()
            _initialize_schema(self._anchor)
            return

        parent = os.path.dirname(os.path.abspath(raw_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        connection = self._new_connection()
        try:
            _initialize_schema(connection)
        finally:
            connection.close()

    def _new_connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self._database,
            timeout=5.0,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _connect(self) -> sqlite3.Connection:
        if self._anchor is not None:
            return self._anchor
        if self._database == ":memory:":
            raise ValueError("the in-memory ProgressStore has been closed")
        return self._new_connection()

    def _disconnect(self, connection: sqlite3.Connection) -> None:
        if connection is not self._anchor:
            connection.close()

    def close(self) -> None:
        """Close the store.  File-backed stores have no long-lived handle."""
        anchor = self._anchor
        if anchor is not None:
            self._anchor = None
            anchor.close()

    def __enter__(self) -> "ProgressStore":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    def save(self, checkpoint: Any, event: Any) -> None:
        """Atomically store an event and advance its checkpoint.

        All validation happens before any write.  A replay of the same event
        id with identical session, sequence, payload and canonical checkpoint
        is an idempotent no-op: it neither inserts a duplicate event nor
        overwrites (potentially newer) progress.  A different payload or
        checkpoint for the same event id, or a different event id for an
        already-used ``(session_id, seq)``, raises ``ProgressConflictError``.

        Updating an existing checkpoint in the same session with an event
        whose ``seq`` is older than the checkpoint's current sequence also
        raises ``ProgressConflictError`` so progress cannot regress.
        """
        normalized_checkpoint = _normalize_checkpoint(checkpoint)
        normalized_event, payload_json = _normalize_event(event)
        checkpoint_json = _canonical_checkpoint_json(normalized_checkpoint)

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    """
                    SELECT session_id, seq, payload_json, checkpoint_json
                    FROM events
                    WHERE event_id = ?
                    """,
                    (normalized_event["event_id"],),
                ).fetchone()

                if existing is not None:
                    same_contents = (
                        existing["session_id"] == normalized_event["session_id"]
                        and existing["seq"] == normalized_event["seq"]
                        and existing["payload_json"] == payload_json
                        and existing["checkpoint_json"] == checkpoint_json
                    )
                    if same_contents:
                        # Duplicate delivery.  In particular, do not write the
                        # supplied checkpoint: it may be older than current state.
                        connection.execute("ROLLBACK")
                        return
                    raise ProgressConflictError(
                        f"event_id {normalized_event['event_id']!r} already exists "
                        "with different contents or checkpoint"
                    )

                if (
                    normalized_checkpoint["session_id"]
                    != normalized_event["session_id"]
                ):
                    raise ProgressValidationError(
                        "event session_id must match checkpoint session_id"
                    )

                sequence_owner = connection.execute(
                    "SELECT event_id FROM events WHERE session_id = ? AND seq = ?",
                    (normalized_event["session_id"], normalized_event["seq"]),
                ).fetchone()
                if sequence_owner is not None:
                    raise ProgressConflictError(
                        f"session {normalized_event['session_id']!r} seq "
                        f"{normalized_event['seq']} is already used by event "
                        f"{sequence_owner['event_id']!r}"
                    )

                current_checkpoint = connection.execute(
                    """
                    SELECT session_id, seq
                    FROM checkpoints
                    WHERE child_id = ? AND book_id = ? AND edition_id = ?
                    """,
                    (
                        normalized_checkpoint["child_id"],
                        normalized_checkpoint["book_id"],
                        normalized_checkpoint["edition_id"],
                    ),
                ).fetchone()
                if (
                    current_checkpoint is not None
                    and current_checkpoint["session_id"]
                    == normalized_event["session_id"]
                    and normalized_event["seq"] < current_checkpoint["seq"]
                ):
                    raise ProgressConflictError(
                        f"session {normalized_event['session_id']!r} seq "
                        f"{normalized_event['seq']} is older than current "
                        f"checkpoint seq {current_checkpoint['seq']}; stale "
                        "sequence rejected"
                    )

                # Progress is written first so the event write is the final
                # step of the transaction; any failure rolls both back.
                self._write_checkpoint(
                    connection, normalized_checkpoint, normalized_event["seq"]
                )
                self._write_event(
                    connection, normalized_event, payload_json, checkpoint_json
                )
                connection.execute("COMMIT")
            except BaseException:
                try:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                except sqlite3.Error:
                    # Preserve the original failure if rollback itself fails.
                    pass
                raise
        finally:
            self._disconnect(connection)

    def _write_checkpoint(
        self,
        connection: sqlite3.Connection,
        checkpoint: dict[str, Any],
        seq: int,
    ) -> None:
        connection.execute(
            """
            INSERT INTO checkpoints
                (child_id, book_id, edition_id, session_id, segment_id,
                 offset_ms, seq)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (child_id, book_id, edition_id) DO UPDATE SET
                session_id = excluded.session_id,
                segment_id = excluded.segment_id,
                offset_ms = excluded.offset_ms,
                seq = excluded.seq
            """,
            (
                checkpoint["child_id"],
                checkpoint["book_id"],
                checkpoint["edition_id"],
                checkpoint["session_id"],
                checkpoint["segment_id"],
                checkpoint["offset_ms"],
                seq,
            ),
        )

    def _write_event(
        self,
        connection: sqlite3.Connection,
        event: dict[str, Any],
        payload_json: str,
        checkpoint_json: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO events
                (event_id, session_id, seq, payload_json, checkpoint_json,
                 acknowledged)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (
                event["event_id"],
                event["session_id"],
                event["seq"],
                payload_json,
                checkpoint_json,
            ),
        )

    def ack(self, event_id: str) -> bool:
        """Explicitly acknowledge an event.

        Returns ``True`` when the event id exists (including when it was
        already acknowledged) and ``False`` for an unknown event id.  The
        event row and its deduplication keys are deliberately retained.
        """
        event_id = _require_string(event_id, "event_id")

        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT acknowledged FROM events WHERE event_id = ?",
                    (event_id,),
                ).fetchone()
                if row is None:
                    connection.execute("ROLLBACK")
                    return False
                if not row["acknowledged"]:
                    connection.execute(
                        "UPDATE events SET acknowledged = 1 WHERE event_id = ?",
                        (event_id,),
                    )
                connection.execute("COMMIT")
                return True
            except BaseException:
                try:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
        finally:
            self._disconnect(connection)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    def get_checkpoint(
        self, child_id: str, book_id: str, edition_id: str
    ) -> dict[str, Any] | None:
        """Return the checkpoint for the exact child/book/edition key."""
        child_id = _require_string(child_id, "child_id")
        book_id = _require_string(book_id, "book_id")
        edition_id = _require_string(edition_id, "edition_id")

        connection = self._connect()
        try:
            row = connection.execute(
                """
                SELECT child_id, book_id, edition_id, session_id, segment_id, offset_ms
                FROM checkpoints
                WHERE child_id = ? AND book_id = ? AND edition_id = ?
                """,
                (child_id, book_id, edition_id),
            ).fetchone()
        finally:
            self._disconnect(connection)

        if row is None:
            return None
        return {
            "child_id": row["child_id"],
            "book_id": row["book_id"],
            "edition_id": row["edition_id"],
            "session_id": row["session_id"],
            "segment_id": row["segment_id"],
            "offset_ms": row["offset_ms"],
        }

    def pending_events(self, session_id: str | None = None) -> list[dict[str, Any]]:
        """Return unacknowledged events ordered by ``(session_id, seq)``.

        If ``session_id`` is supplied, only that session's pending events are
        returned, ordered by ``seq``.
        """
        if session_id is not None:
            session_id = _require_string(session_id, "session_id")

        connection = self._connect()
        try:
            if session_id is None:
                rows = connection.execute(
                    """
                    SELECT event_id, session_id, seq, payload_json
                    FROM events
                    WHERE acknowledged = 0
                    ORDER BY session_id ASC, seq ASC
                    """
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT event_id, session_id, seq, payload_json
                    FROM events
                    WHERE acknowledged = 0 AND session_id = ?
                    ORDER BY seq ASC
                    """,
                    (session_id,),
                ).fetchall()
        finally:
            self._disconnect(connection)

        return [_event_row_to_dict(row) for row in rows]

    # Convenient aliases for the read/ack operations.
    read_checkpoint = get_checkpoint
    load_checkpoint = get_checkpoint
    get_pending_events = pending_events
    list_pending_events = pending_events
    acknowledge = ack
    ack_event = ack
    acknowledge_event = ack
