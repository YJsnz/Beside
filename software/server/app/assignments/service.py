"""Publish a full-book task to currently authorized class members."""
import hashlib
import json
import re
import uuid
from datetime import date

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..auth.sessions import authenticate_session
from ..plans.service import _verify_publication_manifest
from ..dashboard.service import DashboardUnauthorized
from ..sync.outbox import queue_task_change


class TaskDenied(Exception):
    """The requested class, publication or authorization is unavailable."""


class TaskConflict(Exception):
    """The request key was already used for different input."""


def _validate_selection(class_id, pack_id, request_key, segment_ids, child_ids, due_date):
    for value in (class_id, pack_id, request_key):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
            raise ValueError("invalid identifier")
    for values in (segment_ids, child_ids):
        if values is not None and (not isinstance(values, list) or not values or len(values) > 1000
                or any(not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", v) for v in values)
                or len(set(values)) != len(values)):
            raise ValueError("invalid selection")
    if due_date is not None:
        if not isinstance(due_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due_date):
            raise ValueError("invalid deadline")
        date.fromisoformat(due_date)


def publish_task(conn, token, class_id, pack_id, request_key, segment_ids=None, child_ids=None, due_date=None,
                 tier=None, tier_revision=None, activity_mode=None):
    _validate_selection(class_id, pack_id, request_key, segment_ids, child_ids, due_date)
    if activity_mode not in (None, "reading", "recitation"):
        raise ValueError("invalid activity mode")
    if (tier is not None or tier_revision is not None) and (tier not in ('basic', 'advanced', 'high')
            or type(tier_revision) is not int or tier_revision < 1):
        raise ValueError("invalid tier")
    fingerprint_data = [class_id, pack_id]
    if any(v is not None for v in (segment_ids, child_ids, due_date)):
        fingerprint_data.extend([segment_ids, child_ids, due_date])
    if tier is not None:
        fingerprint_data.extend([tier, tier_revision])
    if activity_mode == "recitation":
        fingerprint_data.append("recitation")
    fingerprint = hashlib.sha256(json.dumps(fingerprint_data, separators=(",", ":")).encode()).hexdigest()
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
                       WHERE sp.id=%s AND (p.visibility='public' OR (p.visibility='class' AND p.class_id=%s))
                         AND p.published_at<=now() AND p.expires_at>now()
                       FOR SHARE OF sp,p""", (pack_id, class_id))
        publication = cur.fetchone()
        if not publication:
            raise TaskDenied()
        segments = _verify_publication_manifest(publication)
        if segment_ids is not None and any(s not in segments for s in segment_ids):
            raise TaskDenied()
        selected = [s for s in segments if segment_ids is None or s in segment_ids]
        cur.execute("""
            SELECT e.id AS enrollment_id,e.child_id,g.id AS grant_id
            FROM enrollments e JOIN class_grants g ON g.enrollment_id=e.id
              AND g.purpose='task_feedback' AND g.revoked_at IS NULL
              AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
            WHERE e.class_id=%s AND e.status='active'
            ORDER BY e.id FOR SHARE OF e,g
        """, (class_id,))
        recipients = cur.fetchall()
        if child_ids is not None:
            if set(child_ids) - {r["child_id"] for r in recipients}:
                raise TaskDenied()
            recipients = [r for r in recipients if r["child_id"] in child_ids]
        if not recipients:
            raise TaskDenied()
        policy = None
        if tier is not None:
            cur.execute("""SELECT difficulty,target_minutes,question_count,revision FROM class_task_tiers
                WHERE class_id=%s AND tier=%s FOR SHARE""", (class_id, tier))
            setting = cur.fetchone()
            if not setting or setting['revision'] != tier_revision:
                raise TaskConflict()
            policy = {"tier": tier, "revision": tier_revision, "difficulty": setting['difficulty'],
                      "targetMinutes": setting['target_minutes'], "questionCount": setting['question_count']}
        task = uuid.uuid4().hex
        cur.execute("INSERT INTO tasks(id,class_id) VALUES (%s,%s)", (task, class_id))
        rules = {"segmentIds": selected, "completion": "all", "dueDate": due_date}
        rules["activityMode"] = activity_mode or "reading"
        if policy is not None:
            rules['tierPolicy'] = policy
        cur.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
                       VALUES (%s,1,%s,%s,%s,%s)""",
                    (task, class_id, teacher["id"], pack_id, Jsonb(rules)))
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
        queue_task_change(cur, task)
        return {"taskId": task, "revision": 1}


def cancel_task(conn, token, task_id):
    if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task_id):
        raise ValueError("invalid task")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        principal = authenticate_session(conn, "teacher", token)
        if principal is None:
            raise DashboardUnauthorized()
        cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (principal.account_id,))
        cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (principal.session_id,))
        if authenticate_session(conn, "teacher", token) != principal:
            raise DashboardUnauthorized()
        cur.execute("""SELECT t.id,t.cancelled_at FROM tasks t JOIN teaching h ON h.class_id=t.class_id
                       WHERE t.id=%s AND h.account_id=%s AND h.ended_at IS NULL
                       FOR UPDATE OF t FOR SHARE OF h""", (task_id, principal.account_id))
        task = cur.fetchone()
        if task is None:
            raise TaskDenied()
        if task["cancelled_at"] is None:
            cur.execute("UPDATE tasks SET cancelled_at=now() WHERE id=%s", (task_id,))
            queue_task_change(cur, task_id)
        return {"taskId": task_id, "status": "cancelled"}


def revise_task(conn, token, task_id, expected_revision, pack_id, segment_ids, child_ids, due_date, activity_mode=None):
    _validate_selection(task_id, pack_id, "revision", segment_ids, child_ids, due_date)
    if activity_mode not in (None, "reading", "recitation"):
        raise ValueError("invalid activity mode")
    if type(expected_revision) is not int or expected_revision < 1 or any(
            v is None for v in (segment_ids, child_ids, due_date)):
        raise ValueError("invalid revision")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        principal = authenticate_session(conn, "teacher", token)
        if principal is None:
            raise DashboardUnauthorized()
        cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (principal.account_id,))
        cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (principal.session_id,))
        if authenticate_session(conn, "teacher", token) != principal:
            raise DashboardUnauthorized()
        cur.execute("""SELECT t.class_id,t.cancelled_at,h.id AS teacher_id FROM tasks t
            JOIN teaching h ON h.class_id=t.class_id AND h.account_id=%s AND h.ended_at IS NULL
            WHERE t.id=%s FOR UPDATE OF t FOR SHARE OF h""", (principal.account_id, task_id))
        task = cur.fetchone()
        if not task:
            raise TaskDenied()
        if task["cancelled_at"] is not None:
            raise TaskConflict()
        cur.execute("SELECT revision,rules FROM task_revisions WHERE task_id=%s ORDER BY revision DESC LIMIT 1", (task_id,))
        previous_revision = cur.fetchone()
        if previous_revision["revision"] != expected_revision:
            raise TaskConflict()
        cur.execute("""SELECT sp.manifest_key,p.manifest_bytes,p.manifest_sha256 FROM story_packs sp
            JOIN story_pack_publications p ON p.pack_id=sp.id WHERE sp.id=%s
              AND (p.visibility='public' OR (p.visibility='class' AND p.class_id=%s))
              AND p.published_at<=now() AND p.expires_at>now() FOR SHARE OF sp,p""", (pack_id, task["class_id"]))
        publication = cur.fetchone()
        if not publication:
            raise TaskDenied()
        segments = _verify_publication_manifest(publication)
        if set(segment_ids) - set(segments):
            raise TaskDenied()
        cur.execute("""SELECT e.id AS enrollment_id,e.child_id,g.id AS grant_id FROM enrollments e
            JOIN class_grants g ON g.enrollment_id=e.id AND g.purpose='task_feedback'
              AND g.revoked_at IS NULL AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
            WHERE e.class_id=%s AND e.status='active' ORDER BY e.id FOR SHARE OF e,g""", (task["class_id"],))
        roster = {r["child_id"]: r for r in cur.fetchall()}
        if set(child_ids) - set(roster):
            raise TaskDenied()
        cur.execute("""SELECT a.id,a.child_id,a.status,a.enrollment_id,a.feedback_grant_id,a.pack_id,a.revision,r.rules
            FROM assignments a JOIN task_revisions r ON r.task_id=a.task_id AND r.revision=a.revision
            WHERE a.task_id=%s FOR UPDATE OF a""", (task_id,))
        previous = cur.fetchall()
        started = {a["child_id"] for a in previous if a["status"] in ("reading", "completed")
                   and a["child_id"] in roster and a["enrollment_id"] == roster[a["child_id"]]["enrollment_id"]
                   and a["feedback_grant_id"] == roster[a["child_id"]]["grant_id"]}
        recipients = [roster[c] for c in child_ids if c not in started]
        if not recipients:
            raise TaskConflict()
        manual = {a['child_id']: a for a in previous if a['status'] == 'pending' and a['rules'].get('manualGroup')
                  and a['child_id'] in roster and a['enrollment_id'] == roster[a['child_id']]['enrollment_id']
                  and a['feedback_grant_id'] == roster[a['child_id']]['grant_id']}
        if any(r['child_id'] in manual and manual[r['child_id']]['pack_id'] != pack_id for r in recipients):
            raise TaskConflict()
        pending = [a["id"] for a in previous if a["status"] == "pending"]
        if pending:
            cur.execute("UPDATE assignments SET status='cancelled' WHERE id=ANY(%s)", (pending,))
            cur.execute("UPDATE deliveries SET status='cancelled' WHERE assignment_id=ANY(%s)", (pending,))
        revision = expected_revision
        selected = [s for s in segments if s in segment_ids]
        rules = {"segmentIds": selected, "completion": "all", "dueDate": due_date}
        cur.execute("""SELECT revision,rules FROM task_revisions WHERE task_id=%s AND NOT (rules ? 'manualGroup')
            ORDER BY revision DESC LIMIT 1""", (task_id,))
        base = cur.fetchone()
        base_rules = base['rules']
        mode = activity_mode or base_rules.get("activityMode", "reading")
        rules["activityMode"] = mode
        if 'tierPolicy' in base_rules:
            rules['tierPolicy'] = base_rules['tierPolicy']
        group_revisions = {}
        for recipient in recipients:
            old = manual.get(recipient['child_id'])
            group = old['rules']['manualGroup'] if old else None
            if group not in group_revisions:
                revision += 1
                group_rules = dict(old['rules'], dueDate=due_date, activityMode=mode) if old else rules
                cur.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
                    VALUES (%s,%s,%s,%s,%s,%s)""", (task_id, revision, task["class_id"], task["teacher_id"], pack_id,
                    Jsonb(group_rules)))
                cur.execute("""INSERT INTO task_reading_cycles(task_id,task_revision,revision,start_date,end_date,daily_minutes,updated_by)
                    SELECT task_id,%s,1,start_date,end_date,daily_minutes,updated_by FROM task_reading_cycles
                    WHERE task_id=%s AND task_revision=%s""", (revision, task_id, old['revision'] if old else base['revision']))
                group_revisions[group] = revision
            recipient_revision = group_revisions[group]
            assignment = uuid.uuid4().hex
            cur.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (assignment, task_id, recipient_revision, pack_id, task["class_id"],
                recipient["child_id"], recipient["enrollment_id"], recipient["grant_id"]))
            cur.execute("""SELECT p.id FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id
                JOIN devices d ON d.id=b.device_id WHERE p.child_id=%s AND p.ended_at IS NULL
                AND b.ended_at IS NULL AND d.state='ready' ORDER BY p.id FOR SHARE OF p,b,d""", (recipient["child_id"],))
            for profile in cur.fetchall():
                cur.execute("""INSERT INTO deliveries(id,assignment_id,profile_id,child_id,pack_id,status)
                    VALUES (%s,%s,%s,%s,%s,'queued')""",
                    (uuid.uuid4().hex, assignment, profile["id"], recipient["child_id"], pack_id))
        queue_task_change(cur, task_id)
        return {"taskId": task_id, "revision": revision, "preserved": len(started), "assigned": len(recipients)}
