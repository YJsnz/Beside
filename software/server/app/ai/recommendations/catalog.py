"""Authorized candidate books for parent recommendations."""
import json

from ...ai.parent_assistant.sessions import _guardian
from ...plans.service import _verify_publication_manifest


def recommendation_catalog(conn, token, child):
    with conn.transaction(), conn.cursor() as cur:
        _, family = _guardian(conn, cur, token, child)
        cur.execute("""SELECT s.id,s.manifest_key,p.manifest_bytes,p.manifest_sha256,
            COALESCE(c.category,'unclassified'),COALESCE(h.n,0),h.last_read
            FROM story_packs s JOIN story_pack_publications p ON p.pack_id=s.id
            LEFT JOIN story_pack_categories c ON c.pack_id=s.id
            LEFT JOIN LATERAL (SELECT count(*) n,max(started_at) last_read
                FROM reading_sessions WHERE child_id=%s AND pack_id=s.id) h ON true
            WHERE p.published_at<=now() AND p.expires_at>now()
              AND (p.visibility='public' OR p.family_id=%s)
            ORDER BY s.id LIMIT 500 FOR SHARE OF p""", (child, family))
        rows = cur.fetchall()
        items = []
        for pack, key, raw, digest, category, count, last in rows:
            segment_ids = _verify_publication_manifest({"manifest_key": key, "manifest_bytes": raw, "manifest_sha256": digest})
            manifest = json.loads(bytes(raw))
            duration = 0
            segment_durations = []
            complete = True
            for segment in manifest["segments"]:
                audio = segment.get("audio", {})
                start, end = audio.get("startMs"), audio.get("endMs")
                if type(start) is not int or type(end) is not int or not 0 <= start < end:
                    complete = False
                    break
                duration += end - start
                segment_durations.append(end - start)
            items.append({"packId": pack, "title": str(manifest.get("title") or pack),
                          "language": str(manifest.get("language") or ""),
                          "category": category, "durationMs": duration if complete else None,
                          "segmentDurations": segment_durations if complete else [],
                          "segmentIds": list(segment_ids),
                          "readCount": int(count), "lastReadAt": last.isoformat() if last else None})
        return {"items": items}
