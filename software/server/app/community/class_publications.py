"""Publish a reviewed draft and recheck every reference when displaying it."""

import uuid

from psycopg.rows import dict_row

from .drafts import DraftConflict, _draft, _visible
from .teacher_materials import authorize_teacher


def publish_class_draft(conn, token, class_id, expected_revision):
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValueError("invalid revision")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        account = authorize_teacher(conn, cur, token, class_id)
        cur.execute("SELECT id FROM classrooms WHERE id=%s FOR UPDATE", (class_id,))
        draft = _draft(cur, class_id, account)
        if not draft or draft["revision"] != expected_revision:
            raise DraftConflict()
        cur.execute("SELECT publication_id FROM community_draft_items WHERE draft_id=%s ORDER BY position", (draft["id"],))
        entries = cur.fetchall()
        if not entries:
            raise ValueError("empty draft")
        for entry in entries:
            if _visible(cur, class_id, entry["publication_id"]) is None:
                raise PermissionError("material unavailable")
        cur.execute("SELECT id,version,draft_id,draft_revision FROM community_class_publications WHERE class_id=%s AND sealed ORDER BY version DESC LIMIT 1", (class_id,))
        latest = cur.fetchone()
        if latest and (latest["draft_id"], latest["draft_revision"]) == (draft["id"], expected_revision):
            return {"id": latest["id"], "version": latest["version"]}
        cur.execute("SELECT id FROM community_class_publications WHERE draft_id=%s AND draft_revision=%s", (draft["id"], expected_revision))
        if cur.fetchone():
            raise DraftConflict()
        publication_id = str(uuid.uuid4())
        version = latest["version"] + 1 if latest else 1
        cur.execute("""INSERT INTO community_class_publications(id,class_id,draft_id,draft_revision,version,introduction)
            VALUES (%s,%s,%s,%s,%s,%s)""", (publication_id, class_id, draft["id"], expected_revision, version, draft["introduction"]))
        for position, entry in enumerate(entries):
            cur.execute("""INSERT INTO community_class_publication_items(publication_id,position,material_id,guidance)
                SELECT %s,%s,publication_id,guidance FROM community_draft_items WHERE draft_id=%s AND publication_id=%s""",
                (publication_id, position, draft["id"], entry["publication_id"]))
        cur.execute("UPDATE community_class_publications SET sealed=true WHERE id=%s", (publication_id,))
        return {"id": publication_id, "version": version}


def read_class_display(conn, token, class_id):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        authorize_teacher(conn, cur, token, class_id)
        cur.execute("""SELECT id,version,introduction FROM community_class_publications
            WHERE class_id=%s AND sealed ORDER BY version DESC LIMIT 1 FOR SHARE""", (class_id,))
        publication = cur.fetchone()
        if not publication:
            return {"version": 0, "introduction": "", "items": []}
        cur.execute("""SELECT material_id,guidance FROM community_class_publication_items
            WHERE publication_id=%s ORDER BY position""", (publication["id"],))
        entries = cur.fetchall()
        items = []
        for entry in entries:
            material = _visible(cur, class_id, entry["material_id"])
            items.append({"material": material, "guidance": entry["guidance"] if material else ""})
        return {"version": publication["version"], "introduction": publication["introduction"], "items": items}
