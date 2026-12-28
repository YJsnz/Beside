"""PostgreSQL integration tests. Set BESIDE_TEST_DATABASE_URL to a disposable database."""
import hashlib
import os
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql

from software.server.app.dashboard.service import dashboard, DashboardUnauthorized


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class DashboardDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True)
        cls.schema = "test_dashboard_" + uuid.uuid4().hex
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

    def test_scopes_and_revocation(self):
        c = self.conn
        with c.transaction():
            c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('q','q'),('t','t')")
            for account, app, token in [('p','parent','A'*43), ('q','parent','B'*43), ('t','teacher','C'*43)]:
                c.execute("""INSERT INTO account_password_credentials
                    (id,account_id,algorithm,iterations,salt,password_digest)
                    VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                    (account, account, b'x'*16, b'x'*32))
                c.execute("""INSERT INTO app_sessions
                    (id,account_id,password_credential_id,application,token_digest,expires_at)
                    VALUES (%s,%s,%s,%s,%s,now()+interval '1 hour')""",
                    (account, account, account, app, hashlib.sha256(token.encode()).hexdigest()))
            c.execute("INSERT INTO families VALUES ('f','F'),('g','G')")
            c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p'),('n','g','q')")
            c.execute("INSERT INTO children VALUES ('c','f','童一'),('d','g','童二')")
            c.execute("INSERT INTO child_access VALUES ('m','c','f','guardian'),('n','d','g','guardian')")
            c.execute("INSERT INTO classrooms(id,name) VALUES ('class','一班')")
            c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','t','class','teacher')")
        parent = dashboard(c, "parent", "A"*43)
        self.assertEqual([x["id"] for x in parent["children"]], ["c"])
        self.assertEqual(parent["children"][0]["daysMs"], [0]*7)
        self.assertEqual([x["id"] for x in dashboard(c, "teacher", "C"*43)["classes"]], ["class"])
        with self.assertRaises(DashboardUnauthorized):
            dashboard(c, "teacher", "A"*43)
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m2','f','q')")
        c.execute("INSERT INTO child_access VALUES ('m2','c','f','guardian')")
        c.execute("DELETE FROM child_access WHERE member_id='m' AND child_id='c'")
        self.assertEqual(dashboard(c, "parent", "A"*43)["children"], [])
        c.execute("UPDATE teaching SET ended_at=now() WHERE id='teach'")
        self.assertEqual(dashboard(c, "teacher", "C"*43)["classes"], [])
        c.execute("UPDATE app_sessions SET revoked_at=now() WHERE id='p'")
        with self.assertRaises(DashboardUnauthorized):
            dashboard(c, "parent", "A"*43)
