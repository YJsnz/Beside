"""Resolve an authorized published paragraph for a guardian simulation."""

import json

from ...plans.service import _verify_publication_manifest
from ...questions.answers import _id
from ..parent_assistant.dialogue import _redact
from ..parent_assistant.sessions import _guardian
from .question_drafts import BookEdition, Paragraph


def authorized_simulation_scope(conn, token, child_id, pack_id, segment_id):
    _id(pack_id)
    _id(segment_id)
    with conn.transaction(), conn.cursor() as cur:
        _, family = _guardian(conn, cur, token, child_id)
        cur.execute("""SELECT s.book_id,s.edition_id,s.revision,s.manifest_key,p.manifest_bytes,p.manifest_sha256
            FROM story_packs s JOIN story_pack_publications p ON p.pack_id=s.id
            WHERE s.id=%s AND p.published_at<=clock_timestamp() AND p.expires_at>clock_timestamp()
              AND (p.visibility='public' OR p.family_id=%s)
            FOR SHARE OF s,p""", (pack_id, family))
        row = cur.fetchone()
        if not row:
            raise PermissionError()
        book, edition, revision, key, raw, digest = row
        _verify_publication_manifest({"manifest_key": key, "manifest_bytes": raw, "manifest_sha256": digest})
        manifest = json.loads(bytes(raw))
        if (manifest.get("bookId") != book or manifest.get("editionId") != edition
                or manifest.get("packRevision") != revision):
            raise PermissionError()
        segments = [s for s in manifest.get("segments", []) if s.get("segmentId") == segment_id]
        if len(segments) != 1 or not isinstance(segments[0].get("text"), str):
            raise ValueError("segment unavailable")
        text = _redact(segments[0]["text"])
        if not text.strip() or len(text) > 4000:
            raise ValueError("segment unavailable")
        return book, BookEdition(edition, str(manifest["packRevision"]), (Paragraph(segment_id, text),)), digest
