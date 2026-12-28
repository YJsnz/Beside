"""Isolated PostgreSQL tests for consent-bound reading clips."""
import hashlib
import io
import json
import os
import unittest
import uuid
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from software.server.app.auth.passwords import hash_password
from software.server.app.devices.credentials import issue_device_credential


def wav(seconds):
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        f.writeframes(b"\0\0" * (16000 * seconds))
    return out.getvalue()


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class PracticeMediaTests(unittest.TestCase):
    def test_consent_and_revocation(self):
        base = os.environ["BESIDE_TEST_DATABASE_URL"]
        schema = "test_practice_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                pw = hash_password("test-password")
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p')")
                c.execute("""INSERT INTO account_password_credentials
                    (id,account_id,algorithm,iterations,salt,password_digest)
                    VALUES ('cred','p','pbkdf2_sha256',600000,%s,%s)""", (pw.salt, pw.password_digest))
                c.execute("""INSERT INTO app_sessions
                    (id,account_id,password_credential_id,application,token_digest,expires_at)
                    VALUES ('app','p','cred','parent',%s,now()+interval '1 hour')""",
                    (hashlib.sha256(("A" * 43).encode()).hexdigest(),))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子')")
                c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian')")
                c.execute("INSERT INTO classrooms(id,name) VALUES ('class','班级')")
                c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('t','p','class','teacher')")
                raw = json.dumps({"title": "纸船", "segments": [
                    {"segmentId": "s1", "page": 1, "text": "纸船漂向荷叶。"}]},
                    ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                digest = hashlib.sha256(raw).hexdigest()
                c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", (digest,))
                c.execute("""INSERT INTO story_pack_publications
                    (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
                    VALUES ('pack',%s,%s,'public','test',now()+interval '1 day')""", (raw, digest))
                c.execute("INSERT INTO enrollments VALUES ('en','child','class','active')")
                c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
                    VALUES ('g','en','child','class','task_feedback','p')""")
                c.execute("INSERT INTO tasks(id,class_id) VALUES ('task','class')")
                c.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
                    VALUES ('task',1,'class','t','pack','{"segmentIds":["s1"]}')""")
                c.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
                    VALUES ('a','task',1,'pack','class','child','en','g')""")
                c.execute("INSERT INTO devices(id,bootstrap_ref,state) VALUES ('dev','boot','ready')")
                c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('bind','dev','f')")
                c.execute("""INSERT INTO device_profiles(id,binding_id,child_id,family_id)
                    VALUES ('profile','bind','child','f')""")
                device_token = issue_device_credential(c, "dev", "bind",
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
                c.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,assignment_id,started_at)
                    VALUES ('session','profile','child','pack','a',now())""")
                import sys
                sys.path.insert(0, str(Path("software/server").resolve()))
                from app.main import app
                from fastapi.testclient import TestClient
                url = make_conninfo(base, options="-c search_path=" + schema)
                with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
                    parent = {"Authorization": "Bearer " + "A" * 43}
                    device = {"Authorization": "Bearer " + device_token}
                    root = "/v1/children/child/reading-practice"
                    dev = "/v1/device/profiles/profile/reading-practice"
                    summary = {"completion": 0.8, "charactersPerMinute": 90, "coveredKeywords": ["纸船"],
                               "uncertainRanges": [[2, 3]], "repeatCount": 1, "pauseCount": 2}
                    self.assertEqual(client.put(dev + "/session/s1/summary", headers=device, json=summary).status_code, 200)
                    self.assertEqual(client.put(dev + "/session/s1/summary", headers=device, json=summary).status_code, 200)
                    self.assertEqual(client.put(dev + "/session/s1/summary", headers=device,
                        json=dict(summary, coveredKeywords=["外部文本"])).status_code, 400)
                    report = client.get(root + "/reports", headers=parent).json()["items"][0]
                    self.assertIsNone(report["consentId"])
                    self.assertFalse(report["audioReady"])
                    self.assertEqual(client.get(dev + "/consents", headers=device).json()["items"], [])
                    self.assertEqual(client.put(dev + "/consents/unknown/audio", headers={
                        **device, "Content-Type": "audio/wav"}, content=wav(1)).status_code, 403)
                    consent = client.post(root + "/session/consents", headers=parent, json={"segmentId": "s1"})
                    self.assertEqual(consent.status_code, 200, consent.text)
                    cid = consent.json()["id"]
                    self.assertEqual(consent.json()["maxSeconds"], 10)
                    self.assertEqual(client.get(root + "/consents/" + cid + "/audio", headers=parent).status_code, 403)
                    self.assertEqual(client.get(dev + "/consents", headers=device).json()["items"][0]["id"], cid)
                    endpoint = dev + "/consents/" + cid + "/audio"
                    audio_headers = {**device, "Content-Type": "audio/wav"}
                    c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('q','q')")
                    c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m2','f','q')")
                    c.execute("INSERT INTO child_access VALUES ('m2','child','f','guardian')")
                    c.execute("DELETE FROM child_access WHERE member_id='m' AND child_id='child'")
                    self.assertEqual(client.put(endpoint, headers=audio_headers, content=wav(1)).status_code, 403)
                    c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian')")
                    self.assertEqual(client.put(endpoint, headers=audio_headers, content=wav(11)).status_code, 413)
                    self.assertEqual(client.put(endpoint, headers=audio_headers, content=b"bad").status_code, 400)
                    self.assertEqual(client.put(endpoint, headers=audio_headers, content=wav(2)).status_code, 200)
                    self.assertEqual(client.put(endpoint, headers=audio_headers, content=wav(2)).status_code, 200)
                    self.assertEqual(client.put(endpoint, headers=audio_headers, content=wav(1)).status_code, 409)
                    played = client.get(root + "/consents/" + cid + "/audio", headers=parent)
                    self.assertEqual(played.content, wav(2))
                    self.assertEqual(played.headers["cache-control"], "no-store")
                    self.assertEqual(client.delete(root + "/consents/" + cid, headers=parent).status_code, 200)
                    self.assertEqual(client.get(root + "/consents/" + cid + "/audio", headers=parent).status_code, 403)
                    self.assertEqual(client.put(endpoint, headers=audio_headers, content=wav(2)).status_code, 403)
                    self.assertEqual(c.execute("SELECT audio FROM reading_practice_consents WHERE id=%s",
                                               (cid,)).fetchone()[0], None)
                    self.assertEqual(client.get(root + "/reports", headers=parent).json()["items"][0]["summary"], summary)
                    short = client.post(root + "/session/consents", headers=parent,
                                        json={"segmentId": "s1", "maxSeconds": 1}).json()["id"]
                    short_endpoint = dev + "/consents/" + short + "/audio"
                    self.assertEqual(client.put(short_endpoint, headers=audio_headers, content=wav(2)).status_code, 400)
                    self.assertEqual(client.put(short_endpoint, headers=audio_headers, content=wav(1)).status_code, 200)
                    reply_path = root + "/reports/session/s1/replies/request1"
                    parent_audio = {**parent, "Content-Type": "audio/wav"}
                    reply = client.put(reply_path, headers=parent_audio, content=wav(2))
                    self.assertEqual(reply.status_code, 200, reply.text)
                    rid = reply.json()["id"]
                    self.assertEqual(reply.json()["pending"], 1)
                    self.assertEqual(client.put(reply_path, headers=parent_audio, content=wav(2)).json()["id"], rid)
                    self.assertEqual(client.put(reply_path, headers=parent_audio, content=wav(1)).status_code, 409)
                    replies = dev + "/replies"
                    self.assertEqual(client.get(replies, headers=device).json()["items"][0]["id"], rid)
                    self.assertEqual(client.get(replies + "/" + rid + "/audio", headers=device).content, wav(2))
                    receipt = replies + "/" + rid + "/receipt"
                    self.assertEqual(client.post(receipt, headers=device, json={"outcome": "played"}).status_code, 409)
                    self.assertEqual(client.post(receipt, headers=device, json={"outcome": "delivered"}).status_code, 200)
                    status = root + "/replies/" + rid
                    self.assertEqual(client.get(status, headers=parent).json()["played"], 0)
                    self.assertEqual(client.post(receipt, headers=device, json={"outcome": "played"}).status_code, 200)
                    self.assertEqual(client.post(receipt, headers=device, json={"outcome": "played"}).status_code, 200)
                    self.assertEqual(client.get(status, headers=parent).json()["played"], 1)
                    self.assertEqual(client.get(root + "/reports", headers=parent).json()["items"][0]["replies"][0]["played"], 1)
                    self.assertEqual(client.get(replies, headers=device).json()["items"], [])
                    self.assertEqual(client.delete(status, headers=parent).status_code, 200)
                    self.assertEqual(client.get(replies + "/" + rid + "/audio", headers=device).status_code, 403)
                    c.execute("UPDATE class_grants SET revoked_at=now() WHERE id='g'")
                    self.assertEqual(client.get(root + "/consents/" + short + "/audio", headers=parent).status_code, 403)
                    self.assertEqual(client.get(root + "/reports", headers=parent).json()["items"], [])
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
