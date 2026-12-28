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


def entitlements(conn, profile):
    """Live class-derived narration permissions for one active device profile.

    Call inside the resource or event transaction. Shared locks serialize rule,
    enrollment and consent revocation with the authorized operation.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""SELECT r.*,p.child_id,a.id AS assignment_id,a.status AS assignment_status,
            g.expires_at AS grant_expiry,pub.expires_at AS base_expiry,pub.manifest_bytes AS base_manifest
            FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id AND b.ended_at IS NULL
            JOIN devices d ON d.id=b.device_id AND d.state='ready'
            JOIN assignments a ON a.child_id=p.child_id AND a.status IN ('pending','reading','completed')
            JOIN tasks t ON t.id=a.task_id AND t.cancelled_at IS NULL
            JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
            JOIN class_grants g ON g.id=a.feedback_grant_id AND g.purpose='task_feedback'
              AND g.revoked_at IS NULL AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
            JOIN class_narration_rules r ON r.class_id=a.class_id AND r.basic_pack_id=a.pack_id AND r.enabled
            JOIN story_pack_publications pub ON pub.pack_id=r.basic_pack_id AND pub.visibility='public'
              AND pub.published_at<=now() AND pub.expires_at>now()
            WHERE p.id=%s AND p.ended_at IS NULL FOR SHARE OF p,b,d,a,t,e,g,r,pub""", (profile,))
        rules = cur.fetchall()
        result = []
        for row in rules:
            cur.execute("""SELECT a.pack_id,g.expires_at FROM assignments a
                JOIN tasks t ON t.id=a.task_id AND t.cancelled_at IS NULL
                JOIN enrollments e ON e.id=a.enrollment_id AND e.status='active'
                JOIN class_grants g ON g.id=a.feedback_grant_id AND g.purpose='task_feedback'
                  AND g.revoked_at IS NULL AND g.granted_at<=now() AND (g.expires_at IS NULL OR g.expires_at>now())
                WHERE a.class_id=%s AND a.child_id=%s AND a.status='completed' FOR SHARE OF a,t,e,g""",
                (row["class_id"], row["child_id"]))
            completed = {}
            for item in cur.fetchall():
                key, expiry = item["pack_id"], item["expires_at"]
                if key not in completed or expiry is None or (completed[key] is not None and expiry > completed[key]):
                    completed[key] = expiry
            packs = dict(zip(MODES, (row["basic_pack_id"], row["detail_pack_id"], row["thinking_pack_id"])))
            # A separately unlocked edition is read as a free source. It can satisfy
            # the next prerequisite after verified full coverage, without completing
            # or creating a classroom assignment.
            for mode in (row["detail_requires"], row["thinking_requires"]):
                if mode and packs[mode] not in completed and _completed_free_pack(conn, row["child_id"], packs[mode]):
                    completed[packs[mode]] = None
            for mode, requirement in (("basic", None), ("detail", row["detail_requires"]),
                                      ("thinking", row["thinking_requires"])):
                if mode == "basic" and row["assignment_status"] != "completed":
                    continue
                prerequisite = packs.get(requirement)
                if prerequisite and prerequisite not in completed:
                    continue
                expiries = [x for x in (row["grant_expiry"], row["base_expiry"], completed.get(prerequisite)) if x is not None]
                result.append({"class": row["class_id"], "basic": packs["basic"], "mode": mode,
                               "pack": packs[mode], "base_edition": json.loads(bytes(row["base_manifest"]))["editionId"],
                               "expiry": min(expiries) if expiries else None})
        return result


def _completed_free_pack(conn, child, pack):
    from ..reading.events import _selected_coverage_complete
    with conn.cursor() as cur:
        cur.execute("""SELECT s.id,s.started_at FROM reading_sessions s
            JOIN reading_session_summaries r ON r.session_id=s.id AND r.ended
            WHERE s.child_id=%s AND s.pack_id=%s AND s.assignment_id IS NULL
              AND s.family_plan_id IS NULL ORDER BY s.started_at,s.id""", (child, pack))
        sessions = cur.fetchall()
        if not sessions:
            return False
        cur.execute("SELECT manifest_bytes,manifest_sha256 FROM story_pack_publications WHERE pack_id=%s", (pack,))
        publication = cur.fetchone()
        if not publication:
            return False
        try:
            from ..reading.events import _manifest_segment_durations, _parse_published_manifest, _EventOutcome
            import hashlib
            import hmac
            raw, manifest = _parse_published_manifest(publication[0])
            if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), publication[1]):
                return False
            segments = list(_manifest_segment_durations(manifest))
        except (_EventOutcome, TypeError, ValueError):
            return False
        return _selected_coverage_complete(cur, pack, segments, sessions)


def permits_pack(conn, profile, pack):
    with conn.transaction(), conn.cursor() as cur:
        choices = [item for item in entitlements(conn, profile) if item["pack"] == pack]
        cur.execute("""SELECT expires_at FROM story_pack_publications WHERE pack_id=%s
            AND visibility='public' AND published_at<=clock_timestamp() AND expires_at>clock_timestamp()
            FOR SHARE""", (pack,))
        publication = cur.fetchone()
        if not publication:
            return False
        cur.execute("SELECT clock_timestamp()")
        now = cur.fetchone()[0]
        return publication[0] > now and any(item["expiry"] is None or item["expiry"] > now for item in choices)
