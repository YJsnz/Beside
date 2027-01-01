"""Exercise recipient, source, position and revocation with real authorization rows."""

import hashlib
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
import test_question_intake as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.materials import ShareReview, publish_material, revoke_material
from app.community.privacy import PrivacyReview
from app.community.replay_materials import select_replay_materials
from app.community.replay_routes import router
from app.community.share_intake import record_share_intent


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class CommunityReplayTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.QuestionIntakeIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        for name in ("049_story_pack_segment_mappings.sql", "050_community_share_intents.sql", "051_community_material_publications.sql", "055_community_memory_links.sql", "056_community_board_consent.sql"):
            self.conn.execute((Path("software/server/db") / name).read_text(encoding="utf8"), prepare=False)
        self.source, self.pack, self.assignment = self.fixture._setup_assignment_pack(segment_ids=("seg-1", "seg-2"))
        a = self.assignment
        self.source_grant = self.fixture._insert_class_grant(a["enrollment_id"], self.source["child_id"], a["class_id"],
            "memory_replay", given_by=self.source["guardian_account_id"], expires_delta=None)
        self.board_grant = self.fixture._insert_class_grant(a["enrollment_id"], self.source["child_id"], a["class_id"],
            "class_board", given_by=self.source["guardian_account_id"], expires_delta=None)
        intent, _ = record_share_intent(self.conn, self.source["principal"], source_event_id="event-1",
            profile_id=self.source["profile_id"], pack_id=self.pack, segment_id="seg-1", assignment_id=a["assignment_id"],
            grant_id=self.source_grant, kind="idea", child_confirmed=True, simulated=False, idea_text="我想折一只船。")
        text = "纸船为什么会漂走？"
        review = ShareReview(intent, PrivacyReview("review-1", hashlib.sha256(text.encode()).hexdigest(), True), "故事情节")
        self.publication = publish_material(self.conn, intent, text, review)
        self.intent = intent
        self.target = self.fixture._setup_context()
        enrollment, assignment = str(uuid.uuid4()), str(uuid.uuid4())
        self.conn.execute("INSERT INTO enrollments(id,child_id,class_id,status) VALUES (%s,%s,%s,'active')",
            (enrollment, self.target["child_id"], a["class_id"]))
        feedback = self.fixture._insert_class_grant(enrollment, self.target["child_id"], a["class_id"],
            "task_feedback", given_by=a["teacher_account_id"], expires_delta=None)
        self.conn.execute("""INSERT INTO assignments(id,task_id,revision,pack_id,class_id,child_id,enrollment_id,
            feedback_grant_id,status) VALUES (%s,%s,1,%s,%s,%s,%s,%s,'pending')""",
            (assignment, a["task_id"], self.pack, a["class_id"], self.target["child_id"], enrollment, feedback))
        grant = self.fixture._insert_class_grant(enrollment, self.target["child_id"], a["class_id"],
            "memory_replay", given_by=self.target["guardian_account_id"], expires_delta=None)
        self.fields = dict(profile_id=self.target["profile_id"], pack_id=self.pack, segment_id="seg-1",
                           assignment_id=assignment, grant_id=grant)

    def lookup(self, **changes):
        return select_replay_materials(self.conn, self.target["principal"], **dict(self.fields, **changes))

    def test_authorization_position_and_revocation(self):
        self.assertEqual(self.lookup(), [{"id": self.publication, "kind": "idea", "text": "纸船为什么会漂走？", "topic": "故事情节"}])
        self.assertEqual(self.lookup(segment_id="seg-2"), [])
        with self.assertRaises(PermissionError):
            self.lookup(segment_id="missing")
        with self.assertRaises(PermissionError):
            self.lookup(grant_id=self.source_grant)
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.source_grant,))
        self.assertEqual(self.lookup(), [])
        self.fixture._insert_class_grant(self.assignment["enrollment_id"], self.source["child_id"], self.assignment["class_id"],
            "memory_replay", given_by=self.source["guardian_account_id"], expires_delta=None)
        self.assertEqual(self.lookup(), [])
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.fields["grant_id"],))
        with self.assertRaises(PermissionError):
            self.lookup()

    def test_http_and_publication_revocation(self):
        app = FastAPI()
        app.include_router(router)
        url = make_conninfo(self.fixture.url, options=f"-c search_path={self.fixture.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = "/v1/reader/community/replay-materials"
            self.assertEqual(client.post(path, json=self.fields).status_code, 401)
            auth = {"Authorization": "Bearer " + self.target["token"]}
            response = client.post(path, json=self.fields, headers=auth)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(set(response.json()["materials"][0]), {"id", "kind", "text", "topic"})
            self.assertEqual(client.post(path, json=dict(self.fields, extra=True), headers=auth).status_code, 400)
            self.assertTrue(revoke_material(self.conn, self.publication))
            self.assertEqual(client.post(path, json=self.fields, headers=auth).json(), {"materials": []})

    def test_other_class_and_own_material_are_excluded(self):
        own = dict(profile_id=self.source["profile_id"], pack_id=self.pack, segment_id="seg-1",
                   assignment_id=self.assignment["assignment_id"], grant_id=self.source_grant)
        self.assertEqual(select_replay_materials(self.conn, self.source["principal"], **own), [])
        other = self.fixture._setup_context()
        assignment = self.fixture._insert_assignment(other, self.pack)
        grant = self.fixture._insert_class_grant(assignment["enrollment_id"], other["child_id"], assignment["class_id"],
            "memory_replay", given_by=other["guardian_account_id"], expires_delta=None)
        intent, _ = record_share_intent(self.conn, other["principal"], source_event_id="other-event",
            profile_id=other["profile_id"], pack_id=self.pack, segment_id="seg-1", assignment_id=assignment["assignment_id"],
            grant_id=grant, kind="idea", child_confirmed=True, simulated=False, idea_text="我想画船。")
        text = "船是什么颜色的？"
        review = ShareReview(intent, PrivacyReview("review-other", hashlib.sha256(text.encode()).hexdigest(), True), "故事情节")
        publish_material(self.conn, intent, text, review)
        self.assertEqual([item["id"] for item in self.lookup()], [self.publication])
