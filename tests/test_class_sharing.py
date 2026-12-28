import hashlib
import os
from pathlib import Path
import unittest
import uuid
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class ClassSharingTests(unittest.TestCase):
    def test_guardian_purposes_are_independent_and_regrant_has_new_identity(self):
        from software.server.app.auth.passwords import hash_password
        import sys
        sys.path.insert(0, str(Path("software/server").resolve()))
        from app.main import app
        from fastapi.testclient import TestClient
        base = os.environ["BESIDE_TEST_DATABASE_URL"]
        schema = "sharing_test_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for p in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(p.read_text(encoding="utf8"), prepare=False)
                pw = hash_password("test-password")
                for account, token in (("guardian", "A"), ("other", "B")):
                    c.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (account, account))
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (account, account, pw.salt, pw.password_digest))
                    c.execute("""INSERT INTO app_sessions(id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256((token*43).encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('member','f','guardian')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子')")
                c.execute("INSERT INTO child_access VALUES ('member','child','f','guardian')")
                c.execute("INSERT INTO classrooms(id,name) VALUES ('class','班级')")
                c.execute("INSERT INTO enrollments VALUES ('en','child','class','active')")
                c.execute("""INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by)
                    VALUES ('task-grant','en','child','class','task_feedback','guardian')""")
                with patch.dict(os.environ, {"DATABASE_URL": make_conninfo(base, options="-c search_path="+schema)}), TestClient(app) as client:
                    auth = {"Authorization": "Bearer "+"A"*43}
                    other = {"Authorization": "Bearer "+"B"*43}
                    path = "/v1/parent/enrollments/en/sharing-permissions"
                    self.assertEqual(client.get(path, headers=other).status_code, 403)
                    self.assertTrue(all(x["grantId"] is None for x in client.get(path, headers=auth).json()["items"]))
                    def change(purpose, enabled, expected):
                        return client.put(path+"/"+purpose, headers=auth,
                                          json={"enabled": enabled, "expectedGrantId": expected})
                    def ids(response):
                        self.assertEqual(response.status_code, 200, response.text)
                        return {x["purpose"]: x["grantId"] for x in response.json()["items"]}
                    q = ids(change("question_text", True, None))["question_text"]
                    board = ids(change("class_board", True, None))["class_board"]
                    self.assertTrue(q and board and q != board)
                    current = ids(change("question_text", False, q))
                    self.assertIsNone(current["question_text"])
                    self.assertEqual(current["class_board"], board)
                    q2 = ids(change("question_text", True, None))["question_text"]
                    self.assertNotEqual(q, q2)
                    self.assertEqual(change("question_text", False, q).status_code, 409)
                    self.assertEqual(change("task_feedback", False, "task-grant").status_code, 400)
                    c.execute("UPDATE enrollments SET status='ended' WHERE id='en'")
                    self.assertEqual(client.get(path, headers=auth).status_code, 409)
                    self.assertEqual(c.execute("SELECT revoked_at IS NULL FROM class_grants WHERE id='task-grant'").fetchone(), (True,))
            finally:
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
