"""Parent reading history with explicit UTC date and source filters."""
from datetime import date, datetime, time, timedelta, timezone
import re

from .service import authorize_parent_child


def _day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("invalid date")
    result = date.fromisoformat(value)
    if result.year < 1970 or result.year > 9998:
        raise ValueError("invalid date")
    return result


def reading_history(conn, token, child_id, first, last, source="all", before=None, limit=50):
    start, end = _day(first), _day(last)
    if start > end or source not in ("all", "free", "family", "class"):
        raise ValueError("invalid history filter")
    if before is not None and (not isinstance(before, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", before)):
        raise ValueError("invalid history cursor")
    lower = datetime.combine(start, time.min, timezone.utc)
    upper = datetime.combine(end + timedelta(days=1), time.min, timezone.utc)
    with conn.transaction(), conn.cursor() as cur:
        authorize_parent_child(conn, cur, token, child_id)
        # The cursor must belong to the same child and filter, including date boundaries.
        base = """FROM reading_sessions s JOIN story_packs p ON p.id=s.pack_id
            LEFT JOIN reading_session_summaries r ON r.session_id=s.id
            LEFT JOIN assignments a ON a.id=s.assignment_id
            WHERE s.child_id=%s AND s.started_at>=%s AND s.started_at<%s
            AND (%s='all' OR CASE WHEN s.assignment_id IS NOT NULL THEN 'class'
                WHEN s.family_plan_id IS NOT NULL THEN 'family' ELSE 'free' END=%s)"""
        args = (child_id, lower, upper, source, source)
        boundary = None
        if before is not None:
            cur.execute("SELECT s.started_at,s.id " + base + " AND s.id=%s", (*args, before))
            boundary = cur.fetchone()
            if not boundary:
                raise ValueError("invalid history cursor")
        cur.execute("""SELECT s.id,p.book_id,s.pack_id,s.started_at,COALESCE(r.ended,false),
            COALESCE(r.effective_ms,0), CASE WHEN s.assignment_id IS NOT NULL THEN 'class'
            WHEN s.family_plan_id IS NOT NULL THEN 'family' ELSE 'free' END,a.status """ + base + """
            AND (%s::timestamptz IS NULL OR (s.started_at,s.id)<(%s::timestamptz,%s::text))
            ORDER BY s.started_at DESC,s.id DESC LIMIT %s""",
            (*args, boundary[0] if boundary else None, boundary[0] if boundary else None,
             boundary[1] if boundary else None, limit + 1))
        rows = cur.fetchall()
        items = [{"id": i, "bookId": book, "packId": pack, "startedAt": started.isoformat(),
                  "finished": ended, "effectiveMs": int(ms), "source": origin, "taskResult": status}
                 for i, book, pack, started, ended, ms, origin, status in rows[:limit]]
        return {"items": items, "nextBefore": items[-1]["id"] if len(rows) > limit else None}
