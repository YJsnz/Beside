"""Explicit safety lesson completion, scoped to an active device profile."""
from datetime import datetime, time, timedelta, timezone
import re
import uuid

from psycopg.rows import dict_row

from ..dashboard.history import _day
from ..dashboard.service import DashboardUnauthorized, authorize_parent_child
from ..devices.credentials import authenticate_device


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("invalid identifier")
    return value


def _device(conn, token):
    principal = authenticate_device(conn, token)
    if principal is None:
        raise DashboardUnauthorized()
    return principal


def device_topics(conn, token):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        _device(conn, token)
        cur.execute("""SELECT id,revision,title,summary FROM safety_topics
            WHERE published_at<=now() AND withdrawn_at IS NULL ORDER BY id,revision DESC""")
        return {"items": [dict(row) for row in cur.fetchall()]}


def complete_topic(conn, token, profile_id, topic_id, revision, client_id):
    _id(profile_id); _id(topic_id); _id(client_id)
    if type(revision) is not int or revision < 1 or revision > 2147483647:
        raise ValueError("invalid topic revision")
    with conn.transaction(), conn.cursor() as cur:
        principal = _device(conn, token)
        # Serialize with credential, device, binding, profile and topic withdrawal.
        cur.execute("""SELECT p.child_id FROM device_credentials c
            JOIN device_bindings b ON b.id=c.binding_id AND b.device_id=c.device_id
            JOIN devices d ON d.id=c.device_id
            JOIN device_profiles p ON p.binding_id=b.id AND p.family_id=b.family_id
            WHERE c.id=%s AND c.device_id=%s AND b.id=%s AND p.id=%s
              AND c.revoked_at IS NULL AND c.expires_at>now() AND b.ended_at IS NULL
              AND p.ended_at IS NULL AND d.state='ready' FOR SHARE OF c,b,d,p""",
            (principal.credential_id, principal.device_id, principal.binding_id, profile_id))
        profile = cur.fetchone()
        if not profile:
            raise PermissionError()
        cur.execute("""SELECT 1 FROM safety_topics WHERE id=%s AND revision=%s
            AND published_at<=now() AND withdrawn_at IS NULL FOR SHARE""", (topic_id, revision))
        if not cur.fetchone():
            raise PermissionError()
        completion_id = str(uuid.uuid4())
        cur.execute("""INSERT INTO safety_completions(id,profile_id,child_id,client_id,topic_id,topic_revision)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (profile_id,client_id) DO NOTHING
            RETURNING id""", (completion_id, profile_id, profile[0], client_id, topic_id, revision))
        inserted = cur.fetchone()
        if inserted:
            return {"id": inserted[0]}
        cur.execute("""SELECT id,topic_id,topic_revision FROM safety_completions
            WHERE profile_id=%s AND client_id=%s""", (profile_id, client_id))
        existing = cur.fetchone()
        if existing[1:] != (topic_id, revision):
            raise RuntimeError("revision conflict")
        return {"id": existing[0]}


def parent_history(conn, token, child_id, first, last, before=None, limit=50):
    start, end = _day(first), _day(last)
    if start > end or (before is not None and
                       (not isinstance(before, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", before))):
        raise ValueError("invalid history filter")
    lower = datetime.combine(start, time.min, timezone.utc)
    upper = datetime.combine(end + timedelta(days=1), time.min, timezone.utc)
    with conn.transaction(), conn.cursor() as cur:
        authorize_parent_child(conn, cur, token, child_id)
        base = """FROM safety_completions c JOIN safety_topics t
            ON t.id=c.topic_id AND t.revision=c.topic_revision
            WHERE c.child_id=%s AND c.completed_at>=%s AND c.completed_at<%s"""
        args = (child_id, lower, upper)
        boundary = None
        if before is not None:
            cur.execute("SELECT c.completed_at,c.id " + base + " AND c.id=%s", (*args, before))
            boundary = cur.fetchone()
            if not boundary:
                raise ValueError("invalid history cursor")
        cur.execute("SELECT c.id,c.completed_at,t.id,t.revision,t.title,t.summary " + base + """
            AND (%s::timestamptz IS NULL OR (c.completed_at,c.id)<(%s::timestamptz,%s::text))
            ORDER BY c.completed_at DESC,c.id DESC LIMIT %s""",
            (*args, boundary[0] if boundary else None, boundary[0] if boundary else None,
             boundary[1] if boundary else None, limit + 1))
        rows = cur.fetchall()
        items = [{"id": i, "completedAt": stamp.isoformat(), "topicId": topic, "revision": rev,
                  "title": title, "summary": summary} for i, stamp, topic, rev, title, summary in rows[:limit]]
        return {"items": items, "nextBefore": items[-1]["id"] if len(rows) > limit else None}
