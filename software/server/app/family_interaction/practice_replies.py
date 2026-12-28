"""Private guardian voice replies with separate delivery and playback receipts."""
import hashlib
import uuid

from .practice_media import _segment, _wav
from .encouragement import _profile
from ..ai.parent_assistant.sessions import _guardian
from ..questions.answers import _id


def _owner(cur, member, child):
    cur.execute("""SELECT 1 FROM family_members m JOIN child_access a
        ON a.member_id=m.id AND a.family_id=m.family_id JOIN accounts u ON u.id=m.account_id
        WHERE m.id=%s AND m.ended_at IS NULL AND a.child_id=%s AND a.role='guardian'
          AND u.disabled_at IS NULL FOR SHARE OF m,a,u""", (member, child))
    if not cur.fetchone():
        raise PermissionError()


def _report(cur, child, session, segment):
    _segment(cur, child, session, segment)
    cur.execute("SELECT 1 FROM reading_practice_reports WHERE session_id=%s AND segment_id=%s", (session, segment))
    if not cur.fetchone():
        raise PermissionError()


def _status(cur, rid):
    cur.execute("""SELECT count(*) FILTER (WHERE delivered_at IS NULL),
        count(*) FILTER (WHERE delivered_at IS NOT NULL),count(*) FILTER (WHERE outcome='played'),
        count(*) FILTER (WHERE outcome='interrupted') FROM reading_practice_reply_deliveries WHERE reply_id=%s""", (rid,))
    pending, delivered, played, interrupted = cur.fetchone()
    return {"id": rid, "pending": pending, "delivered": delivered, "played": played, "interrupted": interrupted}


def create_reply(conn, token, child, session, segment, request_key, raw):
    _id(request_key)
    data = _wav(raw, 10)
    digest = hashlib.sha256(data).hexdigest()
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        _report(cur, child, session, segment)
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (member + ":" + request_key,))
        cur.execute("""SELECT id,child_id,session_id,segment_id,audio_sha256,revoked_at
            FROM reading_practice_replies WHERE member_id=%s AND request_key=%s""", (member, request_key))
        old = cur.fetchone()
        if old:
            if old[1:5] != (child, session, segment, digest) or old[5] is not None:
                raise RuntimeError("revision conflict")
            return _status(cur, old[0])
        cur.execute("""SELECT p.id FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id
            JOIN devices d ON d.id=b.device_id WHERE p.child_id=%s AND p.ended_at IS NULL
              AND b.ended_at IS NULL AND d.state='ready' FOR SHARE OF p,b,d""", (child,))
        profiles = [r[0] for r in cur.fetchall()]
        if not profiles:
            raise RuntimeError("revision conflict")
        rid = str(uuid.uuid4())
        cur.execute("""INSERT INTO reading_practice_replies
            (id,session_id,segment_id,child_id,member_id,request_key,audio,audio_sha256)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (rid, session, segment, child, member, request_key, data, digest))
        for profile in profiles:
            cur.execute("""INSERT INTO reading_practice_reply_deliveries(reply_id,profile_id,child_id)
                VALUES (%s,%s,%s)""", (rid, profile, child))
        return _status(cur, rid)


def reply_status(conn, token, child, rid, revoke=False):
    _id(rid)
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        cur.execute("""SELECT session_id,segment_id,revoked_at FROM reading_practice_replies
            WHERE id=%s AND child_id=%s AND member_id=%s FOR UPDATE""", (rid, child, member))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        if revoke:
            cur.execute("""UPDATE reading_practice_replies SET audio=NULL,revoked_at=COALESCE(revoked_at,now())
                WHERE id=%s""", (rid,))
            return {"revoked": True}
        _report(cur, child, row[0], row[1])
        if row[2] is not None:
            raise PermissionError()
        return _status(cur, rid)


def _available(cur, child, profile, rid):
    _id(rid)
    cur.execute("""SELECT r.member_id,r.session_id,r.segment_id,r.audio,r.revoked_at,d.delivered_at,d.outcome
        FROM reading_practice_replies r JOIN reading_practice_reply_deliveries d ON d.reply_id=r.id
        WHERE r.id=%s AND r.child_id=%s AND d.profile_id=%s FOR UPDATE OF d FOR SHARE OF r""",
        (rid, child, profile))
    row = cur.fetchone()
    if not row or row[4] is not None or row[3] is None:
        raise PermissionError()
    _owner(cur, row[0], child)
    _report(cur, child, row[1], row[2])
    return row


def pending_replies(conn, token, profile):
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        cur.execute("""SELECT r.id FROM reading_practice_replies r JOIN reading_practice_reply_deliveries d
            ON d.reply_id=r.id WHERE d.profile_id=%s AND d.outcome IS NULL AND r.revoked_at IS NULL
            ORDER BY r.created_at,r.id LIMIT 100""", (profile,))
        ids = [r[0] for r in cur.fetchall()]
        items = []
        for rid in ids:
            try:
                row = _available(cur, child, profile, rid)
            except PermissionError:
                continue
            items.append({"id": rid, "delivered": row[5] is not None})
        return {"items": items}


def reply_audio(conn, token, profile, rid):
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        row = _available(cur, child, profile, rid)
        if row[6] is not None:
            raise RuntimeError("revision conflict")
        return bytes(row[3])


def receipt(conn, token, profile, rid, outcome):
    if outcome not in ("delivered", "played", "interrupted"):
        raise ValueError("invalid receipt")
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        row = _available(cur, child, profile, rid)
        delivered, finished = row[5:7]
        if outcome == "delivered":
            if finished is not None:
                raise RuntimeError("revision conflict")
            cur.execute("""UPDATE reading_practice_reply_deliveries SET delivered_at=COALESCE(delivered_at,now())
                WHERE reply_id=%s AND profile_id=%s""", (rid, profile))
        else:
            if delivered is None or (finished is not None and finished != outcome):
                raise RuntimeError("revision conflict")
            cur.execute("""UPDATE reading_practice_reply_deliveries SET outcome=%s,finished_at=COALESCE(finished_at,now())
                WHERE reply_id=%s AND profile_id=%s""", (outcome, rid, profile))
        return {"outcome": outcome}
