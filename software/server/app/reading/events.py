"""SYNC-02/SYNC-03 reading event ingestion and session summaries.

The public entry point is :func:`receive_batch`.  It receives an already
authenticated ``device_id`` and a bounded batch of reading events, and returns
one status dictionary per event.  Each event is processed in its own
transaction on an autocommit connection so that a rejected event cannot leave
behind a partially created reading session.  After a newly accepted event the
session summary is replayed deterministically from stored events in the same
transaction while the session row is locked.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from .summary import replay_events

MAX_BATCH_SIZE = 100
MAX_ID_LENGTH = 128
MAX_SEQ = 2_147_483_647
MAX_MS = 2_147_483_647
MAX_TIMESTAMP_LENGTH = 64

_KINDS = frozenset(("started", "progress", "ended", "question"))

_ENVELOPE_KEYS = frozenset(
    (
        "event_id",
        "session_id",
        "profile_id",
        "seq",
        "kind",
        "occurred_at",
        "payload",
    )
)
_STARTED_KEYS = frozenset(("pack_id", "assignment_id"))
_PROGRESS_KEYS = frozenset(("segment_id", "offset_ms", "effective_ms"))

# Opaque service-issued IDs: printable, non-whitespace ASCII, length bounded.
_SAFE_ID = re.compile(r"^[\x21-\x7e]{1,128}$")


class _EventOutcome(Exception):
    """Internal sentinel used to roll back a per-event transaction."""

    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


def _is_safe_id(value) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


def _parse_occurred_at(value):
    """Return a timezone-aware UTC datetime, or None if invalid."""
    if type(value) is not str:
        return None
    if not value or len(value) > MAX_TIMESTAMP_LENGTH:
        return None
    if value != value.strip():
        return None
    text = value
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _as_utc(value):
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return None
    try:
        return value.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _canonical_json(value):
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return None


def _validate_event(raw):
    """Validate and normalize one event envelope.

    Returns a normalized dictionary, or None when the event is invalid.
    """
    if not isinstance(raw, dict):
        return None
    if set(raw.keys()) != _ENVELOPE_KEYS:
        return None

    event_id = raw["event_id"]
    session_id = raw["session_id"]
    profile_id = raw["profile_id"]
    if not _is_safe_id(event_id):
        return None
    if not _is_safe_id(session_id):
        return None
    if not _is_safe_id(profile_id):
        return None

    seq = raw["seq"]
    if type(seq) is not int or seq < 1 or seq > MAX_SEQ:
        return None

    kind = raw["kind"]
    if type(kind) is not str or kind not in _KINDS:
        return None

    occurred_at = _parse_occurred_at(raw["occurred_at"])
    if occurred_at is None:
        return None

    payload = raw["payload"]
    if not isinstance(payload, dict):
        return None

    if kind == "started":
        if seq != 1:
            return None
        keys = set(payload.keys())
        if not keys <= _STARTED_KEYS or "pack_id" not in keys:
            return None
        pack_id = payload["pack_id"]
        if not _is_safe_id(pack_id):
            return None
        normalized_payload = {"pack_id": pack_id}
        if "assignment_id" in payload:
            assignment_id = payload["assignment_id"]
            if not _is_safe_id(assignment_id):
                return None
            normalized_payload["assignment_id"] = assignment_id
    elif kind in ("progress", "ended"):
        if seq <= 1 or seq > MAX_SEQ:
            return None
        if set(payload.keys()) != _PROGRESS_KEYS:
            return None
        segment_id = payload["segment_id"]
        if not _is_safe_id(segment_id):
            return None
        offset_ms = payload["offset_ms"]
        effective_ms = payload["effective_ms"]
        if type(offset_ms) is not int or type(effective_ms) is not int:
            return None
        if offset_ms < 0 or effective_ms < 0:
            return None
        if offset_ms > MAX_MS or effective_ms > MAX_MS:
            return None
        normalized_payload = {
            "segment_id": segment_id,
            "offset_ms": offset_ms,
            "effective_ms": effective_ms,
        }
    else:  # question
        if seq <= 1 or seq > MAX_SEQ:
            return None
        if set(payload.keys()) != set():
            return None
        normalized_payload = {}

    return {
        "event_id": event_id,
        "session_id": session_id,
        "profile_id": profile_id,
        "seq": seq,
        "kind": kind,
        "occurred_at": occurred_at,
        "payload": normalized_payload,
    }


def _result_event_id(raw):
    if isinstance(raw, dict):
        candidate = raw.get("event_id")
        if _is_safe_id(candidate):
            return candidate
    return None


def receive_batch(
    conn,
    device_id,
    events,
    *,
    allow_free_pack=None,
    credential_id=None,
):
    """Process a bounded batch of reading events.

    ``device_id`` and the optional trusted ``credential_id`` must come from
    authentication, never from an event body.  When ``credential_id`` is
    supplied, its credential/device/binding state is rechecked inside every
    event transaction after the active context lock, so a credential revoked
    between authentication and insertion cannot be used to write events.
    The connection must be in autocommit mode; each event uses its own
    transaction block.
    """
    if getattr(conn, "autocommit", None) is not True:
        raise ValueError("receive_batch requires an autocommit connection")
    if not _is_safe_id(device_id):
        raise ValueError("invalid device_id")
    if not isinstance(events, (list, tuple)):
        raise ValueError("events must be a list")
    if len(events) > MAX_BATCH_SIZE:
        raise ValueError("batch exceeds maximum size")
    if allow_free_pack is not None and not callable(allow_free_pack):
        raise ValueError("allow_free_pack must be callable")
    if credential_id is not None and not _is_safe_id(credential_id):
        raise ValueError("invalid credential_id")

    results = []
    for raw in events:
        event = _validate_event(raw)
        if event is None:
            results.append(
                {"event_id": _result_event_id(raw), "status": "invalid"}
            )
            continue
        status = _process_event(
            conn, device_id, event, allow_free_pack, credential_id
        )
        results.append({"event_id": event["event_id"], "status": status})
    return results


def _process_event(conn, device_id, event, allow_free_pack, credential_id=None):
    try:
        with conn.transaction():
            return _process_event_tx(
                conn, device_id, event, allow_free_pack, credential_id
            )
    except _EventOutcome as outcome:
        return outcome.status
    except Exception as exc:
        # Fail closed and keep the batch alive.  No event details are logged.
        sqlstate = getattr(exc, "sqlstate", None)
        if sqlstate == "23514":
            return "forbidden"
        if sqlstate == "23505":
            return "conflict"
        return "retry"


def _lock_active_context(cur, device_id, profile_id):
    cur.execute(
        """
        SELECT d.id, b.id, p.child_id
          FROM devices d
          JOIN device_bindings b
            ON b.device_id = d.id AND b.ended_at IS NULL
          JOIN device_profiles p
            ON p.binding_id = b.id
           AND p.family_id = b.family_id
           AND p.ended_at IS NULL
         WHERE d.id = %s
           AND p.id = %s
           AND d.state = 'ready'
         FOR UPDATE OF d, b, p
        """,
        (device_id, profile_id),
    )
    row = cur.fetchone()
    if row is None:
        raise _EventOutcome("forbidden")
    return row[2]


def _require_active_credential(cur, credential_id, device_id, profile_id):
    """Recheck the authenticated credential inside the event transaction.

    The active device/binding/profile context has already been locked FOR
    UPDATE.  Lock the credential FOR SHARE and verify it is still unrevoked,
    unexpired, bound to the same device and active context, while the device
    remains ready.  A concurrent revocation must therefore either commit
    before this check (and reject the event) or wait for the event outcome.
    """
    cur.execute(
        """
        SELECT c.id
          FROM device_credentials c
          JOIN device_bindings b
            ON b.id = c.binding_id
           AND b.device_id = c.device_id
          JOIN devices d
            ON d.id = c.device_id
          JOIN device_profiles p
            ON p.binding_id = b.id
           AND p.family_id = b.family_id
         WHERE c.id = %s
           AND c.device_id = %s
           AND p.id = %s
           AND c.revoked_at IS NULL
           AND c.expires_at > now()
           AND b.ended_at IS NULL
           AND p.ended_at IS NULL
           AND d.state = 'ready'
         FOR SHARE OF c
        """,
        (credential_id, device_id, profile_id),
    )
    if cur.fetchone() is None:
        raise _EventOutcome("forbidden")


def _find_authorized_assignment(cur, child_id, pack_id, assignment_id):
    cur.execute(
        """
        SELECT a.id
          FROM assignments a
          JOIN tasks t
            ON t.id = a.task_id
           AND t.class_id = a.class_id
           AND t.cancelled_at IS NULL
          JOIN enrollments e
            ON e.id = a.enrollment_id
           AND e.child_id = a.child_id
           AND e.class_id = a.class_id
           AND e.status = 'active'
          JOIN class_grants g
            ON g.id = a.feedback_grant_id
           AND g.enrollment_id = a.enrollment_id
           AND g.child_id = a.child_id
           AND g.class_id = a.class_id
           AND g.purpose = 'task_feedback'
           AND g.revoked_at IS NULL
           AND (g.expires_at IS NULL OR g.expires_at > now())
         WHERE a.child_id = %s
           AND a.pack_id = %s
           AND a.id = %s
           AND a.status IN ('pending', 'reading')
         LIMIT 1 FOR SHARE OF a, t, e, g
        """,
        (child_id, pack_id, assignment_id),
    )
    return cur.fetchone() is not None


def _load_session_for_start(cur, session_id):
    cur.execute(
        """
        SELECT profile_id, child_id, pack_id, assignment_id, started_at
          FROM reading_sessions
         WHERE id = %s
         FOR UPDATE
        """,
        (session_id,),
    )
    return cur.fetchone()


def _require_free_pack(conn, device_id, profile_id, pack_id, allow_free_pack):
    allowed = False
    if allow_free_pack is not None:
        try:
            allowed = (
                allow_free_pack(conn, device_id, profile_id, pack_id) is True
            )
        except Exception:
            raise _EventOutcome("forbidden")
    if not allowed:
        raise _EventOutcome("forbidden")


def _started_event(conn, cur, device_id, profile_id, child_id, event, allow_free_pack):
    session_id = event["session_id"]
    payload = event["payload"]
    pack_id = payload["pack_id"]
    requested_assignment_id = payload.get("assignment_id")

    cur.execute(
        "SELECT id FROM story_packs WHERE id = %s FOR SHARE",
        (pack_id,),
    )
    if cur.fetchone() is None:
        raise _EventOutcome("forbidden")

    if requested_assignment_id is not None:
        if not _find_authorized_assignment(
            cur, child_id, pack_id, requested_assignment_id
        ):
            raise _EventOutcome("forbidden")
    else:
        # A free start never carries an assignment_id, so it always requires
        # explicit free-pack permission, even when the child has an authorized
        # assignment for this pack.  The session stores assignment_id NULL.
        _require_free_pack(
            conn, device_id, profile_id, pack_id, allow_free_pack
        )

    session = _load_session_for_start(cur, session_id)
    if session is None:
        cur.execute(
            """
            INSERT INTO reading_sessions
                (id, profile_id, child_id, pack_id, assignment_id, started_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            """,
            (
                session_id,
                profile_id,
                child_id,
                pack_id,
                requested_assignment_id,
                event["occurred_at"],
            ),
        )
        session = _load_session_for_start(cur, session_id)
        if session is None:
            raise _EventOutcome("retry")

    s_profile, s_child, s_pack, s_assignment, s_started = session
    if s_profile != profile_id:
        raise _EventOutcome("forbidden")
    if s_child != child_id:
        raise _EventOutcome("conflict")
    if s_pack != pack_id:
        raise _EventOutcome("conflict")
    if s_assignment != requested_assignment_id:
        raise _EventOutcome("conflict")
    if _as_utc(s_started) != event["occurred_at"]:
        raise _EventOutcome("conflict")


def _non_started_event(
    cur,
    profile_id,
    child_id,
    event,
    conn=None,
    device_id=None,
    allow_free_pack=None,
):
    session_id = event["session_id"]
    cur.execute(
        """
        SELECT profile_id, child_id, pack_id, assignment_id
          FROM reading_sessions
         WHERE id = %s
         FOR UPDATE
        """,
        (session_id,),
    )
    session = cur.fetchone()
    if session is None:
        raise _EventOutcome("retry")
    if session[0] != profile_id:
        raise _EventOutcome("forbidden")
    if session[1] != child_id:
        raise _EventOutcome("conflict")
    pack_id, assignment_id = session[2], session[3]
    if assignment_id is None:
        # Free-reading sessions carry no assignment.  Recheck the pack grant
        # inside this event transaction so a revoked or future-dated grant
        # stops any further progress/question/ended uploads.  Default deny.
        if conn is None or device_id is None:
            raise _EventOutcome("forbidden")
        _require_free_pack(
            conn, device_id, profile_id, pack_id, allow_free_pack
        )


def _recompute_summary(cur, session_id):
    """Rebuild and persist the summary from stored events in this transaction.

    The caller already holds ``FOR UPDATE`` on the reading session row.  The
    replay never trusts ordering in storage and stops safely at gaps or
    malformed/invalid events.
    """
    cur.execute(
        "SELECT started_at FROM reading_sessions WHERE id = %s",
        (session_id,),
    )
    session = cur.fetchone()
    if session is None:
        raise _EventOutcome("retry")
    started_at = session[0]

    cur.execute(
        """
        SELECT seq, kind, occurred_at, payload
          FROM reading_events
         WHERE session_id = %s
         ORDER BY seq
        """,
        (session_id,),
    )
    summary = replay_events(cur.fetchall(), started_at=started_at)

    cur.execute(
        """
        INSERT INTO reading_session_summaries
            (session_id, last_contiguous_seq, effective_ms, question_count,
             latest_segment_id, latest_offset_ms, ended, invalid_seq)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (session_id) DO UPDATE
           SET last_contiguous_seq = EXCLUDED.last_contiguous_seq,
               effective_ms = EXCLUDED.effective_ms,
               question_count = EXCLUDED.question_count,
               latest_segment_id = EXCLUDED.latest_segment_id,
               latest_offset_ms = EXCLUDED.latest_offset_ms,
               ended = EXCLUDED.ended,
               invalid_seq = EXCLUDED.invalid_seq
        """,
        (
            session_id,
            summary.last_contiguous_seq,
            summary.effective_ms,
            summary.question_count,
            summary.latest_segment_id,
            summary.latest_offset_ms,
            summary.ended,
            summary.invalid_seq,
        ),
    )

    # Only a valid ended event is allowed to close the session.
    if summary.ended and summary.ended_at is not None:
        cur.execute(
            "UPDATE reading_sessions SET ended_at = %s WHERE id = %s",
            (summary.ended_at, session_id),
        )


def _row_matches(row, device_id, event):
    (
        stored_device,
        stored_event,
        stored_session,
        stored_profile,
        stored_seq,
        stored_kind,
        stored_occurred_at,
        stored_payload,
    ) = row
    if stored_device != device_id:
        return False
    if stored_event != event["event_id"]:
        return False
    if stored_session != event["session_id"]:
        return False
    if stored_profile != event["profile_id"]:
        return False
    if stored_seq != event["seq"]:
        return False
    if stored_kind != event["kind"]:
        return False
    if _as_utc(stored_occurred_at) != event["occurred_at"]:
        return False
    expected_payload = _canonical_json(event["payload"])
    stored_canonical = _canonical_json(stored_payload)
    if expected_payload is None or stored_canonical is None:
        return False
    return expected_payload == stored_canonical


def _process_event_tx(
    conn, device_id, event, allow_free_pack, credential_id=None
):
    profile_id = event["profile_id"]
    with conn.cursor() as cur:
        child_id = _lock_active_context(cur, device_id, profile_id)
        if credential_id is not None:
            _require_active_credential(
                cur, credential_id, device_id, profile_id
            )

        if event["kind"] == "started":
            _started_event(
                conn,
                cur,
                device_id,
                profile_id,
                child_id,
                event,
                allow_free_pack,
            )
        else:
            _non_started_event(
                cur,
                profile_id,
                child_id,
                event,
                conn=conn,
                device_id=device_id,
                allow_free_pack=allow_free_pack,
            )

        stored_payload = _canonical_json(event["payload"])
        if stored_payload is None:
            raise _EventOutcome("invalid")

        cur.execute(
            """
            INSERT INTO reading_events
                (device_id, event_id, session_id, profile_id, seq, kind,
                 occurred_at, payload)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT DO NOTHING
            """,
            (
                device_id,
                event["event_id"],
                event["session_id"],
                profile_id,
                event["seq"],
                event["kind"],
                event["occurred_at"],
                stored_payload,
            ),
        )
        if cur.rowcount == 1:
            _recompute_summary(cur, event["session_id"])
            return "accepted"

        cur.execute(
            """
            SELECT device_id, event_id, session_id, profile_id, seq, kind,
                   occurred_at, payload
              FROM reading_events
             WHERE (device_id = %s AND event_id = %s)
                OR (session_id = %s AND seq = %s)
            """,
            (
                device_id,
                event["event_id"],
                event["session_id"],
                event["seq"],
            ),
        )
        rows = cur.fetchall()
        if len(rows) == 1 and _row_matches(rows[0], device_id, event):
            raise _EventOutcome("duplicate")
        raise _EventOutcome("conflict")
