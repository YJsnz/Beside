import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from device.reader.sync.daily_limits import DailyLimitCache
from device.reader.session.rest_advisory import RestAdvisory


class DeviceDailyLimitsTests(unittest.TestCase):
    def test_cached_policy_merges_local_and_server_without_counting_other_events(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = datetime(2026, 12, 29, 12, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
            journal = root / "journal.db"
            with closing(sqlite3.connect(journal)) as db, db:
                db.execute("CREATE TABLE reading_event_journal (session_id,profile_id,seq,kind,occurred_at,payload_json)")
                for seq, kind, when, total in [
                    (1, "progress", "2026-12-28T15:59:00+00:00", 30000),
                    (2, "progress", "2026-12-28T16:01:00+00:00", 90000),
                    (3, "question", "2026-12-29T01:00:00+00:00", 0),
                    (4, "coverage", "2026-12-29T01:00:00+00:00", 0),
                ]:
                    db.execute("INSERT INTO reading_event_journal VALUES ('session','profile',?,?,?,?)",
                               (seq, kind, when, json.dumps({"effective_ms": total})))
            cache = DailyLimitCache(root / "cache.db", "scope", journal, now=lambda: now)
            try:
                policy = dict(limitMinutes=2, timeZone="Asia/Shanghai", revision=1, day="2026-12-29",
                              effectiveMs=60000, sessionMs={"session": 60000}, validUntil=now+3600)
                cache.save("profile", policy)
                self.assertEqual(cache.estimate("profile", "session", 100000)[1:], (70000, 120000))
                self.assertIsNone(cache.estimate("other"))
                cache.now = lambda: now+3600
                self.assertIsNone(cache.estimate("profile"))
                with self.assertRaises(ValueError):
                    cache.save("profile", dict(policy, limitMinutes=-1))
            finally:
                cache.close()

    def test_advisory_once_and_does_not_play_below_limit(self):
        from datetime import date
        with tempfile.TemporaryDirectory() as directory:
            advisory = RestAdvisory(Path(directory) / "rest.db")
            played = []
            def check(ms):
                return advisory.check("child", date(2026, 12, 29), ms, 60000,
                    resolve_authorized_audio=lambda _: "local", play=lambda audio: played.append(audio) or True)
            try:
                self.assertEqual(check(59999), "below_limit")
                self.assertEqual(check(60000), "played")
                self.assertEqual(check(90000), "already_offered")
                self.assertEqual(played, ["local"])
            finally:
                advisory.close()
