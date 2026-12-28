"""Publish a full-book task to currently authorized class members."""
import hashlib
import json
import re
import uuid

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..auth.sessions import authenticate_session
from ..plans.service import _verify_publication_manifest
from ..dashboard.service import DashboardUnauthorized


class TaskDenied(Exception):
    """The requested class, publication or authorization is unavailable."""


class TaskConflict(Exception):
    """The request key was already used for different input."""


def publish_task(conn, token, class_id, pack_id, request_key):
    for value in (class_id, pack_id, request_key):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
            raise ValueError("invalid identifier")
    fingerprint = hashlib.sha256(json.dumps([class_id, pack_id], separators=(",", ":")).encode()).hexdigest()
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        principal = authenticate_session(conn, "teacher", token)
        if principal is None:
            raise DashboardUnauthorized()
        cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (principal.account_id,))
        cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (principal.session_id,))
        if authenticate_session(conn, "teacher", token) != principal:
            raise DashboardUnauthorized()
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (principal.account_id + ":" + request_key,))
        cur.execute("""SELECT id FROM teaching WHERE account_id=%s AND class_id=%s
                       AND ended_at IS NULL FOR SHARE""", (principal.account_id, class_id))
        teacher = cur.fetchone()
        if teacher is None:
            raise TaskDenied()
        cur.execute("""SELECT task_id, fingerprint FROM class_task_requests
                       WHERE account_id=%s AND request_key=%s""", (principal.account_id, request_key))
        existing = cur.fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise TaskConflict()
            return {"taskId": existing["task_id"], "revision": 1}
        cur.execute("""SELECT sp.manifest_key, p.manifest_bytes, p.manifest_sha256
                       FROM story_packs sp JOIN story_pack_publications p ON p.pack_id=sp.id
                       WHERE sp.id=%s AND p.visibility='public' AND p.expires_at>now()
                       FOR SHARE OF sp,p""", (pack_id,))
        publication = cur.fetchone()
        if not publication:
            raise TaskDenied()
        segments = _verify_publication_manifest(publication)
        cur.execute("""
            SELECT e.id AS enrollment_id,e.child_id,g.id AS grant_id
            FROM enrollments e JOIN class_grants g ON g.enrollment_id=e.id
              AND g.purpose='task_feedback' AND g.revoked_at IS NULL
              AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
            WHERE e.class_id=%s AND e.status='active'
            ORDER BY e.id FOR SHARE OF e,g
        """, (class_id,))
        recipients = cur.fetchall()
        if not recipients:
            raise TaskDenied()
        task = uuid.uuid4().hex
        cur.execute("INSERT INTO tasks(id,class_id) VALUES (%s,%s)", (task, class_id))
        cur.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
                       VALUES (%s,1,%s,%s,%s,%s)""",
                    (task, class_id, teacher["id"], pack_id,
                     Jsonb({"segmentIds": list(segments), "completion": "all"})))
        for recipient in recipients:
            assignment = uuid.uuid4().hex
            cur.execute("""INSERT INTO assignments
                (id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
                VALUES (%s,%s,1,%s,%s,%s,%s,%s)""",
                (assignment, task, pack_id, class_id, recipient["child_id"],
                 recipient["enrollment_id"], recipient["grant_id"]))
            cur.execute("""
                SELECT p.id FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id
                JOIN devices d ON d.id=b.device_id
                WHERE p.child_id=%s AND p.ended_at IS NULL AND b.ended_at IS NULL
                  AND d.state='ready' ORDER BY p.id FOR SHARE OF p,b,d
            """, (recipient["child_id"],))
            for profile in cur.fetchall():
                cur.execute("""INSERT INTO deliveries(id,assignment_id,profile_id,child_id,pack_id,status)
                               VALUES (%s,%s,%s,%s,%s,'queued')""",
                            (uuid.uuid4().hex, assignment, profile["id"], recipient["child_id"], pack_id))
        cur.execute("""INSERT INTO class_task_requests(account_id,request_key,fingerprint,task_id)
                       VALUES (%s,%s,%s,%s)""", (principal.account_id, request_key, fingerprint, task))
        return {"taskId": task, "revision": 1}
