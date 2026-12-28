"""Private assistant sessions scoped to the current guardian and child."""
import uuid

from ...questions.answers import _id, _principal


def _guardian(conn, cur, token, child_id):
    _id(child_id)
    account = _principal(conn, cur, "parent", token)
    cur.execute("""SELECT m.id,m.family_id FROM family_members m
        JOIN child_access a ON a.member_id=m.id AND a.family_id=m.family_id
        WHERE m.account_id=%s AND m.ended_at IS NULL AND a.child_id=%s AND a.role='guardian'
        FOR SHARE OF m,a""", (account, child_id))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    return row


def _session(conn, cur, token, child_id, session_id, lock=False):
    _id(session_id)
    member, family = _guardian(conn, cur, token, child_id)
    cur.execute("""SELECT id FROM parent_assistant_sessions
        WHERE id=%s AND child_id=%s AND member_id=%s AND family_id=%s""" +
        (" FOR UPDATE" if lock else " FOR SHARE"), (session_id, child_id, member, family))
    if not cur.fetchone():
        raise PermissionError()


def create_session(conn, token, child_id):
    with conn.transaction(), conn.cursor() as cur:
        member, family = _guardian(conn, cur, token, child_id)
        sid = str(uuid.uuid4())
        cur.execute("""INSERT INTO parent_assistant_sessions(id,family_id,member_id,child_id)
            VALUES (%s,%s,%s,%s)""", (sid, family, member, child_id))
        return {"id": sid, "turns": []}


def list_sessions(conn, token, child_id):
    with conn.transaction(), conn.cursor() as cur:
        member, family = _guardian(conn, cur, token, child_id)
        cur.execute("""SELECT id,created_at FROM parent_assistant_sessions
            WHERE member_id=%s AND family_id=%s AND child_id=%s
            ORDER BY created_at DESC,id DESC LIMIT 50""", (member, family, child_id))
        return {"items": [{"id": sid, "createdAt": created.isoformat()} for sid, created in cur.fetchall()]}


def session_context(conn, token, child_id, session_id):
    with conn.transaction(), conn.cursor() as cur:
        _session(conn, cur, token, child_id, session_id)
        cur.execute("""SELECT sequence,speaker,body,request_id,pack_id FROM (
            SELECT sequence,speaker,body,request_id,pack_id FROM parent_assistant_turns
            WHERE session_id=%s AND cancelled_at IS NULL ORDER BY sequence DESC LIMIT 20
        ) t ORDER BY sequence""", (session_id,))
        rows = cur.fetchall()
        pending = None
        if rows and rows[-1][1] == "user" and rows[-1][3]:
            _, _, body, request_id, pack = rows[-1]
            pending = {"requestId": request_id, "body": body, "packId": pack}
        return {"id": session_id, "lastRequestId": rows[-1][3] if rows else None,
                "turns": [{"sequence": n, "speaker": s, "body": b}
                                             for n, s, b, _, _ in rows], "pending": pending}


def append_turn(conn, token, child_id, session_id, speaker, body):
    """Internal writer. The public API never accepts a caller-supplied assistant role."""
    if speaker not in ("user", "assistant") or not isinstance(body, str):
        raise ValueError("invalid turn")
    body = body.strip()
    if not 1 <= len(body) <= 4000 or any(ord(c) < 32 and c not in "\n\t" for c in body):
        raise ValueError("invalid turn")
    with conn.transaction(), conn.cursor() as cur:
        _session(conn, cur, token, child_id, session_id, lock=True)
        cur.execute("""SELECT sequence,speaker FROM parent_assistant_turns
            WHERE session_id=%s ORDER BY sequence DESC LIMIT 1""", (session_id,))
        last = cur.fetchone()
        if (not last and speaker != "user") or (last and last[1] == speaker):
            raise ValueError("invalid turn order")
        sequence = last[0] + 1 if last else 1
        cur.execute("""INSERT INTO parent_assistant_turns(session_id,sequence,speaker,body)
            VALUES (%s,%s,%s,%s)""", (session_id, sequence, speaker, body))
        return {"sequence": sequence, "speaker": speaker, "body": body}
