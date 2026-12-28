"""FAM-04 的隔离数据库与 HTTP 验证。"""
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
from app.auth.passwords import hash_password
from app.families.invitations import invite_companion, accept_companion, revoke_companion


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class CompanionInvitationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True)
        cls.schema = "test_companion_" + uuid.uuid4().hex
        cls.conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema)))
        cls.conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(cls.schema)))
        try:
            for path in sorted(Path("software/server/db").glob("*.sql")):
                cls.conn.execute(path.read_text(encoding="utf8"), prepare=False)
        except Exception:
            cls.conn.execute("ROLLBACK")
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.conn.execute("SET search_path TO public")
        cls.conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(cls.schema)))
        cls.conn.close()

    def test_selected_children_single_use_and_revocation(self):
        c = self.conn
        password = hash_password("test-password")
        for account, token in [("admin", "A" * 43), ("recipient", "B" * 43), ("outsider", "C" * 43)]:
            c.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (account, account))
            c.execute("""INSERT INTO account_password_credentials
                (id,account_id,algorithm,iterations,salt,password_digest)
                VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                (account, account, password.salt, password.password_digest))
            c.execute("""INSERT INTO app_sessions
                (id,account_id,password_credential_id,application,token_digest,expires_at)
                VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
        c.execute("INSERT INTO families VALUES ('family','家庭'),('other','其他家庭')")
        c.execute("""INSERT INTO family_members(id,family_id,account_id,is_admin)
            VALUES ('member','family','admin',true)""")
        c.execute("INSERT INTO children VALUES ('one','family','一'),('two','family','二'),('foreign','other','外')")
        c.execute("INSERT INTO child_access VALUES ('member','one','family','guardian'),('member','two','family','guardian')")
        with self.assertRaises(PermissionError):
            invite_companion(c, "A" * 43, "family", "recipient", ["foreign"])
        old = invite_companion(c, "A" * 43, "family", "recipient", ["two"])["code"]
        code = invite_companion(c, "A" * 43, "family", "recipient", ["one"])["code"]
        with self.assertRaises(PermissionError):
            accept_companion(c, "B" * 43, old)
        with self.assertRaises(PermissionError):
            accept_companion(c, "C" * 43, code)
        member = accept_companion(c, "B" * 43, code)["memberId"]
        self.assertEqual(accept_companion(c, "B" * 43, code)["memberId"], member)
        with self.assertRaises(PermissionError):
            invite_companion(c, "B" * 43, "family", "outsider", ["one"])
        from fastapi.testclient import TestClient
        from app.main import app
        url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + self.schema)
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            headers = {"Authorization": "Bearer " + "B" * 43}
            response = client.get("/v1/app/parent/dashboard", headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([x["id"] for x in response.json()["children"]], ["one"])
            self.assertEqual(response.json()["families"], [])
            denied = client.post("/v1/families/companion-invitations/accept", headers={"Authorization": "Bearer " + "C" * 43}, json={"code": code})
            self.assertEqual(denied.status_code, 403)
        pending = invite_companion(c, "A" * 43, "family", "recipient", ["one", "two"])["code"]
        with self.assertRaises(PermissionError):
            revoke_companion(c, "B" * 43, "family", "one", member)
        self.assertTrue(revoke_companion(c, "A" * 43, "family", "one", member)["revoked"])
        with self.assertRaises(PermissionError):
            accept_companion(c, "B" * 43, pending)
        with self.assertRaises(PermissionError):
            accept_companion(c, "B" * 43, code)
        expired = invite_companion(c, "A" * 43, "family", "recipient", ["two"])["code"]
        c.execute("UPDATE family_invitations SET expires_at=now()-interval '1 second' WHERE token_digest=%s",
                  (hashlib.sha256(expired.encode()).hexdigest(),))
        with self.assertRaises(PermissionError):
            accept_companion(c, "B" * 43, expired)
