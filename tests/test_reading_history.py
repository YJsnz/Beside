"""Historical reading filters, cursor scope and HTTP authorization on PostgreSQL."""
from datetime import datetime, timezone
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
from app.dashboard.history import reading_history
from app.dashboard.service import DashboardUnauthorized


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class ReadingHistoryTests(unittest.TestCase):
    def test_dates_sources_pagination_and_access(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as c:
            schema = "test_history_" + uuid.uuid4().hex
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('q','q')")
                for account, token in [("p", "A"*43), ("q", "B"*43)]:
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                        (account, account, bytes(16), bytes(32)))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭'),('g','其他家庭')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p'),('n','g','q')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子'),('other','g','另一孩子')")
                c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian'),('n','other','g','guardian')")
                c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('d','boot')")
                c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('b','d','f')")
                c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','b','child','f')")
                c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,'key')")
                c.execute("""INSERT INTO family_plans(id,family_id,child_id,created_by_member_id)
                    VALUES ('plan','f','child','m')""")
                c.execute("""INSERT INTO family_plan_revisions
                    (family_plan_id,revision,family_id,child_id,pack_id,start_date,end_date,rules)
                    VALUES ('plan',1,'f','child','pack','2026-01-01','2026-12-31','{}')""")
                for sid, stamp, plan in [("a","2026-01-01 00:00Z",False), ("b","2026-01-02 23:59Z",True),
                                         ("c","2026-01-02 23:59Z",False), ("d","2026-01-03 00:00Z",False)]:
                    c.execute("""INSERT INTO reading_sessions
                        (id,profile_id,child_id,pack_id,started_at,family_plan_id,family_plan_revision)
                        VALUES (%s,'profile','child','pack',%s,%s,%s)""",
                        (sid, stamp, "plan" if plan else None, 1 if plan else None))
                args = (c, "A"*43, "child", "2026-01-01", "2026-01-02")
                first = reading_history(*args, limit=2)
                self.assertEqual([r["id"] for r in first["items"]], ["c","b"])
                second = reading_history(*args, before=first["nextBefore"], limit=2)
                self.assertEqual([r["id"] for r in second["items"]], ["a"])
                self.assertIsNone(second["nextBefore"])
                self.assertEqual([r["id"] for r in reading_history(*args, source="family")["items"]], ["b"])
                with self.assertRaises(ValueError):
                    reading_history(*args, source="family", before="c")
                with self.assertRaises(ValueError):
                    reading_history(*args, before="d")
                with self.assertRaises(ValueError):
                    reading_history(c, "A"*43, "child", "2026-02-30", "2026-03-01")
                with self.assertRaises(PermissionError):
                    reading_history(c, "B"*43, "child", "2026-01-01", "2026-01-02")
                with self.assertRaises(DashboardUnauthorized):
                    reading_history(c, "invalid", "child", "2026-01-01", "2026-01-02")
                from fastapi.testclient import TestClient
                from app.main import app
                url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + schema)
                with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
                    headers = {"Authorization": "Bearer " + "A"*43}
                    path = "/v1/children/child/reading-history?from=2026-01-01&to=2026-01-02&source=family"
                    response = client.get(path, headers=headers)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["items"][0]["source"], "family")
                    self.assertEqual(client.get(path).status_code, 401)
                    self.assertEqual(client.get(path+"&source=all", headers=headers).status_code, 400)
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
