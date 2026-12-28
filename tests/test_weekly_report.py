"""R10-01：跨周、缺序和重复上传的周报统计。"""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import sys
import unittest
import uuid

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

sys.path.insert(0, str(Path("software/server").resolve()))
from app.dashboard.weekly import weekly_report
from app.reading.events import _recompute_summary


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class WeeklyReportTests(unittest.TestCase):
    def test_cross_week_valid_prefix_and_duplicate(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as c:
            schema = "test_weekly_" + uuid.uuid4().hex
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('x','x')")
                for account, token in [("p", "A" * 43), ("x", "B" * 43)]:
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (account, account, bytes(16), bytes(32)))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子')")
                c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian')")
                c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('d','boot')")
                c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('b','d','f')")
                c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','b','child','f')")
                c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,'key')")
                c.execute("INSERT INTO story_pack_categories VALUES ('pack','science','review',now())")
                c.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at)
                    VALUES ('session','profile','child','pack','2026-12-27 23:59:00Z')""")
                events = [
                    (1, "started", "2026-12-27 23:59:00Z", {"pack_id": "pack"}),
                    (2, "progress", "2026-12-27 23:59:30Z", {"segment_id": "s", "offset_ms": 0, "effective_ms": 30000}),
                    (3, "progress", "2026-12-28 00:00:30Z", {"segment_id": "s", "offset_ms": 0, "effective_ms": 90000}),
                    (4, "question", "2026-12-28 00:01:00Z", {}),
                    (5, "ended", "2026-12-28 00:01:30Z", {"segment_id": "s", "offset_ms": 0, "effective_ms": 120000}),
                    (6, "question", "2026-12-28 00:02:00Z", {})]
                def insert(event):
                    seq, kind, stamp, payload = event
                    c.execute("""INSERT INTO reading_events
                        (device_id,event_id,session_id,profile_id,seq,kind,occurred_at,payload)
                        VALUES ('d',%s,'session','profile',%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                        ("e" + str(seq), seq, kind, stamp, Jsonb(payload)))
                for index in [0, 1, 3, 4, 5]:
                    insert(events[index])
                with c.cursor() as cur:
                    _recompute_summary(cur, "session")
                now = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
                self.assertEqual(weekly_report(c, "A" * 43, "child", "2026-12-28", now)["effectiveMs"], 0)
                insert(events[2])
                insert(events[2])
                with c.cursor() as cur:
                    _recompute_summary(cur, "session")
                old = weekly_report(c, "A" * 43, "child", "2026-12-21", now)
                new = weekly_report(c, "A" * 43, "child", "2026-12-28", now)
                self.assertEqual(old["effectiveMs"], 60000)
                self.assertEqual((new["effectiveMs"], new["questions"]), (60000, 1))
                self.assertEqual(new["days"][0]["effectiveMs"], 60000)
                self.assertEqual(new["categories"], [{"category": "science", "effectiveMs": 60000}])
                self.assertIsNotNone(new["updatedAt"])
                self.assertEqual(new["records"][0]["sessionId"], "session")
                self.assertEqual(new["records"][0]["effectiveMs"], 60000)
                with self.assertRaises(PermissionError):
                    weekly_report(c, "B" * 43, "child", "2026-12-28", now)
                for i in range(31):
                    sid = "extra-" + str(i)
                    c.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at)
                        VALUES (%s,'profile','child','pack','2026-12-28 01:00Z')""", (sid,))
                    for seq, kind, payload in [(1, "started", {"pack_id": "pack"}), (2, "question", {})]:
                        c.execute("""INSERT INTO reading_events
                            (device_id,event_id,session_id,profile_id,seq,kind,occurred_at,payload)
                            VALUES ('d',%s,%s,'profile',%s,%s,'2026-12-28 01:00Z',%s)""",
                            (sid + "-" + str(seq), sid, seq, kind, Jsonb(payload)))
                    with c.cursor() as cur:
                        _recompute_summary(cur, sid)
                first = weekly_report(c, "A" * 43, "child", "2026-12-28", now)
                second = weekly_report(c, "A" * 43, "child", "2026-12-28", now, first["nextBefore"])
                self.assertEqual((len(first["records"]), len(second["records"])), (30, 2))
                self.assertEqual(first["questions"], 32)
                self.assertFalse({r["sessionId"] for r in first["records"]} &
                                 {r["sessionId"] for r in second["records"]})
                with self.assertRaises(ValueError):
                    weekly_report(c, "A" * 43, "child", "2026-12-28", now, "missing")
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
