"""Private discussion history remains scoped to the current guardian and grant."""
from datetime import datetime, timezone
import hashlib
import json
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
from app.discussions.history import discussion_history
from app.discussions.service import open_discussion, send_message, mark_read


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class DiscussionHistoryTests(unittest.TestCase):
    def test_status_and_revocation(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as c:
            schema = "test_disc_history_" + uuid.uuid4().hex
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('t','t'),('q','q')")
                for account, role, token in [("p","parent","A"*43), ("t","teacher","B"*43), ("q","parent","C"*43)]:
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (account, account, bytes(16), bytes(32)))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,%s,%s,now()+interval '1 hour')""",
                        (account, account, account, role, hashlib.sha256(token.encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子')")
                c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian')")
                c.execute("INSERT INTO classrooms(id,name) VALUES ('class','班级')")
                c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','t','class','teacher')")
                raw = json.dumps({"title":"测试书","segments":[]}).encode()
                digest = hashlib.sha256(raw).hexdigest()
                c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", (digest,))
                c.execute("""INSERT INTO story_pack_publications
                    (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
                    VALUES ('pack',%s,%s,'public','test',now()+interval '1 day')""", (raw, digest))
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
                day = datetime.now(timezone.utc).date().isoformat()
                def history(token="A"*43):
                    return discussion_history(c, token, "child", day, day)["items"]
                self.assertEqual(history()[0]["status"], "empty")
                send_message(c, "parent", "A"*43, thread, "one", "测试留言")
                self.assertEqual(history()[0]["status"], "sent")
                mark_read(c, "teacher", "B"*43, thread, 1)
                self.assertEqual(history()[0]["status"], "read")
                send_message(c, "teacher", "B"*43, thread, "two", "测试回复")
                self.assertEqual(history()[0]["status"], "unread")
                self.assertNotIn("body", history()[0])
                from fastapi.testclient import TestClient
                from app.main import app
                url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + schema)
                with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
                    path = f"/v1/children/child/discussion-history?from={day}&to={day}"
                    headers = {"Authorization": "Bearer " + "A"*43}
                    response = client.get(path, headers=headers)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["items"][0]["status"], "unread")
                    self.assertEqual(client.get(path).status_code, 401)
                    self.assertEqual(client.get(path + "&from=" + day, headers=headers).status_code, 400)
                with self.assertRaises(ValueError):
                    discussion_history(c, "A"*43, "child", day, day, "unknown")
                with self.assertRaises(PermissionError):
                    history("C"*43)
                c.execute("UPDATE class_grants SET revoked_at=now() WHERE id='grant'")
                self.assertEqual(history(), [])
                with self.assertRaises(PermissionError):
                    discussion_history(c, "A"*43, "child", day, day, thread)
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
