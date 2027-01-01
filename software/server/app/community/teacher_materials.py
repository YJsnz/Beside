"""Current teachers may view only live, reviewed anonymous class material."""

from psycopg.rows import dict_row

from ..auth.sessions import authenticate_session
from ..dashboard.service import DashboardUnauthorized
from ..questions.answers import _id
from .materials import _active_intent
from .privacy import AnonymousText
from .public_material import public_material


def authorize_teacher(conn, cur, token, class_id):
    _id(class_id)
    principal = authenticate_session(conn, "teacher", token)
    if principal is None:
        raise DashboardUnauthorized()
    cur.execute("SELECT id FROM accounts WHERE id=%s FOR SHARE", (principal.account_id,))
    cur.execute("SELECT id FROM app_sessions WHERE id=%s FOR SHARE", (principal.session_id,))
    if authenticate_session(conn, "teacher", token) != principal:
        raise DashboardUnauthorized()
    cur.execute("""SELECT id FROM teaching WHERE class_id=%s AND account_id=%s AND ended_at IS NULL
        FOR SHARE""", (class_id, principal.account_id))
    if not cur.fetchone():
        raise PermissionError("class unavailable")
    return principal.account_id


def teacher_materials(conn, token, class_id, *, limit=100, with_scan=False):
    if type(limit) is not int or not 1 <= limit <= 1001:
        raise ValueError("invalid limit")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        authorize_teacher(conn, cur, token, class_id)
        cur.execute("""SELECT p.id,p.intent_id,p.text_body,p.text_sha256,p.topic,p.review_reference,
                i.kind,i.pack_id,i.segment_id
            FROM community_material_publications p JOIN community_share_intents i ON i.id=p.intent_id
            JOIN story_pack_publications s ON s.pack_id=i.pack_id AND s.visibility='public'
            WHERE i.class_id=%s AND p.revoked_at IS NULL
              AND s.published_at<=clock_timestamp() AND s.expires_at>clock_timestamp()
            ORDER BY p.published_at DESC,p.id LIMIT %s FOR SHARE OF p,i,s""", (class_id, limit))
        candidates = cur.fetchall()
        result = []
        for item in candidates:
            try:
                _active_intent(cur, item["intent_id"], require_board=True)
            except PermissionError:
                continue
            view = public_material(AnonymousText(item["text_body"], item["review_reference"], item["text_sha256"]),
                                   topic=item["topic"])
            if view:
                result.append({"id": item["id"], "kind": item["kind"], "packId": item["pack_id"],
                               "segmentId": item["segment_id"], **view})
        return (result, len(candidates)) if with_scan else result


def aggregate_teacher_materials(conn, token, class_id):
    """Group only currently visible material; report the bounded result explicitly."""
    materials, scanned = teacher_materials(conn, token, class_id, limit=1001, with_scan=True)
    groups = {}
    for item in materials[:1000]:
        key = (item["packId"], item["segmentId"], item["topic"])
        groups.setdefault(key, []).append(item)
    return {"truncated": scanned >= 1001, "groups": [
        {"packId": pack, "segmentId": segment, "topic": topic, "materials": groups[(pack, segment, topic)]}
        for pack, segment, topic in sorted(groups)]}
