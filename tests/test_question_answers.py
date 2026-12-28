"""Isolated PostgreSQL and HTTP tests for authorized answer proposals."""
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
from app.auth.passwords import hash_password
from app.questions.answers import question_inbox, submit_answer


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class QuestionAnswerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True)
        cls.schema = "test_answers_" + uuid.uuid4().hex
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

    def test_parent_evidence_and_http(self):
        c = self.conn
        password = hash_password("test-password")
        c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('other','other')")
        for account, token in [("p", "A"*43), ("other", "B"*43)]:
            c.execute("""INSERT INTO account_password_credentials
                (id,account_id,algorithm,iterations,salt,password_digest)
                VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                (account, account, password.salt, password.password_digest))
            c.execute("""INSERT INTO app_sessions
                (id,account_id,password_credential_id,application,token_digest,expires_at)
                VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
        c.execute("INSERT INTO families VALUES ('f','Family')")
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p')")
        c.execute("INSERT INTO children VALUES ('c','f','Child')")
        c.execute("INSERT INTO child_access VALUES ('m','c','f','guardian')")
        c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('d','boot')")
        c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('b','d','f')")
        c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','b','c','f')")
        manifest = json.dumps({"title": "Book", "segments": [{"segmentId": "s1", "page": 1,
            "text": "纸船漂向荷叶旁边。"}]}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(manifest).hexdigest()
        c.execute("INSERT INTO story_packs VALUES ('pack','book','edition',1,%s)", (digest,))
        c.execute("""INSERT INTO story_pack_publications
            (pack_id,manifest_bytes,manifest_sha256,visibility,review_reference,expires_at)
            VALUES ('pack',%s,%s,'public','test',now()+interval '1 day')""", (manifest, digest))
        c.execute("""INSERT INTO question_requests
            (id,device_id,source_event_id,profile_id,child_id,family_id,pack_id,segment_id,question_text)
            VALUES ('q','d','event','profile','c','f','pack','s1','纸船漂向哪里')""")
        self.assertEqual(question_inbox(c, "parent", "A"*43)["items"][0]["page"], 1)
        self.assertEqual(question_inbox(c, "parent", "B"*43)["items"], [])
        with self.assertRaises(PermissionError):
            submit_answer(c, "parent", "B"*43, "q", 0, "荷叶旁", "荷叶旁边")
        with self.assertRaises(ValueError):
            submit_answer(c, "parent", "A"*43, "q", 0, "荷叶旁", "海边")
        from fastapi.testclient import TestClient
        from app.main import app
        url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + self.schema)
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            headers = {"Authorization": "Bearer " + "A"*43}
            path = "/v1/app/parent/questions/q/drafts"
            body = {"expectedRevision": 0, "answer": "漂向荷叶旁边。", "quote": "荷叶旁边"}
            self.assertEqual(client.post(path, headers=headers, json=body).json()["status"], "pending")
            self.assertEqual(client.post(path, headers=headers, json=body).status_code, 409)
            self.assertEqual(client.get("/v1/app/teacher/questions", headers=headers).status_code, 401)
        self.assertEqual(c.execute("SELECT count(*) FROM reviewed_reader_knowledge").fetchone()[0], 0)
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m2','f','other')")
        c.execute("INSERT INTO child_access VALUES ('m2','c','f','guardian')")
        c.execute("DELETE FROM child_access WHERE member_id='m'")
        self.assertEqual(question_inbox(c, "parent", "A"*43)["items"], [])
        with self.assertRaises(PermissionError):
            submit_answer(c, "parent", "A"*43, "q", 1, "荷叶旁", "荷叶旁边")
