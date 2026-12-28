"""Current-permission account notification inbox."""
import json

from psycopg.rows import dict_row

from ..questions.answers import _id, _principal
from ..worker.notifications import recipient_authorized


def list_notifications(conn, role, token, before=None):
    if before is not None:
        _id(before)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = _principal(conn, cur, role, token)
        position = None
        if before is not None:
            cur.execute("SELECT created_at,outbox_id FROM account_notifications WHERE account_id=%s AND outbox_id=%s",
                        (account, before))
            position = cur.fetchone()
            if not position:
                raise PermissionError()
        cur.execute("""SELECT n.outbox_id,n.created_at,n.read_at,c.kind,c.resource_id
            FROM account_notifications n JOIN notification_outbox o ON o.id=n.outbox_id
            JOIN changes c USING(scope_id,cursor_value)
            WHERE n.account_id=%s AND (%s::timestamptz IS NULL OR (n.created_at,n.outbox_id)<(%s,%s))
            ORDER BY n.created_at DESC,n.outbox_id DESC LIMIT 51""",
            (account, position["created_at"] if position else None,
             position["created_at"] if position else None, position["outbox_id"] if position else None))
        rows = cur.fetchall()
        items = []
        for row in rows[:50]:
            if recipient_authorized(cur, account, row["kind"], row["resource_id"], role):
                items.append({"id": row["outbox_id"], "kind": row["kind"], "createdAt": row["created_at"].isoformat(),
                              "readAt": row["read_at"].isoformat() if row["read_at"] else None})
        return {"items": items, "nextBefore": rows[49]["outbox_id"] if len(rows) > 50 else None}


def open_notification(conn, role, token, notification_id):
    _id(notification_id)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = _principal(conn, cur, role, token)
        cur.execute("""SELECT c.kind,c.resource_id FROM account_notifications n
            JOIN notification_outbox o ON o.id=n.outbox_id JOIN changes c USING(scope_id,cursor_value)
            WHERE n.account_id=%s AND n.outbox_id=%s FOR UPDATE OF n""", (account, notification_id))
        row = cur.fetchone()
        if not row or not recipient_authorized(cur, account, row["kind"], row["resource_id"], role):
            raise PermissionError()
        detail = {"kind": row["kind"], "resourceId": row["resource_id"]}
        if row["kind"] == "unread_reading":
            cur.execute("""SELECT r.consecutive_days,c.nickname FROM unread_reminders r
                JOIN children c ON c.id=r.child_id WHERE r.id=%s""", (row["resource_id"],))
            reminder = cur.fetchone()
            detail["title"] = str(reminder["nickname"]) + " 已连续 " + str(reminder["consecutive_days"]) + " 天未阅读"
        if row["kind"] == "class_task":
            cur.execute("""SELECT p.manifest_bytes,v.rules FROM assignments a
                JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
                JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
                  AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
                JOIN children c ON c.id=a.child_id
                JOIN child_access ca ON ca.child_id=c.id AND ca.family_id=c.family_id AND ca.role='guardian'
                JOIN family_members m ON m.id=ca.member_id AND m.family_id=c.family_id AND m.ended_at IS NULL
                JOIN task_revisions v ON v.task_id=a.task_id AND v.revision=a.revision
                JOIN story_pack_publications p ON p.pack_id=a.pack_id AND p.expires_at>now()
                WHERE a.task_id=%s AND m.account_id=%s ORDER BY a.revision DESC,a.id LIMIT 1""",
                (row["resource_id"], account))
            task = cur.fetchone()
            manifest = json.loads(bytes(task["manifest_bytes"])) if task else {}
            detail["title"] = str(manifest.get("title") or "班级阅读任务")[:200]
            detail["dueDate"] = (task["rules"].get("dueDate") or "") if task else ""
        cur.execute("UPDATE account_notifications SET read_at=COALESCE(read_at,now()) WHERE outbox_id=%s AND account_id=%s",
                    (notification_id, account))
        return detail
