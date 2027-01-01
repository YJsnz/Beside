"""Teacher session and current teaching relationship gate anonymous views."""

import os
import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
import test_community_replay_materials as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.auth import passwords, sessions
from app.dashboard.service import DashboardUnauthorized
from app.community.teacher_materials import aggregate_teacher_materials, teacher_materials
from app.community.teacher_routes import router
from app.community.materials import ShareReview, publish_material, pending_board_reviews, review_source
from app.community.drafts import read_draft, save_draft
from app.community.class_publications import publish_class_draft, read_class_display
from app.community.privacy import PrivacyReview
from app.community.share_intake import record_share_intent
from app.consents.class_sharing import set_permission


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class TeacherMaterialTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.CommunityReplayTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        self.conn.execute(Path("software/server/db/052_community_suggestions.sql").read_text(encoding="utf8"), prepare=False)
        self.class_id = self.fixture.assignment["class_id"]
        account = self.fixture.assignment["teacher_account_id"]
        subject = self.conn.execute("SELECT auth_subject FROM accounts WHERE id=%s", (account,)).fetchone()[0]
        password = "synthetic teacher test password"
        passwords.set_account_password(self.conn, subject, password)
        self.token = sessions.login(self.conn, "teacher", subject, password).token
        self.parent_token = sessions.login(self.conn, "parent", subject, password).token

    def test_current_teacher_only_and_source_revocation(self):
        result = teacher_materials(self.conn, self.token, self.class_id)
        self.assertEqual(len(result), 1)
        self.assertEqual(set(result[0]), {"id", "kind", "packId", "segmentId", "text", "topic"})
        with self.assertRaises(DashboardUnauthorized):
            teacher_materials(self.conn, self.parent_token, self.class_id)
        with self.assertRaises(PermissionError):
            teacher_materials(self.conn, self.token, "another-class")
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.fixture.source_grant,))
        self.assertEqual(teacher_materials(self.conn, self.token, self.class_id), [])
        self.conn.execute("UPDATE teaching SET ended_at=now() WHERE class_id=%s", (self.class_id,))
        with self.assertRaises(PermissionError):
            teacher_materials(self.conn, self.token, self.class_id)

    def test_http_requires_teacher_and_disables_cache(self):
        app = FastAPI()
        app.include_router(router)
        url = make_conninfo(self.fixture.fixture.url, options=f"-c search_path={self.fixture.fixture.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = f"/v1/teacher/classes/{self.class_id}/community-materials"
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.get(path, headers={"Authorization": "Bearer " + self.parent_token}).status_code, 401)
            response = client.get(path, headers={"Authorization": "Bearer " + self.token})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(len(response.json()["materials"]), 1)

    def test_reviewed_suggestion_uses_same_consent(self):
        source = self.fixture.source
        intent, created = record_share_intent(self.conn, source["principal"], source_event_id="suggestion-1",
            profile_id=source["profile_id"], pack_id=self.fixture.pack, segment_id="seg-2",
            assignment_id=self.fixture.assignment["assignment_id"], grant_id=self.fixture.source_grant,
            kind="suggestion", child_confirmed=True, simulated=False, idea_text="可以画一张图。")
        self.assertTrue(created)
        text = "可以用画画来讲故事。"
        review = ShareReview(intent, PrivacyReview("suggestion-review", hashlib.sha256(text.encode()).hexdigest(), True), "表达想法")
        publication = publish_material(self.conn, intent, text, review)
        items = teacher_materials(self.conn, self.token, self.class_id)
        self.assertEqual(next(item for item in items if item["id"] == publication)["kind"], "suggestion")
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.fixture.source_grant,))
        self.assertEqual(teacher_materials(self.conn, self.token, self.class_id), [])

    def test_aggregate_only_live_material_by_position_and_topic(self):
        result = aggregate_teacher_materials(self.conn, self.token, self.class_id)
        self.assertFalse(result["truncated"])
        self.assertEqual(len(result["groups"]), 1)
        group = result["groups"][0]
        self.assertEqual((group["packId"], group["segmentId"], group["topic"]), (self.fixture.pack, "seg-1", "故事情节"))
        with self.assertRaises(PermissionError):
            aggregate_teacher_materials(self.conn, self.token, "other-class")
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.fixture.source_grant,))
        self.assertEqual(aggregate_teacher_materials(self.conn, self.token, self.class_id)["groups"], [])

    def test_board_consent_is_independent_and_never_reactivated(self):
        for name in ("053_community_drafts.sql", "054_community_publications.sql"):
            self.conn.execute((Path("software/server/db") / name).read_text(encoding="utf8"), prepare=False)
        source = self.fixture.source
        pending, _ = record_share_intent(self.conn, source["principal"], source_event_id="pending-board",
            profile_id=source["profile_id"], pack_id=self.fixture.pack, segment_id="seg-1",
            assignment_id=self.fixture.assignment["assignment_id"], grant_id=self.fixture.source_grant,
            kind="idea", child_confirmed=True, simulated=False, idea_text="我想画一张图。")
        self.assertIn(pending, pending_board_reviews(self.conn))
        self.assertEqual(review_source(self.conn, pending, purpose="class_board")["text"], "我想画一张图。")
        save_draft(self.conn, self.token, self.class_id, expected_revision=0, introduction="一起读",
                   items=[{"id": self.fixture.publication, "guidance": "先读"}])
        publish_class_draft(self.conn, self.token, self.class_id, 1)
        guardian = self.fixture.source["guardian_account_id"]
        subject = self.conn.execute("SELECT auth_subject FROM accounts WHERE id=%s", (guardian,)).fetchone()[0]
        password = "synthetic guardian test password"
        passwords.set_account_password(self.conn, subject, password)
        token = sessions.login(self.conn, "parent", subject, password).token
        enrollment = self.fixture.assignment["enrollment_id"]
        old = self.fixture.board_grant
        set_permission(self.conn, token, enrollment, "class_board", False, old)
        self.assertEqual(teacher_materials(self.conn, self.token, self.class_id), [])
        self.assertNotIn(pending, pending_board_reviews(self.conn))
        with self.assertRaises(PermissionError):
            review_source(self.conn, pending, purpose="class_board")
        self.assertEqual(review_source(self.conn, pending)["text"], "我想画一张图。")
        self.assertIsNone(read_draft(self.conn, self.token, self.class_id)["items"][0]["material"])
        self.assertEqual(read_class_display(self.conn, self.token, self.class_id)["items"],
                         [{"material": None, "guidance": ""}])
        self.assertEqual(len(self.fixture.lookup()), 1)
        set_permission(self.conn, token, enrollment, "class_board", True, None)
        self.assertEqual(teacher_materials(self.conn, self.token, self.class_id), [])
        self.assertNotIn(pending, pending_board_reviews(self.conn))
