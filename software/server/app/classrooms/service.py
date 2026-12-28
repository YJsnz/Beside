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
