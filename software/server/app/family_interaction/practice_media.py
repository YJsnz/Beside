"""Private, separately authorized reading clips. Audio is never returned with summaries."""
import hashlib
import io
import math
import uuid
import wave

from psycopg.types.json import Jsonb

from .task_practice import _source
from .encouragement import _profile
from ..ai.parent_assistant.sessions import _guardian
from ..questions.answers import _id

MAX_WAV_BYTES = 324096
RATE = 16000


def _segment(cur, child, session, segment, profile=None):
    _id(session); _id(segment)
    cur.execute("""SELECT assignment_id,profile_id FROM reading_sessions
        WHERE id=%s AND child_id=%s FOR SHARE""", (session, child))
    row = cur.fetchone()
    if not row or not row[0] or (profile is not None and row[1] != profile):
        raise PermissionError()
    item = _source(cur, child, row[0])
    source = next((s for s in item["segments"] if s["id"] == segment), None)
    if not source:
        raise PermissionError()
    return source


def _summary(value, source):
    if type(value) is not dict or set(value) != {
            "completion", "charactersPerMinute", "coveredKeywords", "uncertainRanges", "repeatCount", "pauseCount"}:
        raise ValueError("invalid summary")
    completion, rate = value["completion"], value["charactersPerMinute"]
    def number(n, maximum):
        return type(n) in (int, float) and 0 <= n <= maximum and math.isfinite(n)
    if not number(completion, 1) or (rate is not None and not number(rate, 10000)):
        raise ValueError("invalid metrics")
    for key in ("repeatCount", "pauseCount"):
        if type(value[key]) is not int or not 0 <= value[key] <= 1000:
            raise ValueError("invalid count")
    text = source["text"]
    if not isinstance(text, str):
        raise ValueError("missing source")
    keywords, ranges = value["coveredKeywords"], value["uncertainRanges"]
    if (type(keywords) is not list or len(keywords) > 20 or
            any(not isinstance(k, str) or not 1 <= len(k) <= 40 or k not in text for k in keywords)
            or len(set(keywords)) != len(keywords)):
        raise ValueError("invalid keywords")
    length = sum(c.isalnum() for c in text)
    if type(ranges) is not list or len(ranges) > 50:
        raise ValueError("invalid ranges")
    previous = 0
    for pair in ranges:
        if (type(pair) is not list or len(pair) != 2 or any(type(n) is not int for n in pair)
                or not previous <= pair[0] < pair[1] <= length):
            raise ValueError("invalid range")
        previous = pair[1]
    return value


def save_summary(conn, token, profile, session, segment, summary):
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        source = _segment(cur, child, session, segment, profile)
        _summary(summary, source)
        cur.execute("""INSERT INTO reading_practice_reports(session_id,segment_id,summary)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", (session, segment, Jsonb(summary)))
        cur.execute("SELECT summary FROM reading_practice_reports WHERE session_id=%s AND segment_id=%s",
                    (session, segment))
        if cur.fetchone()[0] != summary:
            raise RuntimeError("revision conflict")
        return {"saved": True}


def grant_clip(conn, token, child, session, segment, seconds=10):
    if type(seconds) is not int or not 1 <= seconds <= 10:
        raise ValueError("invalid duration")
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        _segment(cur, child, session, segment)
        cur.execute("""SELECT 1 FROM reading_practice_reports WHERE session_id=%s AND segment_id=%s""",
                    (session, segment))
        if not cur.fetchone():
            raise PermissionError()
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (member + ":" + session + ":" + segment,))
        cur.execute("""SELECT id,max_seconds FROM reading_practice_consents
            WHERE session_id=%s AND segment_id=%s AND member_id=%s AND revoked_at IS NULL""",
            (session, segment, member))
        row = cur.fetchone()
        if row:
            if row[1] != seconds:
                raise RuntimeError("revision conflict")
            return {"id": row[0], "maxSeconds": row[1]}
        cid = str(uuid.uuid4())
        cur.execute("""INSERT INTO reading_practice_consents(id,session_id,segment_id,member_id,max_seconds)
            VALUES (%s,%s,%s,%s,%s)""", (cid, session, segment, member, seconds))
        return {"id": cid, "maxSeconds": seconds}


def _consent(cur, child, cid, member=None, profile=None):
    _id(cid)
    cur.execute("""SELECT c.session_id,c.segment_id,c.member_id,c.max_seconds,c.revoked_at,c.audio_sha256,
            s.profile_id FROM reading_practice_consents c JOIN reading_sessions s ON s.id=c.session_id
        WHERE c.id=%s AND s.child_id=%s FOR UPDATE OF c""", (cid, child))
    row = cur.fetchone()
    if not row or row[4] is not None or (member is not None and row[2] != member) or (
            profile is not None and row[6] != profile):
        raise PermissionError()
    cur.execute("""SELECT 1 FROM family_members m JOIN child_access a
        ON a.member_id=m.id AND a.family_id=m.family_id JOIN accounts u ON u.id=m.account_id
        WHERE m.id=%s AND m.ended_at IS NULL AND a.child_id=%s AND a.role='guardian'
          AND u.disabled_at IS NULL FOR SHARE OF m,a,u""", (row[2], child))
    if not cur.fetchone():
        raise PermissionError()
    _segment(cur, child, row[0], row[1], profile)
    return row


def revoke_clip(conn, token, child, cid):
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        _id(cid)
        cur.execute("""UPDATE reading_practice_consents c SET revoked_at=COALESCE(revoked_at,now()),
            audio=NULL,audio_sha256=NULL FROM reading_sessions s WHERE c.id=%s AND c.member_id=%s
            AND s.id=c.session_id AND s.child_id=%s RETURNING c.id""", (cid, member, child))
        if not cur.fetchone():
            raise PermissionError()
        return {"revoked": True}


def _wav(raw, seconds):
    if type(raw) is not bytes or not 44 <= len(raw) <= MAX_WAV_BYTES:
        raise ValueError("invalid audio")
    try:
        with wave.open(io.BytesIO(raw), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getcomptype()) != (1, 2, RATE, "NONE"):
                raise ValueError("invalid format")
            frames = source.getnframes()
            if not 0 < frames <= RATE * seconds:
                raise ValueError("invalid duration")
            pcm = source.readframes(frames)
            if len(pcm) != frames * 2:
                raise ValueError("truncated audio")
    except (wave.Error, EOFError) as exc:
        raise ValueError("invalid wav") from exc
    # Store only canonical PCM data, discarding ancillary WAV metadata.
    out = io.BytesIO()
    with wave.open(out, "wb") as target:
        target.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        target.writeframes(pcm)
    return out.getvalue()


def upload_clip(conn, token, profile, cid, raw):
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        row = _consent(cur, child, cid, profile=profile)
        data = _wav(raw, row[3])
        digest = hashlib.sha256(data).hexdigest()
        if row[5] and row[5] != digest:
            raise RuntimeError("revision conflict")
        cur.execute("UPDATE reading_practice_consents SET audio=%s,audio_sha256=%s WHERE id=%s",
                    (data, digest, cid))
        return {"stored": True}


def read_clip(conn, token, child, cid):
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        _consent(cur, child, cid, member=member)
        cur.execute("SELECT audio FROM reading_practice_consents WHERE id=%s", (cid,))
        data = cur.fetchone()[0]
        if data is None:
            raise PermissionError()
        return bytes(data)


def device_consents(conn, token, profile):
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        cur.execute("""SELECT c.id FROM reading_practice_consents c JOIN reading_sessions s ON s.id=c.session_id
            WHERE s.profile_id=%s AND s.child_id=%s AND c.revoked_at IS NULL AND c.audio IS NULL
            ORDER BY c.granted_at,c.id LIMIT 100""", (profile, child))
        ids = [r[0] for r in cur.fetchall()]
        items = []
        for cid in ids:
            try:
                row = _consent(cur, child, cid, profile=profile)
                source = _segment(cur, child, row[0], row[1], profile)
            except PermissionError:
                continue
            cur.execute("SELECT pack_id,assignment_id FROM reading_sessions WHERE id=%s", (row[0],))
            pack, assignment = cur.fetchone()
            items.append({"id": cid, "sessionId": row[0], "segmentId": row[1], "maxSeconds": row[3],
                          "packId": pack, "assignmentId": assignment, "text": source["text"]})
        return {"items": items}


def list_reports(conn, token, child):
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        cur.execute("""SELECT r.session_id,r.segment_id,r.summary,c.id,c.audio IS NOT NULL
            FROM reading_practice_reports r JOIN reading_sessions s ON s.id=r.session_id
            LEFT JOIN reading_practice_consents c ON c.session_id=r.session_id
              AND c.segment_id=r.segment_id AND c.member_id=%s AND c.revoked_at IS NULL
            WHERE s.child_id=%s ORDER BY r.created_at DESC,r.session_id,r.segment_id LIMIT 100""", (member, child))
        rows = cur.fetchall()
        items = []
        for session, segment, summary, cid, ready in rows:
            try:
                source = _segment(cur, child, session, segment)
            except PermissionError:
                continue
            cur.execute("SELECT pack_id FROM reading_sessions WHERE id=%s", (session,))
            pack = cur.fetchone()[0]
            cur.execute("""SELECT id FROM reading_practice_replies WHERE session_id=%s AND segment_id=%s
                AND member_id=%s AND revoked_at IS NULL ORDER BY created_at,id""", (session, segment, member))
            reply_ids = [r[0] for r in cur.fetchall()]
            from .practice_replies import _status
            items.append({"sessionId": session, "segmentId": segment, "packId": pack,
                          "page": source["page"], "summary": summary, "consentId": cid, "audioReady": bool(ready),
                          "replies": [_status(cur, rid) for rid in reply_ids]})
        return {"items": items}
