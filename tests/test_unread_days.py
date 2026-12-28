import hashlib
import os
import uuid
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from software.server.app.auth.passwords import hash_password
from software.server.app.devices.credentials import issue_device_credential


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class UnreadDaysTests(unittest.TestCase):
    def test_observed_days_permissions_reset_and_gaps(self):
        base = os.environ["BESIDE_TEST_DATABASE_URL"]
        schema = "unread_test_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for p in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(p.read_text(encoding="utf8"), prepare=False)
                pw = hash_password("test-password")
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('q','q')")
                for account, token in (("p", "A"), ("q", "B")):
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                        ("cred"+account, account, pw.salt, pw.password_digest))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                        ("app"+account, account, "cred"+account, hashlib.sha256((token*43).encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭'),('other','其他')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p'),('n','other','q')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子')")
                c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian')")
                c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('dev','boot'),('dev2','boot2')")
                c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('bind','dev','f'),('bind2','dev2','f')")
                c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','bind','child','f'),('profile2','bind2','child','f')")
                token = issue_device_credential(c, "dev", "bind", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
                token2 = issue_device_credential(c, "dev2", "bind2", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
                import sys
                sys.path.insert(0, str(Path("software/server").resolve()))
                from app.main import app
                from fastapi.testclient import TestClient
                with patch.dict(os.environ, {"DATABASE_URL": make_conninfo(base, options="-c search_path="+schema)}), TestClient(app) as client:
                    path = "/v1/children/child/unread-reading"
                    parent = {"Authorization": "Bearer "+"A"*43}
                    dev = {"Authorization": "Bearer "+token}
                    dev2 = {"Authorization": "Bearer "+token2}
                    self.assertEqual(client.get(path, headers={"Authorization": "Bearer "+"B"*43}).status_code, 403)
                    self.assertEqual(client.post("/v1/device/profiles/profile2/unread-observation", headers=dev,
                                                 json={"journalComplete": True}).status_code, 403)
                    for profile, auth in (("profile", dev), ("profile2", dev2)):
                        url = "/v1/device/profiles/"+profile+"/unread-observation"
                        self.assertEqual(client.post(url, headers=auth, json={"journalComplete": True}).status_code, 200)
                    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
                    c.execute("""INSERT INTO unread_day_observations(profile_id,time_zone,local_day,settled_at)
                        SELECT p,'Asia/Shanghai',%s::date-n,now()
                        FROM unnest(ARRAY['profile','profile2']) p CROSS JOIN generate_series(1,3) n""", (today,))
                    self.assertEqual(client.get(path, headers=parent).json()["consecutiveDays"], 3)
                    c.execute("DELETE FROM unread_day_observations WHERE profile_id='profile2' AND local_day=%s", (today-timedelta(days=2),))
                    self.assertEqual(client.get(path, headers=parent).json()["consecutiveDays"], 1)
                    body = {"thresholdDays": 1, "expectedRevision": 0}
                    self.assertTrue(client.put(path, headers=parent, json=body).json()["reached"])
                    self.assertEqual(client.put(path, headers=parent, json=dict(body, thresholdDays=2)).status_code, 409)
                    from app.family_interaction.unread_days import queue_due
                    from app.worker.notifications import deliver_one
                    self.assertEqual(queue_due(c), 1)
                    self.assertEqual(queue_due(c), 0)
                    self.assertEqual(deliver_one(c), "delivered")
                    inbox = client.get("/v1/app/parent/notifications", headers=parent).json()["items"]
                    self.assertEqual(inbox[0]["kind"], "unread_reading")
                    detail = client.post("/v1/app/parent/notifications/"+inbox[0]["id"]+"/open", headers=parent).json()
                    self.assertIn("未阅读", detail["title"])
                    c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", ("0"*64,))
                    c.execute("INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at) VALUES ('s','profile','child','pack',now())")
                    c.execute("INSERT INTO reading_session_summaries(session_id,last_contiguous_seq,effective_ms) VALUES ('s',1,1000)")
                    c.execute("""INSERT INTO reading_events(device_id,event_id,session_id,profile_id,seq,kind,occurred_at,payload)
                        VALUES ('dev','event','s','profile',1,'progress',now(),'{"effective_ms":1000}')""")
                    self.assertEqual(client.get(path, headers=parent).json()["consecutiveDays"], 0)
                    self.assertEqual(queue_due(c), 0)
                    c.execute("UPDATE reading_events SET occurred_at=now()-interval '2 days' WHERE event_id='event'")
                    self.assertEqual(queue_due(c), 1)
                    self.assertEqual(queue_due(c), 0)
                    c.execute("UPDATE reading_events SET occurred_at=now() WHERE event_id='event'")
                    c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('second','f','q')")
                    c.execute("INSERT INTO child_access VALUES ('second','child','f','guardian')")
                    c.execute("UPDATE child_access SET role='companion' WHERE member_id='m' AND child_id='child'")
                    self.assertEqual(client.post("/v1/app/parent/notifications/"+inbox[0]["id"]+"/open", headers=parent).status_code, 403)
                    c.execute("UPDATE reading_session_summaries SET last_contiguous_seq=0 WHERE session_id='s'")
                    c.execute("""INSERT INTO unread_day_observations(profile_id,time_zone,local_day)
                        VALUES ('profile','Asia/Shanghai',%s)""", (today-timedelta(days=10),))
                    client.post("/v1/device/profiles/profile/unread-observation", headers=dev, json={"journalComplete": True})
                    self.assertIsNone(c.execute("""SELECT settled_at FROM unread_day_observations WHERE profile_id='profile'
                        AND local_day=%s""", (today-timedelta(days=10),)).fetchone()[0])
                    c.execute("UPDATE reading_session_summaries SET last_contiguous_seq=1 WHERE session_id='s'")
                    client.post("/v1/device/profiles/profile/unread-observation", headers=dev, json={"journalComplete": False})
                    self.assertIsNone(c.execute("""SELECT settled_at FROM unread_day_observations WHERE profile_id='profile'
                        AND local_day=%s""", (today-timedelta(days=10),)).fetchone()[0])
                    client.post("/v1/device/profiles/profile/unread-observation", headers=dev, json={"journalComplete": True})
                    self.assertIsNotNone(c.execute("""SELECT settled_at FROM unread_day_observations WHERE profile_id='profile'
                        AND local_day=%s""", (today-timedelta(days=10),)).fetchone()[0])
            finally:
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
