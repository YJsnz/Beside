"""Conservative, current classroom unread-reminder eligibility."""
from datetime import timedelta
import re

from psycopg.rows import dict_row

from .tiers import _authorize
from .service import TaskDenied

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
        JOIN story_pack_publications pub ON pub.pack_id=a.pack_id AND pub.visibility='public'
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
