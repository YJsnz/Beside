"""Persist an account change and its notification in the caller's transaction."""
import re
import uuid

KINDS = frozenset(("class_task", "discussion", "family_plan", "question", "permission", "unread_reading"))


def queue_change(cur, account_id, kind, resource_id, operation="upsert"):
    """The caller must own the business transaction and authorize the recipient."""
    valid_id = lambda value: isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value)
    if not valid_id(account_id) or not valid_id(resource_id) or kind not in KINDS or operation not in ("upsert", "revoke"):
        raise ValueError("invalid change")
    scope = "account:" + account_id
    # Updating the head locks this scope until commit, preserving commit order.
    cur.execute("""WITH head AS (
        INSERT INTO sync_heads(scope_id,last_cursor) VALUES (%s,1)
        ON CONFLICT(scope_id) DO UPDATE SET last_cursor=sync_heads.last_cursor+1
        RETURNING scope_id,last_cursor
    ), change AS (
        INSERT INTO changes(scope_id,cursor_value,kind,resource_id,operation)
        SELECT scope_id,last_cursor,%s,%s,%s FROM head RETURNING scope_id,cursor_value
    ) INSERT INTO notification_outbox(id,scope_id,cursor_value)
      SELECT %s,scope_id,cursor_value FROM change""",
        (scope, kind, resource_id, operation, uuid.uuid4().hex))


def queue_task_change(cur, task_id):
    """Notify current guardians of affected children without storing message text."""
    cur.execute("""SELECT DISTINCT m.account_id FROM assignments a
        JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
        JOIN class_grants g ON g.id=a.feedback_grant_id AND g.revoked_at IS NULL
          AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
        JOIN children c ON c.id=a.child_id
        JOIN child_access ca ON ca.child_id=c.id AND ca.family_id=c.family_id AND ca.role='guardian'
        JOIN family_members m ON m.id=ca.member_id AND m.family_id=c.family_id AND m.ended_at IS NULL
        JOIN accounts u ON u.id=m.account_id AND u.disabled_at IS NULL
        WHERE a.task_id=%s ORDER BY m.account_id""", (task_id,))
    accounts = [r["account_id"] for r in cur.fetchall()]
    for account in accounts:
        queue_change(cur, account, "class_task", task_id)
