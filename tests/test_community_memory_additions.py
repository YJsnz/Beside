"""Independent consent and idempotency for a position-bound memory addition."""

import hashlib
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
import test_community_replay_materials as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.materials import ShareReview, publish_material, revoke_material
from app.community.memory_additions import record_memory_addition
from app.community.memory_routes import router
from app.community.privacy import PrivacyReview
from app.community.share_intake import record_share_intent, ShareConflict, ShareDenied


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class MemoryAdditionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.CommunityReplayTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        target = self.fixture.target
        self.fields = dict(self.fixture.fields, source_event_id="addition-1", parent_publication_id=self.fixture.publication,
            kind="idea", child_confirmed=True, simulated=False, idea_text="我也想画纸船。")
        self.principal = target["principal"]

    def test_consent_position_retry_and_conflict(self):
        for changes in ({"child_confirmed": False}, {"simulated": True}, {"segment_id": "seg-2"}, {"grant_id": self.fixture.source_grant}):
            with self.assertRaises(PermissionError):
                record_memory_addition(self.conn, self.principal, **dict(self.fields, **changes))
        intent, created = record_memory_addition(self.conn, self.principal, **self.fields)
        self.assertTrue(created)
        self.assertEqual(record_memory_addition(self.conn, self.principal, **self.fields), (intent, False))
        with self.assertRaises(ShareConflict):
            record_memory_addition(self.conn, self.principal, **dict(self.fields, idea_text="另一种想法。"))
        revoke_material(self.conn, self.fixture.publication)
        with self.assertRaises(ShareDenied):
            record_memory_addition(self.conn, self.principal, **self.fields)

    def test_unlinked_event_cannot_be_retroactively_linked(self):
        plain = {key: value for key, value in self.fields.items() if key != "parent_publication_id"}
        record_share_intent(self.conn, self.principal, **plain)
        with self.assertRaises(ShareConflict):
            record_memory_addition(self.conn, self.principal, **self.fields)

    def test_retry_cannot_change_parent(self):
        record_memory_addition(self.conn, self.principal, **self.fields)
        source, assignment = self.fixture.source, self.fixture.assignment
        intent, _ = record_share_intent(self.conn, source["principal"], source_event_id="second-parent",
            profile_id=source["profile_id"], pack_id=self.fixture.pack, segment_id="seg-1",
            assignment_id=assignment["assignment_id"], grant_id=self.fixture.source_grant, kind="idea",
            child_confirmed=True, simulated=False, idea_text="我想折纸船。")
        text = "我们可以折纸船。"
        review = ShareReview(intent, PrivacyReview("second-review", hashlib.sha256(text.encode()).hexdigest(), True), "表达想法")
        other = publish_material(self.conn, intent, text, review)
        with self.assertRaises(ShareConflict):
            record_memory_addition(self.conn, self.principal, **dict(self.fields, parent_publication_id=other))

    def test_authenticated_endpoint(self):
        app = FastAPI()
        app.include_router(router)
        base = self.fixture.fixture
        url = make_conninfo(base.url, options=f"-c search_path={base.schema}")
        with patch.dict(os.environ, {"DATABASE_URL": url}), TestClient(app) as client:
            path = "/v1/reader/community/memory-additions"
            self.assertEqual(client.post(path, json=self.fields).status_code, 401)
            auth = {"Authorization": "Bearer " + self.fixture.target["token"]}
            response = client.post(path, json=self.fields, headers=auth)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["created"])
            self.assertFalse(client.post(path, json=self.fields, headers=auth).json()["created"])
            self.assertEqual(response.headers["cache-control"], "no-store")
