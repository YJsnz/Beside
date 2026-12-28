"""Authorized question inbox and immutable, evidence-bound answer proposals."""
import json
import re
import uuid

from ..auth.sessions import authenticate_session
from ..dashboard.service import DashboardUnauthorized
from ..plans.service import _verify_publication_manifest


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ValueError("invalid identifier")
    return value


def _principal(conn, cur, role, token):
    if role not in ("parent", "teacher"):
        raise DashboardUnauthorized()
    p = authenticate_session(conn, role, token)
    if p is None:
        raise DashboardUnauthorized()
    cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (p.account_id,))
    cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (p.session_id,))
    if authenticate_session(conn, role, token) != p:
        raise DashboardUnauthorized()
    return p.account_id


def _questions(cur, role, account, question_id=None):
    # Lock consent and relationship rows while a proposal is being written.
    if role == "parent":
        joins = """JOIN child_access a ON a.child_id=q.child_id AND a.family_id=q.family_id
            JOIN family_members m ON m.id=a.member_id AND m.family_id=a.family_id"""
        condition = "a.role='guardian' AND m.account_id=%s AND m.ended_at IS NULL"
        locks = "a,m"
    else:
        joins = """JOIN question_teacher_deliveries d ON d.question_id=q.id
            JOIN class_grants g ON g.id=d.grant_id
            JOIN enrollments e ON e.id=d.enrollment_id
            JOIN teaching t ON t.class_id=d.class_id
            JOIN family_members m ON m.account_id=g.given_by AND m.family_id=q.family_id
            JOIN child_access a ON a.member_id=m.id AND a.child_id=q.child_id
            JOIN accounts ga ON ga.id=m.account_id"""
        condition = """t.account_id=%s AND t.ended_at IS NULL AND e.status='active'
            AND g.purpose='question_text' AND g.revoked_at IS NULL AND g.granted_at<=now()
            AND (g.expires_at IS NULL OR g.expires_at>now()) AND m.ended_at IS NULL
            AND a.role='guardian' AND ga.disabled_at IS NULL"""
        locks = "d,g,e,t,m,a,ga"
    cur.execute(f"""SELECT q.id,q.child_id,c.nickname,q.pack_id,q.segment_id,q.question_text,
            q.created_at,sp.manifest_key,pub.manifest_bytes,pub.manifest_sha256
        FROM question_requests q JOIN children c ON c.id=q.child_id
        JOIN story_packs sp ON sp.id=q.pack_id
        JOIN story_pack_publications pub ON pub.pack_id=sp.id
        {joins} WHERE {condition} AND (%s::text IS NULL OR q.id=%s)
          AND pub.expires_at>now() AND (pub.visibility='public' OR pub.family_id=q.family_id)
        ORDER BY q.created_at DESC,q.id DESC LIMIT 100 FOR SHARE OF {locks}""",
        (account, question_id, question_id))
    result = []
    for qid, child, name, pack, segment, question, created, key, raw, sha in cur.fetchall():
        _verify_publication_manifest({"manifest_key": key, "manifest_bytes": raw, "manifest_sha256": sha})
        manifest = json.loads(bytes(raw).decode("utf-8"))
        source = next((s for s in manifest["segments"] if s["segmentId"] == segment), None)
        if source is None or not isinstance(source.get("text"), str):
            raise ValueError("invalid source segment")
        cur.execute("""SELECT id,revision FROM question_answer_drafts WHERE question_id=%s
            ORDER BY revision DESC LIMIT 1""", (qid,))
        draft = cur.fetchone()
        result.append({"id": qid, "childId": child, "nickname": name, "packId": pack,
                       "title": manifest["title"], "segmentId": segment, "page": source["page"],
                       "sourceText": source["text"], "question": question,
                       "createdAt": created.isoformat(), "revision": draft[1] if draft else 0})
    return result


def question_inbox(conn, role, token):
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, role, token)
        return {"items": _questions(cur, role, account)}


def submit_answer(conn, role, token, question_id, expected_revision, answer, quote):
    _id(question_id)
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("invalid revision")
    for value, limit in ((answer, 1000), (quote, 2000)):
        if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
            raise ValueError("invalid answer")
        value.encode("utf-8")
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, role, token)
        # Serialize revisions before reading the current version.
        cur.execute("SELECT id FROM question_requests WHERE id=%s FOR UPDATE", (question_id,))
        items = _questions(cur, role, account, question_id)
        if not items:
            raise PermissionError()
        item = items[0]
        if item["revision"] != expected_revision:
            raise RuntimeError("revision conflict")
        if quote not in item["sourceText"]:
            raise ValueError("quote must be an exact source substring")
        draft_id = str(uuid.uuid4())
        cur.execute("""INSERT INTO question_answer_drafts
            (id,question_id,author_id,author_role,revision,answer,quote)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (draft_id, question_id, account, role, expected_revision + 1, answer, quote))
        return {"draftId": draft_id, "revision": expected_revision + 1, "status": "pending"}
