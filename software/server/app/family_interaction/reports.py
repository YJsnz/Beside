"""Weekly projection of the current guardian's private co-reading sessions."""
from .sessions import _guardian


def family_reading_week(conn, cur, token, child, start, end):
    try:
        member, family = _guardian(conn, cur, token, child)
    except PermissionError:
        return None
    cur.execute("""SELECT s.id,s.pack_id,s.status,s.finished_at,
        count(a.request_id),count(a.request_id) FILTER (WHERE a.feedback='understood'),
        count(a.request_id) FILTER (WHERE a.feedback='rethink'),
        count(a.request_id) FILTER (WHERE a.feedback='unsure')
        FROM family_reading_sessions s LEFT JOIN family_reading_answers a ON a.session_id=s.id
        WHERE s.child_id=%s AND s.member_id=%s AND s.family_id=%s
          AND s.status IN ('completed','exited') AND s.finished_at>=%s AND s.finished_at<%s
        GROUP BY s.id,s.pack_id,s.status,s.finished_at ORDER BY s.finished_at DESC,s.id DESC""",
        (child, member, family, start, end))
    rows = cur.fetchall()
    result = {"completed": 0, "exited": 0, "answers": 0,
              "feedback": {"understood": 0, "rethink": 0, "unsure": 0}, "records": [], "updatedAt": None}
    for sid, pack, status, finished, count, understood, rethink, unsure in rows:
        result[status] += 1
        result["answers"] += count
        for key, value in (("understood", understood), ("rethink", rethink), ("unsure", unsure)):
            result["feedback"][key] += value
        if result["updatedAt"] is None:
            result["updatedAt"] = finished.isoformat()
        if len(result["records"]) < 20:
            result["records"].append({"id": sid, "packId": pack, "status": status,
                                      "finishedAt": finished.isoformat(), "answers": count})
    return result
