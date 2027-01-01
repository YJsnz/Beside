"""Trusted review and publication of consented community material.

These operations are internal to the authorized human review workflow.
"""

from dataclasses import dataclass
import uuid

from psycopg.rows import dict_row

from ..questions.answers import _id
from .privacy import PrivacyReview, reviewed_anonymous_text
from .public_material import public_material


@dataclass(frozen=True)
class ShareReview:
    intent_id: str
    privacy: PrivacyReview
    topic: str


def _active_intent(cur, intent_id, _seen=(), *, require_board=False):
    if intent_id in _seen or len(_seen) >= 32:
        raise PermissionError("share dependency unavailable")
    _id(intent_id)
    cur.execute("""SELECT i.id,i.child_id,i.family_id,i.class_id,i.pack_id,i.segment_id,i.kind,
        i.idea_text,q.question_text,c.nickname,f.label,cl.name,g.granted_at,g.expires_at
        FROM community_share_intents i
        JOIN class_grants g ON g.id=i.grant_id AND g.enrollment_id=i.enrollment_id
          AND g.child_id=i.child_id AND g.class_id=i.class_id AND g.purpose='memory_replay' AND g.revoked_at IS NULL
        JOIN enrollments e ON e.id=i.enrollment_id AND e.child_id=i.child_id AND e.class_id=i.class_id AND e.status='active'
        JOIN assignments a ON a.id=i.assignment_id AND a.child_id=i.child_id AND a.pack_id=i.pack_id
          AND a.enrollment_id=i.enrollment_id AND a.class_id=i.class_id AND a.status<>'cancelled'
        JOIN tasks t ON t.id=a.task_id AND t.cancelled_at IS NULL
        JOIN accounts u ON u.id=g.given_by AND u.disabled_at IS NULL
        JOIN family_members m ON m.account_id=u.id AND m.family_id=i.family_id AND m.ended_at IS NULL
        JOIN child_access ca ON ca.member_id=m.id AND ca.family_id=m.family_id AND ca.child_id=i.child_id AND ca.role='guardian'
        JOIN children c ON c.id=i.child_id AND c.family_id=i.family_id
        JOIN families f ON f.id=i.family_id JOIN classrooms cl ON cl.id=i.class_id
        JOIN story_pack_publications p ON p.pack_id=i.pack_id AND p.published_at<=clock_timestamp() AND p.expires_at>clock_timestamp()
        LEFT JOIN question_requests q ON q.id=i.question_id
        WHERE i.id=%s FOR SHARE OF i,g,e,a,t,u,m,ca,c,f,cl,p""", (intent_id,))
    row = cur.fetchone()
    cur.execute("SELECT clock_timestamp() AS now")
    now = cur.fetchone()["now"]
    if not row or row["granted_at"] > now or (row["expires_at"] and row["expires_at"] <= now):
        raise PermissionError("share permission unavailable")
    if require_board:
        cur.execute("""SELECT g.granted_at,g.expires_at FROM community_share_board_grants b
            JOIN class_grants g ON g.id=b.grant_id AND g.purpose='class_board' AND g.revoked_at IS NULL
            JOIN accounts u ON u.id=g.given_by AND u.disabled_at IS NULL
            JOIN family_members m ON m.account_id=u.id AND m.family_id=%s AND m.ended_at IS NULL
            JOIN child_access ca ON ca.member_id=m.id AND ca.family_id=m.family_id AND ca.child_id=%s AND ca.role='guardian'
            WHERE b.intent_id=%s FOR SHARE OF b,g,u,m,ca""", (row["family_id"], row["child_id"], intent_id))
        board = cur.fetchone()
        cur.execute("SELECT clock_timestamp() AS now")
        board_now = cur.fetchone()["now"]
        if not board or board["granted_at"] > board_now or (board["expires_at"] and board["expires_at"] <= board_now):
            raise PermissionError("board permission unavailable")
    cur.execute("""SELECT p.intent_id FROM community_memory_links l
        JOIN community_material_publications p ON p.id=l.parent_publication_id AND p.revoked_at IS NULL
        WHERE l.child_intent_id=%s FOR SHARE OF l,p""", (intent_id,))
    parent = cur.fetchone()
    if parent:
        from .position_mapping import resolve_position_mapping
        source = _active_intent(cur, parent["intent_id"], (*_seen, intent_id), require_board=require_board)
        if resolve_position_mapping(cur.connection, source["pack_id"], source["segment_id"], row["pack_id"]) != row["segment_id"]:
            raise PermissionError("share position dependency unavailable")
    else:
        cur.execute("SELECT 1 FROM community_memory_links WHERE child_intent_id=%s", (intent_id,))
        if cur.fetchone():
            raise PermissionError("share dependency unavailable")
    return row


def review_source(conn, intent_id, *, purpose="memory_replay"):
    """Read private source only for the trusted reviewer after authorization."""
    if purpose not in ("memory_replay", "class_board"):
        raise ValueError("invalid review purpose")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = _active_intent(cur, intent_id, require_board=purpose == "class_board")
        return {"text": row["question_text"] if row["kind"] == "question" else row["idea_text"],
                "identifiers": [row["nickname"], row["label"], row["name"]]}


def pending_board_reviews(conn):
    """Trusted reviewer queue; revalidate purpose and ancestors before returning IDs."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""SELECT b.intent_id FROM community_share_board_grants b
            JOIN community_share_intents i ON i.id=b.intent_id
            WHERE NOT EXISTS (SELECT 1 FROM community_material_publications p WHERE p.intent_id=i.id)
            ORDER BY i.created_at DESC,i.id LIMIT 100 FOR SHARE OF b,i""")
        candidates = cur.fetchall()
        result = []
        for candidate in candidates:
            try:
                _active_intent(cur, candidate["intent_id"], require_board=True)
                result.append(candidate["intent_id"])
            except PermissionError:
                continue
        return result


def publish_material(conn, intent_id, text, review, *, additional_identifiers=()):
    if (not isinstance(review, ShareReview) or review.intent_id != intent_id
            or not isinstance(additional_identifiers, (tuple, list))):
        raise ValueError("invalid review")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        row = _active_intent(cur, intent_id)
        identifiers = [row["nickname"], row["label"], row["name"], *additional_identifiers]
        approved = reviewed_anonymous_text(text, identifiers=identifiers, review=review.privacy)
        if not approved or not public_material(approved, topic=review.topic):
            raise ValueError("anonymous review failed")
        publication_id = str(uuid.uuid4())
        cur.execute("""INSERT INTO community_material_publications
            (id,intent_id,text_body,text_sha256,topic,review_reference) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING RETURNING id""", (publication_id, intent_id, approved.text,
                approved.sha256, review.topic, approved.review_reference))
        inserted = cur.fetchone()
        if inserted:
            return inserted["id"]
        cur.execute("""SELECT id,text_body,text_sha256,topic,review_reference FROM community_material_publications
            WHERE intent_id=%s AND revoked_at IS NULL""", (intent_id,))
        existing = cur.fetchone()
        if (existing and (existing["text_body"], existing["text_sha256"], existing["topic"], existing["review_reference"])
                == (approved.text, approved.sha256, review.topic, approved.review_reference)):
            return existing["id"]
        raise ValueError("publication conflict")


def revoke_material(conn, publication_id):
    _id(publication_id)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""UPDATE community_material_publications SET revoked_at=clock_timestamp()
            WHERE id=%s AND revoked_at IS NULL RETURNING id""", (publication_id,))
        if cur.fetchone():
            return True
        cur.execute("SELECT id FROM community_material_publications WHERE id=%s", (publication_id,))
        return bool(cur.fetchone())
