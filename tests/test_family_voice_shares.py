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
class VoiceShareTests(unittest.TestCase):
    def test_scopes_retry_revocation(self):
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
                    self.assertEqual(client.put(root+"/grants/n/family_voice", headers=auth("B"), json={"enabled":True}).status_code, 403)
                    grant = client.put(root+"/grants/n/family_voice", headers=auth("A"), json={"enabled":True})
                    self.assertEqual(grant.status_code, 200, grant.text)
                    gid = grant.json()["grantId"]
                    children_path = "/v1/app/parent/family-voice/children"
                    self.assertEqual(client.get(children_path, headers=auth("B")).json()["items"],
                                     [{"id":"child","nickname":"孩子"}])
                    self.assertEqual(client.get(children_path, headers=auth("C")).json()["items"], [])
                    self.assertEqual(client.get(path+"/grants", headers=dev).json()["items"],
                                     [{"id":gid,"purpose":"family_voice"}])
                    upload = path+"/grants/"+gid+"/sessions/session/shares/action"
                    first = client.put(upload, headers=dev, content=wav())
                    self.assertEqual(first.status_code, 200, first.text)
                    self.assertEqual(client.put(upload, headers=dev, content=wav()).json(), first.json())
                    self.assertEqual(client.put(upload, headers=dev, content=b"invalid").status_code, 400)
                    self.assertEqual(client.put(path+"/grants", headers=dev, content=wav()).status_code, 405)
                    other = client.put(root+"/grants/n/question_audio", headers=auth("A"), json={"enabled":True})
                    self.assertNotEqual(other.json()["grantId"], gid)
                    sid = first.json()["id"]
                    url = root+"/shares/"+sid+"/audio"
                    self.assertEqual(client.get(url, headers=auth("B")).status_code, 200)
                    self.assertEqual(client.get(url, headers=auth("A")).status_code, 403)
                    self.assertEqual(client.get(url, headers=auth("C")).status_code, 403)
                    self.assertEqual(client.put(root+"/grants/n/family_voice", headers=auth("A"), json={"enabled":False}).status_code, 200)
                    self.assertEqual(client.get(url, headers=auth("B")).status_code, 403)
                    self.assertEqual(client.put(upload, headers=dev, content=wav()).status_code, 403)
                    self.assertIsNone(c.execute("SELECT audio FROM family_voice_shares WHERE id=%s", (sid,)).fetchone()[0])
                    new = client.put(root+"/grants/n/family_voice", headers=auth("A"), json={"enabled":True}).json()["grantId"]
                    self.assertNotEqual(new, gid)
                    self.assertEqual(client.get(url, headers=auth("B")).status_code, 403)
            finally:
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
