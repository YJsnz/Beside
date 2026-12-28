"""Comparable reading-time shares by explicitly reviewed book category."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from ..questions.answers import _id, _principal


def _percent(value, total):
    if not total:
        return None
    return Decimal(value) * 100 / Decimal(total)


def _round(value):
    return float(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)) if value is not None else None


def week_bounds(week, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    current = now.date() - timedelta(days=now.weekday())
    try:
        monday = date.fromisoformat(week)
    except (TypeError, ValueError):
        raise ValueError("invalid week") from None
    if monday.isoformat() != week or monday.weekday() or not current - timedelta(weeks=104) <= monday <= current:
        raise ValueError("invalid week")
    start = datetime.combine(monday, time.min, timezone.utc)
    end = min(start + timedelta(days=7), now)
    return monday, start, end


def authorize_child(conn, cur, token, child_id):
    _id(child_id)
    account = _principal(conn, cur, "parent", token)
    cur.execute("""SELECT 1 FROM child_access a JOIN family_members m ON m.id=a.member_id
        AND m.family_id=a.family_id WHERE a.child_id=%s AND m.account_id=%s
        AND m.ended_at IS NULL FOR SHARE OF a,m""", (child_id, account))
    if not cur.fetchone():
        raise PermissionError()


def category_comparison(conn, token, child_id, week, now=None):
    monday, start, end = week_bounds(week, now)
    _id(child_id)
    previous = start - timedelta(days=7)
    previous_end = previous + (end - start)
    with conn.transaction(), conn.cursor() as cur:
        authorize_child(conn, cur, token, child_id)
        # Attribute each session's summary to its UTC start time for both periods.
        cur.execute("""SELECT COALESCE(c.category,'unclassified'),
            COALESCE(sum(r.effective_ms) FILTER (WHERE s.started_at >= %s AND s.started_at < %s),0),
            COALESCE(sum(r.effective_ms) FILTER (WHERE s.started_at >= %s AND s.started_at < %s),0)
            FROM reading_sessions s JOIN reading_session_summaries r ON r.session_id=s.id
            LEFT JOIN story_pack_categories c ON c.pack_id=s.pack_id
            WHERE s.child_id=%s AND s.started_at >= %s AND s.started_at < %s
            GROUP BY 1 ORDER BY 1""", (start, end, previous, previous_end, child_id, previous, end))
        rows = [(category, int(a), int(b)) for category, a, b in cur.fetchall() if a or b]
    total = sum(a for _, a, _ in rows)
    baseline = sum(b for _, _, b in rows)
    items = []
    for category, a, b in rows:
        share, old = _percent(a, total), _percent(b, baseline)
        delta = _round(share - old) if share is not None and old is not None else None
        items.append({"category": category, "currentMs": a, "previousMs": b,
                      "currentPercent": _round(share), "previousPercent": _round(old),
                      "deltaPoints": delta, "trend": "unknown" if delta is None else
                      "up" if delta > 0 else "down" if delta < 0 else "flat"})
    return {"weekStart": monday.isoformat(), "previousWeekStart": previous.date().isoformat(),
            "asOf": end.isoformat(), "currentMs": total, "previousMs": baseline, "items": items}
