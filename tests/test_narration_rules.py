import hashlib
import json
import os
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.conninfo import make_conninfo
from software.server.app.auth.passwords import hash_password


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class NarrationRulesTests(unittest.TestCase):
    def test_class_rules_and_completed_prerequisites(self):
        base = os.environ["BESIDE_TEST_DATABASE_URL"]
        schema = "narration_test_" + uuid.uuid4().hex
        with psycopg.connect(base, autocommit=True) as c:
            c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                for p in sorted(Path("software/server/db").glob("*.sql")):
                    c.execute(p.read_text(encoding="utf8"), prepare=False)
                pw = hash_password("test-password")
                for account, token in (("teacher", "A"), ("other", "B")):
                    c.execute("INSERT INTO accounts(id,auth_subject) VALUES (%s,%s)", (account, account))
                    c.execute("""INSERT INTO account_password_credentials
                        (id,account_id,algorithm,iterations,salt,password_digest)
                        VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                        (account, account, pw.salt, pw.password_digest))
                    c.execute("""INSERT INTO app_sessions(id,account_id,password_credential_id,application,token_digest,expires_at)
                        VALUES (%s,%s,%s,'teacher',%s,now()+interval '1 hour')""",
                        (account, account, account, hashlib.sha256((token*43).encode()).hexdigest()))
                c.execute("INSERT INTO classrooms(id,name) VALUES ('class','班级')")
                c.execute("INSERT INTO teaching(id,account_id,class_id,role) VALUES ('teach','teacher','class','teacher')")
                for pack in ("basic", "detail", "thinking", "wrong"):
                    manifest = {"bookId": "other" if pack == "wrong" else "book", "editionId": pack,
                                "segments": [{"segmentId": "s1", "page": 1}]}
                    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
                    digest = hashlib.sha256(raw).hexdigest()
                    c.execute("INSERT INTO story_packs VALUES (%s,%s,%s,1,%s)",
                              (pack, manifest["bookId"], pack, digest))
                    c.execute("""INSERT INTO story_pack_publications(pack_id,manifest_bytes,manifest_sha256,
                        visibility,review_reference,expires_at) VALUES (%s,%s,%s,'public','review',now()+interval '1 day')""",
                        (pack, raw, digest))
                c.execute("INSERT INTO families VALUES ('f','家庭')")
                c.execute("INSERT INTO children VALUES ('child','f','孩子')")
                c.execute("INSERT INTO enrollments VALUES ('en','child','class','active')")
                c.execute("INSERT INTO class_grants(id,enrollment_id,child_id,class_id,purpose,given_by) VALUES ('g','en','child','class','task_feedback','teacher')")
                c.execute("INSERT INTO tasks(id,class_id) VALUES ('task','class')")
                c.execute("INSERT INTO task_revisions(task_id,revision,class_id,author_teaching_id,pack_id,rules) VALUES ('task',1,'class','teach','basic','{}')")
                c.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,feedback_grant_id)
                    VALUES ('a','task',1,'basic','class','child','en','g')""")
                import sys
                sys.path.insert(0, str(Path("software/server").resolve()))
                from app.main import app
                from app.assignments.narration_rules import allowed_modes
                from fastapi.testclient import TestClient
                with patch.dict(os.environ, {"DATABASE_URL": make_conninfo(base, options="-c search_path="+schema)}), TestClient(app) as client:
                    auth = {"Authorization": "Bearer "+"A"*43}
                    other = {"Authorization": "Bearer "+"B"*43}
                    path = "/v1/teacher/classes/class/narration-rules"
                    body = dict(detailPackId="detail", thinkingPackId="thinking", detailRequires="basic",
                                thinkingRequires="detail", enabled=True, expectedRevision=0)
                    self.assertEqual(client.get(path, headers=other).status_code, 403)
                    self.assertEqual(client.put(path+"/basic", headers=auth, json=dict(body, detailPackId="wrong")).status_code, 400)
                    result = client.put(path+"/basic", headers=auth, json=body)
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertEqual(client.put(path+"/basic", headers=auth, json=body).status_code, 409)
                    with c.cursor(row_factory=dict_row) as cur:
                        self.assertEqual(allowed_modes(cur, "class", "child", "basic"), {"basic": "basic"})
                        c.execute("UPDATE assignments SET status='completed' WHERE id='a'")
                        self.assertEqual(allowed_modes(cur, "class", "child", "basic"), {"basic": "basic", "detail": "detail"})
                        self.assertEqual(allowed_modes(cur, "class", "other", "basic"), {"basic": "basic"})
                    disabled = client.put(path+"/basic", headers=auth, json=dict(body, enabled=False, expectedRevision=1))
                    self.assertEqual(disabled.status_code, 200, disabled.text)
                    with c.cursor(row_factory=dict_row) as cur:
                        self.assertEqual(allowed_modes(cur, "class", "child", "basic"), {})
            finally:
                c.execute("SET search_path TO public")
                c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
