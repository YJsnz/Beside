"""History encouragement is private, idempotent and acknowledged by the target device."""
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import sys
import unittest
import uuid
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

sys.path.insert(0, str(Path("software/server").resolve()))
from app.devices.credentials import issue_device_credential
from app.discussions.service import open_discussion
from app.family_interaction.encouragement import (create_encouragement, encouragement_status,
    pending_encouragements, acknowledge_encouragement)


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class HistoryEncouragementTests(unittest.TestCase):
    def test_private_delivery_and_revocation(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as c:
            schema = "test_encourage_" + uuid.uuid4().hex
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('t','t'),('q','q')")
                for account, role, token in [("p","parent","A"*43),("t","teacher","B"*43),("q","parent","C"*43)]:
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (account, account, bytes(16), bytes(32)))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,%s,%s,now()+interval '1 hour')""",
                        (account, account, account, role, hashlib.sha256(token.encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭'),('g','另一家庭')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p'),('n','g','q')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子'),('other','g','其他')")
                c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian'),('n','other','g','guardian')")
                c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('d','boot')")
                c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('b','d','f')")
                c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','b','child','f')")
                token = issue_device_credential(c, "d", "b", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
                c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,'key')")
                c.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at)
                    VALUES ('reading','profile','child','pack',now())""")
                c.execute("""INSERT INTO safety_topics(id,revision,title,summary,approval_reference)
                    VALUES ('lesson',1,'安全主题','学习摘要','review')""")
                c.execute("""INSERT INTO safety_completions(id,profile_id,child_id,client_id,topic_id,topic_revision)
                    VALUES ('safety','profile','child','attempt','lesson',1)""")
                c.execute("INSERT INTO classrooms(id,name) VALUES ('class','班级')")
                c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','t','class','teacher')")
                c.execute("INSERT INTO enrollments VALUES ('en','child','class','active')")
                c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
                    VALUES ('grant','en','child','class','task_feedback','p')""")
                c.execute("INSERT INTO tasks(id,class_id) VALUES ('task','class')")
                c.execute("""INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules)
                    VALUES ('task',1,'class','teach','pack','{}')""")
                c.execute("""INSERT INTO assignments
                    (id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
                    VALUES ('assignment','task',1,'pack','class','child','en','grant')""")
                thread = open_discussion(c, "A"*43, "task", "assignment", "t")["id"]
                a = create_encouragement(c, "A"*43, "child", "reading", "reading", "proud", "request")
                self.assertEqual(a["deliveries"], {"pending":1})
                self.assertEqual(a, create_encouragement(c, "A"*43, "child", "reading", "reading", "proud", "request"))
                with self.assertRaises(RuntimeError):
                    create_encouragement(c, "A"*43, "child", "reading", "reading", "keep_going", "request")
                with self.assertRaises(PermissionError):
                    create_encouragement(c, "C"*43, "child", "reading", "reading", "proud", "bad")
                with self.assertRaises(PermissionError):
                    create_encouragement(c, "A"*43, "child", "reading", "safety", "proud", "bad")
                b = create_encouragement(c, "A"*43, "child", "discussion", thread, "keep_going", "discussion")
                safety = create_encouragement(c, "A"*43, "child", "safety", "safety", "good_effort", "safety")
                self.assertEqual(len(pending_encouragements(c, token, "profile")["items"]), 3)
                with self.assertRaises(PermissionError):
                    pending_encouragements(c, token, "other")
                self.assertEqual(acknowledge_encouragement(c, token, "profile", a["id"], "played")["outcome"], "played")
                self.assertEqual(encouragement_status(c, "A"*43, "child", a["id"])["deliveries"], {"played":1})
                with self.assertRaises(RuntimeError):
                    acknowledge_encouragement(c, token, "profile", a["id"], "interrupted")
                c.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant'")
                self.assertNotIn(b["id"], [i["id"] for i in pending_encouragements(c, token, "profile")["items"]])
                with self.assertRaises(PermissionError):
                    acknowledge_encouragement(c, token, "profile", b["id"], "played")
                with self.assertRaises(PermissionError):
                    encouragement_status(c, "A"*43, "child", b["id"])
                from fastapi.testclient import TestClient
                from app.main import app
                url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + schema)
                with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
                    headers = {"Authorization":"Bearer "+"A"*43}
                    path = "/v1/children/child/history-encouragements/" + a["id"]
                    self.assertEqual(client.get(path, headers=headers).json()["deliveries"], {"played":1})
                    self.assertEqual(client.get(path).status_code, 401)
                    response = client.post("/v1/children/child/history-encouragements", headers=headers,
                        json={"kind":"reading","sourceId":"reading","phrase":"proud","requestKey":"request"})
                    self.assertEqual(response.json()["id"], a["id"])
                    device = {"Authorization":"Bearer "+token}
                    path = "/v1/device/profiles/profile/history-encouragements"
                    self.assertEqual(client.get(path, headers=device).status_code, 200)
                    receipt = client.post(path+"/"+safety["id"]+"/receipt", headers=device,
                                          json={"outcome":"interrupted"})
                    self.assertEqual(receipt.json()["outcome"], "interrupted")
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
