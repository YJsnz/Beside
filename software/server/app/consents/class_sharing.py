"""Guardian-controlled, independently versioned classroom sharing grants."""
import uuid

from ..classrooms import service as classrooms

PURPOSES = ("question_text", "class_board", "memory_replay")


def _scope(conn, cur, token, enrollment):
    if not isinstance(enrollment, str) or not 1 <= len(enrollment) <= 128:
        raise ValueError("invalid enrollment")
    account = classrooms._principal(conn, cur, "parent", token)
    cur.execute("""SELECT e.child_id,e.class_id,e.status FROM enrollments e
        JOIN child_access a ON a.child_id=e.child_id AND a.role='guardian'
        JOIN family_members m ON m.id=a.member_id AND m.family_id=a.family_id
        WHERE e.id=%s AND m.account_id=%s AND m.ended_at IS NULL
        FOR UPDATE OF e FOR SHARE OF a,m""", (enrollment, account))
    row = cur.fetchone()
    if not row:
        raise classrooms.ClassDenied()
    if row[2] not in ("pending", "active"):
        raise classrooms.ClassConflict()
    return account, row[0], row[1]


def _items(cur, enrollment):
    cur.execute("""SELECT purpose,id,expires_at FROM class_grants WHERE enrollment_id=%s
        AND revoked_at IS NULL AND granted_at<=now() AND (expires_at IS NULL OR expires_at>now())""", (enrollment,))
    current = {purpose: (id_, expiry) for purpose, id_, expiry in cur.fetchall()}
    return {"items": [{"purpose": p, "grantId": current[p][0] if p in current else None,
                        "expiresAt": current[p][1].isoformat() if p in current and current[p][1] else None}
                       for p in PURPOSES]}


def list_permissions(conn, token, enrollment):
    with conn.transaction(), conn.cursor() as cur:
        _scope(conn, cur, token, enrollment)
        return _items(cur, enrollment)


def set_permission(conn, token, enrollment, purpose, enabled, expected):
    if purpose not in PURPOSES or type(enabled) is not bool or (expected is not None and
            (not isinstance(expected, str) or not 1 <= len(expected) <= 128)):
        raise ValueError("invalid permission")
    with conn.transaction(), conn.cursor() as cur:
        account, child, class_id = _scope(conn, cur, token, enrollment)
        cur.execute("""SELECT id,expires_at,granted_at FROM class_grants WHERE enrollment_id=%s AND purpose=%s
            AND revoked_at IS NULL FOR UPDATE""", (enrollment, purpose))
        row = cur.fetchone()
        cur.execute("SELECT clock_timestamp()")
        now = cur.fetchone()[0]
        active = row[0] if row and row[2] <= now and (row[1] is None or row[1] > now) else None
        if expected != active:
            raise classrooms.ClassConflict()
        if row and (not enabled or active is None):
            cur.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (row[0],))
        if enabled and active is None:
            cur.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
                VALUES (%s,%s,%s,%s,%s,%s)""", (uuid.uuid4().hex, enrollment, child, class_id, purpose, account))
        return _items(cur, enrollment)
