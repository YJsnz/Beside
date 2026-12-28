"""Conservative consecutive unread counts from reconciled device observations."""
from datetime import timedelta
from zoneinfo import ZoneInfo
import uuid

from .daily_limits import _policy
from .encouragement import _guardian, _profile, _id
from ..questions.answers import _principal
from ..sync.outbox import queue_change


def observe(conn, token, profile, journal_complete):
    if type(journal_complete) is not bool:
        raise ValueError("invalid journal state")
    with conn.transaction(), conn.cursor() as cur:
        child = _profile(conn, cur, token, profile)
        _, zone, _ = _policy(cur, child)
        cur.execute("SELECT now()")
        today = cur.fetchone()[0].astimezone(ZoneInfo(zone)).date()
        cur.execute("""INSERT INTO unread_day_observations(profile_id,time_zone,local_day)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""", (profile, zone, today))
        if journal_complete:
            # A gap in received events prevents a day being certified even if the device claims completion.
            cur.execute("""SELECT 1 FROM reading_events e JOIN reading_sessions s ON s.id=e.session_id
                LEFT JOIN reading_session_summaries v ON v.session_id=s.id
                WHERE s.profile_id=%s AND e.seq>COALESCE(v.last_contiguous_seq,0) LIMIT 1""", (profile,))
            if not cur.fetchone():
                cur.execute("""UPDATE unread_day_observations SET settled_at=now()
                    WHERE profile_id=%s AND time_zone=%s AND local_day<%s AND settled_at IS NULL""",
                    (profile, zone, today))
        return {"day": today.isoformat()}


def _status(cur, child):
    _, zone, _ = _policy(cur, child)
    cur.execute("SELECT now()")
    today = cur.fetchone()[0].astimezone(ZoneInfo(zone)).date()
    cur.execute("SELECT threshold_days,revision FROM unread_reminder_settings WHERE child_id=%s", (child,))
    threshold, revision = cur.fetchone() or (3, 0)
    cur.execute("""SELECT p.id FROM device_profiles p JOIN device_bindings b ON b.id=p.binding_id
        JOIN devices d ON d.id=b.device_id WHERE p.child_id=%s AND p.ended_at IS NULL
        AND b.ended_at IS NULL AND d.state='ready'""", (child,))
    profiles = [r[0] for r in cur.fetchall()]
    cur.execute("""WITH counters AS (
        SELECT e.occurred_at,(e.payload->>'effective_ms')::bigint AS total,
          lag((e.payload->>'effective_ms')::bigint,1,0::bigint)
            OVER (PARTITION BY e.session_id ORDER BY e.seq) AS previous
        FROM reading_events e JOIN reading_sessions s ON s.id=e.session_id
        JOIN reading_session_summaries v ON v.session_id=s.id
        WHERE s.child_id=%s AND e.kind IN ('progress','ended') AND e.seq<=v.last_contiguous_seq
      ) SELECT DISTINCT occurred_at FROM counters WHERE total>previous
        AND occurred_at >= now()-interval '367 days'
      UNION ALL SELECT max(occurred_at) FROM counters WHERE total>previous
        AND occurred_at < now()-interval '367 days' HAVING count(*)>0""", (child,))
    read_days = {r[0].astimezone(ZoneInfo(zone)).date() for r in cur.fetchall()}
    cur.execute("""SELECT profile_id,local_day FROM unread_day_observations
        WHERE profile_id=ANY(%s) AND time_zone=%s AND settled_at IS NOT NULL
          AND local_day >= %s AND local_day < %s""", (profiles, zone, today-timedelta(days=366), today))
    observed = {}
    for profile, day in cur.fetchall():
        observed.setdefault(day, set()).add(profile)
    streak = 0
    if today not in read_days and profiles:
        day = today-timedelta(days=1)
        while day not in read_days and observed.get(day, set()) == set(profiles) and streak < 366:
            streak += 1
            day -= timedelta(days=1)
    return {"day": today.isoformat(), "timeZone": zone, "thresholdDays": threshold,
            "revision": revision, "consecutiveDays": streak,
            "lastReadDay": max(read_days).isoformat() if read_days else None,
            "reached": streak >= threshold}


def parent_status(conn, token, child):
    _id(child)
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        _guardian(cur, account, child)
        return _status(cur, child)


def save_threshold(conn, token, child, days, expected):
    _id(child)
    if type(days) is not int or not 1 <= days <= 30 or type(expected) is not int or expected < 0:
        raise ValueError("invalid threshold")
    with conn.transaction(), conn.cursor() as cur:
        account = _principal(conn, cur, "parent", token)
        _guardian(cur, account, child)
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("unread:"+child,))
        cur.execute("SELECT threshold_days,revision FROM unread_reminder_settings WHERE child_id=%s", (child,))
        old, rev = cur.fetchone() or (3, 0)
        if expected != rev and old != days:
            raise RuntimeError("revision conflict")
        if old != days:
            cur.execute("""INSERT INTO unread_reminder_settings VALUES (%s,%s,%s)
                ON CONFLICT(child_id) DO UPDATE SET threshold_days=EXCLUDED.threshold_days,
                revision=EXCLUDED.revision""", (child, days, rev+1))
        return _status(cur, child)


def queue_due(conn):
    """Materialize one notification per child cycle and current guardian."""
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT p.child_id FROM unread_day_observations o
            JOIN device_profiles p ON p.id=o.profile_id WHERE p.ended_at IS NULL ORDER BY p.child_id""")
        children = [r[0] for r in cur.fetchall()]
    count = 0
    for child in children:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("unread:"+child,))
            status = _status(cur, child)
            if not status["reached"]:
                continue
            cycle = status["lastReadDay"] or "initial"
            rid = uuid.uuid4().hex
            cur.execute("""INSERT INTO unread_reminders(id,child_id,cycle_key,consecutive_days)
                VALUES (%s,%s,%s,%s) ON CONFLICT(child_id,cycle_key) DO NOTHING RETURNING id""",
                (rid, child, cycle, status["consecutiveDays"]))
            row = cur.fetchone()
            if not row:
                cur.execute("SELECT id FROM unread_reminders WHERE child_id=%s AND cycle_key=%s", (child, cycle))
                rid = cur.fetchone()[0]
            cur.execute("""SELECT DISTINCT m.account_id FROM child_access a JOIN children c ON c.id=a.child_id
                JOIN family_members m ON m.id=a.member_id AND m.family_id=c.family_id AND m.ended_at IS NULL
                JOIN accounts u ON u.id=m.account_id AND u.disabled_at IS NULL
                WHERE a.child_id=%s AND a.role='guardian' ORDER BY m.account_id""", (child,))
            accounts = [r[0] for r in cur.fetchall()]
            for account in accounts:
                cur.execute("""INSERT INTO unread_reminder_recipients VALUES (%s,%s)
                    ON CONFLICT DO NOTHING RETURNING account_id""", (rid, account))
                if cur.fetchone():
                    queue_change(cur, account, "unread_reading", rid)
                    count += 1
    return count
