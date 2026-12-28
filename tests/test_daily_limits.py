"""Real PostgreSQL and HTTP checks for separately authorized family voice."""
import hashlib
import io
import os
from pathlib import Path
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch
import uuid
import wave

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from software.server.app.auth.passwords import hash_password
from software.server.app.devices.credentials import issue_device_credential


def wav():
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        f.writeframes(bytes(3200))
    return out.getvalue()


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class DailyLimitTests(unittest.TestCase):
    def test_limits_and_effective_deltas(self):
        base = os.environ["BESIDE_TEST_DATABASE_URL"]
        schema = "voice_test_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                pw = hash_password("test-password")
                for account, token in (("p", "A"), ("q", "B"), ("x", "C")):
                    c.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (account, account))
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", ("cred"+account, account, pw.salt, pw.password_digest))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                        ("app"+account, account, "cred"+account, hashlib.sha256((token*43).encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭'),('other','其他')")
                c.execute("""INSERT INTO family_members(id,family_id,account_id)
                    VALUES ('m','f','p'),('n','f','q'),('z','other','x')""")
                c.execute("INSERT INTO children VALUES ('child','f','孩子'),('else','other','另一个')")
                c.execute("""INSERT INTO child_access VALUES ('m','child','f','guardian'),
                    ('n','child','f','companion'),('z','else','other','guardian')""")
                c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", ("0"*64,))
                c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('dev','boot')")
                c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('bind','dev','f')")
                c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','bind','child','f')")
                token = issue_device_credential(c, "dev", "bind", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
                c.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at,ended_at)
                    VALUES ('session','profile','child','pack',now()-interval '1 minute',now())""")
                import sys
                sys.path.insert(0, str(Path("software/server").resolve()))
                from app.main import app
                from fastapi.testclient import TestClient
                with patch.dict(os.environ, {"DATABASE_URL": make_conninfo(base, options="-c search_path="+schema)}), TestClient(app) as client:
                    auth = lambda t: {"Authorization": "Bearer "+t*43}
                    dev = {"Authorization": "Bearer "+token, "Content-Type": "audio/wav"}
                    root = "/v1/children/child/family-voice"
                    path = "/v1/device/profiles/profile/family-voice"
                    from app.family_interaction.daily_limits import parent_limit
                    parent_limit(c,"A"*43,"child")
                    path = "/v1/children/child/daily-reading-limit"
                    devpath = "/v1/device/profiles/profile/daily-reading-limit"
                    self.assertIsNone(client.get(path, headers=auth("A")).json()["limitMinutes"])
                    self.assertEqual(client.get(path, headers=auth("B")).status_code, 403)
                    body = {"limitMinutes": 20, "timeZone": "Asia/Shanghai", "expectedRevision": 0}
                    saved = client.put(path, headers=auth("A"), json=body)
                    self.assertEqual(saved.status_code, 200, saved.text)
                    self.assertEqual(saved.json()["revision"], 1)
                    self.assertEqual(client.put(path, headers=auth("A"), json=body).status_code, 200)
                    self.assertEqual(client.put(path, headers=auth("A"), json=dict(body, limitMinutes=30)).status_code, 409)
                    self.assertEqual(client.put(path, headers=auth("A"), json=dict(body, timeZone="bad")).status_code, 400)
                    c.execute("INSERT INTO reading_session_summaries(session_id,last_contiguous_seq,effective_ms) VALUES ('session',6,90000)")
                    for seq, kind, total in [(1,"started",0),(2,"progress",60000),
                        (3,"question",0),(4,"progress",90000),(5,"ended",90000),(6,"progress",999999)]:
                        c.execute("""INSERT INTO reading_events(device_id,event_id,session_id,profile_id,seq,kind,occurred_at,payload)
                            VALUES ('dev',%s,'session','profile',%s,%s,now(),jsonb_build_object('effective_ms',%s::bigint))""",
                            ("event"+str(seq),seq,kind,total))
                    c.execute("UPDATE reading_session_summaries SET last_contiguous_seq=5 WHERE session_id='session'")
                    c.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at)
                        VALUES ('session2','profile','child','pack',now()-interval '2 days')""")
                    c.execute("INSERT INTO reading_session_summaries(session_id,last_contiguous_seq) VALUES ('session2',2)")
                    for seq, age, total in [(1,172800,10000),(2,0,20000)]:
                        c.execute("""INSERT INTO reading_events(device_id,event_id,session_id,profile_id,seq,kind,occurred_at,payload)
                            VALUES ('dev',%s,'session2','profile',%s,'progress',now()-(%s * interval '1 second'),
                            jsonb_build_object('effective_ms',%s::bigint))""", ("extra"+str(seq),seq,age,total))
                    view = client.get(devpath, headers=dev)
                    self.assertEqual(view.status_code, 200, view.text)
                    self.assertEqual(view.json()["effectiveMs"], 100000)
                    self.assertEqual(view.json()["sessionMs"], {"session":90000,"session2":10000})
                    self.assertGreater(view.json()["validUntil"], 0)
                    off = client.put(path, headers=auth("A"), json={"limitMinutes":None,"timeZone":"Asia/Shanghai","expectedRevision":1})
                    self.assertEqual(off.json()["revision"], 2)
                    self.assertIsNone(off.json()["limitMinutes"])
            finally:
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
