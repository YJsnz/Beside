"""Purpose-specific family voice grants and short private messages."""
import hashlib
import uuid

from .practice_media import _wav
from .encouragement import _profile
from ..ai.parent_assistant.sessions import _guardian
from ..questions.answers import _id, _principal

PURPOSES = ("family_voice", "question_audio")


def _purpose(value):
    if value not in PURPOSES:
        raise ValueError("invalid purpose")
    return value


def _member(cur, account, child):
    cur.execute("""SELECT m.id FROM family_members m JOIN child_access a
        ON a.member_id=m.id AND a.family_id=m.family_id JOIN accounts u ON u.id=m.account_id
        WHERE m.account_id=%s AND a.child_id=%s AND m.ended_at IS NULL AND u.disabled_at IS NULL
        FOR SHARE OF m,a,u""", (account, child))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    return row[0]


def _valid(cur, child, grant):
    _id(grant)
    cur.execute("""SELECT g.recipient_id,g.purpose FROM family_voice_grants g
        JOIN family_members r ON r.id=g.recipient_id AND r.family_id=g.family_id
        JOIN child_access ra ON ra.member_id=r.id AND ra.child_id=g.child_id
        JOIN accounts ru ON ru.id=r.account_id
        JOIN family_members m ON m.id=g.guardian_id AND m.family_id=g.family_id
        JOIN child_access a ON a.member_id=m.id AND a.child_id=g.child_id AND a.role='guardian'
        JOIN accounts u ON u.id=m.account_id
        WHERE g.id=%s AND g.child_id=%s AND g.revoked_at IS NULL
          AND r.ended_at IS NULL AND m.ended_at IS NULL AND ru.disabled_at IS NULL AND u.disabled_at IS NULL
        FOR SHARE OF g,r,ra,ru,m,a,u""", (grant, child))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    return row


def grants(conn, token, child):
    _id(child)
    with conn.transaction(), conn.cursor() as cur:
        guardian, family = _guardian(conn, cur, token, child)
        cur.execute("""SELECT m.id,a.role,m.account_id FROM family_members m JOIN child_access a
            ON a.member_id=m.id AND a.family_id=m.family_id JOIN accounts u ON u.id=m.account_id
            WHERE a.child_id=%s AND m.family_id=%s AND m.ended_at IS NULL AND u.disabled_at IS NULL
            ORDER BY m.id""", (child, family))
        members = cur.fetchall()
        items = []
        for member, role, account in members:
            for purpose in PURPOSES:
                cur.execute("""SELECT id FROM family_voice_grants WHERE child_id=%s AND recipient_id=%s
                    AND purpose=%s AND revoked_at IS NULL""", (child, member, purpose))
                row = cur.fetchone()
                gid = None
                if row:
                    try:
                        _valid(cur, child, row[0])
                        gid = row[0]
                    except PermissionError:
                        pass
                items.append({"memberId": member, "accountId": account, "role": role, "purpose": purpose, "grantId": gid})
        return {"items": items}


def set_grant(conn, token, child, recipient, purpose, enabled):
    _id(child); _id(recipient); _purpose(purpose)
    if type(enabled) is not bool:
        raise ValueError("invalid permission")
    with conn.transaction(), conn.cursor() as cur:
        guardian, family = _guardian(conn, cur, token, child)
        cur.execute("""SELECT 1 FROM family_members m JOIN child_access a ON a.member_id=m.id
            AND a.family_id=m.family_id JOIN accounts u ON u.id=m.account_id
            WHERE m.id=%s AND m.family_id=%s AND a.child_id=%s AND m.ended_at IS NULL
            AND u.disabled_at IS NULL FOR SHARE OF m,a,u""", (recipient, family, child))
        if not cur.fetchone():
            raise PermissionError()
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (child+":"+recipient+":"+purpose,))
        cur.execute("""SELECT id FROM family_voice_grants WHERE child_id=%s AND recipient_id=%s
            AND purpose=%s AND revoked_at IS NULL FOR UPDATE""", (child, recipient, purpose))
        old = cur.fetchone()
        if enabled:
            if old:
                _valid(cur, child, old[0])
                return {"grantId": old[0]}
            gid = str(uuid.uuid4())
            cur.execute("""INSERT INTO family_voice_grants(id,child_id,family_id,recipient_id,guardian_id,purpose)
                VALUES (%s,%s,%s,%s,%s,%s)""", (gid, child, family, recipient, guardian, purpose))
            return {"grantId": gid}
        if old:
            cur.execute("UPDATE family_voice_grants SET revoked_at=now() WHERE id=%s", (old[0],))
            cur.execute("UPDATE family_voice_shares SET audio=NULL WHERE grant_id=%s", (old[0],))
        return {"grantId": None}


def device_grants(conn, token, profile):
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        cur.execute("SELECT id FROM family_voice_grants WHERE child_id=%s AND revoked_at IS NULL ORDER BY id", (child,))
        ids = [r[0] for r in cur.fetchall()]
        items = []
        for gid in ids:
            try:
                _, purpose = _valid(cur, child, gid)
            except PermissionError:
                continue
            items.append({"id": gid, "purpose": purpose})
        return {"items": items}


def share(conn, token, profile, grant, session, action, raw):
    _id(session); _id(action); _id(grant)
    audio = _wav(raw, 10)
    digest = hashlib.sha256(audio).hexdigest()
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        _valid(cur, child, grant)
        cur.execute("""SELECT 1 FROM reading_sessions WHERE id=%s AND profile_id=%s AND child_id=%s
            AND ended_at IS NOT NULL FOR SHARE""", (session, profile, child))
        if not cur.fetchone():
            raise PermissionError()
        sid = str(uuid.uuid4())
        cur.execute("""INSERT INTO family_voice_shares(id,grant_id,session_id,action_id,audio,audio_sha256)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (grant_id,session_id,action_id) DO NOTHING RETURNING id""",
            (sid, grant, session, action, audio, digest))
        if not cur.fetchone():
            cur.execute("""SELECT id,audio_sha256 FROM family_voice_shares
                WHERE grant_id=%s AND session_id=%s AND action_id=%s""", (grant, session, action))
            sid, old_digest = cur.fetchone()
            if old_digest != digest:
                raise RuntimeError("revision conflict")
        return {"id": sid, "actionId": action}


def inbox(conn, token, child):
    _id(child)
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        member = _member(cur, account, child)
        cur.execute("""SELECT s.id,s.grant_id,s.session_id,g.purpose,s.created_at FROM family_voice_shares s
            JOIN family_voice_grants g ON g.id=s.grant_id WHERE g.child_id=%s AND g.recipient_id=%s
            AND s.audio IS NOT NULL AND g.revoked_at IS NULL ORDER BY s.created_at DESC,s.id LIMIT 100""", (child, member))
        rows = cur.fetchall()
        items = []
        for sid, gid, session, purpose, created in rows:
            try:
                _valid(cur, child, gid)
            except PermissionError:
                continue
            items.append({"id": sid, "sessionId": session, "purpose": purpose, "createdAt": created.isoformat()})
        return {"items": items}


def receiving_children(conn, token):
    """List only children for whom this member has a live receiving grant."""
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        cur.execute("""SELECT g.child_id,c.nickname,g.id FROM family_voice_grants g
            JOIN children c ON c.id=g.child_id JOIN family_members m ON m.id=g.recipient_id
            WHERE m.account_id=%s AND m.ended_at IS NULL AND g.revoked_at IS NULL
            ORDER BY g.child_id,g.id""", (account,))
        rows = cur.fetchall()
        result = {}
        for child, nickname, grant in rows:
            try:
                _valid(cur, child, grant)
            except PermissionError:
                continue
            result[child] = {"id": child, "nickname": nickname}
        return {"items": list(result.values())}


def audio(conn, token, child, sid):
    _id(child); _id(sid)
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        member = _member(cur, account, child)
        cur.execute("""SELECT s.grant_id FROM family_voice_shares s JOIN family_voice_grants g ON g.id=s.grant_id
            WHERE s.id=%s AND g.child_id=%s AND g.recipient_id=%s FOR SHARE OF s""", (sid, child, member))
        row = cur.fetchone()
        if not row or _valid(cur, child, row[0])[0] != member:
            raise PermissionError()
        cur.execute("SELECT audio FROM family_voice_shares WHERE id=%s", (sid,))
        data = cur.fetchone()[0]
        if data is None:
            raise PermissionError()
        return bytes(data)
