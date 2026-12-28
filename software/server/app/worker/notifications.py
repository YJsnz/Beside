"""Materialize authorized notifications from the transactional outbox."""
from psycopg.rows import dict_row


def recipient_authorized(cur, account, kind, resource, role=None):
    cur.execute("SELECT id FROM accounts WHERE id=%s AND disabled_at IS NULL FOR SHARE", (account,))
    if not cur.fetchone():
        return False
    if kind == "unread_reading":
        if role not in (None, "parent"):
            return False
        cur.execute("""SELECT 1 FROM unread_reminders r JOIN unread_reminder_recipients n ON n.reminder_id=r.id
            JOIN child_access a ON a.child_id=r.child_id AND a.role='guardian'
            JOIN family_members m ON m.id=a.member_id AND m.family_id=a.family_id AND m.ended_at IS NULL
            WHERE r.id=%s AND n.account_id=%s AND m.account_id=%s FOR SHARE OF r,n,a,m""",
            (resource, account, account))
        return cur.fetchone() is not None
    if kind == "class_task":
        if role not in (None, "parent"):
            return False
        cur.execute("""SELECT a.id FROM assignments a
            JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
            JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
              AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
            JOIN children c ON c.id=a.child_id
            JOIN child_access ca ON ca.child_id=c.id AND ca.family_id=c.family_id AND ca.role='guardian'
            JOIN family_members m ON m.id=ca.member_id AND m.family_id=c.family_id AND m.ended_at IS NULL
            WHERE a.task_id=%s AND m.account_id=%s LIMIT 1 FOR SHARE OF a,e,g,c,ca,m""", (resource, account))
        return cur.fetchone() is not None
    if kind == "discussion":
        # Reuse the same live participant and source checks as the discussion API.
        from ..discussions.service import _eligible
        cur.execute("SELECT * FROM family_discussions WHERE id=%s FOR SHARE", (resource,))
        thread = cur.fetchone()
        if not thread or account not in (thread["guardian_id"], thread["teacher_id"]):
            return False
        if role == "parent" and account != thread["guardian_id"] or role == "teacher" and account != thread["teacher_id"]:
            return False
        role = role or ("parent" if account == thread["guardian_id"] else "teacher")
        source_kind = "task" if thread["assignment_id"] else "question"
        source = thread["assignment_id"] or thread["question_id"]
        return any(r["guardian_id"] == thread["guardian_id"] and r["teacher_id"] == thread["teacher_id"]
                   for r in _eligible(cur, role, account, source_kind, source))
    return False


def _store_notification(cur, item, account):
    cur.execute("""INSERT INTO account_notifications(outbox_id,account_id) VALUES (%s,%s)
        ON CONFLICT (outbox_id) DO NOTHING""", (item["id"], account))


def deliver_one(conn):
    """Commit the inbox row and terminal state together. Concurrent workers skip locks."""
    item_id = None
    try:
        with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""SELECT o.id,o.scope_id,c.kind,c.resource_id,c.operation
                FROM notification_outbox o JOIN changes c USING(scope_id,cursor_value)
                WHERE o.sent_at IS NULL AND o.discarded_at IS NULL AND o.next_try_at<=now()
                ORDER BY o.next_try_at,o.id LIMIT 1 FOR UPDATE OF o SKIP LOCKED""")
            item = cur.fetchone()
            if not item:
                return "empty"
            item_id = item["id"]
            scope = item["scope_id"]
            account = scope[len("account:"):] if scope.startswith("account:") else ""
            if not account or not recipient_authorized(cur, account, item["kind"], item["resource_id"]):
                cur.execute("""UPDATE notification_outbox SET discarded_at=now(),attempts=attempts+1
                    WHERE id=%s""", (item_id,))
                return "discarded"
            _store_notification(cur, item, account)
            cur.execute("UPDATE notification_outbox SET sent_at=now(),attempts=attempts+1 WHERE id=%s", (item_id,))
            return "delivered"
    except Exception:
        if item_id is None:
            raise
        # The business write rolled back. A later worker can safely retry.
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("""UPDATE notification_outbox SET attempts=LEAST(attempts+1,1000000),
                next_try_at=now()+make_interval(secs=>power(2,LEAST(attempts,8))::int)
                WHERE id=%s AND sent_at IS NULL AND discarded_at IS NULL""", (item_id,))
        return "retry"
