"""Generate guardian-only, source-bound parent–child reading prompts."""
import json

from ..ai.reader_qa.reviewed_knowledge import normalize_question
from ..ai.parent_assistant.sessions import _guardian
from ..plans.service import _verify_publication_manifest, _validate_selected_segments
from ..questions.answers import _id


def reading_script(conn, token, child_id, pack_id, segment_ids):
    _id(pack_id)
    if type(segment_ids) is not list or not 1 <= len(segment_ids) <= 50:
        raise ValueError("select 1–50 segments")
    for segment_id in segment_ids:
        _id(segment_id)
    with conn.transaction(), conn.cursor() as cur:
        _, family = _guardian(conn, cur, token, child_id)
        cur.execute("""SELECT p.manifest_key,u.manifest_bytes,u.manifest_sha256
            FROM story_packs p JOIN story_pack_publications u ON u.pack_id=p.id
            WHERE p.id=%s AND u.published_at<=now() AND u.expires_at>now()
              AND (u.visibility='public' OR (u.visibility='family' AND u.family_id=%s))
            FOR SHARE OF p,u""", (pack_id, family))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        key, raw, digest = row
        order = _verify_publication_manifest({"manifest_key": key, "manifest_bytes": raw,
                                             "manifest_sha256": digest})
        _validate_selected_segments(tuple(segment_ids), order)
        manifest = json.loads(bytes(raw).decode("utf-8"))
        segments = {s["segmentId"]: s for s in manifest["segments"]}
        items = []
        for segment_id in segment_ids:
            source = segments[segment_id]
            text = source.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("missing source text")
            cur.execute("""WITH eligible AS (
                SELECT q.question_key,k.quote,k.answer,k.id
                FROM reviewed_reader_knowledge k
                JOIN reviewed_reader_segments s ON s.pack_id=k.pack_id AND s.segment_id=k.segment_id
                JOIN reviewed_reader_knowledge_questions q ON q.entry_id=k.id AND q.pack_id=k.pack_id
                WHERE k.pack_id=%s AND k.segment_id=%s AND s.source_text=%s
                  AND k.revoked_at IS NULL AND k.published_at<=now()
                ), consistent AS (
                    SELECT question_key FROM eligible GROUP BY question_key HAVING count(DISTINCT answer)=1
                )
                SELECT DISTINCT ON (e.question_key) e.question_key,e.quote,e.answer,e.id
                FROM eligible e JOIN consistent c USING (question_key)
                ORDER BY e.question_key,e.id LIMIT 3""", (pack_id, segment_id, text))
            reviewed = cur.fetchall()
            seen = set()
            for question, quote, answer, entry_id in reviewed:
                normalized = normalize_question(question)
                if normalized in seen or not quote or quote not in text:
                    continue
                seen.add(normalized)
                items.append({"segmentId": segment_id, "page": source.get("page"),
                              "question": question + "？", "hint": quote,
                              "referenceAnswer": answer, "knowledgeId": entry_id})
                if len(seen) == 3:
                    break
            if not seen:
                items.append({"segmentId": segment_id, "page": source.get("page"),
                              "question": "这一段发生了什么？", "hint": text,
                              "referenceAnswer": text, "knowledgeId": None})
        return {"packId": pack_id, "title": manifest.get("title", ""), "items": items}
