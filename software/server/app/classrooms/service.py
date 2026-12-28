"""Authorized classroom creation, invitations and enrollment transitions."""
import hashlib
import json
import secrets
import uuid

from ..auth.sessions import authenticate_session
from ..dashboard.service import DashboardUnauthorized
from .qualification import require_teacher_qualification


class ClassDenied(Exception):
    pass


class ClassConflict(Exception):
    pass


def _principal(conn, cur, role, token):
    p = authenticate_session(conn, role, token)
    if p is None:
        raise DashboardUnauthorized()
    cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (p.account_id,))
    cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (p.session_id,))
    if authenticate_session(conn, role, token) != p:
        raise DashboardUnauthorized()
    return p.account_id


def create_class(conn, token, name, key):
    if not isinstance(name, str) or not name.strip() or len(name) > 100 or not name.isprintable():
        raise ValueError("invalid class name")
    if not isinstance(key, str) or not 1 <= len(key) <= 100 or not key.isascii() or not key.isalnum():
        raise ValueError("invalid request key")
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "teacher", token)
        require_teacher_qualification(cur, account, ClassDenied)
        class_id = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(["beside:class", account, key])).hex
        cur.execute("INSERT INTO classrooms(id,name) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING id",
                    (class_id, name.strip()))
        if cur.fetchone():
            cur.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES (%s,%s,%s,'lead')",
                        (uuid.uuid4().hex, account, class_id))
        else:
            cur.execute("""SELECT c.name FROM classrooms c JOIN teaching t ON t.class_id=c.id
                           WHERE c.id=%s AND t.account_id=%s AND t.ended_at IS NULL""", (class_id, account))
            row = cur.fetchone()
            if not row or row[0] != name.strip():
                raise ClassConflict()
        return class_id


def issue_invite(conn, token, class_id):
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "teacher", token)
        cur.execute("SELECT id FROM classrooms WHERE id=%s FOR UPDATE", (class_id,))
        if cur.fetchone() is None:
            raise ClassDenied()
        cur.execute("""SELECT id FROM teaching WHERE class_id=%s AND account_id=%s
                       AND role='lead' AND ended_at IS NULL FOR SHARE""", (class_id, account))
        teacher = cur.fetchone()
        if teacher is None:
            raise ClassDenied()
        code = "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(8))
        digest = hashlib.sha256(code.encode()).hexdigest()
        cur.execute("UPDATE class_invites SET revoked_at=now() WHERE class_id=%s AND revoked_at IS NULL", (class_id,))
        cur.execute("""INSERT INTO class_invites(id,class_id,issuer_id,token_digest,expires_at)
                       VALUES (%s,%s,%s,%s,now()+interval '24 hours')""",
                    (uuid.uuid4().hex, class_id, teacher[0], digest))
        return code


def request_enrollment(conn, token, child_id, code, purposes):
    if (not isinstance(child_id, str) or not 1 <= len(child_id) <= 128
            or not isinstance(code, str) or len(code) != 8 or not code.isascii()
            or not code.isalnum() or not isinstance(purposes, list)
            or not purposes or any(p not in ("task_feedback", "question_text", "class_board", "memory_replay")
                                   for p in purposes) or len(set(purposes)) != len(purposes)
            or "task_feedback" not in purposes):
        raise ValueError("invalid enrollment")
    digest = hashlib.sha256(code.encode()).hexdigest()
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        cur.execute("""SELECT c.id FROM children c JOIN child_access a ON a.child_id=c.id
                       JOIN family_members m ON m.id=a.member_id
                       WHERE c.id=%s AND m.account_id=%s AND m.ended_at IS NULL
                         AND a.role='guardian' FOR UPDATE OF c FOR SHARE OF a,m""", (child_id, account))
        if cur.fetchone() is None:
            raise ClassDenied()
        cur.execute("""SELECT i.class_id FROM class_invites i
                       JOIN teaching t ON t.id=i.issuer_id AND t.class_id=i.class_id
                       WHERE i.token_digest=%s AND i.revoked_at IS NULL
                         AND i.expires_at>clock_timestamp() AND t.ended_at IS NULL""", (digest,))
        invite = cur.fetchone()
        if not invite:
            raise ClassDenied()
        class_id = invite[0]
        cur.execute("SELECT id FROM classrooms WHERE id=%s FOR SHARE", (class_id,))
        # Recheck after taking the class lock, since invite rotation locks the class first.
        cur.execute("""SELECT 1 FROM class_invites i JOIN teaching t ON t.id=i.issuer_id
                       WHERE i.token_digest=%s AND i.class_id=%s AND i.revoked_at IS NULL
                         AND i.expires_at>clock_timestamp() AND t.ended_at IS NULL
                       FOR SHARE OF i,t""", (digest, class_id))
        if cur.fetchone() is None:
            raise ClassDenied()
        cur.execute("""SELECT id,status FROM enrollments WHERE child_id=%s AND class_id=%s
                       AND status IN ('pending','active') FOR UPDATE""", (child_id, class_id))
        current = cur.fetchone()
        if current:
            cur.execute("""SELECT purpose FROM class_grants WHERE enrollment_id=%s
                           AND revoked_at IS NULL""", (current[0],))
            if {r[0] for r in cur.fetchall()} != set(purposes):
                raise ClassConflict()
            return current[0], current[1]
        enrollment = uuid.uuid4().hex
        cur.execute("INSERT INTO enrollments(id,child_id,class_id,status) VALUES (%s,%s,%s,'pending')",
                    (enrollment, child_id, class_id))
        for purpose in purposes:
            cur.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
                           VALUES (%s,%s,%s,%s,%s,%s)""",
                        (uuid.uuid4().hex, enrollment, child_id, class_id, purpose, account))
        return enrollment, "pending"


def decide_enrollment(conn, token, enrollment_id, approved):
    if type(approved) is not bool:
        raise ValueError("invalid decision")
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "teacher", token)
        cur.execute("""SELECT e.class_id FROM enrollments e JOIN teaching t ON t.class_id=e.class_id
                       WHERE e.id=%s AND t.account_id=%s AND t.role='lead' AND t.ended_at IS NULL""", (enrollment_id, account))
        row = cur.fetchone()
        if not row:
            raise ClassDenied()
        cur.execute("SELECT id FROM classrooms WHERE id=%s FOR SHARE", (row[0],))
        cur.execute("""SELECT id FROM teaching WHERE class_id=%s AND account_id=%s
                       AND role='lead' AND ended_at IS NULL FOR SHARE""", (row[0], account))
        if not cur.fetchone():
            raise ClassDenied()
        cur.execute("SELECT status FROM enrollments WHERE id=%s FOR UPDATE", (enrollment_id,))
        status = cur.fetchone()[0]
        target = "active" if approved else "rejected"
        if status == target:
            return target
        if status != "pending":
            raise ClassConflict()
        cur.execute("UPDATE enrollments SET status=%s WHERE id=%s", (target, enrollment_id))
        if not approved:
            cur.execute("UPDATE class_grants SET revoked_at=now() WHERE enrollment_id=%s AND revoked_at IS NULL",
                        (enrollment_id,))
        return target


def leave_class(conn, token, enrollment_id):
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        cur.execute("""SELECT e.id,e.status FROM enrollments e JOIN child_access a ON a.child_id=e.child_id
                       JOIN family_members m ON m.id=a.member_id AND m.family_id=a.family_id
                       WHERE e.id=%s AND m.account_id=%s AND m.ended_at IS NULL AND a.role='guardian'
                       FOR UPDATE OF e FOR SHARE OF a,m""", (enrollment_id, account))
        row = cur.fetchone()
        if not row:
            raise ClassDenied()
        if row[1] == "ended":
            return "ended"
        if row[1] not in ("pending", "active"):
            raise ClassConflict()
        cur.execute("UPDATE enrollments SET status='ended' WHERE id=%s", (enrollment_id,))
        cur.execute("UPDATE class_grants SET revoked_at=now() WHERE enrollment_id=%s AND revoked_at IS NULL",
                    (enrollment_id,))
        return "ended"


def revoke_question_grant(conn, token, enrollment_id):
    """Revoke teaching question text without ending task feedback authorization."""
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        cur.execute("""SELECT e.id FROM enrollments e JOIN child_access a ON a.child_id=e.child_id
            JOIN family_members m ON m.id=a.member_id AND m.family_id=a.family_id
            WHERE e.id=%s AND m.account_id=%s AND m.ended_at IS NULL AND a.role='guardian'
            FOR UPDATE OF e FOR SHARE OF a,m""", (enrollment_id, account))
        if not cur.fetchone():
            raise ClassDenied()
        cur.execute("""UPDATE class_grants SET revoked_at=now() WHERE enrollment_id=%s
            AND purpose='question_text' AND revoked_at IS NULL""", (enrollment_id,))
        return "revoked"


def _lead(cur, account, class_id):
    cur.execute("SELECT id FROM classrooms WHERE id=%s FOR UPDATE", (class_id,))
    if not cur.fetchone():
        raise ClassDenied()
    cur.execute("""SELECT id FROM teaching WHERE class_id=%s AND account_id=%s
                   AND role='lead' AND ended_at IS NULL FOR SHARE""", (class_id, account))
    row = cur.fetchone()
    if not row:
        raise ClassDenied()
    return row[0]


def invite_teacher(conn, token, class_id, recipient):
    if not isinstance(recipient, str) or not 1 <= len(recipient) <= 128:
        raise ValueError("invalid recipient")
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "teacher", token)
        issuer = _lead(cur, account, class_id)
        require_teacher_qualification(cur, recipient, ClassDenied)
        cur.execute("SELECT 1 FROM teaching WHERE class_id=%s AND account_id=%s AND ended_at IS NULL",
                    (class_id, recipient))
        if cur.fetchone():
            raise ClassConflict()
        cur.execute("""UPDATE class_teacher_invitations SET revoked_at=now()
                       WHERE class_id=%s AND recipient_id=%s AND accepted_at IS NULL
                         AND revoked_at IS NULL AND expires_at<=now()""", (class_id, recipient))
        cur.execute("""SELECT id FROM class_teacher_invitations WHERE class_id=%s AND recipient_id=%s
                       AND accepted_at IS NULL AND revoked_at IS NULL""", (class_id, recipient))
        existing = cur.fetchone()
        if existing:
            return existing[0]
        invitation = uuid.uuid4().hex
        cur.execute("""INSERT INTO class_teacher_invitations(id,class_id,issuer_id,recipient_id)
                       VALUES (%s,%s,%s,%s)""", (invitation, class_id, issuer, recipient))
        return invitation


def accept_teacher(conn, token, invitation):
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "teacher", token)
        require_teacher_qualification(cur, account, ClassDenied)
        cur.execute("SELECT class_id FROM class_teacher_invitations WHERE id=%s AND recipient_id=%s",
                    (invitation, account))
        row = cur.fetchone()
        if not row:
            raise ClassDenied()
        class_id = row[0]
        cur.execute("SELECT id FROM classrooms WHERE id=%s FOR UPDATE", (class_id,))
        cur.execute("""SELECT i.accepted_at,i.revoked_at,i.expires_at>now(),t.ended_at
                       FROM class_teacher_invitations i JOIN teaching t ON t.id=i.issuer_id
                       WHERE i.id=%s AND i.recipient_id=%s FOR UPDATE OF i FOR SHARE OF t""",
                    (invitation, account))
        accepted, revoked, valid, issuer_ended = cur.fetchone()
        cur.execute("""SELECT id FROM teaching WHERE class_id=%s AND account_id=%s AND ended_at IS NULL""",
                    (class_id, account))
        current = cur.fetchone()
        if accepted and current:
            return class_id
        if accepted or revoked or not valid or issuer_ended or current:
            raise ClassConflict()
        cur.execute("""INSERT INTO teaching(id,account_id,class_id,role) VALUES (%s,%s,%s,'teacher')""",
                    (uuid.uuid4().hex, account, class_id))
        cur.execute("UPDATE class_teacher_invitations SET accepted_at=now() WHERE id=%s", (invitation,))
        return class_id


def end_teaching(conn, token, class_id, teaching_id):
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "teacher", token)
        _lead(cur, account, class_id)
        cur.execute("""SELECT role,ended_at FROM teaching WHERE id=%s AND class_id=%s FOR UPDATE""",
                    (teaching_id, class_id))
        row = cur.fetchone()
        if not row or row[0] != 'teacher':
            raise ClassDenied()
        if row[1] is None:
            cur.execute("UPDATE teaching SET ended_at=now() WHERE id=%s", (teaching_id,))
        return "ended"
