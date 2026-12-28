"""One-to-one family discussions with live source and participant authorization."""
import uuid

from psycopg.rows import dict_row

from ..questions.answers import _id, _principal


def _eligible(cur, role, account, kind=None, source_id=None):
    if kind not in (None, "task", "question"):
        raise ValueError("invalid discussion type")
    result = []
    for source_kind in ("task", "question"):
        if kind and source_kind != kind:
            continue
        if source_kind == "task":
            source = """assignments s JOIN enrollments e ON e.id=s.enrollment_id
                JOIN class_grants g ON g.id=s.feedback_grant_id"""
            fields = "s.id AS source_id,s.child_id,s.class_id,s.pack_id,NULL::text AS question"
            purpose = "task_feedback"
            extra = "s,e,g"
        else:
            source = """question_requests s JOIN question_teacher_deliveries d ON d.question_id=s.id
                JOIN enrollments e ON e.id=d.enrollment_id JOIN class_grants g ON g.id=d.grant_id"""
            fields = "s.id AS source_id,s.child_id,d.class_id,s.pack_id,s.question_text AS question"
            purpose = "question_text"
            extra = "s,d,e,g"
        participant = "m.account_id=%s" if role == "parent" else "t.account_id=%s"
        cur.execute(f"""SELECT {fields},c.family_id,c.nickname,cl.name AS class_name,
                m.account_id AS guardian_id,t.account_id AS teacher_id
            FROM {source} JOIN children c ON c.id=s.child_id
            JOIN classrooms cl ON cl.id=e.class_id
            JOIN teaching t ON t.class_id=e.class_id AND t.ended_at IS NULL
            JOIN accounts ta ON ta.id=t.account_id AND ta.disabled_at IS NULL
            JOIN child_access a ON a.child_id=c.id AND a.family_id=c.family_id AND a.role='guardian'
            JOIN family_members m ON m.id=a.member_id AND m.ended_at IS NULL
            JOIN accounts ma ON ma.id=m.account_id AND ma.disabled_at IS NULL
            WHERE e.status='active' AND g.purpose=%s AND g.revoked_at IS NULL
              AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
              AND EXISTS (SELECT 1 FROM family_members gm JOIN child_access ga ON ga.member_id=gm.id
                WHERE gm.account_id=g.given_by AND gm.family_id=c.family_id AND gm.ended_at IS NULL
                AND ga.child_id=c.id AND ga.role='guardian')
              AND {participant} AND (%s::text IS NULL OR s.id=%s)
            ORDER BY s.id,m.account_id,t.account_id LIMIT 500 FOR SHARE OF {extra},c,cl,t,ta,a,m,ma""",
            (purpose, account, source_id, source_id))
        for row in cur.fetchall():
            result.append(dict(row, kind=source_kind))
    return result


def _thread(cur, role, account, thread_id, lock=False):
    _id(thread_id)
    cur.execute("SELECT * FROM family_discussions WHERE id=%s " + ("FOR UPDATE" if lock else "FOR SHARE"), (thread_id,))
    thread = cur.fetchone()
    if not thread or account != thread["guardian_id" if role == "parent" else "teacher_id"]:
        raise PermissionError()
    kind = "task" if thread["assignment_id"] else "question"
    source = thread["assignment_id"] or thread["question_id"]
    for row in _eligible(cur, role, account, kind, source):
        if row["guardian_id"] == thread["guardian_id"] and row["teacher_id"] == thread["teacher_id"]:
            return thread, row
    raise PermissionError()


def discussion_candidates(conn, token):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = _principal(conn, cur, "parent", token)
        return {"items": [dict(row) for row in _eligible(cur, "parent", account)]}


def open_discussion(conn, token, kind, source_id, teacher_id):
    _id(source_id)
    _id(teacher_id)
    if kind not in ("task", "question"):
        raise ValueError("invalid discussion type")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = _principal(conn, cur, "parent", token)
        rows = _eligible(cur, "parent", account, kind, source_id)
        if not any(r["teacher_id"] == teacher_id for r in rows):
            raise PermissionError()
        column = "assignment_id" if kind == "task" else "question_id"
        # A unique index resolves simultaneous opens of the same discussion.
        thread_id = str(uuid.uuid4())
        cur.execute(f"""INSERT INTO family_discussions(id,{column},guardian_id,teacher_id)
            VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
            (thread_id, source_id, account, teacher_id))
        created = cur.fetchone()
        if not created:
            cur.execute(f"""SELECT id FROM family_discussions WHERE {column}=%s
                AND guardian_id=%s AND teacher_id=%s""", (source_id, account, teacher_id))
            thread_id = cur.fetchone()["id"]
        return {"id": thread_id}


def list_discussions(conn, role, token):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = _principal(conn, cur, role, token)
        column = "guardian_id" if role == "parent" else "teacher_id"
        cur.execute(f"SELECT * FROM family_discussions WHERE {column}=%s ORDER BY created_at DESC,id LIMIT 200", (account,))
        threads = cur.fetchall()
        result = []
        for thread in threads:
            try:
                _, scope = _thread(cur, role, account, thread["id"])
            except PermissionError:
                continue
            result.append({"id": thread["id"], **scope})
        return {"items": result}
