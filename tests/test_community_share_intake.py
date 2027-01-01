"""Real device authorization and consent checks in an isolated PostgreSQL schema."""

from datetime import timedelta
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

import test_question_intake as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.share_intake import record_share_intent, ShareDenied, ShareConflict
from app.community.share_routes import router


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class CommunityShareTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.QuestionIntakeIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        migration = Path("software/server/db/050_community_share_intents.sql")
        self.conn.execute(migration.read_text(encoding="utf8"), prepare=False)
        for name in ("051_community_material_publications.sql", "056_community_board_consent.sql"):
            self.conn.execute((migration.parent / name).read_text(encoding="utf8"), prepare=False)
        self.context, self.pack, self.assignment = self.fixture._setup_assignment_pack(segment_ids=("seg-1", "seg-2"))
        self.grant = self.fixture._insert_class_grant(self.assignment["enrollment_id"], self.context["child_id"],
            self.assignment["class_id"], "memory_replay", given_by=self.context["guardian_account_id"], expires_delta=None)
        self.fields = {"source_event_id": "event-1", "profile_id": self.context["profile_id"], "pack_id": self.pack,
            "segment_id": "seg-1", "assignment_id": self.assignment["assignment_id"], "grant_id": self.grant,
            "kind": "idea", "child_confirmed": True, "simulated": False, "idea_text": "我想折一只船。"}

    def test_consent_scope_idempotency_and_revocation(self):
        principal = self.context["principal"]
        for changes in ({"child_confirmed": False}, {"simulated": True}, {"segment_id": "missing"},
                        {"grant_id": "unknown"}):
            with self.assertRaises(ShareDenied):
                record_share_intent(self.conn, principal, **dict(self.fields, **changes))
        first, created = record_share_intent(self.conn, principal, **self.fields)
        self.assertTrue(created)
        self.assertEqual(record_share_intent(self.conn, principal, **self.fields), (first, False))
        with self.assertRaises(ShareConflict):
            record_share_intent(self.conn, principal, **dict(self.fields, idea_text="另一想法。"))
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.grant,))
        with self.assertRaises(ShareDenied):
            record_share_intent(self.conn, principal, **self.fields)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM community_share_intents").fetchone()[0], 1)

    def test_question_reference_and_authenticated_http(self):
        question = self.fixture._record(self.context, self.pack, source_event_id="question-1",
            assignment_id=self.assignment["assignment_id"], question_text="为什么纸船漂走了？")
        fields = dict(self.fields, kind="question", question_id=question.question_id)
        del fields["idea_text"]
        app = FastAPI()
        app.include_router(router)
        url = make_conninfo(self.fixture.url, options=f"-c search_path={self.fixture.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = "/v1/reader/community/share-intents"
            self.assertEqual(client.post(path, json=fields).status_code, 401)
            auth = {"Authorization": "Bearer " + self.context["token"]}
            response = client.post(path, headers=auth, json=fields)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["created"])
            replay = client.post(path, headers=auth, json=fields)
            self.assertEqual(replay.json()["intentId"], response.json()["intentId"])
            self.assertFalse(replay.json()["created"])
            wrong = client.post(path, headers=auth, json=dict(fields, segment_id="seg-2"))
            self.assertEqual(wrong.status_code, 403)
