"""Guardian selections from the exact text authorized by a teacher assignment."""
import json

from psycopg.types.json import Jsonb

from ..ai.parent_assistant.sessions import _guardian
from ..plans.service import _verify_publication_manifest, _validate_selected_segments
from ..questions.answers import _id


def _source(cur, child, assignment):
    _id(assignment)
    cur.execute("""SELECT a.pack_id,r.rules,p.manifest_key,u.manifest_bytes,u.manifest_sha256
        FROM assignments a JOIN tasks t ON t.id=a.task_id
        JOIN task_revisions r ON r.task_id=a.task_id AND r.revision=a.revision
        JOIN enrollments e ON e.id=a.enrollment_id
        JOIN class_grants g ON g.id=a.feedback_grant_id
        JOIN story_packs p ON p.id=a.pack_id JOIN story_pack_publications u ON u.pack_id=p.id
        WHERE a.id=%s AND a.child_id=%s AND a.status<>'cancelled' AND t.cancelled_at IS NULL
          AND e.status='active' AND g.revoked_at IS NULL AND g.granted_at<=now()
          AND (g.expires_at IS NULL OR g.expires_at>now())
          AND u.visibility='public' AND u.published_at<=now() AND u.expires_at>now()
        FOR SHARE OF a,t,r,e,g,p,u""", (assignment, child))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    pack, rules, key, raw, digest = row
    order = _verify_publication_manifest({"manifest_key": key, "manifest_bytes": raw, "manifest_sha256": digest})
    allowed = rules.get("segmentIds", [])
    _validate_selected_segments(tuple(allowed), order)
    manifest = json.loads(bytes(raw))
    segments = [{"id": s["segmentId"], "page": s.get("page"), "text": s.get("text", "")}
                for s in manifest["segments"] if s["segmentId"] in allowed]
    return {"assignmentId": assignment, "packId": pack, "title": manifest.get("title", pack),
            "activityMode": rules.get("activityMode", "reading"), "segments": segments}


def list_practice(conn, token, child):
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        cur.execute("""SELECT a.id FROM assignments a JOIN tasks t ON t.id=a.task_id
            JOIN enrollments e ON e.id=a.enrollment_id JOIN class_grants g ON g.id=a.feedback_grant_id
            JOIN story_pack_publications u ON u.pack_id=a.pack_id
            WHERE a.child_id=%s AND a.status<>'cancelled' AND t.cancelled_at IS NULL AND e.status='active'
              AND g.revoked_at IS NULL AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
              AND u.visibility='public' AND u.published_at<=now() AND u.expires_at>now()
            ORDER BY a.id LIMIT 100""", (child,))
        ids = [r[0] for r in cur.fetchall()]
        items = []
        for assignment in ids:
            item = _source(cur, child, assignment)
            cur.execute("""SELECT revision,segment_ids FROM task_practice_selections
                WHERE assignment_id=%s AND member_id=%s""", (assignment, member))
            saved = cur.fetchone()
            item.update(revision=saved[0] if saved else 0, selected=saved[1] if saved else [])
            items.append(item)
        return {"items": items}


def select_practice(conn, token, child, assignment, expected, segments):
    _id(assignment)
    if type(expected) is not int or expected < 0 or type(segments) is not list or not 1 <= len(segments) <= 50:
        raise ValueError("invalid selection")
    for segment in segments:
        _id(segment)
    if len(set(segments)) != len(segments):
        raise ValueError("duplicate segment")
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        # Serialize first writes as well as subsequent revisions for this guardian and assignment.
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (member + ":" + assignment,))
        item = _source(cur, child, assignment)
        _validate_selected_segments(tuple(segments), tuple(s["id"] for s in item["segments"]))
        cur.execute("""SELECT revision,segment_ids FROM task_practice_selections
            WHERE assignment_id=%s AND member_id=%s FOR UPDATE""", (assignment, member))
        old = cur.fetchone()
        revision = old[0] if old else 0
        if old and old[1] == segments and expected in (revision, revision - 1):
            return {"revision": revision, "selected": segments}
        if expected != revision:
            raise RuntimeError("revision conflict")
        revision += 1
        cur.execute("""INSERT INTO task_practice_selections(assignment_id,member_id,revision,segment_ids)
            VALUES (%s,%s,%s,%s) ON CONFLICT (assignment_id,member_id) DO UPDATE
            SET revision=EXCLUDED.revision,segment_ids=EXCLUDED.segment_ids,updated_at=now()""",
            (assignment, member, revision, Jsonb(segments)))
        return {"revision": revision, "selected": segments}
