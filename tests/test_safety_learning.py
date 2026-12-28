"""Device-reported safety completion and parent history authorization."""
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
from app.devices.credentials import issue_device_credential, revoke_device_credential, authenticate_device
from app.safety_learning.service import complete_topic, device_topics, parent_history


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class SafetyLearningTests(unittest.TestCase):
    def test_completion_scope_replay_and_withdrawal(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as c:
            schema = "test_safety_" + uuid.uuid4().hex
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('q','q')")
                for account, token in [("p","A"*43),("q","B"*43)]:
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (account, account, bytes(16), bytes(32)))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭'),('g','另一家庭')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p'),('n','g','q')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子'),('other','g','其他')")
                c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian'),('n','other','g','guardian')")
                c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('d','boot')")
                c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('b','d','f')")
                c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','b','child','f')")
                token = issue_device_credential(c, "d", "b", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
                c.execute("""INSERT INTO safety_topics(id,revision,title,summary,approval_reference)
                    VALUES ('lesson',1,'网络消息安全','遇到陌生消息先询问家长。','test-review'),
                           ('lesson2',1,'安全上网','保护个人信息。','test-review')""")
                self.assertEqual(len(device_topics(c, token)["items"]), 2)
                first = complete_topic(c, token, "profile", "lesson", 1, "attempt")
                self.assertEqual(first, complete_topic(c, token, "profile", "lesson", 1, "attempt"))
                with self.assertRaises(RuntimeError):
                    complete_topic(c, token, "profile", "lesson2", 1, "attempt")
                with self.assertRaises(PermissionError):
                    complete_topic(c, token, "other", "lesson", 1, "attempt2")
                day = datetime.now(timezone.utc).date().isoformat()
                self.assertEqual(parent_history(c, "A"*43, "child", day, day)["items"][0]["id"], first["id"])
                with self.assertRaises(PermissionError):
                    parent_history(c, "B"*43, "child", day, day)
                from fastapi.testclient import TestClient
                from app.main import app
                url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + schema)
                with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
                    headers = {"Authorization": "Bearer " + token}
                    self.assertEqual(client.get("/v1/device/safety-topics", headers=headers).status_code, 200)
                    response = client.post("/v1/device/safety-completions", headers=headers,
                        json={"profileId":"profile","topicId":"lesson","revision":1,"clientId":"attempt"})
                    self.assertEqual(response.json(), first)
                    path = f"/v1/children/child/safety-history?from={day}&to={day}"
                    self.assertEqual(client.get(path, headers={"Authorization":"Bearer "+"A"*43}).status_code, 200)
                    self.assertEqual(client.get(path, headers=headers).status_code, 401)
                c.execute("UPDATE safety_topics SET withdrawn_at=now() WHERE id='lesson'")
                self.assertEqual(len(device_topics(c, token)["items"]), 1)
                with self.assertRaises(PermissionError):
                    complete_topic(c, token, "profile", "lesson", 1, "new")
                self.assertEqual(len(parent_history(c, "A"*43, "child", day, day)["items"]), 1)
                credential = authenticate_device(c, token).credential_id
                revoke_device_credential(c, credential)
                from app.dashboard.service import DashboardUnauthorized
                with self.assertRaises(DashboardUnauthorized):
                    complete_topic(c, token, "profile", "lesson2", 1, "new")
                self.assertEqual(c.execute("SELECT count(*) FROM safety_completions").fetchone()[0], 1)
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
