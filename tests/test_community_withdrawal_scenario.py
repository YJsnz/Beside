"""Two classrooms and independent families, with real sessions and PostgreSQL."""

import hashlib
import os
from pathlib import Path
import sys
import unittest

import test_community_teacher_materials as fixture_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.auth import passwords, sessions
from app.catalog.manifest_access import ManifestNotFound
from app.community.class_publications import publish_class_draft, read_class_display
from app.community.drafts import read_draft, save_draft
from app.community.materials import ShareReview, pending_board_reviews, publish_material
from app.community.privacy import PrivacyReview
from app.community.replay_materials import select_replay_materials
from app.community.share_intake import record_share_intent
from app.community.teacher_materials import teacher_materials
from app.consents.class_sharing import set_permission


@unittest.skipUnless(os.environ.get("BESIDE_TEST_DATABASE_URL"), "需要隔离 PostgreSQL")
class WithdrawalScenarioTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture_module.TeacherMaterialTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.conn = self.fixture.conn
        for name in ("053_community_drafts.sql", "054_community_publications.sql"):
            self.conn.execute((Path("software/server/db") / name).read_text(encoding="utf8"), prepare=False)
        self.source = self.fixture.fixture

    def login_account(self, account, application):
        subject = self.conn.execute("SELECT auth_subject FROM accounts WHERE id=%s", (account,)).fetchone()[0]
        password = "synthetic scenario password"
        passwords.set_account_password(self.conn, subject, password)
        return subject, password, sessions.login(self.conn, application, subject, password).token

    def test_withdrawal_survives_old_links_and_new_login(self):
        other = self.source.fixture._setup_context()
        assignment = self.source.fixture._insert_assignment(other, self.source.pack)
        for purpose in ("memory_replay", "class_board"):
            self.source.fixture._insert_class_grant(assignment["enrollment_id"], other["child_id"], assignment["class_id"],
                purpose, given_by=other["guardian_account_id"], expires_delta=None)
        intent, _ = record_share_intent(self.conn, other["principal"], source_event_id="other-class",
            profile_id=other["profile_id"], pack_id=self.source.pack, segment_id="seg-1",
            assignment_id=assignment["assignment_id"],
            grant_id=self.conn.execute("SELECT id FROM class_grants WHERE enrollment_id=%s AND purpose='memory_replay'",
                                      (assignment["enrollment_id"],)).fetchone()[0],
            kind="idea", child_confirmed=True, simulated=False, idea_text="我想画小船。")
        text = "纸船是什么颜色的？"
        review = ShareReview(intent, PrivacyReview("other-review", hashlib.sha256(text.encode()).hexdigest(), True), "故事情节")
        other_publication = publish_material(self.conn, intent, text, review)
        _, _, other_teacher = self.login_account(assignment["teacher_account_id"], "teacher")
        guardian_subject, guardian_password, guardian = self.login_account(
            self.source.source["guardian_account_id"], "parent")
        teacher_subject = self.conn.execute("SELECT auth_subject FROM accounts WHERE id=%s",
            (self.source.assignment["teacher_account_id"],)).fetchone()[0]
        self.assertEqual([m["id"] for m in teacher_materials(self.conn, other_teacher, assignment["class_id"])], [other_publication])
        with self.assertRaises(PermissionError):
            teacher_materials(self.conn, other_teacher, self.fixture.class_id)
        save_draft(self.conn, self.fixture.token, self.fixture.class_id, expected_revision=0, introduction="一起读",
                   items=[{"id": self.source.publication, "guidance": "先读"}])
        publish_class_draft(self.conn, self.fixture.token, self.fixture.class_id, 1)
        self.assertEqual(len(self.source.lookup()), 1)
        pending, _ = record_share_intent(self.conn, self.source.source["principal"], source_event_id="pending-scenario",
            profile_id=self.source.source["profile_id"], pack_id=self.source.pack, segment_id="seg-1",
            assignment_id=self.source.assignment["assignment_id"], grant_id=self.source.source_grant,
            kind="idea", child_confirmed=True, simulated=False, idea_text="我想画图。")
        self.assertIn(pending, pending_board_reviews(self.conn))
        set_permission(self.conn, guardian, self.source.assignment["enrollment_id"], "memory_replay", False, self.source.source_grant)
        self.assertTrue(sessions.revoke_session(self.conn, "teacher", self.fixture.token))
        self.assertTrue(sessions.revoke_session(self.conn, "parent", guardian))
        teacher = sessions.login(self.conn, "teacher", teacher_subject, "synthetic teacher test password").token
        guardian = sessions.login(self.conn, "parent", guardian_subject, guardian_password).token
        set_permission(self.conn, guardian, self.source.assignment["enrollment_id"], "memory_replay", True, None)
        self.assertEqual(self.source.lookup(publication_id=self.source.publication), [])
        with self.assertRaises(PermissionError):
            record_share_intent(self.conn, self.source.source["principal"], source_event_id="event-1",
                profile_id=self.source.source["profile_id"], pack_id=self.source.pack, segment_id="seg-1",
                assignment_id=self.source.assignment["assignment_id"], grant_id=self.source.source_grant,
                kind="idea", child_confirmed=True, simulated=False, idea_text="我想折一只船。")
        self.assertEqual(teacher_materials(self.conn, teacher, self.fixture.class_id), [])
        self.assertNotIn(pending, pending_board_reviews(self.conn))
        self.assertIsNone(read_draft(self.conn, teacher, self.fixture.class_id)["items"][0]["material"])
        self.assertEqual(read_class_display(self.conn, teacher, self.fixture.class_id)["items"], [{"material": None, "guidance": ""}])
        self.assertEqual([m["id"] for m in teacher_materials(self.conn, other_teacher, assignment["class_id"])], [other_publication])
        with self.assertRaises(ManifestNotFound):
            select_replay_materials(self.conn, other["principal"], **self.source.fields)
