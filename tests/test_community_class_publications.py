"""Publication snapshots and live permission rechecks in PostgreSQL."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import psycopg

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
import test_community_drafts as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.class_publications import publish_class_draft, read_class_display
from app.community.drafts import DraftConflict, save_draft
from app.community.materials import revoke_material
from app.community.publication_routes import router


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class ClassPublicationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.CommunityDraftTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn, self.token, self.class_id = self.fixture.conn, self.fixture.token, self.fixture.class_id
        self.conn.execute(Path("software/server/db/054_community_publications.sql").read_text(encoding="utf8"), prepare=False)

    def test_publish_snapshot_and_recheck_on_display(self):
        self.assertEqual(read_class_display(self.conn, self.token, self.class_id)["version"], 0)
        save_draft(self.conn, self.token, self.class_id, **self.fixture.fields)
        first = publish_class_draft(self.conn, self.token, self.class_id, 1)
        self.assertEqual(publish_class_draft(self.conn, self.token, self.class_id, 1), first)
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("INSERT INTO community_class_publication_items VALUES (%s,1,%s,'追加')", (first["id"], self.fixture.publication))
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("UPDATE community_class_publications SET introduction='changed' WHERE id=%s", (first["id"],))
        display = read_class_display(self.conn, self.token, self.class_id)
        self.assertEqual(display["items"][0]["guidance"], "先读一读")
        save_draft(self.conn, self.token, self.class_id, **dict(self.fixture.fields, expected_revision=1, introduction="新的开场"))
        self.assertEqual(read_class_display(self.conn, self.token, self.class_id)["introduction"], "一起想一想")
        with self.assertRaises(DraftConflict):
            publish_class_draft(self.conn, self.token, self.class_id, 1)
        revoke_material(self.conn, self.fixture.publication)
        display = read_class_display(self.conn, self.token, self.class_id)
        self.assertEqual(display["items"], [{"material": None, "guidance": ""}])
        with self.assertRaises(PermissionError):
            publish_class_draft(self.conn, self.token, self.class_id, 2)

    def test_http_authorization_and_revision(self):
        save_draft(self.conn, self.token, self.class_id, **self.fixture.fields)
        app = FastAPI()
        app.include_router(router)
        base = self.fixture.fixture.fixture.fixture
        url = make_conninfo(base.url, options=f"-c search_path={base.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = f"/v1/teacher/classes/{self.class_id}/community-publication"
            auth = {"Authorization": "Bearer " + self.token}
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.post(path, headers=auth, json={"expected_revision": 2}).status_code, 409)
            self.assertEqual(client.post(path, headers=auth, json={"expected_revision": 1}).status_code, 200)
            response = client.get(path, headers=auth)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-store")
