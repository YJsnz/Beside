"""Local persistence for unanswered reader-dialogue questions (R03-01).

The caller is responsible for deciding that a question is in the current
reading scene *and* that retrieval found no answer.  This module only persists
such an explicit question using the standard-library ``sqlite3`` driver.

Only the six explicit identity/content fields are stored (plus local status
and timestamps).  A pending question may additionally store an explicit upload
context (``profile_id``, ``pack_id`` and optional ``assignment_id``) in a
separate table keyed by the original ``event_id``.  No network, model, or
audio data is involved.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional


STATUS_PENDING = "pending"
STATUS_CONFIRMED = "confirmed"

_SELECT_COLUMNS = (
    "SELECT event_id, child_id, book_id, edition_id, segment_id, question, "
    "status, created_at, confirmed_at FROM pending_questions"
)

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS pending_questions (
    event_id TEXT PRIMARY KEY NOT NULL,
    child_id TEXT NOT NULL,
    book_id TEXT NOT NULL,
    edition_id TEXT NOT NULL,
    segment_id TEXT NOT NULL,
    question TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed')),
    created_at TEXT NOT NULL,
    confirmed_at TEXT,
    CHECK (
        (status = 'pending' AND confirmed_at IS NULL)
        OR (status = 'confirmed' AND confirmed_at IS NOT NULL)
    )
)
"""

_CREATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_pending_questions_scope
ON pending_questions (child_id, book_id, edition_id, segment_id, status)
"""

_CREATE_CONTEXT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS pending_question_upload_contexts (
    event_id TEXT PRIMARY KEY NOT NULL,
    profile_id TEXT NOT NULL,
    pack_id TEXT NOT NULL,
    assignment_id TEXT,
    family_delivery_id TEXT,
    local_grant_id TEXT,
    teacher_grant_id TEXT,
    FOREIGN KEY (event_id) REFERENCES pending_questions (event_id)
)
"""

_SELECT_CONTEXT_SQL = (
    "SELECT profile_id, pack_id, assignment_id, family_delivery_id, local_grant_id, teacher_grant_id "
    "FROM pending_question_upload_contexts WHERE event_id = ?"
)

_SELECT_UPLOAD_CONTEXT_SQL = (
    "SELECT q.child_id, q.book_id, q.edition_id, q.segment_id, "
    "c.profile_id, c.pack_id, c.assignment_id, c.family_delivery_id, c.local_grant_id, c.teacher_grant_id "
    "FROM pending_questions AS q "
    "JOIN pending_question_upload_contexts AS c ON c.event_id = q.event_id "
    "WHERE q.event_id = ?"
)

_UPLOAD_CONTEXT_FIELDS = frozenset(
    ("profile_id", "pack_id", "assignment_id", "family_delivery_id", "local_grant_id", "teacher_grant_id")
)


class PendingQuestionError(Exception):
    """Base error for pending-question persistence."""


class InvalidPendingQuestionError(PendingQuestionError, ValueError):
    """Raised when a required explicit input is missing or invalid."""


# A descriptive alias for callers that prefer the "validation" wording.
PendingQuestionValidationError = InvalidPendingQuestionError


class PendingQuestionConflictError(PendingQuestionError, ValueError):
    """Raised when an event id is reused with different content."""

    def __init__(self, event_id: str, message: Optional[str] = None) -> None:
        self.event_id = event_id
        super().__init__(
            message
            or (
                "pending question already exists with different content "
                f"for event_id={event_id!r}"
            )
        )


class PendingQuestionNotFoundError(PendingQuestionError, LookupError):
    """Raised when confirmation targets an event id that is not stored."""

    def __init__(self, event_id: str, message: Optional[str] = None) -> None:
        self.event_id = event_id
        super().__init__(message or f"pending question not found: {event_id!r}")


@dataclass(frozen=True)
class PendingQuestion:
    """A persisted in-scope retrieval-miss question awaiting delivery."""

    event_id: str
    child_id: str
    book_id: str
    edition_id: str
    segment_id: str
    question: str
    status: str = STATUS_PENDING
    created_at: str = ""
    confirmed_at: Optional[str] = None

    @property
    def is_pending(self) -> bool:
        return self.status == STATUS_PENDING

    @property
    def is_confirmed(self) -> bool:
        return self.status == STATUS_CONFIRMED


def _validate_required_text(field_name: str, value: object) -> str:
    if not isinstance(value, str):
        raise InvalidPendingQuestionError(f"{field_name} must be a non-empty string")
    if not value.strip():
        raise InvalidPendingQuestionError(f"{field_name} must not be empty or blank")
    return value


def _validate_upload_context(
    upload_context: object,
) -> Optional[tuple[str, str, Optional[str], Optional[str], Optional[str]]]:
    """Validate and normalize an upload context, preserving ``None``."""

    if upload_context is None:
        return None
    if not isinstance(upload_context, Mapping):
        raise InvalidPendingQuestionError(
            "upload_context must be a mapping containing profile_id and pack_id"
        )

    unknown_fields = set(upload_context.keys()) - _UPLOAD_CONTEXT_FIELDS
    if unknown_fields:
        names = ", ".join(sorted(str(name) for name in unknown_fields))
        raise InvalidPendingQuestionError(
            f"upload_context contains unexpected field(s): {names}"
        )
    for required in ("profile_id", "pack_id"):
        if required not in upload_context:
            raise InvalidPendingQuestionError(
                f"upload_context.{required} is required"
            )

    profile_id = _validate_required_text(
        "upload_context.profile_id", upload_context["profile_id"]
    )
    pack_id = _validate_required_text(
        "upload_context.pack_id", upload_context["pack_id"]
    )
    assignment_id = upload_context.get("assignment_id")
    if assignment_id is not None:
        assignment_id = _validate_required_text(
            "upload_context.assignment_id", assignment_id
        )
    family_delivery_id = upload_context.get("family_delivery_id")
    if family_delivery_id is not None:
        family_delivery_id = _validate_required_text(
            "upload_context.family_delivery_id", family_delivery_id
        )
    if assignment_id is not None and family_delivery_id is not None:
        raise InvalidPendingQuestionError("reading sources are mutually exclusive")
    local_grant_id = upload_context.get("local_grant_id")
    if local_grant_id is not None:
        local_grant_id = _validate_required_text("upload_context.local_grant_id", local_grant_id)
        if len(local_grant_id) > 128 or any(not 0x21 <= ord(c) <= 0x7e for c in local_grant_id):
            raise InvalidPendingQuestionError("invalid local_grant_id")
    teacher_grant_id = upload_context.get("teacher_grant_id")
    if teacher_grant_id is not None:
        teacher_grant_id = _validate_required_text("upload_context.teacher_grant_id", teacher_grant_id)
        if assignment_id is None or len(teacher_grant_id) > 128 or any(not 0x21 <= ord(c) <= 0x7e for c in teacher_grant_id):
            raise InvalidPendingQuestionError("invalid teacher_grant_id")
    return profile_id, pack_id, assignment_id, family_delivery_id, local_grant_id, teacher_grant_id


def _context_tuple(row: Optional[sqlite3.Row]) -> Optional[tuple]:
    if row is None:
        return None
    return (row["profile_id"], row["pack_id"], row["assignment_id"],
            row["family_delivery_id"], row["local_grant_id"], row["teacher_grant_id"])


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _row_to_question(row: sqlite3.Row) -> PendingQuestion:
    return PendingQuestion(
        event_id=row["event_id"],
        child_id=row["child_id"],
        book_id=row["book_id"],
        edition_id=row["edition_id"],
        segment_id=row["segment_id"],
        question=row["question"],
        status=row["status"],
        created_at=row["created_at"],
        confirmed_at=row["confirmed_at"],
    )


class GrantBoundPendingStore:
    """Attach the current local grant to every question from one reading session."""

    def __init__(self, store, grant_id, teacher_grant_id=None):
        self.store = store
        self.grant_id = _validate_required_text("local_grant_id", grant_id)
        self.teacher_grant_id = teacher_grant_id

    def enqueue(self, *args, **kwargs):
        context = dict(kwargs.get("upload_context") or {})
        if "local_grant_id" in context and context["local_grant_id"] != self.grant_id:
            raise InvalidPendingQuestionError("conflicting local grant")
        context["local_grant_id"] = self.grant_id
        if self.teacher_grant_id is not None:
            context["teacher_grant_id"] = self.teacher_grant_id
        kwargs["upload_context"] = context
        return self.store.enqueue(*args, **kwargs)


class PendingQuestionStore:
    """SQLite-backed pending-question store.

    Every operation commits in its own explicit transaction.  Enqueue and
    confirm are idempotent: re-enqueueing the same event id with identical
    content is a no-op (including after confirmation), while re-enqueueing it
    with different content raises :class:`PendingQuestionConflictError`.
    """

    def __init__(self, db_path: os.PathLike | str) -> None:
        try:
            path = os.fspath(db_path)
        except TypeError as exc:
            raise TypeError("db_path must be a string or path-like object") from exc
        if not isinstance(path, str):
            raise TypeError("db_path must resolve to a string path")
        if not path.strip():
            raise ValueError("db_path must not be empty")

        self._db_path = path
        self._is_memory = path == ":memory:"
        self._lock = threading.RLock()
        self._closed = False
        self._memory_connection: Optional[sqlite3.Connection] = None

        if not self._is_memory:
            parent = os.path.dirname(os.path.abspath(path))
            if parent:
                os.makedirs(parent, exist_ok=True)
        else:
            self._memory_connection = self._open_connection()

        try:
            self._ensure_schema()
        except BaseException:
            if self._memory_connection is not None:
                self._memory_connection.close()
                self._memory_connection = None
            raise

    # ------------------------------------------------------------------ setup
    def _open_connection(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self._db_path,
            isolation_level=None,
            timeout=5.0,
            check_same_thread=False,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _acquire_connection(self) -> tuple[sqlite3.Connection, bool]:
        if self._closed:
            raise PendingQuestionError("pending question store is closed")
        if self._memory_connection is not None:
            return self._memory_connection, False
        return self._open_connection(), True

    def _ensure_schema(self) -> None:
        connection, owns_connection = self._acquire_connection()
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(_CREATE_TABLE_SQL)
            connection.execute(_CREATE_INDEX_SQL)
            connection.execute(_CREATE_CONTEXT_TABLE_SQL)
            columns = {row["name"] for row in connection.execute(
                "PRAGMA table_info(pending_question_upload_contexts)")}
            if "family_delivery_id" not in columns:
                connection.execute("ALTER TABLE pending_question_upload_contexts ADD COLUMN family_delivery_id TEXT")
            if "local_grant_id" not in columns:
                connection.execute("ALTER TABLE pending_question_upload_contexts ADD COLUMN local_grant_id TEXT")
            if "teacher_grant_id" not in columns:
                connection.execute("ALTER TABLE pending_question_upload_contexts ADD COLUMN teacher_grant_id TEXT")
            connection.commit()
        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            if owns_connection:
                connection.close()

    # --------------------------------------------------------------- lifecycle
    def close(self) -> None:
        """Close local resources; safe to call more than once."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._memory_connection is not None:
                self._memory_connection.close()
                self._memory_connection = None

    def __enter__(self) -> "PendingQuestionStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ---------------------------------------------------------------- mutations
    def enqueue(
        self,
        event_id: str,
        child_id: str,
        book_id: str,
        edition_id: str,
        segment_id: str,
        question: str,
        upload_context: Optional[Mapping[str, Any]] = None,
    ) -> PendingQuestion:
        """Persist one explicitly confirmed in-scene retrieval miss.

        The same ``event_id`` with identical fields and an identical upload
        context (including both having no context) is a no-op and returns the
        existing record, even if it has already been confirmed.  Reusing the
        id with any different field or context raises
        ``PendingQuestionConflictError``; an old record without context is
        never backfilled with a guessed identity.
        """

        _validate_required_text("event_id", event_id)
        _validate_required_text("child_id", child_id)
        _validate_required_text("book_id", book_id)
        _validate_required_text("edition_id", edition_id)
        _validate_required_text("segment_id", segment_id)
        _validate_required_text("question", question)
        validated_context = _validate_upload_context(upload_context)

        with self._lock:
            connection, owns_connection = self._acquire_connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing_row = connection.execute(
                    _SELECT_COLUMNS + " WHERE event_id = ?", (event_id,)
                ).fetchone()

                if existing_row is not None:
                    existing = _row_to_question(existing_row)
                    existing_context = _context_tuple(
                        connection.execute(
                            _SELECT_CONTEXT_SQL, (event_id,)
                        ).fetchone()
                    )
                    if (
                        existing.child_id == child_id
                        and existing.book_id == book_id
                        and existing.edition_id == edition_id
                        and existing.segment_id == segment_id
                        and existing.question == question
                        and existing_context == validated_context
                    ):
                        connection.rollback()
                        return existing
                    connection.rollback()
                    raise PendingQuestionConflictError(event_id)

                created_at = _utc_now()
                connection.execute(
                    "INSERT INTO pending_questions ("
                    "event_id, child_id, book_id, edition_id, segment_id, "
                    "question, status, created_at, confirmed_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                    (
                        event_id,
                        child_id,
                        book_id,
                        edition_id,
                        segment_id,
                        question,
                        STATUS_PENDING,
                        created_at,
                    ),
                )
                if validated_context is not None:
                    profile_id, pack_id, assignment_id, family_delivery_id, local_grant_id, teacher_grant_id = validated_context
                    connection.execute(
                        "INSERT INTO pending_question_upload_contexts ("
                        "event_id, profile_id, pack_id, assignment_id, family_delivery_id, local_grant_id, teacher_grant_id"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (event_id, profile_id, pack_id, assignment_id, family_delivery_id, local_grant_id, teacher_grant_id),
                    )
                inserted_row = connection.execute(
                    _SELECT_COLUMNS + " WHERE event_id = ?", (event_id,)
                ).fetchone()
                connection.commit()
                return _row_to_question(inserted_row)
            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                if owns_connection:
                    connection.close()

    def confirm(self, event_id: str) -> bool:
        """Mark a stored question confirmed by its event id.

        Returns ``True`` only when this call changed the state from pending to
        confirmed.  Repeated confirmation is an idempotent no-op returning
        ``False`` and preserving the original confirmation timestamp.
        """

        _validate_required_text("event_id", event_id)

        with self._lock:
            connection, owns_connection = self._acquire_connection()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing_row = connection.execute(
                    _SELECT_COLUMNS + " WHERE event_id = ?", (event_id,)
                ).fetchone()
                if existing_row is None:
                    connection.rollback()
                    raise PendingQuestionNotFoundError(event_id)
                if existing_row["status"] == STATUS_CONFIRMED:
                    connection.rollback()
                    return False

                confirmed_at = _utc_now()
                cursor = connection.execute(
                    "UPDATE pending_questions "
                    "SET status = ?, confirmed_at = ? "
                    "WHERE event_id = ? AND status = ?",
                    (STATUS_CONFIRMED, confirmed_at, event_id, STATUS_PENDING),
                )
                if cursor.rowcount != 1:
                    connection.rollback()
                    raise PendingQuestionError(
                        f"failed to confirm pending question {event_id!r}"
                    )
                connection.commit()
                return True
            except BaseException:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                if owns_connection:
                    connection.close()

    # ------------------------------------------------------------------- reads
    def pending_watermark(self):
        with self._lock:
            connection, owns_connection = self._acquire_connection()
            try:
                row = connection.execute(
                    "SELECT coalesce(max(rowid), 0), count(*) FROM pending_questions WHERE status=?",
                    (STATUS_PENDING,)).fetchone()
                return row[0], row[1]
            finally:
                if owns_connection:
                    connection.close()

    def pending_page(self, after, through, limit=100):
        if (type(after) is not int or type(through) is not int or not 0 <= after <= through
                or type(limit) is not int or not 1 <= limit <= 100):
            raise ValueError("invalid pending page")
        with self._lock:
            connection, owns_connection = self._acquire_connection()
            try:
                rows = connection.execute(
                    "SELECT rowid AS cursor, event_id, child_id, book_id, edition_id, segment_id, "
                    "question, status, created_at, confirmed_at FROM pending_questions "
                    "WHERE status=? AND rowid>? AND rowid<=? ORDER BY rowid LIMIT ?",
                    (STATUS_PENDING, after, through, limit)).fetchall()
                return tuple((row["cursor"], _row_to_question(row)) for row in rows)
            finally:
                if owns_connection:
                    connection.close()

    def list_pending(
        self,
        child_id: str,
        book_id: str,
        edition_id: str,
        segment_id: str,
    ) -> List[PendingQuestion]:
        """Return pending questions for exactly one identity scope, FIFO."""

        _validate_required_text("child_id", child_id)
        _validate_required_text("book_id", book_id)
        _validate_required_text("edition_id", edition_id)
        _validate_required_text("segment_id", segment_id)

        with self._lock:
            connection, owns_connection = self._acquire_connection()
            try:
                rows = connection.execute(
                    _SELECT_COLUMNS
                    + " WHERE child_id = ? AND book_id = ? AND edition_id = ?"
                    + " AND segment_id = ? AND status = ? ORDER BY rowid ASC",
                    (
                        child_id,
                        book_id,
                        edition_id,
                        segment_id,
                        STATUS_PENDING,
                    ),
                ).fetchall()
                return [_row_to_question(row) for row in rows]
            finally:
                if owns_connection:
                    connection.close()

    def get(self, event_id: str) -> Optional[PendingQuestion]:
        """Return one stored question by event id, or ``None`` if absent."""

        _validate_required_text("event_id", event_id)

        with self._lock:
            connection, owns_connection = self._acquire_connection()
            try:
                row = connection.execute(
                    _SELECT_COLUMNS + " WHERE event_id = ?", (event_id,)
                ).fetchone()
                return None if row is None else _row_to_question(row)
            finally:
                if owns_connection:
                    connection.close()

    def get_upload_context(self, event_id: str) -> Optional[Dict[str, Any]]:
        """Return the persisted upload context for ``event_id``, or ``None``.

        The returned mapping contains ``child_id``, ``book_id``, ``edition_id``,
        ``segment_id``, ``profile_id``, ``pack_id`` and ``assignment_id`` and
        is suitable for use as the upload client's ``context_resolver``.
        Legacy records without a stored context, and unknown event ids, return
        ``None``; no identity is inferred.
        """

        _validate_required_text("event_id", event_id)

        with self._lock:
            connection, owns_connection = self._acquire_connection()
            try:
                row = connection.execute(
                    _SELECT_UPLOAD_CONTEXT_SQL, (event_id,)
                ).fetchone()
                if row is None:
                    return None
                context = {
                    "child_id": row["child_id"],
                    "book_id": row["book_id"],
                    "edition_id": row["edition_id"],
                    "segment_id": row["segment_id"],
                    "profile_id": row["profile_id"],
                    "pack_id": row["pack_id"],
                    "assignment_id": row["assignment_id"],
                }
                if row["family_delivery_id"] is not None:
                    context["family_delivery_id"] = row["family_delivery_id"]
                if row["local_grant_id"] is not None:
                    context["local_grant_id"] = row["local_grant_id"]
                if row["teacher_grant_id"] is not None:
                    context["teacher_grant_id"] = row["teacher_grant_id"]
                return context
            finally:
                if owns_connection:
                    connection.close()

    # Common verbosity-friendly aliases.
    get_by_event_id = get
    list_pending_questions = list_pending
    confirm_pending = confirm


__all__ = [
    "InvalidPendingQuestionError",
    "PendingQuestion",
    "PendingQuestionConflictError",
    "PendingQuestionError",
    "PendingQuestionNotFoundError",
    "PendingQuestionStore",
    "PendingQuestionValidationError",
    "STATUS_CONFIRMED",
    "STATUS_PENDING",
]
