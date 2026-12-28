"""Daily reading advisory settings and effective time from validated event deltas."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from ..ai.parent_assistant.sessions import _guardian
from ..family_interaction.encouragement import _profile
from ..questions.answers import _id

DEFAULT_ZONE = "Asia/Shanghai"


def _zone(cur, zone):
    if not isinstance(zone, str) or not 1 <= len(zone) <= 80:
        raise ValueError("invalid time zone")
    try:
        ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("invalid time zone") from exc
    return zone


def _policy(cur, child):
    cur.execute("SELECT limit_minutes,time_zone,revision FROM daily_reading_limits WHERE child_id=%s", (child,))
    row = cur.fetchone()
    return row if row else (None, DEFAULT_ZONE, 0)


def _view(cur, child, profile=None):
    limit, zone, revision = _policy(cur, child)
    cur.execute("SELECT now()")
    day = cur.fetchone()[0].astimezone(ZoneInfo(zone)).date()
    start = datetime.combine(day, time.min, tzinfo=ZoneInfo(zone))
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=ZoneInfo(zone))
    # Cumulative effective counters exclude pauses and non-reading audio at the device.
    # Attribute each validated increment to its event's local calendar day.
    counters = """WITH counters AS (
        SELECT e.session_id,s.profile_id,e.occurred_at,(e.payload->>'effective_ms')::bigint AS total,
          lag((e.payload->>'effective_ms')::bigint,1,0::bigint)
            OVER (PARTITION BY e.session_id ORDER BY e.seq) AS previous
        FROM reading_events e JOIN reading_sessions s ON s.id=e.session_id
        JOIN reading_session_summaries v ON v.session_id=s.id
        WHERE s.child_id=%s AND e.kind IN ('progress','ended') AND e.seq<=v.last_contiguous_seq
      ) """
    cur.execute(counters + """SELECT COALESCE(sum(GREATEST(total-previous,0)) FILTER
            (WHERE occurred_at >= %s AND occurred_at < %s),0)
        FROM counters""", (child, start, end))
    used = cur.fetchone()[0]
    result = {"limitMinutes": limit, "timeZone": zone, "revision": revision,
              "day": day.isoformat(), "effectiveMs": int(used)}
    if profile is not None:
        cur.execute(counters + """SELECT session_id,sum(GREATEST(total-previous,0)) FROM counters
            WHERE profile_id=%s AND occurred_at >= %s AND occurred_at < %s
            GROUP BY session_id ORDER BY session_id LIMIT 1001""", (child, profile, start, end))
        rows = cur.fetchall()
        if len(rows) > 1000:
            raise RuntimeError("revision conflict")
        result["sessionMs"] = {sid: int(ms) for sid, ms in rows}
        cur.execute("SELECT now() + interval '24 hours'")
        result["validUntil"] = cur.fetchone()[0].timestamp()
    return result


def parent_limit(conn, token, child):
    _id(child)
    with conn.transaction(), conn.cursor() as cur:
        _guardian(conn, cur, token, child)
        return _view(cur, child)


def save_limit(conn, token, child, minutes, zone, expected):
    _id(child)
    if (minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 1440)
            or type(expected) is not int or expected < 0):
        raise ValueError("invalid limit")
    with conn.transaction(), conn.cursor() as cur:
        _guardian(conn, cur, token, child)
        _zone(cur, zone)
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("daily-limit:"+child,))
        old, old_zone, rev = _policy(cur, child)
        if rev != expected:
            if (old, old_zone) == (minutes, zone):
                return _view(cur, child)
            raise RuntimeError("revision conflict")
        if (old, old_zone) == (minutes, zone):
            return _view(cur, child)
        cur.execute("""INSERT INTO daily_reading_limits(child_id,limit_minutes,time_zone,revision)
            VALUES (%s,%s,%s,%s) ON CONFLICT(child_id) DO UPDATE SET
            limit_minutes=EXCLUDED.limit_minutes,time_zone=EXCLUDED.time_zone,
            revision=EXCLUDED.revision,updated_at=now()""", (child, minutes, zone, rev+1))
        return _view(cur, child)


def device_limit(conn, token, profile):
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        return _view(cur, child, profile)
