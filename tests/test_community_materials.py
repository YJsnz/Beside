"""Review, immutable publication and revocation against PostgreSQL."""

import hashlib
import os
from pathlib import Path
import sys
import unittest

import psycopg
import test_question_intake as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.community.materials import ShareReview, publish_material, review_source, revoke_material
from app.community.privacy import PrivacyReview
from app.community.share_intake import record_share_intent


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class CommunityMaterialTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.QuestionIntakeIntegrationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        for name in ("050_community_share_intents.sql", "051_community_material_publications.sql", "055_community_memory_links.sql", "056_community_board_consent.sql"):
            self.conn.execute((Path("software/server/db") / name).read_text(encoding="utf8"), prepare=False)
        self.context, self.pack, self.assignment = self.fixture._setup_assignment_pack(segment_ids=("seg-1", "seg-2"))
        self.grant = self.fixture._insert_class_grant(self.assignment["enrollment_id"], self.context["child_id"],
            self.assignment["class_id"], "memory_replay", given_by=self.context["guardian_account_id"], expires_delta=None)
        self.intent, _ = record_share_intent(self.conn, self.context["principal"], source_event_id="event-1",
            profile_id=self.context["profile_id"], pack_id=self.pack, segment_id="seg-1",
            assignment_id=self.assignment["assignment_id"], grant_id=self.grant, kind="idea",
            child_confirmed=True, simulated=False, idea_text="我想折一只船。")
        self.text = "纸船为什么会漂走？"

    def review(self, text=None, reference="review-1", intent=None, topic="故事情节"):
        digest = hashlib.sha256((text or self.text).encode()).hexdigest()
        return ShareReview(intent or self.intent, PrivacyReview(reference, digest, True), topic)

    def test_review_binding_revocation_and_history(self):
        source = review_source(self.conn, self.intent)
        self.assertEqual(source["text"], "我想折一只船。")
        with self.assertRaises(ValueError):
            publish_material(self.conn, self.intent, self.text, self.review(intent="other"))
        with self.assertRaises(ValueError):
            publish_material(self.conn, self.intent, self.text + "再问", self.review())
        with self.assertRaises(ValueError):
            publish_material(self.conn, self.intent, self.text, self.review(topic="性格"))
        publication = publish_material(self.conn, self.intent, self.text, self.review())
        self.assertEqual(publish_material(self.conn, self.intent, self.text, self.review()), publication)
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("UPDATE community_material_publications SET text_body='changed' WHERE id=%s", (publication,))
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.conn.execute("DELETE FROM community_material_publications WHERE id=%s", (publication,))
        self.assertTrue(revoke_material(self.conn, publication))
        self.assertTrue(revoke_material(self.conn, publication))
        with self.assertRaises(ValueError):
            publish_material(self.conn, self.intent, self.text, self.review())
        replacement = publish_material(self.conn, self.intent, self.text, self.review(reference="review-2"))
        self.assertNotEqual(publication, replacement)
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (self.grant,))
        with self.assertRaises(PermissionError):
            review_source(self.conn, self.intent)
        with self.assertRaises(PermissionError):
            publish_material(self.conn, self.intent, self.text, self.review(reference="review-3"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM community_material_publications WHERE intent_id=%s",
            (self.intent,)).fetchone()[0], 2)

    def test_identity_and_audio_rejected(self):
        source = review_source(self.conn, self.intent)
        for text in (source["identifiers"][0] + "的问题", "录音 test.wav", "孩子性格内向"):
            with self.assertRaises(ValueError):
                publish_material(self.conn, self.intent, text, self.review(text))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM community_material_publications").fetchone()[0], 0)
