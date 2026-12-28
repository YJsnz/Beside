"""Private, resumable parent–child reading sessions."""
import uuid

from psycopg.types.json import Jsonb

from ..ai.parent_assistant.sessions import _guardian
from ..questions.answers import _id
from .scripts import reading_script


def _load(conn, cur, token, child, session_id):
    _id(session_id)
    member, family = _guardian(conn, cur, token, child)
    cur.execute("""SELECT id,pack_id,segment_ids,script,cursor_index,follow_up,status
        FROM family_reading_sessions WHERE id=%s AND child_id=%s AND member_id=%s
          AND family_id=%s FOR UPDATE""", (session_id, child, member, family))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    return row


def _view(cur, row):
    sid, pack, segments, script, index, follow_up, status = row
    cur.execute("""SELECT ordinal,follow_up,mode,answer,feedback,ask_follow_up
        FROM family_reading_answers WHERE session_id=%s ORDER BY ordinal,follow_up""", (sid,))
    answers = [{"index": i, "followUp": f, "mode": m, "answer": a, "feedback": b, "askFollowUp": q}
               for i, f, m, a, b, q in cur.fetchall()]
    prompt = None
    if status == "active":
        prompt = dict(script[index])
        if follow_up:
            prompt["question"] = "你能找出原文中支持这个想法的地方吗？"
    return {"id": sid, "packId": pack, "segmentIds": segments, "index": index,
            "followUp": follow_up, "status": status, "prompt": prompt,
            "total": len(script), "answers": answers}


def _check_script(conn, token, child, row):
    current = reading_script(conn, token, child, row[1], row[2])["items"]
    if current != row[3]:
        raise RuntimeError("revision conflict")


def create_session(conn, token, child, client_id, pack, segments):
    _id(client_id)
    with conn.transaction(), conn.cursor() as cur:
        member, family = _guardian(conn, cur, token, child)
        # Serialize duplicate creation for the same guardian and child.
        cur.execute("SELECT id FROM children WHERE id=%s FOR UPDATE", (child,))
        cur.execute("""SELECT id,pack_id,segment_ids,script,cursor_index,follow_up,status
            FROM family_reading_sessions WHERE member_id=%s AND child_id=%s AND client_id=%s""",
            (member, child, client_id))
        row = cur.fetchone()
        if row:
            if row[1] != pack or row[2] != segments:
                raise RuntimeError("revision conflict")
            _check_script(conn, token, child, row)
            return _view(cur, row)
        script = reading_script(conn, token, child, pack, segments)["items"]
        sid = str(uuid.uuid4())
        cur.execute("""INSERT INTO family_reading_sessions
            (id,family_id,member_id,child_id,pack_id,client_id,segment_ids,script)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (sid, family, member, child, pack, client_id, Jsonb(segments), Jsonb(script)))
        return _view(cur, (sid, pack, segments, script, 0, False, "active"))


def get_session(conn, token, child, sid):
    with conn.transaction(), conn.cursor() as cur:
        row = _load(conn, cur, token, child, sid)
        _check_script(conn, token, child, row)
        return _view(cur, row)


def list_sessions(conn, token, child):
    with conn.transaction(), conn.cursor() as cur:
        member, family = _guardian(conn, cur, token, child)
        cur.execute("""SELECT id,pack_id,status,created_at FROM family_reading_sessions
            WHERE child_id=%s AND member_id=%s AND family_id=%s
            ORDER BY created_at DESC,id DESC LIMIT 20""", (child, member, family))
        return {"items": [{"id": sid, "packId": pack, "status": status, "createdAt": created.isoformat()}
                          for sid, pack, status, created in cur.fetchall()]}


def answer_session(conn, token, child, sid, body):
    if type(body) is not dict or set(body) != {"requestId", "index", "followUp", "mode", "answer", "feedback", "askFollowUp"}:
        raise ValueError()
    rid = _id(body["requestId"])
    i, f, mode, answer, feedback, ask = (body[k] for k in ("index", "followUp", "mode", "answer", "feedback", "askFollowUp"))
    if type(i) is not int or i < 0 or type(f) is not bool or type(ask) is not bool or f and ask:
        raise ValueError()
    if mode not in ("oral_summary", "text") or feedback not in ("understood", "rethink", "unsure"):
        raise ValueError()
    if not isinstance(answer, str) or not 1 <= len(answer.strip()) <= 1000 or "\x00" in answer:
        raise ValueError()
    answer = answer.strip()
    with conn.transaction(), conn.cursor() as cur:
        row = _load(conn, cur, token, child, sid)
        _check_script(conn, token, child, row)
        cur.execute("""SELECT ordinal,follow_up,mode,answer,feedback,ask_follow_up
            FROM family_reading_answers WHERE session_id=%s AND request_id=%s""", (sid, rid))
        previous = cur.fetchone()
        if previous:
            if previous != (i, f, mode, answer, feedback, ask):
                raise RuntimeError("revision conflict")
            return _view(cur, row)
        _, pack, segments, script, index, follow, status = row
        if status != "active" or (i, f) != (index, follow):
            raise RuntimeError("revision conflict")
        cur.execute("""INSERT INTO family_reading_answers
            (session_id,request_id,ordinal,follow_up,mode,answer,feedback,ask_follow_up)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (sid, rid, i, f, mode, answer, feedback, ask))
        index = index if ask else index + 1
        status = "completed" if index >= len(script) else "active"
        cur.execute("""UPDATE family_reading_sessions SET cursor_index=%s,follow_up=%s,status=%s,
            finished_at=CASE WHEN %s='completed' THEN now() ELSE NULL END WHERE id=%s""",
            (index, ask, status, status, sid))
        return _view(cur, (sid, pack, segments, script, index, ask, status))


def exit_session(conn, token, child, sid):
    with conn.transaction(), conn.cursor() as cur:
        row = _load(conn, cur, token, child, sid)
        if row[-1] == "active":
            cur.execute("UPDATE family_reading_sessions SET status='exited',finished_at=now() WHERE id=%s", (sid,))
            row = (*row[:-1], "exited")
        # No source material is returned when closing a revoked session.
        return {"id": sid, "status": row[-1]}
