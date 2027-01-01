"""Private, revisioned teacher drafts referencing live anonymous publications."""

import unicodedata
import uuid

from psycopg.rows import dict_row

from ..questions.answers import _id
from .materials import _active_intent
from .privacy import AnonymousText
from .public_material import public_material
from .teacher_materials import authorize_teacher


class DraftConflict(Exception):
    pass


def _text(value):
    if (not isinstance(value, str) or len(value) > 500
            or any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in value)):
        raise ValueError("invalid guidance")
    return value.strip()


def _visible(cur, class_id, publication_id):
    _id(publication_id)
    cur.execute("""SELECT p.id,p.intent_id,p.text_body,p.text_sha256,p.topic,p.review_reference,
            i.kind,i.pack_id,i.segment_id
        FROM community_material_publications p JOIN community_share_intents i ON i.id=p.intent_id
        JOIN story_pack_publications s ON s.pack_id=i.pack_id AND s.visibility='public'
        WHERE p.id=%s AND i.class_id=%s AND p.revoked_at IS NULL
          AND s.published_at<=clock_timestamp() AND s.expires_at>clock_timestamp()
        FOR SHARE OF p,i,s""", (publication_id, class_id))
    row = cur.fetchone()
    if not row:
        return None
    try:
        _active_intent(cur, row["intent_id"], require_board=True)
    except PermissionError:
        return None
    view = public_material(AnonymousText(row["text_body"], row["review_reference"], row["text_sha256"]), topic=row["topic"])
    return {"id": row["id"], "kind": row["kind"], "packId": row["pack_id"], "segmentId": row["segment_id"], **view} if view else None


def _draft(cur, class_id, account_id, *, lock=False):
    cur.execute("SELECT id,revision,introduction FROM community_drafts WHERE class_id=%s AND teacher_id=%s" +
                (" FOR UPDATE" if lock else " FOR SHARE"), (class_id, account_id))
    return cur.fetchone()


def read_draft(conn, token, class_id):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = authorize_teacher(conn, cur, token, class_id)
        draft = _draft(cur, class_id, account)
        if not draft:
            return {"revision": 0, "introduction": "", "items": []}
        cur.execute("SELECT publication_id,guidance FROM community_draft_items WHERE draft_id=%s ORDER BY position", (draft["id"],))
        entries = cur.fetchall()
        items = []
        for entry in entries:
            material = _visible(cur, class_id, entry["publication_id"])
            items.append({"id": entry["publication_id"], "guidance": entry["guidance"] if material else "",
                          "material": material})
        return {"revision": draft["revision"], "introduction": draft["introduction"], "items": items}


def save_draft(conn, token, class_id, *, expected_revision, introduction, items):
    if type(expected_revision) is not int or expected_revision < 0 or type(items) is not list or len(items) > 30:
        raise ValueError("invalid draft")
    introduction = _text(introduction)
    entries = []
    for item in items:
        if type(item) is not dict or item.keys() != {"id", "guidance"}:
            raise ValueError("invalid draft item")
        _id(item["id"])
        entries.append((item["id"], _text(item["guidance"])))
    if len({item[0] for item in entries}) != len(entries):
        raise ValueError("duplicate draft item")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = authorize_teacher(conn, cur, token, class_id)
        cur.execute("""INSERT INTO community_drafts(id,class_id,teacher_id) VALUES (%s,%s,%s)
            ON CONFLICT (class_id,teacher_id) DO NOTHING""", (str(uuid.uuid4()), class_id, account))
        draft = _draft(cur, class_id, account, lock=True)
        if draft["revision"] != expected_revision:
            raise DraftConflict()
        for publication, _ in entries:
            if _visible(cur, class_id, publication) is None:
                raise PermissionError("material unavailable")
        cur.execute("UPDATE community_drafts SET revision=revision+1,introduction=%s WHERE id=%s RETURNING revision",
                    (introduction, draft["id"]))
        revision = cur.fetchone()["revision"]
        cur.execute("DELETE FROM community_draft_items WHERE draft_id=%s", (draft["id"],))
        for position, (publication, guidance) in enumerate(entries):
            cur.execute("INSERT INTO community_draft_items(draft_id,position,publication_id,guidance) VALUES (%s,%s,%s,%s)",
                        (draft["id"], position, publication, guidance))
        return {"revision": revision}
