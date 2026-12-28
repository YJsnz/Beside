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

import hashlib
import hmac
import json
import re
from datetime import datetime, timezone

from .summary import replay_coverage, replay_events

MAX_BATCH_SIZE = 100
MAX_ID_LENGTH = 128
MAX_SEQ = 2_147_483_647
MAX_MS = 2_147_483_647
MAX_TIMESTAMP_LENGTH = 64

_KINDS = frozenset(
    ("started", "progress", "ended", "question", "coverage")
)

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
_STARTED_KEYS = frozenset(
    ("pack_id", "assignment_id", "family_delivery_id")
)
_PROGRESS_KEYS = frozenset(("segment_id", "offset_ms", "effective_ms"))
_COVERAGE_KEYS = frozenset(("segment_id", "start_ms", "end_ms"))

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


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_json_constant(value):
    raise ValueError("non-standard JSON constant")


def _parse_published_manifest(raw):
    if isinstance(raw, memoryview):
        raw = raw.tobytes()
    if not isinstance(raw, (bytes, bytearray)):
        raise _EventOutcome("invalid")
    raw = bytes(raw)
    try:
        text = raw.decode("utf-8")
        manifest = json.loads(
            text,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _EventOutcome("invalid") from None
    if type(manifest) is not dict:
        raise _EventOutcome("invalid")
    return raw, manifest


def _manifest_segment_durations(manifest):
    """Return ``segment_id -> source audio interval duration`` or fail closed."""
    segments = manifest.get("segments")
    if type(segments) is not list or not segments:
        raise _EventOutcome("invalid")
    assets_present = "assets" in manifest
    asset_durations = {}
    if assets_present:
        assets = manifest.get("assets")
        if type(assets) is not list or not assets:
            raise _EventOutcome("invalid")
        for asset in assets:
            if type(asset) is not dict:
                raise _EventOutcome("invalid")
            path = asset.get("path")
            if type(path) is not str or not path or path in asset_durations:
                raise _EventOutcome("invalid")
            duration_ms = None
            if "durationMs" in asset:
                duration_ms = asset["durationMs"]
                if type(duration_ms) is not int or duration_ms <= 0:
                    raise _EventOutcome("invalid")
            asset_durations[path] = duration_ms

    durations = {}
    for segment in segments:
        if type(segment) is not dict:
            raise _EventOutcome("invalid")
        segment_id = segment.get("segmentId")
        if not _is_safe_id(segment_id) or segment_id in durations:
            raise _EventOutcome("invalid")
        audio = segment.get("audio")
        if type(audio) is not dict:
            raise _EventOutcome("invalid")
        asset_path = audio.get("asset")
        if type(asset_path) is not str or not asset_path:
            raise _EventOutcome("invalid")
        asset_duration = None
        if assets_present:
            if asset_path not in asset_durations:
                raise _EventOutcome("invalid")
            asset_duration = asset_durations[asset_path]
        start_ms = audio.get("startMs")
        end_ms = audio.get("endMs")
        if type(start_ms) is not int or type(end_ms) is not int:
            raise _EventOutcome("invalid")
        if start_ms < 0 or end_ms <= start_ms:
            raise _EventOutcome("invalid")
        if asset_duration is not None and end_ms > asset_duration:
            raise _EventOutcome("invalid")
        durations[segment_id] = end_ms - start_ms
    return durations


def _validate_coverage_manifest(cur, pack_id, coverage):
    """Validate a coverage event against the pack's published manifest.

    Any missing or malformed publication row causes the event to be rejected;
    there is no fallback to an unpublished or cached manifest.
    """
    try:
        cur.execute(
            """
            SELECT manifest_bytes, manifest_sha256
              FROM story_pack_publications
             WHERE pack_id = %s
             FOR SHARE
            """,
            (pack_id,),
        )
    except Exception as exc:
        if getattr(exc, "sqlstate", None) in ("42P01", "42703"):
            raise _EventOutcome("invalid") from None
        raise
    row = cur.fetchone()
    if row is None:
        raise _EventOutcome("invalid")
    raw, manifest = _parse_published_manifest(row[0])
    expected_sha256 = row[1]
    if type(expected_sha256) is not str:
        raise _EventOutcome("invalid")
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise _EventOutcome("invalid")
    durations = _manifest_segment_durations(manifest)
    duration_ms = durations.get(coverage["segment_id"])
    if duration_ms is None:
        raise _EventOutcome("invalid")
    if coverage["end_ms"] > duration_ms:
        raise _EventOutcome("invalid")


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
        has_assignment = "assignment_id" in payload
        has_family_delivery = "family_delivery_id" in payload
        if has_assignment and has_family_delivery:
            # An explicit class assignment and an explicit family delivery are
            # mutually exclusive authorization sources.
            return None
        normalized_payload = {"pack_id": pack_id}
        if has_assignment:
            assignment_id = payload["assignment_id"]
            if not _is_safe_id(assignment_id):
                return None
            normalized_payload["assignment_id"] = assignment_id
        elif has_family_delivery:
            family_delivery_id = payload["family_delivery_id"]
            if not _is_safe_id(family_delivery_id):
                return None
            normalized_payload["family_delivery_id"] = family_delivery_id
    elif kind == "coverage":
        if seq <= 1 or seq > MAX_SEQ:
            return None
        if set(payload.keys()) != _COVERAGE_KEYS:
            return None
        segment_id = payload["segment_id"]
        if not _is_safe_id(segment_id):
            return None
        start_ms = payload["start_ms"]
        end_ms = payload["end_ms"]
        if type(start_ms) is not int or type(end_ms) is not int:
            return None
        if start_ms < 0 or start_ms >= end_ms or end_ms > MAX_MS:
            return None
        normalized_payload = {
            "segment_id": segment_id,
            "start_ms": start_ms,
            "end_ms": end_ms,
        }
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


def _lock_active_context_row(cur, device_id, profile_id):
    """Lock and return the active device/binding/profile context row.

    The context rows are locked ``FOR SHARE`` rather than ``FOR UPDATE`` so
    revocation/context updates are still serialized while remaining compatible
    with the family-plan services' shared device/profile locks.  This avoids a
    lock-order cycle between reading-event ingestion (which locks the plan
    after the profile) and plan revision/cancellation (which locks the plan
    first and then shares the profile).
    """
    cur.execute(
        """
        SELECT d.id, b.id, p.child_id, b.family_id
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
         FOR SHARE OF d, b, p
        """,
        (device_id, profile_id),
    )
    return cur.fetchone()


def _lock_active_context(cur, device_id, profile_id):
    row = _lock_active_context_row(cur, device_id, profile_id)
    if row is None:
        raise _EventOutcome("forbidden")
    return row[2]


def _resolve_active_context(cur, device_id, profile_id):
    row = _lock_active_context_row(cur, device_id, profile_id)
    if row is None:
        raise _EventOutcome("forbidden")
    return row[2], row[3]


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


def _find_authorized_assignment(cur, child_id, pack_id, assignment_id, completed_retry=False):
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
           AND (a.status IN ('pending', 'reading') OR (%s AND a.status='completed'))
         LIMIT 1 FOR SHARE OF a, t, e, g
        """,
        (child_id, pack_id, assignment_id, completed_retry),
    )
    return cur.fetchone() is not None


def _lock_family_plan_for_delivery(
    cur, profile_id, child_id, family_id, pack_id, delivery_id
):
    """Lock the delivery's family plan first, matching plan service order.

    The delivery row itself is deliberately not locked in this statement; it
    is re-read and locked only after the plan shared lock is held so a
    concurrent revision or cancellation cannot commit between the plan lock
    and the final status/revision checks.
    """
    cur.execute(
        """
        SELECT p.id
          FROM family_plan_deliveries AS d
          JOIN family_plans AS p
            ON p.id = d.family_plan_id
           AND p.family_id = d.family_id
           AND p.child_id = d.child_id
         WHERE d.id = %s
           AND d.profile_id = %s
           AND d.child_id = %s
           AND d.family_id = %s
           AND d.pack_id = %s
         FOR SHARE OF p
        """,
        (delivery_id, profile_id, child_id, family_id, pack_id),
    )
    row = cur.fetchone()
    if row is None:
        raise _EventOutcome("forbidden")
    return row[0]


def _latest_family_plan_revision(cur, plan_id):
    cur.execute(
        """
        SELECT max(r.revision)
          FROM family_plan_revisions AS r
         WHERE r.family_plan_id = %s
        """,
        (plan_id,),
    )
    row = cur.fetchone()
    if row is None or row[0] is None:
        raise _EventOutcome("forbidden")
    return row[0]


def _require_family_delivery_start(
    cur, profile_id, child_id, family_id, pack_id, delivery_id
):
    plan_id = _lock_family_plan_for_delivery(
        cur, profile_id, child_id, family_id, pack_id, delivery_id
    )
    cur.execute(
        """
        SELECT p.id, p.status, d.status, d.revision
          FROM family_plan_deliveries AS d
          JOIN family_plans AS p
            ON p.id = d.family_plan_id
           AND p.family_id = d.family_id
           AND p.child_id = d.child_id
          JOIN family_plan_revisions AS r
            ON r.family_plan_id = d.family_plan_id
           AND r.revision = d.revision
           AND r.family_id = d.family_id
           AND r.child_id = d.child_id
           AND r.pack_id = d.pack_id
         WHERE d.id = %s
           AND p.id = %s
           AND d.profile_id = %s
           AND d.child_id = %s
           AND d.family_id = %s
           AND d.pack_id = %s
         FOR SHARE OF p, d, r
        """,
        (
            delivery_id,
            plan_id,
            profile_id,
            child_id,
            family_id,
            pack_id,
        ),
    )
    delivery = cur.fetchone()
    if delivery is None:
        raise _EventOutcome("forbidden")
    _, plan_status, delivery_status, revision = delivery
    if plan_status != "active":
        raise _EventOutcome("forbidden")
    if delivery_status != "ready":
        raise _EventOutcome("forbidden")
    if _latest_family_plan_revision(cur, plan_id) != revision:
        raise _EventOutcome("forbidden")
    return plan_id, revision


def _revalidate_family_session_source(
    cur,
    profile_id,
    child_id,
    family_id,
    pack_id,
    family_plan_id,
    family_plan_revision,
):
    """Reauthorize a stored family session source against current state.

    The stored plan is locked first, then the exact delivery/revision rows are
    re-read and locked and the plan status, delivery readiness and latest
    revision are re-confirmed.  There is no fallback to another source.
    """
    if family_plan_id is None or family_plan_revision is None:
        raise _EventOutcome("forbidden")
    cur.execute(
        """
        SELECT p.id, p.status
          FROM family_plans AS p
         WHERE p.id = %s
           AND p.family_id = %s
           AND p.child_id = %s
         FOR SHARE OF p
        """,
        (family_plan_id, family_id, child_id),
    )
    plan = cur.fetchone()
    if plan is None or plan[1] != "active":
        raise _EventOutcome("forbidden")

    cur.execute(
        """
        SELECT p.status, d.status, d.revision
          FROM family_plan_deliveries AS d
          JOIN family_plans AS p
            ON p.id = d.family_plan_id
           AND p.family_id = d.family_id
           AND p.child_id = d.child_id
          JOIN family_plan_revisions AS r
            ON r.family_plan_id = d.family_plan_id
           AND r.revision = d.revision
           AND r.family_id = d.family_id
           AND r.child_id = d.child_id
           AND r.pack_id = d.pack_id
         WHERE d.family_plan_id = %s
           AND d.revision = %s
           AND d.profile_id = %s
           AND d.child_id = %s
           AND d.family_id = %s
           AND d.pack_id = %s
         FOR SHARE OF p, d, r
        """,
        (
            family_plan_id,
            family_plan_revision,
            profile_id,
            child_id,
            family_id,
            pack_id,
        ),
    )
    delivery = cur.fetchone()
    if delivery is None:
        raise _EventOutcome("forbidden")
    plan_status, delivery_status, revision = delivery
    if plan_status != "active" or delivery_status != "ready":
        raise _EventOutcome("forbidden")
    if revision != family_plan_revision:
        raise _EventOutcome("forbidden")
    if (
        _latest_family_plan_revision(cur, family_plan_id)
        != family_plan_revision
    ):
        raise _EventOutcome("forbidden")


def _load_session_for_start(cur, session_id):
    # ``to_jsonb`` keeps this compatible with pre-family-plan schemas where
    # the optional family source columns do not exist yet.
    cur.execute(
        """
        SELECT profile_id, child_id, pack_id, assignment_id,
               to_jsonb(rs) ->> 'family_plan_id',
               (to_jsonb(rs) ->> 'family_plan_revision')::integer,
               started_at
          FROM reading_sessions AS rs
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


def _started_event(
    conn,
    cur,
    device_id,
    profile_id,
    child_id,
    event,
    allow_free_pack,
    family_id=None,
):
    session_id = event["session_id"]
    payload = event["payload"]
    pack_id = payload["pack_id"]
    requested_assignment_id = payload.get("assignment_id")
    requested_family_delivery_id = payload.get("family_delivery_id")
    requested_family_plan_id = None
    requested_family_plan_revision = None

    cur.execute(
        "SELECT id FROM story_packs WHERE id = %s FOR SHARE",
        (pack_id,),
    )
    if cur.fetchone() is None:
        raise _EventOutcome("forbidden")

    if requested_family_delivery_id is not None:
        if family_id is None:
            raise _EventOutcome("forbidden")
        (
            requested_family_plan_id,
            requested_family_plan_revision,
        ) = _require_family_delivery_start(
            cur,
            profile_id,
            child_id,
            family_id,
            pack_id,
            requested_family_delivery_id,
        )
    elif requested_assignment_id is not None:
        cur.execute("""SELECT device_id,event_id,session_id,profile_id,seq,kind,occurred_at,payload
                       FROM reading_events WHERE device_id=%s AND event_id=%s""",
                    (device_id, event["event_id"]))
        prior = cur.fetchone()
        completed_retry = prior is not None and _row_matches(prior, device_id, event)
        if not _find_authorized_assignment(
            cur, child_id, pack_id, requested_assignment_id, completed_retry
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
        if requested_family_plan_id is not None:
            cur.execute(
                """
                INSERT INTO reading_sessions
                    (id, profile_id, child_id, pack_id, assignment_id,
                     family_plan_id, family_plan_revision, started_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                (
                    session_id,
                    profile_id,
                    child_id,
                    pack_id,
                    requested_assignment_id,
                    requested_family_plan_id,
                    requested_family_plan_revision,
                    event["occurred_at"],
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO reading_sessions
                    (id, profile_id, child_id, pack_id, assignment_id,
                     started_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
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

    (
        s_profile,
        s_child,
        s_pack,
        s_assignment,
        s_family_plan,
        s_family_revision,
        s_started,
    ) = session
    if s_profile != profile_id:
        raise _EventOutcome("forbidden")
    if s_child != child_id:
        raise _EventOutcome("conflict")
    if s_pack != pack_id:
        raise _EventOutcome("conflict")
    if s_assignment != requested_assignment_id:
        raise _EventOutcome("conflict")
    if s_family_plan != requested_family_plan_id:
        raise _EventOutcome("conflict")
    if s_family_revision != requested_family_plan_revision:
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
    family_id=None,
):
    session_id = event["session_id"]
    cur.execute(
        """
        SELECT profile_id, child_id, pack_id, assignment_id,
               to_jsonb(rs) ->> 'family_plan_id',
               (to_jsonb(rs) ->> 'family_plan_revision')::integer
          FROM reading_sessions AS rs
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
    family_plan_id, family_plan_revision = session[4], session[5]
    if family_plan_id is not None or family_plan_revision is not None:
        # Family sessions are reauthorized against the current plan,
        # delivery, revision and active device context on every event.
        # There is deliberately no fallback to free or assignment sources.
        if family_id is None:
            raise _EventOutcome("forbidden")
        _revalidate_family_session_source(
            cur,
            profile_id,
            child_id,
            family_id,
            pack_id,
            family_plan_id,
            family_plan_revision,
        )
    elif assignment_id is None:
        # Free-reading sessions carry no assignment.  Recheck the pack grant
        # inside this event transaction so a revoked or future-dated grant
        # stops any further progress/question/ended uploads.  Default deny.
        if conn is None or device_id is None:
            raise _EventOutcome("forbidden")
        _require_free_pack(
            conn, device_id, profile_id, pack_id, allow_free_pack
        )
    return pack_id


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


def _update_assignment_progress(cur, assignment_id, child_id):
    """Complete only from valid ended sessions covering every assigned segment."""
    cur.execute("""
        SELECT a.pack_id,r.rules FROM assignments a
        JOIN tasks t ON t.id=a.task_id AND t.cancelled_at IS NULL
        JOIN task_revisions r ON r.task_id=a.task_id AND r.revision=a.revision
        JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
        JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
        WHERE a.id=%s AND a.child_id=%s AND a.status IN ('pending','reading')
          AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
        FOR SHARE OF t,e,g
    """, (assignment_id, child_id))
    row = cur.fetchone()
    if not row:
        return
    pack_id, rules = row
    cur.execute("UPDATE assignments SET status='reading' WHERE id=%s AND status='pending'", (assignment_id,))
    selected = rules.get("segmentIds") if isinstance(rules, dict) else None
    if not isinstance(selected, list) or not selected or not all(isinstance(x, str) for x in selected):
        return
    cur.execute("""SELECT s.id,s.started_at FROM reading_sessions s
                   JOIN reading_session_summaries r ON r.session_id=s.id AND r.ended
                   WHERE s.assignment_id=%s AND s.child_id=%s AND s.pack_id=%s""",
                (assignment_id, child_id, pack_id))
    if _selected_coverage_complete(cur, pack_id, selected, cur.fetchall()):
        cur.execute("UPDATE assignments SET status='completed' WHERE id=%s AND status='reading'", (assignment_id,))


def _selected_coverage_complete(cur, pack_id, selected, sessions):
    """Check selected segments against valid, ended sessions of one source."""
    if not isinstance(selected, list) or not selected or not all(isinstance(x, str) for x in selected):
        return False
    cur.execute("SELECT manifest_bytes,manifest_sha256 FROM story_pack_publications WHERE pack_id=%s", (pack_id,))
    publication = cur.fetchone()
    if not publication:
        return False
    try:
        raw, manifest = _parse_published_manifest(publication[0])
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), publication[1]):
            return False
        durations = _manifest_segment_durations(manifest)
    except (_EventOutcome, TypeError, ValueError):
        return False
    coverage = {}
    for session_id, started_at in sessions:
        cur.execute("""SELECT seq,kind,occurred_at,payload FROM reading_events
                       WHERE session_id=%s ORDER BY seq""", (session_id,))
        for segment, intervals in replay_coverage(cur.fetchall(), started_at=started_at).items():
            coverage.setdefault(segment, []).extend(intervals)
    for segment in selected:
        duration = durations.get(segment)
        if not duration:
            return False
        end = 0
        for left, right in sorted(coverage.get(segment, [])):
            if left > end:
                break
            end = max(end, right)
        if end < duration:
            return False
    return True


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
        # Serialize progress updates for one assignment.
        if event["kind"] == "started":
            assignment_id = event["payload"].get("assignment_id")
        else:
            cur.execute("SELECT assignment_id FROM reading_sessions WHERE id=%s",
                        (event["session_id"],))
            row = cur.fetchone()
            assignment_id = row[0] if row else None
        if assignment_id:
            cur.execute("SELECT id FROM assignments WHERE id=%s FOR UPDATE", (assignment_id,))
        child_id, family_id = _resolve_active_context(
            cur, device_id, profile_id
        )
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
                family_id=family_id,
            )
        else:
            pack_id = _non_started_event(
                cur,
                profile_id,
                child_id,
                event,
                conn=conn,
                device_id=device_id,
                allow_free_pack=allow_free_pack,
                family_id=family_id,
            )
            if event["kind"] == "coverage":
                _validate_coverage_manifest(
                    cur, pack_id, event["payload"]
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
            if assignment_id:
                _update_assignment_progress(cur, assignment_id, child_id)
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
