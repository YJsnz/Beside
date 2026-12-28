"""Parent-only discussion history, with live source authorization on every row."""
from datetime import datetime, time, timedelta, timezone
import re

from psycopg.rows import dict_row

from ..dashboard.history import _day
from ..dashboard.service import authorize_parent_child
from ..questions.answers import _principal
from .service import _thread


def discussion_history(conn, token, child_id, first, last, before=None, limit=50):
    start, end = _day(first), _day(last)
    if start > end or (before is not None and
                       (not isinstance(before, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", before))):
        raise ValueError("invalid history filter")
    lower = datetime.combine(start, time.min, timezone.utc)
    upper = datetime.combine(end + timedelta(days=1), time.min, timezone.utc)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        authorize_parent_child(conn, cur, token, child_id)
        account = _principal(conn, cur, "parent", token)
        base = """FROM family_discussions d
            LEFT JOIN assignments a ON a.id=d.assignment_id
            LEFT JOIN question_requests q ON q.id=d.question_id
            WHERE d.guardian_id=%s AND COALESCE(a.child_id,q.child_id)=%s
            AND d.created_at>=%s AND d.created_at<%s"""
        args = (account, child_id, lower, upper)
        boundary = None
        if before is not None:
            cur.execute("SELECT d.created_at,d.id " + base + " AND d.id=%s", (*args, before))
            boundary = cur.fetchone()
            if not boundary:
                raise ValueError("invalid history cursor")
            _thread(cur, "parent", account, before)
        items = []
        while len(items) <= limit:
            cur.execute("SELECT d.id,d.created_at " + base + """
                AND (%s::timestamptz IS NULL OR (d.created_at,d.id)<(%s::timestamptz,%s::text))
                ORDER BY d.created_at DESC,d.id DESC LIMIT 100""",
                (*args, boundary["created_at"] if boundary else None,
                 boundary["created_at"] if boundary else None, boundary["id"] if boundary else None))
            rows = cur.fetchall()
            for row in rows:
                boundary = row
                try:
                    _, scope = _thread(cur, "parent", account, row["id"])
                except PermissionError:
                    continue
                cur.execute("""SELECT m.sequence,m.sender_id,m.sent_at,
                    COALESCE((SELECT sequence FROM discussion_read_positions
                      WHERE discussion_id=m.discussion_id AND account_id=
                        CASE WHEN m.sender_id=%s THEN %s ELSE %s END),0) AS read_sequence
                    FROM discussion_messages m WHERE m.discussion_id=%s
                    ORDER BY m.sequence DESC LIMIT 1""",
                    (account, scope["teacher_id"], account, row["id"]))
                message = cur.fetchone()
                status = ("empty" if not message else "read" if message["read_sequence"] >= message["sequence"]
                          else "sent" if message["sender_id"] == account else "unread")
                items.append({"id": row["id"], "createdAt": row["created_at"].isoformat(),
                              "kind": scope["kind"], "title": scope["title"], "className": scope["class_name"],
                              "status": status, "lastMessageAt": message["sent_at"].isoformat() if message else None})
                if len(items) > limit:
                    break
            if len(rows) < 100 or len(items) > limit:
                break
        return {"items": items[:limit], "nextBefore": items[limit - 1]["id"] if len(items) > limit else None}
