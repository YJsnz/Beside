"""A withdrawn ancestor hides every dependent reviewed material."""

import hashlib
import os
from pathlib import Path
import sys
import unittest

import psycopg
from psycopg.rows import dict_row
import test_community_replay_materials as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.materials import ShareReview, publish_material, review_source, revoke_material
from app.community.privacy import PrivacyReview
from app.community.share_intake import record_share_intent
from app.community.drafts import _visible


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class MemoryDependencyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.CommunityReplayTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        target, fields = self.fixture.target, self.fixture.fields
        self.intent, _ = record_share_intent(self.conn, target["principal"], source_event_id="addition-1",
            profile_id=target["profile_id"], pack_id=fields["pack_id"], segment_id=fields["segment_id"],
            assignment_id=fields["assignment_id"], grant_id=fields["grant_id"], kind="idea",
            child_confirmed=True, simulated=False, idea_text="我也想画纸船。")
        self.conn.execute("INSERT INTO community_memory_links VALUES (%s,%s)", (self.intent, self.fixture.publication))
        text = "我们可以画一只纸船。"
        review = ShareReview(self.intent, PrivacyReview("addition-review", hashlib.sha256(text.encode()).hexdigest(), True), "表达想法")
        self.child_publication = publish_material(self.conn, self.intent, text, review)

    def test_parent_publication_revocation_hides_child(self):
        self.assertEqual(review_source(self.conn, self.intent)["text"], "我也想画纸船。")
        revoke_material(self.conn, self.fixture.publication)
        with self.assertRaises(PermissionError):
            review_source(self.conn, self.intent)
        with self.conn.transaction(), self.conn.cursor(row_factory=dict_row) as cur:
            self.assertIsNone(_visible(cur, self.fixture.assignment["class_id"], self.child_publication))
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("DELETE FROM community_memory_links WHERE child_intent_id=%s", (self.intent,))

    def test_parent_consent_revocation_hides_child(self):
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.fixture.source_grant,))
        with self.assertRaises(PermissionError):
            review_source(self.conn, self.intent)

    def test_wrong_position_link_is_never_visible(self):
        target, fields = self.fixture.target, self.fixture.fields
        intent, _ = record_share_intent(self.conn, target["principal"], source_event_id="wrong-position",
            profile_id=target["profile_id"], pack_id=fields["pack_id"], segment_id="seg-2",
            assignment_id=fields["assignment_id"], grant_id=fields["grant_id"], kind="idea",
            child_confirmed=True, simulated=False, idea_text="另一页的想法。")
        self.conn.execute("INSERT INTO community_memory_links VALUES (%s,%s)", (intent, self.fixture.publication))
        with self.assertRaises(PermissionError):
            review_source(self.conn, intent)
