"""Single-use, recipient-bound companion invitations for selected children."""
import hashlib
import re
import secrets
import uuid

from ..questions.answers import _id, _principal


def _digest(code):
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def invite_companion(conn, token, family_id, recipient_id, child_ids):
    _id(family_id)
    _id(recipient_id)
    if (not isinstance(child_ids, list) or not 1 <= len(child_ids) <= 100
            or any(not isinstance(x, str) for x in child_ids) or len(set(child_ids)) != len(child_ids)):
        raise ValueError("invalid children")
    for child in child_ids:
        _id(child)
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        cur.execute("SELECT id FROM families WHERE id=%s FOR UPDATE", (family_id,))
        if not cur.fetchone() or account == recipient_id:
            raise PermissionError()
        cur.execute("""SELECT id FROM family_members WHERE family_id=%s AND account_id=%s
            AND is_admin AND ended_at IS NULL FOR SHARE""", (family_id, account))
        member = cur.fetchone()
        cur.execute("SELECT id FROM accounts WHERE id=%s AND disabled_at IS NULL FOR SHARE", (recipient_id,))
        if not member or not cur.fetchone():
            raise PermissionError()
        cur.execute("""SELECT child_id FROM child_access WHERE member_id=%s AND family_id=%s
            AND role='guardian' AND child_id=ANY(%s) FOR SHARE""", (member[0], family_id, child_ids))
        if {r[0] for r in cur.fetchall()} != set(child_ids):
            raise PermissionError()
        cur.execute("""UPDATE family_invitations SET revoked_at=now() WHERE family_id=%s AND recipient_id=%s
            AND consumed_at IS NULL AND revoked_at IS NULL""", (family_id, recipient_id))
        code = secrets.token_urlsafe(18)
        invitation = str(uuid.uuid4())
        cur.execute("""INSERT INTO family_invitations
            (id,family_id,issuer_id,recipient_id,token_digest,expires_at)
            VALUES (%s,%s,%s,%s,%s,now()+interval '24 hours')""",
            (invitation, family_id, member[0], recipient_id, _digest(code)))
        for child in child_ids:
            cur.execute("""INSERT INTO invitation_children(invitation_id,child_id,family_id,role,approved_by)
                VALUES (%s,%s,%s,'companion',%s)""", (invitation, child, family_id, member[0]))
        return {"code": code, "validHours": 24}


def accept_companion(conn, token, code):
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24}", code):
        raise ValueError("invalid invitation")
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        cur.execute("""SELECT id,family_id FROM family_invitations
            WHERE token_digest=%s AND recipient_id=%s""", (_digest(code), account))
        ref = cur.fetchone()
        if not ref:
            raise PermissionError()
        invitation, family = ref
        cur.execute("SELECT id FROM families WHERE id=%s FOR UPDATE", (family,))
        cur.execute("""SELECT issuer_id,consumed_at,revoked_at,expires_at>clock_timestamp()
            FROM family_invitations WHERE id=%s FOR UPDATE""", (invitation,))
        issuer, consumed, revoked, valid = cur.fetchone()
        cur.execute("""SELECT id FROM family_members WHERE family_id=%s AND account_id=%s
            AND ended_at IS NULL FOR SHARE""", (family, account))
        existing = cur.fetchone()
        if consumed:
            if not existing:
                raise PermissionError()
            cur.execute("""SELECT 1 FROM invitation_children i WHERE i.invitation_id=%s
                AND NOT EXISTS (SELECT 1 FROM child_access a WHERE a.member_id=%s
                    AND a.child_id=i.child_id) LIMIT 1""", (invitation, existing[0]))
            if cur.fetchone():
                raise PermissionError()
            return {"memberId": existing[0]}
        if revoked or not valid:
            raise PermissionError()
        cur.execute("""SELECT id FROM family_members WHERE id=%s AND family_id=%s
            AND is_admin AND ended_at IS NULL FOR SHARE""", (issuer, family))
        if not cur.fetchone():
            raise PermissionError()
        cur.execute("""SELECT i.child_id FROM invitation_children i JOIN child_access a
            ON a.child_id=i.child_id AND a.family_id=i.family_id AND a.member_id=i.approved_by
            WHERE i.invitation_id=%s AND i.approved_by=%s AND i.role='companion'
            AND a.role='guardian' FOR SHARE OF i,a""", (invitation, issuer))
        children = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT count(*) FROM invitation_children WHERE invitation_id=%s", (invitation,))
        if not children or len(children) != cur.fetchone()[0]:
            raise PermissionError()
        member = existing[0] if existing else str(uuid.uuid4())
        if not existing:
            cur.execute("INSERT INTO family_members(id,family_id,account_id) VALUES (%s,%s,%s)", (member, family, account))
        for child in children:
            cur.execute("""INSERT INTO child_access(member_id,child_id,family_id,role)
                VALUES (%s,%s,%s,'companion') ON CONFLICT (member_id,child_id) DO NOTHING""", (member, child, family))
        cur.execute("UPDATE family_invitations SET consumed_at=now() WHERE id=%s", (invitation,))
        return {"memberId": member}


def revoke_companion(conn, token, family_id, child_id, member_id):
    for value in (family_id, child_id, member_id):
        _id(value)
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        cur.execute("SELECT id FROM families WHERE id=%s FOR UPDATE", (family_id,))
        if not cur.fetchone():
            raise PermissionError()
        cur.execute("""SELECT m.id FROM family_members m JOIN child_access a ON a.member_id=m.id
            WHERE m.family_id=%s AND m.account_id=%s AND m.is_admin AND m.ended_at IS NULL
            AND a.child_id=%s AND a.role='guardian' FOR SHARE OF m,a""", (family_id, account, child_id))
        if not cur.fetchone():
            raise PermissionError()
        cur.execute("""SELECT m.account_id FROM family_members m JOIN child_access a ON a.member_id=m.id
            WHERE m.id=%s AND m.family_id=%s AND m.ended_at IS NULL AND a.child_id=%s
            AND a.role='companion' FOR UPDATE OF m,a""", (member_id, family_id, child_id))
        target = cur.fetchone()
        if not target:
            raise PermissionError()
        cur.execute("DELETE FROM child_access WHERE member_id=%s AND child_id=%s", (member_id, child_id))
        cur.execute("""UPDATE family_invitations i SET revoked_at=now() WHERE family_id=%s
            AND recipient_id=%s AND consumed_at IS NULL AND revoked_at IS NULL
            AND EXISTS (SELECT 1 FROM invitation_children c WHERE c.invitation_id=i.id AND c.child_id=%s)""",
            (family_id, target[0], child_id))
        return {"revoked": True}
