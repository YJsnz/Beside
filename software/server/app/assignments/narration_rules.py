"""Class narration rules, independent of task tiers."""
import json
import re

from psycopg.rows import dict_row

from .tiers import _authorize
from .service import TaskDenied, TaskConflict
from ..plans.service import _verify_publication_manifest

MODES = ("basic", "detail", "thinking")


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
        raise ValueError("invalid pack")
    return value


def _view(row):
    return {"basicPackId": row["basic_pack_id"], "detailPackId": row["detail_pack_id"],
            "thinkingPackId": row["thinking_pack_id"], "detailRequires": row["detail_requires"],
            "thinkingRequires": row["thinking_requires"], "enabled": row["enabled"], "revision": row["revision"]}


def list_rules(conn, token, class_id):
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        _authorize(conn, cur, token, class_id)
        cur.execute("SELECT * FROM class_narration_rules WHERE class_id=%s ORDER BY basic_pack_id", (class_id,))
        return {"items": [_view(r) for r in cur.fetchall()]}


def save_rule(conn, token, class_id, basic, detail, thinking, detail_requires, thinking_requires, enabled, expected):
    packs = tuple(_id(v) for v in (basic, detail, thinking))
    if (len(set(packs)) != 3 or detail_requires not in (None, "basic")
            or thinking_requires not in (None, "basic", "detail") or type(enabled) is not bool
            or type(expected) is not int or expected < 0):
        raise ValueError("invalid narration rule")
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        _authorize(conn, cur, token, class_id)
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s),hashtext(%s))", (class_id, basic))
        cur.execute("SELECT * FROM class_narration_rules WHERE class_id=%s AND basic_pack_id=%s FOR UPDATE", (class_id, basic))
        old = cur.fetchone()
        if (old["revision"] if old else 0) != expected:
            raise TaskConflict()
        if old and not enabled:
            cur.execute("""UPDATE class_narration_rules SET enabled=false,revision=revision+1
                WHERE class_id=%s AND basic_pack_id=%s RETURNING *""", (class_id, basic))
            return _view(cur.fetchone())
        anchors, book, editions = None, None, set()
        for pack in packs:
            cur.execute("""SELECT sp.manifest_key,p.manifest_bytes,p.manifest_sha256 FROM story_packs sp
                JOIN story_pack_publications p ON p.pack_id=sp.id WHERE sp.id=%s AND p.visibility='public'
                AND p.published_at<=now() AND p.expires_at>now() FOR SHARE OF sp,p""", (pack,))
            row = cur.fetchone()
            if not row:
                raise TaskDenied()
            _verify_publication_manifest(row)
            manifest = json.loads(bytes(row["manifest_bytes"]))
            positions = [(s["segmentId"], s["page"]) for s in manifest["segments"]]
            if book is not None and (manifest["bookId"] != book or positions != anchors):
                raise ValueError("narration anchors differ")
            if manifest["editionId"] in editions:
                raise ValueError("narration editions must differ")
            book, anchors = manifest["bookId"], positions
            editions.add(manifest["editionId"])
        cur.execute("""INSERT INTO class_narration_rules VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(class_id,basic_pack_id) DO UPDATE SET detail_pack_id=EXCLUDED.detail_pack_id,
            thinking_pack_id=EXCLUDED.thinking_pack_id,detail_requires=EXCLUDED.detail_requires,
            thinking_requires=EXCLUDED.thinking_requires,enabled=EXCLUDED.enabled,revision=EXCLUDED.revision
            RETURNING *""", (class_id, basic, detail, thinking, detail_requires, thinking_requires, enabled, expected+1))
        return _view(cur.fetchone())


def allowed_modes(cur, class_id, child, basic):
    """Resolve only current authorized completed classroom assignments as prerequisites."""
    cur.execute("SELECT * FROM class_narration_rules WHERE class_id=%s AND basic_pack_id=%s AND enabled", (class_id, basic))
    row = cur.fetchone()
    if not row:
        return {}
    packs = dict(zip(MODES, (row["basic_pack_id"], row["detail_pack_id"], row["thinking_pack_id"])))
    cur.execute("""SELECT DISTINCT a.pack_id FROM assignments a JOIN enrollments e ON e.id=a.enrollment_id
        JOIN class_grants g ON g.id=a.feedback_grant_id WHERE a.class_id=%s AND a.child_id=%s
        AND a.status='completed' AND e.status='active' AND g.revoked_at IS NULL AND g.granted_at<=now()
        AND (g.expires_at IS NULL OR g.expires_at>now())""", (class_id, child))
    completed = {r["pack_id"] for r in cur.fetchall()}
    requirements = {"basic": None, "detail": row["detail_requires"], "thinking": row["thinking_requires"]}
    return {mode: pack for mode, pack in packs.items()
            if requirements[mode] is None or packs[requirements[mode]] in completed}
