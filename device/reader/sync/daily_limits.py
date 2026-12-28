"""Cached daily policy and deduplicated local effective reading time."""
from datetime import datetime, time, timedelta
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time as clock
from zoneinfo import ZoneInfo

from .history_encouragement import EncouragementClient, _id


class DailyLimitClient(EncouragementClient):
    def fetch(self, profile):
        if not _id(profile):
            raise ValueError("invalid profile")
        return self._request("/v1/device/profiles/" + profile + "/daily-reading-limit")


class DailyLimitCache:
    def __init__(self, path, scope, journal_path, *, now=clock.time):
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS daily_limits (
            scope TEXT, profile TEXT, payload TEXT NOT NULL, PRIMARY KEY(scope,profile))""")
        self.db.commit()
        self.scope, self.journal_path, self.now = scope, Path(journal_path), now

    def save(self, profile, value):
        if (not _id(profile) or type(value) is not dict or set(value) !=
            {"limitMinutes","timeZone","revision","day","effectiveMs","sessionMs","validUntil"}):
            raise ValueError("invalid policy")
        limit = value["limitMinutes"]
        if (limit is not None and (type(limit) is not int or not 1 <= limit <= 1440)
            or type(value["revision"]) is not int or value["revision"] < 0
            or type(value["effectiveMs"]) is not int or value["effectiveMs"] < 0
            or type(value["validUntil"]) not in (int,float) or not self.now() < value["validUntil"] <= self.now()+86460
            or type(value["sessionMs"]) is not dict or len(value["sessionMs"]) > 1000
            or any(not _id(k) or type(v) is not int or v < 0 for k,v in value["sessionMs"].items())):
            raise ValueError("invalid policy values")
        ZoneInfo(value["timeZone"])
        datetime.fromisoformat(value["day"])
        self.db.execute("INSERT OR REPLACE INTO daily_limits VALUES (?,?,?)",
                        (self.scope, profile, json.dumps(value)))
        self.db.commit()

    def estimate(self, profile, active_session=None, active_ms=0):
        row = self.db.execute("SELECT payload FROM daily_limits WHERE scope=? AND profile=?",
                              (self.scope, profile)).fetchone()
        if not row:
            return None
        policy = json.loads(row[0])
        now = self.now()
        if now >= policy["validUntil"] or policy["limitMinutes"] is None:
            return None
        zone = ZoneInfo(policy["timeZone"])
        day = datetime.fromtimestamp(now, zone).date()
        start = datetime.combine(day, time.min, tzinfo=zone).timestamp()
        end = datetime.combine(day+timedelta(days=1), time.min, tzinfo=zone).timestamp()
        server = policy["sessionMs"] if policy["day"] == day.isoformat() else {}
        total = policy["effectiveMs"] if policy["day"] == day.isoformat() else 0
        local = {}
        last_active = 0
        if self.journal_path.is_file():
            with closing(sqlite3.connect(self.journal_path.resolve().as_uri()+"?mode=ro", uri=True)) as j:
                rows = j.execute("""SELECT e.session_id, json_extract(e.payload_json,'$.effective_ms'),
                    COALESCE((SELECT json_extract(p.payload_json,'$.effective_ms') FROM reading_event_journal p
                     WHERE p.session_id=e.session_id AND p.seq<e.seq AND p.kind IN ('progress','ended')
                     ORDER BY p.seq DESC LIMIT 1),0)
                    FROM reading_event_journal e WHERE e.profile_id=? AND e.kind IN ('progress','ended')
                    AND julianday(e.occurred_at)>=julianday(?, 'unixepoch')
                    AND julianday(e.occurred_at)<julianday(?, 'unixepoch')""", (profile,start,end)).fetchall()
                for sid, value, previous in rows:
                    local[sid] = local.get(sid,0) + max(0,int(value)-int(previous))
                if active_session:
                    r = j.execute("""SELECT json_extract(payload_json,'$.effective_ms') FROM reading_event_journal
                        WHERE profile_id=? AND session_id=? AND kind IN ('progress','ended')
                        ORDER BY seq DESC LIMIT 1""", (profile,active_session)).fetchone()
                    last_active = int(r[0]) if r else 0
        if active_session and type(active_ms) is int and active_ms > last_active:
            local[active_session] = local.get(active_session,0) + active_ms-last_active
        total += sum(max(0, ms-server.get(sid,0)) for sid,ms in local.items())
        return day, total, policy["limitMinutes"]*60000

    def close(self):
        self.db.close()


def refresh_daily_limits(path, scope, journal_path, access, base_url, token_provider):
    cache = DailyLimitCache(path, scope, journal_path)
    try:
        client = DailyLimitClient(base_url, token_provider)
        for profile in {g.binding.profile_id for g in access.grants()}:
            cache.save(profile, client.fetch(profile))
    finally:
        cache.close()
