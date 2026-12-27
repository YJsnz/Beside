"""Export live reviewed knowledge for an already authorized exact pack."""
import json

MAX_ENTRIES = 1000
MAX_BYTES = 240 * 1024


def export_knowledge(connection, pack_id, manifest):
    """The caller must authorize the pack in the same transaction."""
    segments = {s["segmentId"]: s["text"] for s in manifest["segments"]}
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT k.id, k.segment_id, k.answer, k.quote, s.source_text, k.review_reference,
                   ARRAY(SELECT q.question_key FROM reviewed_reader_knowledge_questions q
                         WHERE q.entry_id=k.id AND q.pack_id=k.pack_id ORDER BY q.question_key)
              FROM reviewed_reader_knowledge k
              JOIN reviewed_reader_segments s ON s.pack_id=k.pack_id AND s.segment_id=k.segment_id
             WHERE k.pack_id=%s AND k.published_at <= now() AND k.revoked_at IS NULL
             ORDER BY k.id LIMIT %s
        """, (pack_id, MAX_ENTRIES + 1))
        rows = cursor.fetchall()
    if len(rows) > MAX_ENTRIES:
        raise ValueError("knowledge export exceeds limit")
    entries = []
    for key, segment, answer, quote, source, review, questions in rows:
        if (segment not in segments or segments[segment] != source or not quote or quote not in source
                or not answer or not review or not questions or any(not q for q in questions)):
            raise ValueError("knowledge source does not match published pack")
        entries.append({"id": key, "segmentId": segment, "answer": answer, "quote": quote,
                        "questions": questions, "reviewReference": review})
    result = {"version": 1, "packId": pack_id, "bookId": manifest["bookId"],
              "editionId": manifest["editionId"], "packRevision": manifest["packRevision"], "entries": entries}
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        raise ValueError("knowledge export exceeds limit")
    return result
