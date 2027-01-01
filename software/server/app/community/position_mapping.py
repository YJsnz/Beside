"""Reviewed, one-to-one position mappings between immutable published packs.

Internal operations only. Callers must authorize access to both packs and the
recipient's sharing purpose before resolving or publishing a mapping.
"""

import json
import uuid

from ..plans.service import _verify_publication_manifest
from ..questions.answers import _id


def _pack(cur, pack_id):
    _id(pack_id)
    cur.execute("""SELECT s.book_id,s.edition_id,s.revision,s.manifest_key,p.manifest_bytes,p.manifest_sha256
        FROM story_packs s JOIN story_pack_publications p ON p.pack_id=s.id
        WHERE s.id=%s AND p.published_at<=clock_timestamp() AND p.expires_at>clock_timestamp()
        FOR SHARE OF s,p""", (pack_id,))
    row = cur.fetchone()
    if not row:
        return None
    book, edition, revision, key, raw, digest = row
    segments = _verify_publication_manifest({"manifest_key": key, "manifest_bytes": raw, "manifest_sha256": digest})
    manifest = json.loads(bytes(raw))
    if (manifest.get("bookId"), manifest.get("editionId"), manifest.get("packRevision")) != (book, edition, revision):
        raise ValueError("invalid pack identity")
    return book, frozenset(segments)


def publish_position_mapping(conn, source_pack, source_segment, target_pack, target_segment, review_reference):
    """Publish a reviewed mapping. Identical active submissions are idempotent."""
    for value in (source_pack, source_segment, target_pack, target_segment):
        _id(value)
    if (source_pack == target_pack or not isinstance(review_reference, str)
            or not review_reference.strip() or len(review_reference) > 256):
        raise ValueError("invalid mapping")
    with conn.transaction(), conn.cursor() as cur:
        source, target = _pack(cur, source_pack), _pack(cur, target_pack)
        if (not source or not target or source[0] != target[0]
                or source_segment not in source[1] or target_segment not in target[1]):
            raise ValueError("invalid mapping scope")
        mapping_id = str(uuid.uuid4())
        cur.execute("""INSERT INTO story_pack_segment_mappings
            (id,source_pack_id,source_segment_id,target_pack_id,target_segment_id,review_reference)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
            (mapping_id, source_pack, source_segment, target_pack, target_segment, review_reference))
        inserted = cur.fetchone()
        if inserted:
            return inserted[0]
        cur.execute("""SELECT id,target_segment_id,review_reference FROM story_pack_segment_mappings
            WHERE source_pack_id=%s AND target_pack_id=%s AND source_segment_id=%s AND revoked_at IS NULL""",
            (source_pack, target_pack, source_segment))
        existing = cur.fetchone()
        if existing and existing[1:] == (target_segment, review_reference):
            return existing[0]
        raise ValueError("mapping conflict")


def resolve_position_mapping(conn, source_pack, source_segment, target_pack):
    """Return a verified target segment, or None when no active mapping exists."""
    for value in (source_pack, source_segment, target_pack):
        _id(value)
    with conn.transaction(), conn.cursor() as cur:
        source, target = _pack(cur, source_pack), _pack(cur, target_pack)
        if not source or not target or source[0] != target[0] or source_segment not in source[1]:
            return None
        if source_pack == target_pack:
            return source_segment
        cur.execute("""SELECT target_segment_id FROM story_pack_segment_mappings
            WHERE source_pack_id=%s AND source_segment_id=%s AND target_pack_id=%s AND revoked_at IS NULL
            FOR SHARE""", (source_pack, source_segment, target_pack))
        row = cur.fetchone()
        return row[0] if row and row[0] in target[1] else None


def revoke_position_mapping(conn, mapping_id):
    _id(mapping_id)
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("""UPDATE story_pack_segment_mappings SET revoked_at=clock_timestamp()
            WHERE id=%s AND revoked_at IS NULL RETURNING id""", (mapping_id,))
        if cur.fetchone():
            return True
        cur.execute("SELECT id FROM story_pack_segment_mappings WHERE id=%s", (mapping_id,))
        return bool(cur.fetchone())
