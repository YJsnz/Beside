"""Authorized question inbox and immutable, evidence-bound answer proposals."""
import json
import re
import uuid
import hashlib

from ..auth.sessions import authenticate_session
from ..dashboard.service import DashboardUnauthorized
from ..plans.service import _verify_publication_manifest
from ..ai.reader_qa.reviewed_knowledge import publish_reviewed_knowledge, normalize_question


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
          AND pub.expires_at>now() AND (pub.visibility='public' OR pub.family_id=q.family_id OR
              (pub.visibility='class' AND EXISTS (SELECT 1 FROM assignments a
                WHERE a.id=q.assignment_id AND a.pack_id=q.pack_id AND a.class_id=pub.class_id)))
        ORDER BY q.created_at DESC,q.id DESC LIMIT 100 FOR SHARE OF {locks}""",
        (account, question_id, question_id))
    result = []
    for qid, child, name, pack, segment, question, created, key, raw, sha in cur.fetchall():
        _verify_publication_manifest({"manifest_key": key, "manifest_bytes": raw, "manifest_sha256": sha})
        manifest = json.loads(bytes(raw).decode("utf-8"))
        source = next((s for s in manifest["segments"] if s["segmentId"] == segment), None)
        if source is None or not isinstance(source.get("text"), str):
            raise ValueError("invalid source segment")
        cur.execute("""SELECT d.id,d.revision,r.decision,r.reason FROM question_answer_drafts d
            LEFT JOIN question_answer_reviews r ON r.draft_id=d.id WHERE d.question_id=%s
            ORDER BY d.revision DESC LIMIT 1""", (qid,))
        draft = cur.fetchone()
        result.append({"id": qid, "childId": child, "nickname": name, "packId": pack,
                       "title": manifest["title"], "segmentId": segment, "page": source["page"],
                       "sourceText": source["text"], "question": question,
                       "createdAt": created.isoformat(), "revision": draft[1] if draft else 0,
                       "status": (draft[2] or "pending") if draft else "unanswered",
                       "reviewReason": (draft[3] or "") if draft else ""})
    return result


def question_inbox(conn, role, token):
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, role, token)
        items = _questions(cur, role, account)
        # The application needs the book page and display name, not internal family or pack IDs.
        for item in items:
            item.pop("childId", None)
            item.pop("packId", None)
        return {"items": items}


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


def review_inbox(conn, role, token):
    """Only explicitly provisioned family reviewers may see pending proposals."""
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, role, token)
        cur.execute("""SELECT d.id,q.id,q.family_id,q.pack_id,q.segment_id,q.question_text,
                d.revision,d.answer,d.quote
            FROM question_answer_drafts d JOIN question_requests q ON q.id=d.question_id
            JOIN question_reviewers v ON v.family_id=q.family_id AND v.account_id=%s
            LEFT JOIN question_answer_reviews r ON r.draft_id=d.id
            WHERE v.revoked_at IS NULL AND d.author_id<>%s AND r.id IS NULL
              AND NOT EXISTS (SELECT 1 FROM question_answer_drafts n
                WHERE n.question_id=q.id AND n.revision>d.revision)
            ORDER BY d.created_at,d.id LIMIT 100 FOR SHARE OF v""", (account, account))
        return {"items": [{"draftId": d, "questionId": q, "packId": p, "segmentId": s,
                           "question": text, "revision": rev, "answer": a, "quote": quote}
                          for d, q, family, p, s, text, rev, a, quote in cur.fetchall()]}


def review_answer(conn, role, token, draft_id, decision, reason):
    _id(draft_id)
    if decision not in ("approved", "rejected") or not isinstance(reason, str) or len(reason) > 1000:
        raise ValueError("invalid review")
    if "\x00" in reason or (decision == "rejected" and not reason.strip()):
        raise ValueError("review reason required")
    reason.encode("utf-8")
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, role, token)
        cur.execute("""SELECT q.id,q.family_id,d.author_id,d.revision
            FROM question_answer_drafts d JOIN question_requests q ON q.id=d.question_id
            WHERE d.id=%s FOR UPDATE OF q""", (draft_id,))
        row = cur.fetchone()
        if not row or row[2] == account:
            raise PermissionError()
        question_id, family, _, revision = row
        cur.execute("""SELECT 1 FROM question_reviewers WHERE account_id=%s AND family_id=%s
            AND revoked_at IS NULL FOR SHARE""", (account, family))
        if not cur.fetchone():
            raise PermissionError()
        cur.execute("""SELECT 1 FROM question_answer_drafts WHERE question_id=%s AND revision>%s
            UNION ALL SELECT 1 FROM question_answer_reviews WHERE draft_id=%s LIMIT 1""",
            (question_id, revision, draft_id))
        if cur.fetchone():
            raise RuntimeError("revision conflict")
        cur.execute("""INSERT INTO question_answer_reviews(id,draft_id,reviewer_id,decision,reason)
            VALUES (%s,%s,%s,%s,%s)""", (str(uuid.uuid4()), draft_id, account, decision, reason))
        return {"draftId": draft_id, "status": decision}


def publish_answer(conn, role, token, draft_id, questions, privacy_confirmed):
    """Publish curated phrasings only after an independent approval."""
    _id(draft_id)
    if privacy_confirmed is not True or not isinstance(questions, list) or not 1 <= len(questions) <= 30:
        raise ValueError("privacy confirmation and curated questions required")
    if any(not isinstance(q, str) or not q.strip() or len(q) > 500 or "\x00" in q for q in questions):
        raise ValueError("invalid question phrasing")
    keys = [normalize_question(q) for q in questions]
    if not all(keys) or len(set(keys)) != len(keys):
        raise ValueError("duplicate or empty normalized question")
    fingerprint = hashlib.sha256(json.dumps(questions, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, role, token)
        cur.execute("""SELECT q.id,q.family_id,q.pack_id,q.segment_id,d.author_id,d.revision,
                d.answer,d.quote,r.decision,r.reviewer_id
            FROM question_answer_drafts d JOIN question_requests q ON q.id=d.question_id
            JOIN question_answer_reviews r ON r.draft_id=d.id
            WHERE d.id=%s FOR UPDATE OF q""", (draft_id,))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        qid, family, pack, segment, author, revision, answer, quote, decision, reviewer = row
        cur.execute("""SELECT 1 FROM question_reviewers WHERE account_id=%s AND family_id=%s
            AND revoked_at IS NULL FOR SHARE""", (account, family))
        if not cur.fetchone() or account == author or decision != "approved" or reviewer == author:
            raise PermissionError()
        cur.execute("SELECT knowledge_id,request_hash FROM question_knowledge_publications WHERE draft_id=%s", (draft_id,))
        existing = cur.fetchone()
        if existing:
            if existing[1] != fingerprint:
                raise RuntimeError("revision conflict")
            return {"knowledgeId": existing[0], "status": "published"}
        cur.execute("SELECT 1 FROM question_answer_drafts WHERE question_id=%s AND revision>%s", (qid, revision))
        if cur.fetchone():
            raise RuntimeError("revision conflict")
        cur.execute("""SELECT sp.manifest_key,p.manifest_bytes,p.manifest_sha256
            FROM story_packs sp JOIN story_pack_publications p ON p.pack_id=sp.id
            WHERE sp.id=%s AND p.expires_at>now() AND (p.visibility='public' OR p.family_id=%s OR
              (p.visibility='class' AND EXISTS (SELECT 1 FROM question_requests q JOIN assignments a
                ON a.id=q.assignment_id AND a.pack_id=q.pack_id WHERE q.id=%s AND q.pack_id=sp.id
                AND a.class_id=p.class_id))) FOR SHARE OF sp,p""", (pack, family, qid))
        publication = cur.fetchone()
        if not publication:
            raise PermissionError()
        key, raw, sha = publication
        _verify_publication_manifest({"manifest_key": key, "manifest_bytes": raw, "manifest_sha256": sha})
        source = next((s["text"] for s in json.loads(bytes(raw).decode())["segments"] if s["segmentId"] == segment), None)
        if not isinstance(source, str) or quote not in source:
            raise ValueError("invalid source")
        knowledge_id = str(uuid.uuid4())
        publish_reviewed_knowledge(conn, knowledge_id, pack, segment, source, quote, answer, questions,
                                   "review-" + str(uuid.uuid4()))
        cur.execute("""INSERT INTO question_knowledge_publications
            (draft_id,knowledge_id,publisher_id,request_hash) VALUES (%s,%s,%s,%s)""",
            (draft_id, knowledge_id, account, fingerprint))
        return {"knowledgeId": knowledge_id, "status": "published"}
