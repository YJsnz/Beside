"""Weekly metrics from the accepted contiguous reading-event prefix."""
from datetime import datetime, timedelta, timezone

from .categories import authorize_child, week_bounds
from ..questions.answers import _id
from ..family_interaction.reports import family_reading_week


def _micros(delta):
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def _allocate(ms, previous, occurred, start, end):
    """Split a cumulative delta across UTC days, conserving integer milliseconds.

    Events do not record pauses inside an interval. Proportional allocation
    is an estimate when the interval crosses a day boundary.
    """
    if ms <= 0:
        return []
    if previous is None or occurred <= previous:
        return [(occurred.date(), ms)] if start <= occurred < end else []
    left, right = max(previous, start), min(occurred, end)
    if left >= right:
        return []
    span = _micros(occurred - previous)
    result = []
    while left < right:
        boundary = min(right, (left + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0))
        amount = ms * _micros(boundary - previous) // span - ms * _micros(left - previous) // span
        if amount:
            result.append((left.date(), amount))
        left = boundary
    return result


def weekly_report(conn, token, child_id, week, now=None, before=None):
    if before is not None:
        _id(before)
    observed = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    monday, start, end = week_bounds(week, observed)
    days = [{"date": (monday + timedelta(days=i)).isoformat(), "effectiveMs": 0, "questions": 0}
            for i in range(7)]
    categories = {}
    records = {}
    updated = None
    with conn.transaction(), conn.cursor() as cur:
        authorize_child(conn, cur, token, child_id)
        # Window functions must see earlier events before the week is filtered.
        cur.execute("""WITH progress AS (
            SELECT e.occurred_at,e.received_at,COALESCE(c.category,'unclassified') AS category,
              s.id AS session_id,s.pack_id,p.book_id,s.started_at,
              CASE WHEN s.assignment_id IS NOT NULL THEN 'class'
                   WHEN s.family_plan_id IS NOT NULL THEN 'family' ELSE 'free' END AS source,
              CASE WHEN e.kind='started' THEN 0 ELSE (e.payload->>'effective_ms')::bigint END AS total,
              lag(e.occurred_at) OVER (PARTITION BY e.session_id ORDER BY e.seq) AS previous,
              lag(CASE WHEN e.kind='started' THEN 0 ELSE (e.payload->>'effective_ms')::bigint END)
                OVER (PARTITION BY e.session_id ORDER BY e.seq) AS previous_total,
              e.kind
            FROM reading_events e JOIN reading_sessions s ON s.id=e.session_id
            JOIN story_packs p ON p.id=s.pack_id
            JOIN reading_session_summaries r ON r.session_id=s.id AND e.seq<=r.last_contiguous_seq
            LEFT JOIN story_pack_categories c ON c.pack_id=s.pack_id
            WHERE s.child_id=%s AND e.kind IN ('started','progress','ended')
        )
        SELECT previous,occurred_at,total-COALESCE(previous_total,0),category,received_at,
               session_id,pack_id,book_id,started_at,source
        FROM progress WHERE kind<>'started' AND occurred_at<=%s
          AND ((occurred_at>=%s AND occurred_at<%s) OR (previous<%s AND occurred_at>=%s))
        ORDER BY occurred_at""", (child_id, observed, start, end, end, start))
        progress = cur.fetchall()
        cur.execute("""SELECT e.occurred_at,e.received_at,s.id,s.pack_id,p.book_id,s.started_at,
            COALESCE(c.category,'unclassified'),
            CASE WHEN s.assignment_id IS NOT NULL THEN 'class'
                 WHEN s.family_plan_id IS NOT NULL THEN 'family' ELSE 'free' END
            FROM reading_events e
            JOIN reading_sessions s ON s.id=e.session_id
            JOIN story_packs p ON p.id=s.pack_id
            LEFT JOIN story_pack_categories c ON c.pack_id=s.pack_id
            JOIN reading_session_summaries r ON r.session_id=s.id AND e.seq<=r.last_contiguous_seq
            WHERE s.child_id=%s AND e.kind='question' AND e.occurred_at>=%s AND e.occurred_at<%s""",
            (child_id, start, end))
        questions = cur.fetchall()
        family_reading = family_reading_week(conn, cur, token, child_id, start, end)
    def record(sid, pack, book, started, source, category):
        if sid not in records:
            records[sid] = {"sessionId": sid, "packId": pack, "bookId": book,
                            "startedAt": started.astimezone(timezone.utc).isoformat(), "source": source,
                            "category": category, "effectiveMs": 0, "questions": 0}
        return records[sid]
    for previous, occurred, ms, category, received, sid, pack, book, started, source in progress:
        previous = previous.astimezone(timezone.utc) if previous else None
        occurred = occurred.astimezone(timezone.utc)
        portions = _allocate(int(ms), previous, occurred, start, end)
        for day, amount in portions:
            days[(day - monday).days]["effectiveMs"] += amount
            categories[category] = categories.get(category, 0) + amount
            record(sid, pack, book, started, source, category)["effectiveMs"] += amount
        if portions and (updated is None or received > updated):
            updated = received
    for occurred, received, sid, pack, book, started, category, source in questions:
        day = occurred.astimezone(timezone.utc).date()
        days[(day - monday).days]["questions"] += 1
        record(sid, pack, book, started, source, category)["questions"] += 1
        if updated is None or received > updated:
            updated = received
    if family_reading and family_reading["updatedAt"]:
        family_updated = datetime.fromisoformat(family_reading["updatedAt"])
        if updated is None or family_updated > updated:
            updated = family_updated
    ordered = sorted(records.values(), key=lambda r: (r["startedAt"], r["sessionId"]), reverse=True)
    if before is not None:
        index = next((i for i, r in enumerate(ordered) if r["sessionId"] == before), None)
        if index is None:
            raise ValueError("invalid report cursor")
        ordered = ordered[index + 1:]
    page = ordered[:30]
    return {"weekStart": monday.isoformat(), "asOf": end.isoformat(),
            "updatedAt": updated.astimezone(timezone.utc).isoformat() if updated else None,
            "recordCount": len(records),
            "effectiveMs": sum(d["effectiveMs"] for d in days),
            "questions": sum(d["questions"] for d in days), "days": days,
            "familyReading": family_reading,
            "categories": [{"category": k, "effectiveMs": v} for k, v in sorted(categories.items())],
            "records": page, "nextBefore": page[-1]["sessionId"] if len(ordered) > 30 else None}
