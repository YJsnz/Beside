"""Conservative, current classroom unread-reminder eligibility."""
from datetime import timedelta
import re
import hashlib
import json
import uuid

from psycopg.rows import dict_row

from .tiers import _authorize
from .service import TaskDenied, TaskConflict

SYNC_FRESHNESS = timedelta(minutes=15)
REMINDER_COOLDOWN = timedelta(hours=24)


def _candidates(cur, task_id, revision):
    cur.execute("""SELECT a.id,a.child_id,c.nickname,a.pack_id,p.id AS profile_id,
        d.status AS delivery_status,d.ready_at,
        (SELECT max(s.acknowledged_at) FROM device_sync_snapshots s WHERE s.binding_id=b.id) AS synced_at,
        EXISTS(SELECT 1 FROM reading_sessions r WHERE r.assignment_id=a.id) AS started,
        EXISTS(SELECT 1 FROM class_reminders m WHERE m.assignment_id=a.id
               AND m.due_at>now()-%s) AS recent
        FROM assignments a JOIN children c ON c.id=a.child_id
        JOIN tasks t ON t.id=a.task_id AND t.cancelled_at IS NULL
        JOIN task_revisions v ON v.task_id=a.task_id AND v.revision=a.revision
        JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
        JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
          AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
        JOIN story_pack_publications pub ON pub.pack_id=a.pack_id
          AND (pub.visibility='public' OR (pub.visibility='class' AND pub.class_id=a.class_id))
          AND pub.published_at<=now() AND pub.expires_at>now()
        LEFT JOIN device_profiles p ON p.child_id=a.child_id AND p.ended_at IS NULL
        LEFT JOIN device_bindings b ON b.id=p.binding_id AND b.ended_at IS NULL
        LEFT JOIN devices dev ON dev.id=b.device_id AND dev.state='ready'
        LEFT JOIN deliveries d ON d.assignment_id=a.id AND d.profile_id=p.id AND dev.id IS NOT NULL
        WHERE a.task_id=%s AND a.revision=%s AND a.status='pending'
          AND (v.rules->>'dueDate' IS NULL OR v.rules->>'dueDate'>=to_char(now() AT TIME ZONE 'UTC','YYYY-MM-DD'))
        ORDER BY a.id,p.id""", (REMINDER_COOLDOWN, task_id, revision))
    rows = cur.fetchall()
    cur.execute("SELECT now() AS current_time")
    now = cur.fetchone()["current_time"]
    grouped = {}
    for r in rows:
        item = grouped.setdefault(r["id"], {"assignmentId": r["id"], "childId": r["child_id"],
            "nickname": r["nickname"], "packId": r["pack_id"], "profiles": [], "eligible": True})
        sync = r["synced_at"]
        known = (r["profile_id"] and r["delivery_status"] == "ready" and r["ready_at"] is not None
                 and sync is not None and now - SYNC_FRESHNESS <= sync <= now)
        if not known or r["started"] or r["recent"]:
            item["eligible"] = False
        elif r["profile_id"]:
            item["profiles"].append(r["profile_id"])
    return [r for r in grouped.values() if r["eligible"] and r["profiles"]]


def reminder_candidates(conn, token, task_id, revision):
    if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", task_id) or type(revision) is not int or revision < 1:
        raise ValueError("invalid task revision")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT class_id FROM tasks WHERE id=%s AND cancelled_at IS NULL FOR SHARE", (task_id,))
        task = cur.fetchone()
        if not task:
            raise TaskDenied()
        _authorize(conn, cur, token, task["class_id"])
        cur.execute("SELECT 1 FROM task_revisions WHERE task_id=%s AND revision=%s", (task_id, revision))
        if not cur.fetchone():
            raise TaskDenied()
        items = _candidates(cur, task_id, revision)
        return {"items": [{k: v for k, v in item.items() if k not in ("profiles", "eligible")} for item in items]}


def send_reminders(conn, token, task_id, revision, request_key, assignment_ids):
    """Queue only the explicitly confirmed assignments, atomically and idempotently."""
    valid_id = lambda v: isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", v)
    if (not valid_id(task_id) or not valid_id(request_key) or type(revision) is not int or revision < 1
            or not isinstance(assignment_ids, list) or not 1 <= len(assignment_ids) <= 100
            or any(not valid_id(v) for v in assignment_ids) or len(set(assignment_ids)) != len(assignment_ids)):
        raise ValueError("invalid reminder request")
    ids = sorted(assignment_ids)
    fingerprint = hashlib.sha256(json.dumps([task_id, revision, ids], separators=(",", ":")).encode()).hexdigest()
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT class_id FROM tasks WHERE id=%s AND cancelled_at IS NULL FOR UPDATE", (task_id,))
        task = cur.fetchone()
        if not task:
            raise TaskDenied()
        account = _authorize(conn, cur, token, task["class_id"])
        cur.execute("SELECT 1 FROM task_revisions WHERE task_id=%s AND revision=%s", (task_id, revision))
        if not cur.fetchone():
            raise TaskDenied()
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (account + ':' + request_key,))
        cur.execute("SELECT id,fingerprint FROM class_reminder_requests WHERE account_id=%s AND request_key=%s",
                    (account, request_key))
        previous = cur.fetchone()
        if previous:
            if previous["fingerprint"] != fingerprint:
                raise TaskConflict()
            cur.execute("SELECT count(*) AS n FROM class_reminders WHERE request_id=%s", (previous["id"],))
            return {"requestId": previous["id"], "deliveryCount": cur.fetchone()["n"], "status": "queued"}
        # Serialize against progress changes and concurrent sends for these assignments.
        cur.execute("SELECT id FROM assignments WHERE task_id=%s AND revision=%s AND id=ANY(%s) ORDER BY id FOR UPDATE",
                    (task_id, revision, ids))
        if len(cur.fetchall()) != len(ids):
            raise TaskConflict()
        cur.execute("""SELECT e.id,g.id,p.id,b.id,dev.id,pub.pack_id FROM assignments a
            JOIN enrollments e ON e.id=a.enrollment_id
            JOIN class_grants g ON g.id=a.feedback_grant_id
            JOIN device_profiles p ON p.child_id=a.child_id AND p.ended_at IS NULL
            JOIN device_bindings b ON b.id=p.binding_id
            JOIN devices dev ON dev.id=b.device_id
            JOIN story_pack_publications pub ON pub.pack_id=a.pack_id
            WHERE a.id=ANY(%s) ORDER BY a.id,p.id FOR SHARE OF e,g,p,b,dev,pub""", (ids,))
        cur.fetchall()
        eligible = {item["assignmentId"]: item for item in _candidates(cur, task_id, revision)}
        if any(id_ not in eligible for id_ in ids):
            raise TaskConflict()
        batch = uuid.uuid4().hex
        cur.execute("INSERT INTO class_reminder_requests(id,account_id,request_key,fingerprint) VALUES (%s,%s,%s,%s)",
                    (batch, account, request_key, fingerprint))
        count = 0
        for id_ in ids:
            item = eligible[id_]
            for profile in item["profiles"]:
                cur.execute("""INSERT INTO class_reminders(id,request_id,assignment_id,profile_id,child_id,pack_id,
                    due_at,expires_at,audio_id) VALUES (%s,%s,%s,%s,%s,%s,now(),now()+interval '1 hour','task-unread')""",
                    (uuid.uuid4().hex, batch, id_, profile, item["childId"], item["packId"]))
                count += 1
        return {"requestId": batch, "deliveryCount": count, "status": "queued"}
