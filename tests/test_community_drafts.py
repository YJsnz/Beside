"""Draft ordering, revisions and live permission checks in PostgreSQL."""

import os
import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
import test_community_teacher_materials as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.drafts import DraftConflict, read_draft, save_draft
from app.community.draft_routes import router
from app.community.materials import revoke_material
from app.community.materials import ShareReview, publish_material
from app.community.privacy import PrivacyReview
from app.community.share_intake import record_share_intent


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class CommunityDraftTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.TeacherMaterialTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        self.conn.execute(Path("software/server/db/053_community_drafts.sql").read_text(encoding="utf8"), prepare=False)
        self.token = self.fixture.token
        self.class_id = self.fixture.class_id
        self.publication = self.fixture.fixture.publication
        self.fields = {"expected_revision": 0, "introduction": "一起想一想", "items": [
            {"id": self.publication, "guidance": "先读一读"}]}

    def test_save_reopen_conflict_and_revoke(self):
        self.assertEqual(read_draft(self.conn, self.token, self.class_id)["revision"], 0)
        self.assertEqual(save_draft(self.conn, self.token, self.class_id, **self.fields), {"revision": 1})
        draft = read_draft(self.conn, self.token, self.class_id)
        self.assertEqual(draft["introduction"], self.fields["introduction"])
        self.assertEqual(draft["items"][0]["id"], self.publication)
        self.assertEqual(draft["items"][0]["guidance"], "先读一读")
        with self.assertRaises(DraftConflict):
            save_draft(self.conn, self.token, self.class_id, **self.fields)
        with self.assertRaises(ValueError):
            save_draft(self.conn, self.token, self.class_id, **dict(self.fields, items=self.fields["items"] * 2))
        revoke_material(self.conn, self.publication)
        self.assertIsNone(read_draft(self.conn, self.token, self.class_id)["items"][0]["material"])
        with self.assertRaises(PermissionError):
            save_draft(self.conn, self.token, self.class_id, **dict(self.fields, expected_revision=1))
        self.conn.execute("UPDATE teaching SET ended_at=now() WHERE class_id=%s", (self.class_id,))
        with self.assertRaises(PermissionError):
            read_draft(self.conn, self.token, self.class_id)

    def test_http_conflict_and_class_isolation(self):
        app = FastAPI()
        app.include_router(router)
        url = make_conninfo(self.fixture.fixture.fixture.url, options=f"-c search_path={self.fixture.fixture.fixture.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = f"/v1/teacher/classes/{self.class_id}/community-draft"
            auth = {"Authorization": "Bearer " + self.token}
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.put(path, headers=auth, json=self.fields).status_code, 200)
            self.assertEqual(client.put(path, headers=auth, json=self.fields).status_code, 409)
            self.assertEqual(client.get("/v1/teacher/classes/other/community-draft", headers=auth).status_code, 403)
            self.assertEqual(client.get(path, headers=auth).headers["cache-control"], "no-store")

    def test_order_and_guidance_survive_revision(self):
        source = self.fixture.fixture
        intent, _ = record_share_intent(self.conn, source.source["principal"], source_event_id="second",
            profile_id=source.source["profile_id"], pack_id=source.pack, segment_id="seg-2",
            assignment_id=source.assignment["assignment_id"], grant_id=source.source_grant,
            kind="idea", child_confirmed=True, simulated=False, idea_text="我想画一画。")
        text = "我们来画纸船。"
        review = ShareReview(intent, PrivacyReview("review-2", hashlib.sha256(text.encode()).hexdigest(), True), "表达想法")
        second = publish_material(self.conn, intent, text, review)
        fields = dict(self.fields, items=[{"id": second, "guidance": "先画图"}, {"id": self.publication, "guidance": "再讨论"}])
        save_draft(self.conn, self.token, self.class_id, **fields)
        items = read_draft(self.conn, self.token, self.class_id)["items"]
        self.assertEqual([(item["id"], item["guidance"]) for item in items], [(second, "先画图"), (self.publication, "再讨论")])
