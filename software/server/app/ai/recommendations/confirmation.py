"""Explicit confirmation or disposal of a parent-owned recommendation."""
import hashlib
import json

from ..parent_assistant.sessions import _guardian
from ...questions.answers import _id, _principal
from ...plans.service import create_family_plan, FamilyPlanAccessDenied
from .catalog import recommendation_catalog
from .suggestions import _batch, _dates, eligible


def latest_batch(conn, token, child):
    with conn.transaction(), conn.cursor() as cur:
        member, _ = _guardian(conn, cur, token, child)
        cur.execute("""SELECT id FROM plan_suggestion_batches WHERE member_id=%s AND child_id=%s
            ORDER BY created_at DESC,id DESC LIMIT 1""", (member, child))
        row = cur.fetchone()
        if not row:
            return {"batchId": None, "items": []}
        # Reuse the catalog's live publication checks before exposing drafts.
        allowed = {p["packId"] for p in recommendation_catalog(conn, token, child)["items"]}
        batch = _batch(cur, row[0])
        batch["items"] = [i for i in batch["items"] if i["packId"] in allowed]
        return batch


def _locked(conn, cur, token, child, suggestion):
    _id(suggestion)
    member, _ = _guardian(conn, cur, token, child)
    cur.execute("""SELECT s.pack_id,s.segment_ids,s.status,s.plan_id,s.confirmation_fingerprint
        FROM plan_suggestions s JOIN plan_suggestion_batches b ON b.id=s.batch_id
        WHERE s.id=%s AND b.member_id=%s AND b.child_id=%s FOR UPDATE OF s""", (suggestion, member, child))
    row = cur.fetchone()
    if not row:
        raise PermissionError()
    return row


def confirm(conn, token, child, suggestion, segments, start, end, daily):
    if (not isinstance(segments, list) or not segments or len(segments) > 1000
            or any(not isinstance(s, str) for s in segments) or len(set(segments)) != len(segments)):
        raise ValueError("invalid segments")
    fingerprint = hashlib.sha256(json.dumps([segments, start, end, daily], ensure_ascii=False,
                                           separators=(",", ":")).encode()).hexdigest()
    with conn.transaction(), conn.cursor() as cur:
        pack, original, status, plan, previous = _locked(conn, cur, token, child, suggestion)
        if status == "confirmed":
            if previous != fingerprint:
                raise RuntimeError("revision conflict")
            return {"planId": plan}
        if status != "draft":
            raise RuntimeError("revision conflict")
        a, b, capacity = _dates(start, end, daily)
        selected = set(segments)
        if [s for s in original if s in selected] != segments:
            raise ValueError("invalid segments")
        book = next((p for p in recommendation_catalog(conn, token, child)["items"] if p["packId"] == pack), None)
        if not book or not book["segmentDurations"]:
            raise PermissionError()
        durations = dict(zip(book["segmentIds"], book["segmentDurations"]))
        if not all(s in durations for s in segments):
            raise ValueError("invalid segments")
        edited = dict(book, segmentIds=segments, segmentDurations=[durations[s] for s in segments],
                      durationMs=sum(durations[s] for s in segments))
        if not eligible([edited], capacity, daily * 60000):
            raise ValueError("daily capacity exceeded")
        account = _principal(conn, cur, "parent", token)
        try:
            result = create_family_plan(conn, account, "suggestion-" + suggestion, child, pack, segments, a, b)
        except FamilyPlanAccessDenied:
            raise PermissionError() from None
        cur.execute("""UPDATE plan_suggestions SET status='confirmed',plan_id=%s,confirmation_fingerprint=%s
            WHERE id=%s""", (result.family_plan_id, fingerprint, suggestion))
        return {"planId": result.family_plan_id}


def discard(conn, token, child, suggestion):
    with conn.transaction(), conn.cursor() as cur:
        _, _, status, _, _ = _locked(conn, cur, token, child, suggestion)
        if status == "confirmed":
            raise RuntimeError("revision conflict")
        cur.execute("UPDATE plan_suggestions SET status='discarded' WHERE id=%s", (suggestion,))
        return {"discarded": True}
