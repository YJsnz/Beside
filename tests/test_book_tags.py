"""Family sticker binding against an isolated PostgreSQL schema."""
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

sys.path.insert(0, str(Path("software/server").resolve()))


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class BookTagTests(unittest.TestCase):
    def setUp(self):
        self.base = os.environ["BESIDE_TEST_DATABASE_URL"]
        self.schema = "test_book_tags_" + uuid.uuid4().hex
        self.conn = psycopg.connect(self.base, autocommit=True)
        self.conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        self.addCleanup(self.cleanup_schema)
        self.conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
        for path in sorted(Path("software/server/db").glob("*.sql")):
            self.conn.execute(path.read_text(encoding="utf8"), prepare=False)
        c = self.conn
        c.execute("INSERT INTO accounts(id,auth_subject) VALUES ('parent','parent'),('other','other')")
        c.execute("INSERT INTO families VALUES ('family','家庭'),('other-family','其他家庭')")
        c.execute("""INSERT INTO family_members(id,family_id,account_id,is_admin)
            VALUES ('member','family','parent',true),('other-member','other-family','other',true)""")
        c.execute("""INSERT INTO account_password_credentials
            (id,account_id,algorithm,iterations,salt,password_digest)
            VALUES ('cred','parent','pbkdf2_sha256',600000,%s,%s)""", (bytes(16), bytes(32)))
        c.execute("""INSERT INTO app_sessions(id,account_id,password_credential_id,application,token_digest,expires_at)
            VALUES ('session','parent','cred','parent',%s,now()+interval '1 hour')""",
            (hashlib.sha256(("A" * 43).encode()).hexdigest(),))
        for pack, edition, visibility, family in (("p1", "ed1", "public", None),
                ("p2", "ed2", "public", None), ("private", "ed3", "family", "other-family")):
            raw = json.dumps({"title": pack, "bookId": "book", "editionId": edition, "packRevision": 1,
                              "segments": [{"segmentId": "s", "page": 1, "text": "纸船。"}]},
                             ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            digest = hashlib.sha256(raw).hexdigest()
            c.execute("INSERT INTO story_packs VALUES (%s,'book',%s,1,%s)", (pack, edition, digest))
            c.execute("""INSERT INTO story_pack_publications
                (pack_id,manifest_bytes,manifest_sha256,visibility,family_id,review_reference,expires_at)
                VALUES (%s,%s,%s,%s,%s,'review',now()+interval '1 day')""",
                (pack, raw, digest, visibility, family))
        self.url = make_conninfo(self.base, options="-c search_path=" + self.schema)

    def cleanup_schema(self):
        self.conn.execute("ROLLBACK")
        self.conn.execute("SET search_path TO public")
        self.conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.conn.close()

    def test_preview_confirm_replace_and_replay(self):
        from app.catalog import book_tags
        token, uid = "A" * 43, "01020304"
        self.assertIsNone(book_tags.preview(self.conn, token, "family", uid, "p1")["previous"])
        self.assertEqual(book_tags.bind(self.conn, token, "family", uid, "p1", 0)["revision"], 1)
        self.assertEqual(book_tags.bind(self.conn, token, "family", uid.upper(), "p1", 0)["revision"], 1)
        preview = book_tags.preview(self.conn, token, "family", uid, "p2")
        self.assertEqual(preview["previous"]["editionId"], "ed1")
        self.assertEqual(preview["target"]["editionId"], "ed2")
        with self.assertRaises(RuntimeError):
            book_tags.bind(self.conn, token, "family", uid, "p2", 0)
        self.assertEqual(book_tags.bind(self.conn, token, "family", uid, "p2", 1)["revision"], 2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM family_book_tags").fetchone()[0], 1)
        self.assertNotEqual(self.conn.execute("SELECT uid_digest FROM family_book_tags").fetchone()[0], uid)

    def test_permissions_and_invalid_uid(self):
        from app.catalog import book_tags
        with self.assertRaises(PermissionError):
            book_tags.preview(self.conn, "A" * 43, "other-family", "01020304", "p1")
        with self.assertRaises(PermissionError):
            book_tags.preview(self.conn, "A" * 43, "family", "01020304", "private")
        with self.assertRaises(ValueError):
            book_tags.preview(self.conn, "A" * 43, "family", "01 02", "p1")

    def test_http_preview_and_confirm(self):
        from fastapi.testclient import TestClient
        from app.main import app
        with patch.dict(os.environ, {"DATABASE_URL": self.url}), TestClient(app) as client:
            headers = {"Authorization": "Bearer " + "A" * 43}
            path = "/v1/families/family/book-tags/"
            body = {"uid": "01020304", "packId": "p1"}
            response = client.post(path + "preview", headers=headers, json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
            response = client.post(path + "bind", headers=headers, json={**body, "expectedRevision": 0})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(client.post(path + "bind", headers=headers, json=body).status_code, 400)
            self.assertEqual(client.post(path + "preview", json=body).status_code, 401)

    def test_device_snapshot_scopes_rebind_and_revocation(self):
        from datetime import datetime, timedelta, timezone
        from fastapi.testclient import TestClient
        from app.main import app
        from app.catalog import book_tags
        from app.devices.credentials import issue_device_credential
        from contracts.book_tags import tag_digest
        from device.reader.session.card_registry import CardRegistry
        from device.reader.sync.book_tags import SyncedBookTags
        from device.reader.sync.change_pull import ChangePullClient
        from device.reader.sync.replica import SyncReplica
        from urllib.parse import urlsplit
        from test_question_sync import FakeResponse

        c = self.conn
        c.execute("INSERT INTO children VALUES ('child','family','孩子')")
        c.execute("INSERT INTO devices(id,bootstrap_ref) VALUES ('device','boot')")
        c.execute("INSERT INTO device_bindings(id,device_id,family_id) VALUES ('binding','device','family')")
        c.execute("INSERT INTO device_profiles(id,binding_id,child_id,family_id) VALUES ('profile','binding','child','family')")
        c.execute("INSERT INTO device_pack_grants(id,profile_id,pack_id) VALUES ('g1','profile','p1'),('g2','profile','p2')")
        token = issue_device_credential(c, "device", "binding", expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
        book_tags.bind(c, "A"*43, "family", "01020304", "p1", 0)
        c.execute("""INSERT INTO family_book_tags VALUES ('other-family',%s,'p2',1,'other',now())""",
                  (tag_digest("05060708"),))
        replica = SyncReplica(":memory:", scope="binding")
        self.addCleanup(replica.close)
        registry = SyncedBookTags(CardRegistry(), replica)
        with patch.dict(os.environ, {"DATABASE_URL": self.url}), TestClient(app) as client:
            def transport(method, url, headers, body, timeout):
                parts = urlsplit(url)
                response = client.get(parts.path + ("?" + parts.query if parts.query else ""), headers=headers)
                return FakeResponse(response.status_code, response.content)
            pull = ChangePullClient("https://example.invalid", lambda: token, transport=transport, book_tags=True)
            pull.pull_once(replica)
            self.assertEqual(registry.resolve(bytes.fromhex("01020304")).pack_id, "p1")
            self.assertIsNone(registry.resolve(bytes.fromhex("05060708")))
            book_tags.bind(c, "A"*43, "family", "01020304", "p2", 1)
            pull.pull_once(replica)
            self.assertEqual(registry.resolve(bytes.fromhex("01020304")).edition_id, "ed2")
            c.execute("UPDATE device_pack_grants SET revoked_at=now() WHERE id='g2'")
            pull.pull_once(replica)
            self.assertIsNone(registry.resolve(bytes.fromhex("01020304")))
            self.assertEqual(replica.items("book_tag"), [])
