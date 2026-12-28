"""Preview and bind family-owned book stickers to exact published packs."""
import json
from psycopg.rows import dict_row

from contracts.book_tags import tag_digest
from ..questions.answers import _id, _principal
from ..plans.lifecycle import _lock_publication
from ..plans.service import FamilyPlanAccessDenied


def _authorize(conn, cur, token, family):
    _id(family)
    account = _principal(conn, cur, "parent", token)
    # Serialize all changes in this family, including the first insert.
    cur.execute("SELECT id FROM families WHERE id=%s FOR UPDATE", (family,))
    if not cur.fetchone():
        raise PermissionError()
    cur.execute("""SELECT id FROM family_members WHERE family_id=%s AND account_id=%s
        AND is_admin AND ended_at IS NULL FOR SHARE""", (family, account))
    if not cur.fetchone():
        raise PermissionError()
    return account


def _pack(cur, pack_id):
    cur.execute("""SELECT s.id,s.book_id,s.edition_id,s.revision,p.manifest_bytes
        FROM story_packs s JOIN story_pack_publications p ON p.pack_id=s.id WHERE s.id=%s""", (pack_id,))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    manifest = json.loads(bytes(row["manifest_bytes"]))
    return {"packId": row["id"], "bookId": row["book_id"], "editionId": row["edition_id"],
            "revision": row["revision"], "title": str(manifest.get("title") or row["book_id"])[:200]}


def _inspect(conn, cur, token, family, uid, pack):
    _id(pack)
    digest = tag_digest(uid)
    account = _authorize(conn, cur, token, family)
    # The same publication integrity and visibility rules as a family plan.
    try:
        _lock_publication(cur, pack, family)
    except FamilyPlanAccessDenied:
        raise PermissionError() from None
    target = _pack(cur, pack)
    cur.execute("SELECT pack_id,revision FROM family_book_tags WHERE family_id=%s AND uid_digest=%s",
                (family, digest))
    row = cur.fetchone()
    previous = _pack(cur, row["pack_id"]) if row else None
    return account, digest, row, {"previous": previous, "target": target, "revision": row["revision"] if row else 0}


def preview(conn, token, family, uid, pack):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        return _inspect(conn, cur, token, family, uid, pack)[3]


def bind(conn, token, family, uid, pack, expected_revision):
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("invalid revision")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account, digest, row, result = _inspect(conn, cur, token, family, uid, pack)
        if row and row["pack_id"] == pack:
            return result
        if result["revision"] != expected_revision:
            raise RuntimeError("revision conflict")
        if row:
            cur.execute("""UPDATE family_book_tags SET pack_id=%s,revision=revision+1,updated_by=%s,
                updated_at=now() WHERE family_id=%s AND uid_digest=%s""", (pack, account, family, digest))
        else:
            cur.execute("""INSERT INTO family_book_tags(family_id,uid_digest,pack_id,revision,updated_by)
                VALUES (%s,%s,%s,1,%s)""", (family, digest, pack, account))
        result["revision"] += 1
        return result
