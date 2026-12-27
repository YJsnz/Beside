"""Durable SQLite journal for device reading-event wire envelopes.

The journal wraps :class:`ReadingEventBuilder` from ``reading_events.py``.
Every mutating call runs inside a single ``BEGIN IMMEDIATE`` transaction,
replays the immutable events already stored for the session using their
stored identifiers and timestamps, and then appends exactly one new wire
envelope.  Nothing is deleted when an event is acknowledged, so stored
history remains available for deduplication and state restoration after a
reopen or crash.

Public API::

    journal = ReadingJournal(path)
    journal.started(profile_id, session_id, pack_id, assignment_id=None,
                    family_delivery_id=None)
    journal.progress(session_id, segment_id, offset_ms, effective_ms)
    journal.coverage(session_id, segment_id, start_ms, end_ms)
    journal.question(session_id)
    journal.ended(session_id, segment_id, offset_ms, effective_ms)
    journal.pending(limit=100)
    journal.acknowledge(event_id)
    journal.close()

``id_factory`` and ``clock`` are optional keyword-only injectables.  They
default to UUID strings and timezone-aware UTC timestamps respectively.
Returned envelopes are fresh plain dictionaries decoded from their stored
JSON snapshot, so callers can never mutate journal state through them.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

try:  # Prefer a package import, but tolerate loading this file standalone.
    from .reading_events import (
        ReadingEventBuilder,
        ReadingEventError,
        ReadingEventStateError,
        ReadingEventValidationError,
        _validate_id,
    )
except ImportError:  # pragma: no cover - used only for standalone loading
    from reading_events import (  # type: ignore[no-redef]
        ReadingEventBuilder,
        ReadingEventError,
        ReadingEventStateError,
        ReadingEventValidationError,
        _validate_id,
    )

__all__ = [
    "ConflictError",
    "JournalConflictError",
    "JournalError",
    "JournalStateError",
    "JournalValidationError",
    "ReadingJournal",
    "ReadingJournalConflictError",
    "ReadingJournalError",
    "ReadingJournalStateError",
    "ReadingJournalValidationError",
    "ValidationError",
]


class ReadingJournalError(ReadingEventError):
    """Base class for errors raised by the durable reading journal."""


class ReadingJournalValidationError(
    ReadingEventValidationError, ReadingJournalError
):
    """An argument to a journal operation is invalid."""


class ReadingJournalStateError(ReadingEventStateError, ReadingJournalError):
    """A journal operation violates the lifecycle or stored session state."""


class ReadingJournalConflictError(ReadingJournalStateError):
    """A generated identifier conflicts with existing immutable history."""


# Short aliases, mirroring the style of the sibling storage module.
JournalError = ReadingJournalError
JournalValidationError = ReadingJournalValidationError
JournalStateError = ReadingJournalStateError
JournalConflictError = ReadingJournalConflictError
ValidationError = ReadingJournalValidationError
ConflictError = ReadingJournalConflictError


_SCHEMA_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS reading_session_authorizations (
        session_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL
    )""",
    """
    CREATE TABLE IF NOT EXISTS reading_event_journal (
        insertion_id    INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id        TEXT NOT NULL UNIQUE,
        session_id      TEXT NOT NULL,
        profile_id      TEXT NOT NULL,
        seq             INTEGER NOT NULL CHECK (seq > 0),
        kind            TEXT NOT NULL CHECK (
            kind IN ('started', 'progress', 'question', 'ended', 'coverage')
        ),
        occurred_at     TEXT NOT NULL,
        payload_json    TEXT NOT NULL,
        envelope_json   TEXT NOT NULL,
        acknowledged    INTEGER NOT NULL DEFAULT 0 CHECK (acknowledged IN (0, 1)),
        UNIQUE (session_id, seq)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_reading_event_journal_pending
        ON reading_event_journal (acknowledged, insertion_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_reading_event_journal_session
        ON reading_event_journal (session_id, seq)
    """,
)

_MIGRATION_TABLE = "reading_event_journal_migrating"

_MIGRATION_CREATE_TABLE = f"""
    CREATE TABLE {_MIGRATION_TABLE} (
        insertion_id    INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id        TEXT NOT NULL UNIQUE,
        session_id      TEXT NOT NULL,
        profile_id      TEXT NOT NULL,
        seq             INTEGER NOT NULL CHECK (seq > 0),
        kind            TEXT NOT NULL CHECK (
            kind IN ('started', 'progress', 'question', 'ended', 'coverage')
        ),
        occurred_at     TEXT NOT NULL,
        payload_json    TEXT NOT NULL,
        envelope_json   TEXT NOT NULL,
        acknowledged    INTEGER NOT NULL DEFAULT 0 CHECK (acknowledged IN (0, 1)),
        UNIQUE (session_id, seq)
    )
"""

_BUSY_TIMEOUT_MS = 30000


def _default_id_factory() -> str:
    return str(uuid.uuid4())


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


def _parse_stored_timestamp(value: str) -> datetime:
    """Parse the UTC ISO timestamp stored in an envelope back to a datetime."""
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _envelope_json(envelope: Dict[str, Any]) -> str:
    return json.dumps(
        envelope,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _migrate_legacy_schema(connection: sqlite3.Connection) -> None:
    """Rebuild a pre-COV-02 journal table with the expanded kind CHECK.

    SQLite cannot alter a CHECK constraint in place, so the table is rebuilt
    inside the caller's transaction.  Every row (including acknowledged flags,
    insertion order, payload and envelope snapshots) is copied unchanged before
    the old table is replaced and the standard indexes are recreated.
    """
    old_sequence: Optional[int] = None
    try:
        sequence_row = connection.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'reading_event_journal'"
        ).fetchone()
        if sequence_row is not None:
            old_sequence = int(sequence_row[0])
    except (sqlite3.Error, TypeError, ValueError):
        old_sequence = None

    connection.execute(f"DROP TABLE IF EXISTS {_MIGRATION_TABLE}")
    connection.execute(_MIGRATION_CREATE_TABLE)
    connection.execute(
        f"""
        INSERT INTO {_MIGRATION_TABLE}
            (insertion_id, event_id, session_id, profile_id, seq, kind,
             occurred_at, payload_json, envelope_json, acknowledged)
        SELECT insertion_id, event_id, session_id, profile_id, seq, kind,
               occurred_at, payload_json, envelope_json, acknowledged
          FROM reading_event_journal
        ORDER BY insertion_id ASC
        """
    )
    connection.execute("DROP TABLE reading_event_journal")
    connection.execute(
        f"ALTER TABLE {_MIGRATION_TABLE} RENAME TO reading_event_journal"
    )
    if old_sequence is not None:
        try:
            updated = connection.execute(
                "UPDATE sqlite_sequence SET seq = ? "
                "WHERE name = 'reading_event_journal' AND seq < ?",
                (old_sequence, old_sequence),
            )
            if updated.rowcount == 0:
                exists = connection.execute(
                    "SELECT 1 FROM sqlite_sequence "
                    "WHERE name = 'reading_event_journal'"
                ).fetchone()
                if exists is None:
                    connection.execute(
                        "INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                        ("reading_event_journal", old_sequence),
                    )
        except sqlite3.Error:
            pass


def _initialize_schema(connection: sqlite3.Connection) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'table' AND name = 'reading_event_journal'"
        ).fetchone()
        if row is not None and "coverage" not in (row["sql"] or "").lower():
            _migrate_legacy_schema(connection)
        for statement in _SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute("COMMIT")
    except BaseException:
        try:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


class ReadingJournal:
    """SQLite-backed durable journal of reading-event wire envelopes.

    A new connection is opened for every file-backed operation, so another
    instance (or process) may safely use the same database between calls.
    All mutating operations use ``BEGIN IMMEDIATE`` and explicit commit or
    rollback.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        id_factory: Optional[Callable[[], str]] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        try:
            raw_path = os.fspath(path)
        except TypeError as exc:
            raise ValueError("path must be a filesystem path") from exc
        if isinstance(raw_path, bytes):
            raw_path = os.fsdecode(raw_path)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("path must be a non-empty filesystem path")

        if id_factory is None:
            id_factory = _default_id_factory
        if clock is None:
            clock = _default_clock
        if not callable(id_factory):
            raise ReadingEventValidationError("id_factory must be callable")
        if not callable(clock):
            raise ReadingEventValidationError("clock must be callable")

        self.path = raw_path
        self._database = raw_path
        self._id_factory = id_factory
        self._clock = clock
        self._anchor: Optional[sqlite3.Connection] = None
        self._lock = threading.RLock()

        if raw_path == ":memory:":
            self._anchor = self._new_connection()
            try:
                _initialize_schema(self._anchor)
            except BaseException:
                self._anchor.close()
                self._anchor = None
                raise
            return

        parent = os.path.dirname(os.path.abspath(raw_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        connection = self._new_connection()
        try:
            _initialize_schema(connection)
        finally:
            connection.close()

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------
    def _new_connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self._database,
            timeout=_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        return connection

    def _connect(self) -> sqlite3.Connection:
        if self._anchor is not None:
            return self._anchor
        if self._database == ":memory:":
            raise ReadingJournalValidationError(
                "the in-memory ReadingJournal has been closed"
            )
        return self._new_connection()

    def _disconnect(self, connection: sqlite3.Connection) -> None:
        if connection is not self._anchor:
            connection.close()

    def close(self) -> None:
        """Close the journal.  Safe to call more than once."""
        with self._lock:
            anchor = self._anchor
            if anchor is not None:
                self._anchor = None
                anchor.close()

    def __enter__(self) -> "ReadingJournal":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _rollback_quietly(self, connection: sqlite3.Connection) -> None:
        try:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
        except sqlite3.Error:
            # Preserve the original exception if rollback itself fails.
            pass

    def _insert_event(
        self, connection: sqlite3.Connection, event: Dict[str, Any]
    ) -> None:
        existing = connection.execute(
            "SELECT session_id, seq FROM reading_event_journal WHERE event_id = ?",
            (event["event_id"],),
        ).fetchone()
        if existing is not None:
            raise ReadingJournalConflictError(
                f"event_id {event['event_id']!r} is already used by an "
                "existing event"
            )

        sequence_owner = connection.execute(
            "SELECT event_id FROM reading_event_journal "
            "WHERE session_id = ? AND seq = ?",
            (event["session_id"], event["seq"]),
        ).fetchone()
        if sequence_owner is not None:
            raise ReadingJournalConflictError(
                f"session {event['session_id']!r} seq {event['seq']} is "
                f"already used by event {sequence_owner['event_id']!r}"
            )

        try:
            connection.execute(
                """
                INSERT INTO reading_event_journal
                    (event_id, session_id, profile_id, seq, kind,
                     occurred_at, payload_json, envelope_json, acknowledged)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    event["event_id"],
                    event["session_id"],
                    event["profile_id"],
                    event["seq"],
                    event["kind"],
                    event["occurred_at"],
                    _canonical_json(event["payload"]),
                    _envelope_json(event),
                ),
            )
        except sqlite3.IntegrityError as exc:
            # The explicit checks above run under BEGIN IMMEDIATE; this
            # fallback still guarantees conflicts never surface raw.
            raise ReadingJournalConflictError(
                f"conflicting event identity: {exc}"
            ) from exc

    def _reconstruct_builder(
        self,
        profile_id: str,
        session_id: str,
        rows: List[sqlite3.Row],
    ) -> ReadingEventBuilder:
        """Replay stored envelopes into a builder without touching live I/O."""
        state = {"index": 0, "live": False}

        def replay_id_factory() -> str:
            if state["live"]:
                return self._id_factory()
            return rows[state["index"]]["event_id"]

        def replay_clock() -> datetime:
            if state["live"]:
                return self._clock()
            return _parse_stored_timestamp(rows[state["index"]]["occurred_at"])

        builder = ReadingEventBuilder(
            profile_id,
            session_id,
            id_factory=replay_id_factory,
            clock=replay_clock,
        )
        for index, row in enumerate(rows):
            state["index"] = index
            kind = row["kind"]
            payload = json.loads(row["payload_json"])
            if kind == "started":
                builder.started(
                    payload["pack_id"],
                    payload.get("assignment_id"),
                    family_delivery_id=payload.get("family_delivery_id"),
                )
            elif kind == "progress":
                builder.progress(
                    payload["segment_id"],
                    payload["offset_ms"],
                    payload["effective_ms"],
                )
            elif kind == "coverage":
                builder.coverage(
                    payload["segment_id"],
                    payload["start_ms"],
                    payload["end_ms"],
                )
            elif kind == "question":
                builder.question()
            elif kind == "ended":
                builder.ended(
                    payload["segment_id"],
                    payload["offset_ms"],
                    payload["effective_ms"],
                )
            else:
                raise ReadingJournalStateError(
                    f"stored event has unknown kind: {kind!r}"
                )
        state["live"] = True
        return builder

    # ------------------------------------------------------------------
    # Mutating API
    # ------------------------------------------------------------------
    def started(
        self,
        profile_id: str,
        session_id: str,
        pack_id: str,
        assignment_id: Optional[str] = None,
        *,
        family_delivery_id: Optional[str] = None,
        local_grant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create the initial ``started`` event for a new session.

        The optional source identifiers ``assignment_id`` and
        ``family_delivery_id`` are mutually exclusive.  A session's source is
        fixed by its single ``started`` event and is preserved across reopen
        and replay.
        """
        valid_profile_id = _validate_id(profile_id, "profile_id")
        valid_session_id = _validate_id(session_id, "session_id")
        if local_grant_id is not None:
            local_grant_id = _validate_id(local_grant_id, "local_grant_id")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    existing = connection.execute(
                        "SELECT 1 FROM reading_event_journal "
                        "WHERE session_id = ? LIMIT 1",
                        (valid_session_id,),
                    ).fetchone()
                    if existing is not None:
                        raise ReadingJournalStateError(
                            "started may only be emitted once per session"
                        )

                    builder = ReadingEventBuilder(
                        valid_profile_id,
                        valid_session_id,
                        id_factory=self._id_factory,
                        clock=self._clock,
                    )
                    event = builder.started(
                        pack_id,
                        assignment_id,
                        family_delivery_id=family_delivery_id,
                    )
                    self._insert_event(connection, event)
                    if local_grant_id is not None:
                        connection.execute("INSERT INTO reading_session_authorizations VALUES (?, ?)",
                                           (valid_session_id, local_grant_id))
                    connection.execute("COMMIT")
                    return event
                except BaseException:
                    self._rollback_quietly(connection)
                    raise
            finally:
                self._disconnect(connection)

    def _append(
        self,
        session_id: str,
        emit: Callable[[ReadingEventBuilder], Dict[str, Any]],
    ) -> Dict[str, Any]:
        valid_session_id = _validate_id(session_id, "session_id")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    rows = connection.execute(
                        """
                        SELECT event_id, session_id, profile_id, seq, kind,
                               occurred_at, payload_json
                        FROM reading_event_journal
                        WHERE session_id = ?
                        ORDER BY seq ASC
                        """,
                        (valid_session_id,),
                    ).fetchall()
                    if not rows:
                        raise ReadingJournalStateError(
                            f"unknown session_id: {valid_session_id!r}"
                        )

                    profile_id = rows[0]["profile_id"]
                    builder = self._reconstruct_builder(
                        profile_id, valid_session_id, rows
                    )
                    event = emit(builder)
                    self._insert_event(connection, event)
                    connection.execute("COMMIT")
                    return event
                except BaseException:
                    self._rollback_quietly(connection)
                    raise
            finally:
                self._disconnect(connection)

    def progress(
        self,
        session_id: str,
        segment_id: str,
        offset_ms: int,
        effective_ms: int,
    ) -> Dict[str, Any]:
        """Append a ``progress`` event for an existing open session."""
        return self._append(
            session_id,
            lambda builder: builder.progress(
                segment_id, offset_ms, effective_ms
            ),
        )

    def coverage(
        self,
        session_id: str,
        segment_id: str,
        start_ms: int,
        end_ms: int,
    ) -> Dict[str, Any]:
        """Append a segment-relative ``coverage`` interval for a session."""
        return self._append(
            session_id,
            lambda builder: builder.coverage(
                segment_id, start_ms, end_ms
            ),
        )

    def question(self, session_id: str) -> Dict[str, Any]:
        """Append a text-free ``question`` marker for an existing session."""
        return self._append(session_id, lambda builder: builder.question())

    def ended(
        self,
        session_id: str,
        segment_id: str,
        offset_ms: int,
        effective_ms: int,
    ) -> Dict[str, Any]:
        """Append the terminal ``ended`` event for an existing session."""
        return self._append(
            session_id,
            lambda builder: builder.ended(segment_id, offset_ms, effective_ms),
        )

    # ------------------------------------------------------------------
    # Outbox acknowledgement and reads
    # ------------------------------------------------------------------
    def pending(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Return unacknowledged envelopes in insertion order.

        Every call returns freshly decoded dictionaries so callers cannot
        mutate stored history.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ReadingJournalValidationError(
                "limit must be a nonnegative integer"
            )
        with self._lock:
            connection = self._connect()
            try:
                rows = connection.execute(
                    """
                    SELECT envelope_json
                    FROM reading_event_journal
                    WHERE acknowledged = 0
                    ORDER BY insertion_id ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            finally:
                self._disconnect(connection)
        return [json.loads(row["envelope_json"]) for row in rows]

    def pending_with_origins(self, after=0, limit=100):
        """Page pending envelopes with their immutable session start payload.

        The start may already be acknowledged. The local insertion cursor is
        for scanning only and is never sent to the server.
        """
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise ReadingJournalValidationError("invalid pending page")
        with self._lock:
            connection = self._connect()
            try:
                rows = connection.execute("""
                    SELECT e.insertion_id, e.envelope_json, s.payload_json, a.grant_id
                      FROM reading_event_journal e
                      JOIN reading_event_journal s ON s.session_id=e.session_id
                       AND s.profile_id=e.profile_id AND s.kind='started'
                      LEFT JOIN reading_session_authorizations a ON a.session_id=e.session_id
                     WHERE e.acknowledged=0 AND e.insertion_id>?
                     ORDER BY e.insertion_id LIMIT ?
                """, (after, limit)).fetchall()
            finally:
                self._disconnect(connection)
        return [(row["insertion_id"], json.loads(row["envelope_json"]),
                 json.loads(row["payload_json"]), row["grant_id"]) for row in rows]

    def acknowledge(self, event_id: str) -> bool:
        """Mark one exact event id as acknowledged.

        Returns ``True`` when the event exists (including when it was already
        acknowledged) and ``False`` for an unknown id.  The row, its
        envelope, and its deduplication keys are never deleted.
        """
        valid_event_id = _validate_id(event_id, "event_id")
        with self._lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    row = connection.execute(
                        "SELECT acknowledged FROM reading_event_journal "
                        "WHERE event_id = ?",
                        (valid_event_id,),
                    ).fetchone()
                    if row is None:
                        connection.execute("ROLLBACK")
                        return False
                    if not row["acknowledged"]:
                        connection.execute(
                            "UPDATE reading_event_journal "
                            "SET acknowledged = 1 WHERE event_id = ?",
                            (valid_event_id,),
                        )
                    connection.execute("COMMIT")
                    return True
                except BaseException:
                    self._rollback_quietly(connection)
                    raise
            finally:
                self._disconnect(connection)
