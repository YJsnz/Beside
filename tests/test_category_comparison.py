"""R09-01：同口径周分类和历史周的隔离数据库验证。"""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import sys
import unittest
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from unittest.mock import patch

sys.path.insert(0, str(Path("software/server").resolve()))
from app.dashboard.categories import category_comparison


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class CategoryComparisonTests(unittest.TestCase):
    def test_partial_week_baseline_and_permissions(self):
        with psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True) as c:
            schema = "test_categories_" + uuid.uuid4().hex
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for path in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(path.read_text(encoding="utf8"), prepare=False)
                c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('other','other')")
                for account, token in [("p", "A" * 43), ("other", "B" * 43)]:
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""", (account, account, bytes(16), bytes(32)))
                    c.execute("""INSERT INTO app_sessions
                        (id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子')")
                c.execute("INSERT INTO child_access VALUES ('m','child','f','guardian')")
                c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('d','boot')")
                c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('b','d','f')")
                c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','b','child','f')")
                c.execute("""INSERT INTO story_packs VALUES
                    ('fiction','b1','e1',1,'k1'),('science','b2','e2',1,'k2'),('unknown','b3','e3',1,'k3')""")
                c.execute("""INSERT INTO story_pack_categories(pack_id,category,review_reference)
                    VALUES ('fiction','fiction','review-1'),('science','science','review-2')""")
                for sid, pack, started, ms in [
                    ("s1","fiction","2026-12-28 08:00Z",60000),
                    ("s2","science","2026-12-29 09:00Z",60000),
                    ("s3","fiction","2026-12-21 08:00Z",60000),
                    ("s4","science","2026-12-25 08:00Z",900000),
                    ("s5","unknown","2026-12-22 08:00Z",60000)]:
                    c.execute("""INSERT INTO reading_sessions(id,profile_id,child_id,pack_id,started_at)
                        VALUES (%s,'profile','child',%s,%s)""", (sid, pack, started))
                    c.execute("INSERT INTO reading_session_summaries(session_id,effective_ms) VALUES (%s,%s)", (sid, ms))
                now = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
                report = category_comparison(c, "A" * 43, "child", "2026-12-28", now)
                self.assertEqual((report["currentMs"], report["previousMs"]), (120000, 120000))
                items = {i["category"]: i for i in report["items"]}
                self.assertEqual(items["fiction"]["trend"], "flat")
                self.assertEqual(items["science"]["deltaPoints"], 50.0)
                self.assertEqual(items["unclassified"]["trend"], "down")
                empty = category_comparison(c, "A" * 43, "child", "2026-12-14", now)
                self.assertEqual(empty["items"], [])
                no_baseline = category_comparison(c, "A" * 43, "child", "2026-12-21", now)
                self.assertTrue(all(i["deltaPoints"] is None for i in no_baseline["items"]))
                with self.assertRaises(PermissionError):
                    category_comparison(c, "B" * 43, "child", "2026-12-28", now)
                with self.assertRaises(ValueError):
                    category_comparison(c, "A" * 43, "child", "2026-12-29", now)
                from fastapi.testclient import TestClient
                from app.main import app
                url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + schema)
                with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
                    path = "/v1/children/child/category-comparison?week=2026-12-28"
                    self.assertEqual(client.get(path).status_code, 401)
                    self.assertEqual(client.get(path, headers={"Authorization": "Bearer " + "B" * 43}).status_code, 403)
                    self.assertEqual(client.get(path + "&week=2026-12-21",
                        headers={"Authorization": "Bearer " + "A" * 43}).status_code, 400)
            finally:
                c.execute("ROLLBACK")
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
