"""Record explicit child sharing choices against the current memory-replay grant."""

import json
import unicodedata
import uuid

from psycopg.rows import dict_row

from ..catalog import manifest_access
from ..questions.answers import _id


class ShareDenied(PermissionError):
    pass


class ShareConflict(ValueError):
    pass


def _idea(value):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= 500
            or any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in value)):
        raise ValueError("invalid idea")
    return value.strip()


def record_share_intent(conn, principal, *, source_event_id, profile_id, pack_id, segment_id,
                        assignment_id, grant_id, kind, child_confirmed, simulated,
                        question_id=None, idea_text=None):
    for value in (source_event_id, profile_id, pack_id, segment_id, assignment_id, grant_id):
        _id(value)
    if child_confirmed is not True or simulated is not False:
        raise ShareDenied("explicit real sharing confirmation required")
    if kind == "question" and question_id is not None and idea_text is None:
        _id(question_id)
    elif kind in ("idea", "suggestion") and question_id is None:
        idea_text = _idea(idea_text)
    else:
        raise ValueError("invalid share kind")

    with conn.transaction():
        raw = manifest_access.read_published_manifest(conn, principal, pack_id=pack_id,
            profile_id=profile_id, assignment_id=assignment_id)
        if segment_id not in {s["segmentId"] for s in json.loads(raw)["segments"]}:
            raise ShareDenied("segment unavailable")
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""SELECT p.child_id,p.family_id,a.enrollment_id,a.class_id
                FROM device_profiles p JOIN assignments a ON a.child_id=p.child_id AND a.pack_id=%s
                JOIN enrollments e ON e.id=a.enrollment_id AND e.child_id=p.child_id AND e.class_id=a.class_id
                WHERE p.id=%s AND a.id=%s AND e.status='active'
                FOR SHARE OF p,a,e""", (pack_id, profile_id, assignment_id))
            scope = cur.fetchone()
            if not scope:
                raise ShareDenied("class scope unavailable")
            cur.execute("""SELECT g.granted_at,g.expires_at FROM class_grants g
                JOIN accounts u ON u.id=g.given_by AND u.disabled_at IS NULL
                JOIN family_members m ON m.account_id=u.id AND m.family_id=%s AND m.ended_at IS NULL
                JOIN child_access ca ON ca.member_id=m.id AND ca.family_id=m.family_id
                    AND ca.child_id=g.child_id AND ca.role='guardian'
                WHERE g.id=%s AND g.enrollment_id=%s AND g.child_id=%s AND g.class_id=%s
                    AND g.purpose='memory_replay' AND g.revoked_at IS NULL
                FOR SHARE OF g,u,m,ca""", (scope["family_id"], grant_id, scope["enrollment_id"],
                                          scope["child_id"], scope["class_id"]))
            grant = cur.fetchone()
            cur.execute("SELECT clock_timestamp() AS now")
            now = cur.fetchone()["now"]
            if not grant or grant["granted_at"] > now or (grant["expires_at"] and grant["expires_at"] <= now):
                raise ShareDenied("sharing permission unavailable")
            if question_id:
                cur.execute("""SELECT id FROM question_requests WHERE id=%s AND device_id=%s AND profile_id=%s
                    AND child_id=%s AND family_id=%s AND assignment_id=%s AND pack_id=%s AND segment_id=%s
                    FOR SHARE""", (question_id, principal.device_id, profile_id, scope["child_id"],
                    scope["family_id"], assignment_id, pack_id, segment_id))
                if not cur.fetchone():
                    raise ShareDenied("question scope unavailable")
            values = (principal.device_id, source_event_id, profile_id, scope["child_id"], scope["family_id"],
                assignment_id, pack_id, segment_id, scope["enrollment_id"], scope["class_id"], grant_id,
                kind, question_id, idea_text)
            cur.execute("""INSERT INTO community_share_intents
                (id,device_id,source_event_id,profile_id,child_id,family_id,assignment_id,pack_id,segment_id,
                 enrollment_id,class_id,grant_id,kind,question_id,idea_text)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (device_id,source_event_id) DO NOTHING RETURNING id""", (str(uuid.uuid4()), *values))
            row = cur.fetchone()
            if row:
                cur.execute("""SELECT g.id FROM class_grants g
                    JOIN accounts u ON u.id=g.given_by AND u.disabled_at IS NULL
                    JOIN family_members m ON m.account_id=u.id AND m.family_id=%s AND m.ended_at IS NULL
                    JOIN child_access ca ON ca.member_id=m.id AND ca.family_id=m.family_id
                      AND ca.child_id=g.child_id AND ca.role='guardian'
                    WHERE g.enrollment_id=%s AND g.child_id=%s AND g.class_id=%s AND g.purpose='class_board'
                      AND g.revoked_at IS NULL AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
                    FOR SHARE OF g,u,m,ca""", (scope["family_id"], scope["enrollment_id"], scope["child_id"], scope["class_id"]))
                board_grant = cur.fetchone()
                if board_grant:
                    cur.execute("INSERT INTO community_share_board_grants(intent_id,grant_id) VALUES (%s,%s)",
                                (row["id"], board_grant["id"]))
                return row["id"], True
            cur.execute("""SELECT id,device_id,source_event_id,profile_id,child_id,family_id,assignment_id,pack_id,
                segment_id,enrollment_id,class_id,grant_id,kind,question_id,idea_text FROM community_share_intents
                WHERE device_id=%s AND source_event_id=%s""", values[:2])
            existing = cur.fetchone()
            if not existing or tuple(list(existing.values())[1:]) != values:
                raise ShareConflict("share event conflict")
            return existing["id"], False
