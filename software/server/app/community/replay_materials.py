"""Select currently authorized, reviewed material for a reader position."""

import json

from psycopg.rows import dict_row

from ..catalog import manifest_access
from ..questions.answers import _id
from .materials import _active_intent
from .position_mapping import resolve_position_mapping
from .privacy import AnonymousText
from .public_material import public_material


def select_replay_materials(conn, principal, *, profile_id, pack_id, segment_id, assignment_id, grant_id, publication_id=None):
    for value in (profile_id, pack_id, segment_id, assignment_id, grant_id):
        _id(value)
    if publication_id is not None:
        _id(publication_id)
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        raw = manifest_access.read_published_manifest(conn, principal, profile_id=profile_id,
            pack_id=pack_id, assignment_id=assignment_id)
        if segment_id not in {s["segmentId"] for s in json.loads(raw)["segments"]}:
            raise PermissionError("position unavailable")
        cur.execute("""SELECT p.child_id,p.family_id,a.class_id,g.granted_at,g.expires_at
            FROM device_profiles p JOIN assignments a ON a.child_id=p.child_id AND a.pack_id=%s
            JOIN enrollments e ON e.id=a.enrollment_id AND e.child_id=p.child_id AND e.class_id=a.class_id AND e.status='active'
            JOIN class_grants g ON g.id=%s AND g.enrollment_id=e.id AND g.child_id=p.child_id
              AND g.class_id=a.class_id AND g.purpose='memory_replay' AND g.revoked_at IS NULL
            JOIN accounts u ON u.id=g.given_by AND u.disabled_at IS NULL
            JOIN family_members m ON m.account_id=u.id AND m.family_id=p.family_id AND m.ended_at IS NULL
            JOIN child_access ca ON ca.member_id=m.id AND ca.family_id=m.family_id AND ca.child_id=p.child_id AND ca.role='guardian'
            WHERE p.id=%s AND a.id=%s FOR SHARE OF p,a,e,g,u,m,ca""",
            (pack_id, grant_id, profile_id, assignment_id))
        target = cur.fetchone()
        cur.execute("SELECT clock_timestamp() AS now")
        now = cur.fetchone()["now"]
        if not target or target["granted_at"] > now or (target["expires_at"] and target["expires_at"] <= now):
            raise PermissionError("replay permission unavailable")
        cur.execute("""SELECT pub.id,pub.intent_id,pub.text_body,pub.text_sha256,pub.topic,pub.review_reference,
                i.pack_id,i.segment_id,i.kind
            FROM community_material_publications pub JOIN community_share_intents i ON i.id=pub.intent_id
            JOIN story_pack_publications sp ON sp.pack_id=i.pack_id
            JOIN class_grants g ON g.id=i.grant_id AND g.revoked_at IS NULL
            JOIN enrollments e ON e.id=i.enrollment_id AND e.status='active'
            WHERE pub.revoked_at IS NULL AND i.class_id=%s AND i.child_id<>%s
              AND (%s::text IS NULL OR pub.id=%s)
              AND g.granted_at<=clock_timestamp() AND (g.expires_at IS NULL OR g.expires_at>clock_timestamp())
              AND sp.published_at<=clock_timestamp() AND sp.expires_at>clock_timestamp()
              AND (sp.visibility='public' OR (sp.visibility='family' AND sp.family_id=%s))
              AND ((i.pack_id=%s AND i.segment_id=%s) OR EXISTS (
                SELECT 1 FROM story_pack_segment_mappings sm WHERE sm.source_pack_id=i.pack_id
                  AND sm.source_segment_id=i.segment_id AND sm.target_pack_id=%s
                  AND sm.target_segment_id=%s AND sm.revoked_at IS NULL))
            ORDER BY pub.published_at DESC,pub.id LIMIT 100 FOR SHARE OF pub,i,sp""",
            (target["class_id"], target["child_id"], publication_id, publication_id, target["family_id"],
             pack_id, segment_id, pack_id, segment_id))
        candidates = cur.fetchall()
        result = []
        for item in candidates:
            try:
                _active_intent(cur, item["intent_id"])
            except PermissionError:
                continue
            if resolve_position_mapping(conn, item["pack_id"], item["segment_id"], pack_id) != segment_id:
                continue
            view = public_material(AnonymousText(item["text_body"], item["review_reference"], item["text_sha256"]),
                                   topic=item["topic"])
            if view:
                result.append({"id": item["id"], "kind": item["kind"], **view})
        return result
