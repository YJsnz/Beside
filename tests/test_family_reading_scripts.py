"""R07-01 source, authorization and HTTP tests against isolated PostgreSQL."""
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
from app.family_interaction.scripts import reading_script
from app.ai.reader_qa.reviewed_knowledge import publish_reviewed_knowledge
from app.auth.passwords import hash_password


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class FamilyReadingScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = psycopg.connect(os.environ["BESIDE_TEST_DATABASE_URL"], autocommit=True)
        cls.schema = "test_family_script_" + uuid.uuid4().hex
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

    def test_source_scoping_and_http(self):
        c = self.conn
        c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('p','p'),('other','other')")
        password = hash_password("test-password")
        for account, token in (("p", "A"*43), ("other", "B"*43)):
            c.execute("""INSERT INTO account_password_credentials
                (id,account_id,algorithm,iterations,salt,password_digest)
                VALUES (%s,%s,'pbkdf2_sha256',600000,%s,%s)""",
                (account, account, password.salt, password.password_digest))
            c.execute("""INSERT INTO app_sessions(id,account_id,password_credential_id,application,token_digest,expires_at)
                VALUES (%s,%s,%s,'parent',%s,now()+interval '1 hour')""",
                (account, account, account, hashlib.sha256(token.encode()).hexdigest()))
        c.execute("INSERT INTO families VALUES ('f','家庭'),('other-f','其他家庭')")
        c.execute("INSERT INTO family_members(id,family_id,account_id) VALUES ('m','f','p'),('om','other-f','other')")
        c.execute("INSERT INTO children VALUES ('c','f','孩子'),('oc','other-f','其他孩子')")
        c.execute("INSERT INTO child_access VALUES ('m','c','f','guardian'),('om','oc','other-f','guardian')")
        manifest = json.dumps({"title": "纸船", "bookId": "b", "editionId": "e", "packRevision": 1,
            "segments": [{"segmentId": "s1", "page": 1, "text": "纸船漂向荷叶。"},
                         {"segmentId": "s2", "page": 2, "text": "小船停了下来。"}]},
            ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(manifest).hexdigest()
        c.execute("INSERT INTO story_packs VALUES ('pack','b','e',1,%s)", (digest,))
        c.execute("""INSERT INTO story_pack_publications
            (pack_id,manifest_bytes,manifest_sha256,visibility,family_id,review_reference,expires_at)
            VALUES ('pack',%s,%s,'family','f','review',now()+interval '1 day')""", (manifest, digest))
        publish_reviewed_knowledge(c, "k1", "pack", "s1", "纸船漂向荷叶。", "荷叶",
                                   "荷叶旁边。", ["纸船漂向哪里"], "review")
        result = reading_script(c, "A"*43, "c", "pack", ["s1", "s2"])
        self.assertEqual([(x["page"], x["knowledgeId"]) for x in result["items"]], [(1, "k1"), (2, None)])
        self.assertEqual(result["items"][0]["hint"], "荷叶")
        self.assertEqual(result["items"][1]["referenceAnswer"], "小船停了下来。")
        for token, child in (("B"*43, "c"), ("B"*43, "oc")):
            with self.assertRaises(PermissionError):
                reading_script(c, token, child, "pack", ["s1"])
        for segments in ([], ["s2", "s1"], ["s1", "s1"], ["missing"]):
            with self.assertRaises(ValueError):
                reading_script(c, "A"*43, "c", "pack", segments)
        c.execute("UPDATE reviewed_reader_knowledge SET revoked_at=now() WHERE id='k1'")
        self.assertIsNone(reading_script(c, "A"*43, "c", "pack", ["s1"])["items"][0]["knowledgeId"])
        from fastapi.testclient import TestClient
        from app.main import app
        url = make_conninfo(os.environ["BESIDE_TEST_DATABASE_URL"], options="-c search_path=" + self.schema)
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = "/v1/children/c/family-reading/script"
            body = {"packId": "pack", "segmentIds": ["s2"]}
            self.assertEqual(client.post(path, json=body).status_code, 401)
            response = client.post(path, json=body, headers={"Authorization": "Bearer " + "A"*43})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.json()["items"][0]["segmentId"], "s2")
