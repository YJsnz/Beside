"""Q-01 trusted question persistence and teacher-consent routing tests.

Integration tests run against an isolated temporary PostgreSQL schema built
from migrations 001 through 012 and use only BESIDE_TEST_DATABASE_URL.  The
published pack fixture is created through the real trusted publication service
from a complete canonical StoryPack manifest with a real asset file.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
DB_DIR = SERVER_DIR / "db"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

try:
    import psycopg
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    PSYCOPG_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    psycopg = None
    make_conninfo = None
    dict_row = None
    PSYCOPG_AVAILABLE = False

if PSYCOPG_AVAILABLE:
    try:
        from app.catalog import manifest_access, publications
        from app.devices.credentials import (
            DevicePrincipal,
            authenticate_device,
        )
        from app.questions import intake

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        manifest_access = None
        publications = None
        DevicePrincipal = None
        authenticate_device = None
        intake = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    manifest_access = None
    publications = None
    DevicePrincipal = None
    authenticate_device = None
    intake = None
    SERVER_AVAILABLE = False

MIGRATIONS = (
    "001_core.sql",
    "002_reading_summary.sql",
    "003_device_credentials.sql",
    "004_device_pack_grants.sql",
    "005_reviewed_reader_knowledge.sql",
    "006_app_sessions.sql",
    "007_family_creation.sql",
    "008_pairing_challenges.sql",
    "009_pairing_confirmation.sql",
    "010_device_wipe_requests.sql",
    "011_story_pack_publications.sql",
    "012_question_requests.sql",
    "013_family_plans.sql",
    "014_family_plan_requests.sql",
    "015_question_family_delivery.sql",
    "048_class_narration_rules.sql",
)


def _database_url():
    value = os.environ.get("BESIDE_TEST_DATABASE_URL")
    if value is not None and value.strip():
        return value.strip()
    return None


def _now():
    return datetime.now(timezone.utc)


def _token_digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _connect(url, schema):
    conn = psycopg.connect(url, autocommit=True)
    conn.execute(f'SET search_path TO "{schema}", public')
    return conn


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "psycopg test dependencies are not installed; skipping question intake "
    "validation tests",
)
class QuestionIntakeValidationTests(unittest.TestCase):
    def _valid_arguments(self):
        return {
            "source_event_id": "evt-1",
            "profile_id": "profile-1",
            "pack_id": "pack-1",
            "segment_id": "seg-1",
            "question_text": "Why is the sky blue?",
            "assignment_id": None,
        }

    def test_invalid_ids_and_text_are_rejected_before_db_access(self):
        bad_ids = (
            "",
            "bad id",
            "bad\tid",
            "bad\nid",
            "bad\u00e9id",
            "a" * 129,
            "bad\x00id",
            " ",
            123,
            None,
            ["evt-1"],
        )
        for field in (
            "source_event_id",
            "profile_id",
            "pack_id",
            "segment_id",
        ):
            for value in bad_ids:
                with self.subTest(field=field, value=value):
                    arguments = self._valid_arguments()
                    arguments[field] = value
                    conn = mock.Mock()
                    with self.assertRaises(intake.InvalidQuestionInput):
                        intake.record_question(
                            conn, mock.Mock(), **arguments
                        )
                    conn.transaction.assert_not_called()

        for value in bad_ids:
            if value is None:
                continue
            with self.subTest(field="assignment_id", value=value):
                arguments = self._valid_arguments()
                arguments["assignment_id"] = value
                conn = mock.Mock()
                with self.assertRaises(intake.InvalidQuestionInput):
                    intake.record_question(conn, mock.Mock(), **arguments)
                conn.transaction.assert_not_called()

        bad_texts = (
            "",
            "   ",
            "\t\n",
            "a" * 501,
            "x\x00y",
            "\ud800",
            123,
            None,
            b"bytes",
        )
        for value in bad_texts:
            with self.subTest(field="question_text", value=repr(value)[:30]):
                arguments = self._valid_arguments()
                arguments["question_text"] = value
                conn = mock.Mock()
                with self.assertRaises(intake.InvalidQuestionInput):
                    intake.record_question(conn, mock.Mock(), **arguments)
                conn.transaction.assert_not_called()


@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg test dependencies are not installed; skipping question intake "
    "integration tests",
)
class QuestionIntakeIntegrationTests(unittest.TestCase):
    def setUp(self):
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "q01_" + uuid.uuid4().hex
        try:
            admin = psycopg.connect(url, autocommit=True)
        except Exception as exc:
            self.skipTest(f"PostgreSQL unavailable: {exc}")

        self.addCleanup(self._drop_schema, admin, schema)
        admin.execute(f'CREATE SCHEMA "{schema}"')
        admin.execute(f'SET search_path TO "{schema}", public')
        for migration in MIGRATIONS:
            admin.execute(
                (DB_DIR / migration).read_text(encoding="utf-8")
            )

        self.schema = schema
        self.url = url
        self.admin = admin
        self.conn = _connect(url, schema)
        self.addCleanup(self.conn.close)
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)

    @staticmethod
    def _drop_schema(admin, schema):
        try:
            admin.execute("SET search_path TO public")
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        finally:
            admin.close()

    def _query_one(self, sql, params=()):
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchone()

    def _query_all(self, sql, params=()):
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def _create_account(self, *, disabled=False):
        account_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO accounts (id, auth_subject, disabled_at)
            VALUES (%s, %s, %s)
            """,
            (
                account_id,
                f"user-{uuid.uuid4().hex}",
                _now() if disabled else None,
            ),
        )
        return account_id

    def _create_family(self, label="Question Family"):
        family_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, label),
        )
        return family_id

    def _create_child(self, family_id, nickname="Kid"):
        child_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO children (id, family_id, nickname)
            VALUES (%s, %s, %s)
            """,
            (child_id, family_id, nickname),
        )
        return child_id

    def _create_member(
        self,
        family_id,
        account_id,
        *,
        ended=False,
        is_admin=False,
    ):
        member_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO family_members
                (id, family_id, account_id, is_admin, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                member_id,
                family_id,
                account_id,
                is_admin,
                _now() if ended else None,
            ),
        )
        return member_id

    def _add_child_access(
        self,
        member_id,
        child_id,
        family_id,
        *,
        role="guardian",
    ):
        self.conn.execute(
            """
            INSERT INTO child_access
                (member_id, child_id, family_id, role)
            VALUES (%s, %s, %s, %s)
            """,
            (member_id, child_id, family_id, role),
        )

    def _add_guardian_account(self, family_id, child_id, *, role="guardian"):
        account_id = self._create_account()
        member_id = self._create_member(family_id, account_id)
        self._add_child_access(
            member_id, child_id, family_id, role=role
        )
        return account_id, member_id

    def _create_device(self, state="ready"):
        device_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO devices (id, bootstrap_ref, state)
            VALUES (%s, %s, %s)
            """,
            (device_id, f"boot-{uuid.uuid4().hex}", state),
        )
        return device_id

    def _create_binding(self, device_id, family_id, *, ended=False):
        binding_id = str(uuid.uuid4())
        now = _now()
        self.conn.execute(
            """
            INSERT INTO device_bindings
                (id, device_id, family_id, bound_at, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                binding_id,
                device_id,
                family_id,
                now - timedelta(hours=1),
                now if ended else None,
            ),
        )
        return binding_id

    def _create_profile(
        self,
        binding_id,
        child_id,
        family_id,
        *,
        ended=False,
    ):
        profile_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO device_profiles
                (id, binding_id, child_id, family_id, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                profile_id,
                binding_id,
                child_id,
                family_id,
                _now() if ended else None,
            ),
        )
        return profile_id

    def _create_credential(
        self,
        device_id,
        binding_id,
        *,
        token=None,
        expires_delta=timedelta(hours=1),
        revoked=False,
    ):
        if token is None:
            token = secrets.token_urlsafe(32)
        credential_id = str(uuid.uuid4())
        now = _now()
        self.conn.execute(
            """
            INSERT INTO device_credentials
                (id, device_id, binding_id, token_digest, issued_at,
                 expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                credential_id,
                device_id,
                binding_id,
                _token_digest(token),
                now,
                now + expires_delta,
                now if revoked else None,
            ),
        )
        return token, credential_id

    def _setup_context(
        self,
        *,
        family_id=None,
        child_id=None,
        credential_expires_delta=timedelta(hours=1),
        credential_revoked=False,
        device_state="ready",
        binding_ended=False,
        profile_ended=False,
    ):
        if family_id is None:
            family_id = self._create_family()
        if child_id is None:
            child_id = self._create_child(family_id)
        guardian_account_id, guardian_member_id = self._add_guardian_account(
            family_id, child_id
        )
        device_id = self._create_device(state=device_state)
        binding_id = self._create_binding(
            device_id, family_id, ended=binding_ended
        )
        profile_id = self._create_profile(
            binding_id,
            child_id,
            family_id,
            ended=profile_ended,
        )
        token, credential_id = self._create_credential(
            device_id,
            binding_id,
            expires_delta=credential_expires_delta,
            revoked=credential_revoked,
        )
        principal = DevicePrincipal(
            device_id=device_id,
            binding_id=binding_id,
            credential_id=credential_id,
        )
        return {
            "family_id": family_id,
            "child_id": child_id,
            "guardian_account_id": guardian_account_id,
            "guardian_member_id": guardian_member_id,
            "device_id": device_id,
            "binding_id": binding_id,
            "profile_id": profile_id,
            "token": token,
            "credential_id": credential_id,
            "principal": principal,
        }

    def _publish_pack(
        self,
        *,
        segment_ids=("seg-1",),
        visibility="public",
        family_id=None,
    ):
        asset_bytes = b"q01-fixture-audio-" + uuid.uuid4().bytes
        asset_digest = hashlib.sha256(asset_bytes).hexdigest()
        base = Path(self.tempdir.name) / (
            "pack-" + uuid.uuid4().hex
        )
        asset_root = base / "assets"
        (asset_root / "audio").mkdir(parents=True)
        (asset_root / "audio" / "a.bin").write_bytes(asset_bytes)

        manifest = {
            "manifestVersion": 1,
            "bookId": "book-" + uuid.uuid4().hex,
            "editionId": "edition-" + uuid.uuid4().hex,
            "packRevision": 1,
            "language": "en",
            "narrationId": "narrator-1",
            "title": "Q-01 published fixture",
            "rights": {
                "scope": "family" if visibility == "family" else "public",
                "expiresAt": "2099-12-31T23:59:59Z",
                "reviewReference": "q01-review",
            },
            "sources": [
                {"id": "src-1", "provenance": "Q-01 test fixture"}
            ],
            "assets": [
                {
                    "path": "audio/a.bin",
                    "size": len(asset_bytes),
                    "sha256": asset_digest,
                    "durationMs": 100000,
                }
            ],
            "segments": [
                {
                    "segmentId": segment_id,
                    "page": index + 1,
                    "chapterId": "chapter-1",
                    "text": f"Fixture segment text for {segment_id}",
                    "audio": {
                        "asset": "audio/a.bin",
                        "startMs": index * 1000,
                        "endMs": (index + 1) * 1000,
                    },
                    "sourceId": "src-1",
                }
                for index, segment_id in enumerate(segment_ids)
            ],
        }
        manifest_path = base / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False),
            encoding="utf-8",
        )
        return publications.publish_story_pack(
            self.conn,
            manifest_path=manifest_path,
            asset_root=asset_root,
            store_root=base / "store",
            visibility=visibility,
            family_id=family_id,
            review_reference="q01-review",
        )

    def _insert_device_pack_grant(
        self,
        profile_id,
        pack_id,
        *,
        granted_at=None,
        revoked_at=None,
    ):
        grant_id = str(uuid.uuid4())
        if granted_at is None:
            granted_at = _now() - timedelta(minutes=5)
        if revoked_at is True:
            revoked_at = _now() - timedelta(minutes=1)
        elif revoked_at is False:
            revoked_at = None
        self.conn.execute(
            """
            INSERT INTO device_pack_grants
                (id, profile_id, pack_id, granted_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (grant_id, profile_id, pack_id, granted_at, revoked_at),
        )
        return grant_id

    def _insert_class_grant(
        self,
        enrollment_id,
        child_id,
        class_id,
        purpose,
        *,
        given_by,
        granted_delta=timedelta(hours=-2),
        expires_delta=timedelta(hours=1),
        revoked=False,
        revoked_delta=timedelta(minutes=-1),
    ):
        now = _now()
        grant_id = str(uuid.uuid4())
        granted_at = now + granted_delta
        expires_at = (
            None if expires_delta is None else now + expires_delta
        )
        revoked_at = now + revoked_delta if revoked else None
        self.conn.execute(
            """
            INSERT INTO class_grants
                (id, enrollment_id, child_id, class_id, purpose, given_by,
                 granted_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                grant_id,
                enrollment_id,
                child_id,
                class_id,
                purpose,
                given_by,
                granted_at,
                expires_at,
                revoked_at,
            ),
        )
        return grant_id

    def _insert_assignment(
        self,
        context,
        pack_id,
        *,
        assignment_id=None,
        status="pending",
        task_cancelled=False,
        enrollment_status="active",
        feedback_grant_expires_delta=timedelta(hours=1),
        feedback_grant_revoked=False,
    ):
        now = _now()
        teacher_account_id = self._create_account()
        classroom_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO classrooms (id, school_id, name)
            VALUES (%s, NULL, %s)
            """,
            (classroom_id, "Class"),
        )
        teaching_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO teaching (id, account_id, class_id, role, ended_at)
            VALUES (%s, %s, %s, 'lead', NULL)
            """,
            (teaching_id, teacher_account_id, classroom_id),
        )
        task_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO tasks (id, class_id, cancelled_at) VALUES (%s, %s, %s)",
            (task_id, classroom_id, now if task_cancelled else None),
        )
        self.conn.execute(
            """
            INSERT INTO task_revisions
                (task_id, revision, class_id, author_teaching_id, pack_id,
                 rules)
            VALUES (%s, 1, %s, %s, %s, '{}'::jsonb)
            """,
            (task_id, classroom_id, teaching_id, pack_id),
        )
        enrollment_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO enrollments (id, child_id, class_id, status)
            VALUES (%s, %s, %s, %s)
            """,
            (
                enrollment_id,
                context["child_id"],
                classroom_id,
                enrollment_status,
            ),
        )
        feedback_grant_id = self._insert_class_grant(
            enrollment_id,
            context["child_id"],
            classroom_id,
            "task_feedback",
            given_by=teacher_account_id,
            expires_delta=feedback_grant_expires_delta,
            revoked=feedback_grant_revoked,
        )
        if assignment_id is None:
            assignment_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO assignments
                (id, task_id, revision, pack_id, class_id, child_id,
                 enrollment_id, feedback_grant_id, status)
            VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s)
            """,
            (
                assignment_id,
                task_id,
                pack_id,
                classroom_id,
                context["child_id"],
                enrollment_id,
                feedback_grant_id,
                status,
            ),
        )
        return {
            "assignment_id": assignment_id,
            "feedback_grant_id": feedback_grant_id,
            "enrollment_id": enrollment_id,
            "class_id": classroom_id,
            "task_id": task_id,
            "teacher_account_id": teacher_account_id,
        }

    def _record(
        self,
        context,
        pack_id,
        *,
        source_event_id="evt-1",
        segment_id="seg-1",
        question_text="Why is the sky blue?",
        assignment_id=None,
        teacher_grant_id="auto",
        principal=None,
        conn=None,
    ):
        if principal is None:
            principal = context["principal"]
        if conn is None:
            conn = self.conn
        if teacher_grant_id == "auto":
            row = self._query_one("""SELECT g.id FROM assignments a JOIN class_grants g
                ON g.enrollment_id=a.enrollment_id AND g.purpose='question_text' AND g.revoked_at IS NULL
                WHERE a.id=%s""", (assignment_id,)) if assignment_id else None
            teacher_grant_id = row["id"] if row else None
        return intake.record_question(
            conn,
            principal,
            source_event_id=source_event_id,
            profile_id=context["profile_id"],
            pack_id=pack_id,
            segment_id=segment_id,
            question_text=question_text,
            assignment_id=assignment_id,
            teacher_grant_id=teacher_grant_id,
        )

    def _question_count(self, device_id, source_event_id):
        row = self._query_one(
            """
            SELECT count(*) AS count
              FROM question_requests
             WHERE device_id = %s
               AND source_event_id = %s
            """,
            (device_id, source_event_id),
        )
        return row["count"]

    def _delivery_count(self):
        row = self._query_one(
            "SELECT count(*) AS count FROM question_teacher_deliveries"
        )
        return row["count"]

    def _setup_assignment_pack(self, *, segment_ids=("seg-1",)):
        context = self._setup_context()
        pack_id = self._publish_pack(segment_ids=segment_ids)
        assignment = self._insert_assignment(context, pack_id)
        return context, pack_id, assignment

    def test_free_reading_question_stores_derived_context_and_no_audio(self):
        context = self._setup_context()
        pack_id = self._publish_pack(segment_ids=("seg-1", "seg-2"))
        self._insert_device_pack_grant(context["profile_id"], pack_id)

        result = self._record(
            context,
            pack_id,
            source_event_id="evt-free",
            segment_id="seg-2",
            question_text="Why do birds sing?",
        )
        self.assertTrue(result.created)
        self.assertFalse(result.duplicate)
        self.assertIsNone(result.teacher_delivery_id)

        row = self._query_one(
            """
            SELECT *
              FROM question_requests
             WHERE id = %s
            """,
            (result.question_id,),
        )
        self.assertEqual(row["device_id"], context["device_id"])
        self.assertEqual(row["source_event_id"], "evt-free")
        self.assertEqual(row["profile_id"], context["profile_id"])
        self.assertEqual(row["child_id"], context["child_id"])
        self.assertEqual(row["family_id"], context["family_id"])
        self.assertEqual(row["pack_id"], pack_id)
        self.assertEqual(row["segment_id"], "seg-2")
        self.assertIsNone(row["assignment_id"])
        self.assertEqual(row["question_text"], "Why do birds sing?")
        self.assertNotIn("audio", set(row.keys()))
        self.assertEqual(self._delivery_count(), 0)

        # 500 Unicode code points are accepted and stored verbatim.
        boundary_text = "\u00e9" * 500
        boundary = self._record(
            context,
            pack_id,
            source_event_id="evt-boundary",
            segment_id="seg-1",
            question_text=boundary_text,
        )
        row = self._query_one(
            "SELECT question_text FROM question_requests WHERE id = %s",
            (boundary.question_id,),
        )
        self.assertEqual(row["question_text"], boundary_text)

    def test_duplicate_identical_returns_same_id_without_new_delivery(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        question_grant_id = self._insert_class_grant(
            assignment["enrollment_id"],
            context["child_id"],
            assignment["class_id"],
            "question_text",
            given_by=context["guardian_account_id"],
        )

        first = self._record(
            context,
            pack_id,
            source_event_id="evt-dup",
            assignment_id=assignment["assignment_id"],
            question_text="What is a comet?",
        )
        self.assertTrue(first.created)
        self.assertIsNotNone(first.teacher_delivery_id)
        self.assertEqual(self._question_count(context["device_id"], "evt-dup"), 1)
        self.assertEqual(self._delivery_count(), 1)

        second = self._record(
            context,
            pack_id,
            source_event_id="evt-dup",
            assignment_id=assignment["assignment_id"],
            question_text="What is a comet?",
        )
        self.assertFalse(second.created)
        self.assertTrue(second.duplicate)
        self.assertEqual(second.question_id, first.question_id)
        self.assertIsNone(second.teacher_delivery_id)
        self.assertEqual(self._question_count(context["device_id"], "evt-dup"), 1)
        self.assertEqual(self._delivery_count(), 1)
        delivery = self._query_one(
            "SELECT * FROM question_teacher_deliveries WHERE question_id = %s",
            (first.question_id,),
        )
        self.assertEqual(delivery["grant_id"], question_grant_id)

    def test_changed_content_for_same_source_event_conflicts(self):
        context = self._setup_context()
        pack_id = self._publish_pack(segment_ids=("seg-1", "seg-2"))
        self._insert_device_pack_grant(context["profile_id"], pack_id)
        assignment = self._insert_assignment(context, pack_id)

        original = self._record(
            context,
            pack_id,
            source_event_id="evt-conflict",
            segment_id="seg-1",
            question_text="Original question?",
            assignment_id=None,
        )
        self.assertTrue(original.created)

        changes = (
            {"question_text": "Changed question?"},
            {"segment_id": "seg-2"},
            {"assignment_id": assignment["assignment_id"]},
        )
        for change in changes:
            with self.subTest(change=change):
                arguments = {
                    "source_event_id": "evt-conflict",
                    "segment_id": "seg-1",
                    "question_text": "Original question?",
                    "assignment_id": None,
                }
                arguments.update(change)
                with self.assertRaises(intake.QuestionConflict):
                    self._record(context, pack_id, **arguments)
                self.assertEqual(
                    self._question_count(context["device_id"], "evt-conflict"),
                    1,
                )
                self.assertEqual(self._delivery_count(), 0)

        row = self._query_one(
            "SELECT question_text, segment_id, assignment_id "
            "FROM question_requests WHERE id = %s",
            (original.question_id,),
        )
        self.assertEqual(row["question_text"], "Original question?")
        self.assertEqual(row["segment_id"], "seg-1")
        self.assertIsNone(row["assignment_id"])

    def test_invalid_segment_is_rejected_and_leaves_no_question(self):
        context = self._setup_context()
        pack_id = self._publish_pack(segment_ids=("seg-1",))
        self._insert_device_pack_grant(context["profile_id"], pack_id)

        with self.assertRaises(intake.QuestionSegmentNotFound):
            self._record(
                context,
                pack_id,
                source_event_id="evt-bad-segment",
                segment_id="seg-missing",
            )
        self.assertEqual(
            self._question_count(context["device_id"], "evt-bad-segment"), 0
        )
        self.assertEqual(self._delivery_count(), 0)

    def test_expired_and_revoked_credentials_are_rejected(self):
        for label, kwargs in (
            ("expired", {"credential_expires_delta": -timedelta(minutes=5)}),
            ("revoked", {"credential_revoked": True}),
        ):
            with self.subTest(case=label):
                context = self._setup_context(**kwargs)
                pack_id = self._publish_pack()
                self._insert_device_pack_grant(
                    context["profile_id"], pack_id
                )
                with self.assertRaises(
                    manifest_access.ManifestCredentialInvalid
                ):
                    self._record(
                        context,
                        pack_id,
                        source_event_id="evt-bad-credential",
                    )
                self.assertEqual(
                    self._question_count(
                        context["device_id"], "evt-bad-credential"
                    ),
                    0,
                )

        # A credential revoked after authentication is still rejected inside
        # the intake transaction.
        context = self._setup_context()
        pack_id = self._publish_pack()
        self._insert_device_pack_grant(context["profile_id"], pack_id)
        principal = authenticate_device(self.conn, context["token"])
        self.assertIsNotNone(principal)
        self.conn.execute(
            "UPDATE device_credentials SET revoked_at = now() WHERE id = %s",
            (principal.credential_id,),
        )
        with self.assertRaises(manifest_access.ManifestCredentialInvalid):
            self._record(
                context,
                pack_id,
                source_event_id="evt-revoked-after-auth",
                principal=principal,
            )
        self.assertEqual(
            self._question_count(
                context["device_id"], "evt-revoked-after-auth"
            ),
            0,
        )

    def test_expired_or_revoked_access_is_rejected(self):
        context = self._setup_context()
        pack_id = self._publish_pack()
        with self.assertRaises(manifest_access.ManifestNotFound):
            self._record(
                context,
                pack_id,
                source_event_id="evt-no-free-grant",
            )
        self.assertEqual(
            self._question_count(
                context["device_id"], "evt-no-free-grant"
            ),
            0,
        )

        self._insert_device_pack_grant(
            context["profile_id"],
            pack_id,
            granted_at=_now() - timedelta(hours=1),
            revoked_at=True,
        )
        with self.assertRaises(manifest_access.ManifestNotFound):
            self._record(
                context,
                pack_id,
                source_event_id="evt-revoked-free-grant",
            )
        self.assertEqual(
            self._question_count(
                context["device_id"], "evt-revoked-free-grant"
            ),
            0,
        )

        # Invalid assignment access paths never fall back to free reading.
        context2 = self._setup_context()
        pack2 = self._publish_pack()
        self._insert_device_pack_grant(context2["profile_id"], pack2)
        assignment = self._insert_assignment(context2, pack2)
        cases = (
            ("expired-feedback", {"feedback_grant_expires_delta": -timedelta(hours=1)}),
            ("revoked-feedback", {"feedback_grant_revoked": True}),
            ("cancelled-task", {"task_cancelled": True}),
            ("ended-enrollment", {"enrollment_status": "ended"}),
            ("completed", {"status": "completed"}),
        )
        for index, (label, assignment_kwargs) in enumerate(cases):
            with self.subTest(case=label):
                bad_assignment = self._insert_assignment(
                    context2, pack2, **assignment_kwargs
                )
                with self.assertRaises(manifest_access.ManifestNotFound):
                    self._record(
                        context2,
                        pack2,
                        source_event_id=f"evt-bad-access-{index}",
                        assignment_id=bad_assignment["assignment_id"],
                    )
                self.assertEqual(
                    self._question_count(
                        context2["device_id"], f"evt-bad-access-{index}"
                    ),
                    0,
                )

        with self.assertRaises(manifest_access.ManifestNotFound):
            self._record(
                context2,
                pack2,
                source_event_id="evt-unknown-assignment",
                assignment_id=str(uuid.uuid4()),
            )
        self.assertEqual(
            self._question_count(
                context2["device_id"], "evt-unknown-assignment"
            ),
            0,
        )

        # Publication scope and inactive context checks.
        other_family = self._create_family("Other Family")
        other_pack = self._publish_pack(
            visibility="family", family_id=other_family
        )
        self._insert_device_pack_grant(context2["profile_id"], other_pack)
        with self.assertRaises(manifest_access.ManifestNotFound):
            self._record(
                context2,
                other_pack,
                source_event_id="evt-other-family-pack",
            )
        self.assertEqual(
            self._question_count(
                context2["device_id"], "evt-other-family-pack"
            ),
            0,
        )
        self.assertIsNotNone(assignment)

    def test_absent_question_text_grant_creates_family_only_question(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        result = self._record(
            context,
            pack_id,
            source_event_id="evt-family-only",
            assignment_id=assignment["assignment_id"],
        )
        self.assertTrue(result.created)
        self.assertIsNone(result.teacher_delivery_id)
        row = self._query_one(
            """
            SELECT child_id, family_id, assignment_id
              FROM question_requests
             WHERE id = %s
            """,
            (result.question_id,),
        )
        self.assertEqual(row["child_id"], context["child_id"])
        self.assertEqual(row["family_id"], context["family_id"])
        self.assertEqual(row["assignment_id"], assignment["assignment_id"])
        self.assertEqual(self._delivery_count(), 0)

    def test_invalid_and_wrong_guardian_grants_do_not_create_delivery(self):
        cases = (
            "expired",
            "revoked",
            "future",
            "wrong-purpose",
            "companion",
            "other-family-guardian",
            "sibling-only-guardian",
            "ended-member",
            "disabled-account",
        )
        for index, case in enumerate(cases):
            with self.subTest(case=case):
                context, pack_id, assignment = self._setup_assignment_pack()
                account_id = context["guardian_account_id"]

                if case == "expired":
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "question_text",
                        given_by=account_id,
                        expires_delta=-timedelta(minutes=1),
                    )
                elif case == "revoked":
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "question_text",
                        given_by=account_id,
                        revoked=True,
                    )
                elif case == "future":
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "question_text",
                        given_by=account_id,
                        granted_delta=timedelta(hours=1),
                        expires_delta=timedelta(hours=2),
                    )
                elif case == "wrong-purpose":
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "class_board",
                        given_by=account_id,
                    )
                elif case == "companion":
                    companion_id, _ = self._add_guardian_account(
                        context["family_id"],
                        context["child_id"],
                        role="companion",
                    )
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "question_text",
                        given_by=companion_id,
                    )
                elif case == "other-family-guardian":
                    other_family = self._create_family("Other Family")
                    other_child = self._create_child(other_family)
                    other_account, _ = self._add_guardian_account(
                        other_family, other_child
                    )
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "question_text",
                        given_by=other_account,
                    )
                elif case == "sibling-only-guardian":
                    sibling = self._create_child(
                        context["family_id"], "Sibling"
                    )
                    sibling_account, _ = self._add_guardian_account(
                        context["family_id"], sibling
                    )
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "question_text",
                        given_by=sibling_account,
                    )
                elif case == "ended-member":
                    ended_account, ended_member = self._add_guardian_account(
                        context["family_id"], context["child_id"]
                    )
                    self.conn.execute(
                        """
                        UPDATE family_members
                           SET ended_at = now()
                         WHERE id = %s
                        """,
                        (ended_member,),
                    )
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "question_text",
                        given_by=ended_account,
                    )
                else:  # disabled-account
                    disabled_account, _ = self._add_guardian_account(
                        context["family_id"], context["child_id"]
                    )
                    self.conn.execute(
                        """
                        UPDATE accounts
                           SET disabled_at = now()
                         WHERE id = %s
                        """,
                        (disabled_account,),
                    )
                    self._insert_class_grant(
                        assignment["enrollment_id"],
                        context["child_id"],
                        assignment["class_id"],
                        "question_text",
                        given_by=disabled_account,
                    )

                result = self._record(
                    context,
                    pack_id,
                    source_event_id=f"evt-grant-{index}",
                    assignment_id=assignment["assignment_id"],
                )
                self.assertTrue(result.created)
                self.assertIsNone(result.teacher_delivery_id)
                self.assertEqual(self._delivery_count(), 0)

    def test_valid_assignment_with_active_guardian_grant_creates_delivery(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        grant_id = self._insert_class_grant(
            assignment["enrollment_id"],
            context["child_id"],
            assignment["class_id"],
            "question_text",
            given_by=context["guardian_account_id"],
            expires_delta=None,
        )
        result = self._record(
            context,
            pack_id,
            source_event_id="evt-teacher",
            assignment_id=assignment["assignment_id"],
            question_text="Why do leaves change color?",
        )
        self.assertTrue(result.created)
        self.assertIsNotNone(result.teacher_delivery_id)
        delivery = self._query_one(
            """
            SELECT *
              FROM question_teacher_deliveries
             WHERE id = %s
            """,
            (result.teacher_delivery_id,),
        )
        self.assertEqual(delivery["question_id"], result.question_id)
        self.assertEqual(delivery["child_id"], context["child_id"])
        self.assertEqual(delivery["family_id"], context["family_id"])
        self.assertEqual(delivery["pack_id"], pack_id)
        self.assertEqual(delivery["grant_id"], grant_id)
        self.assertEqual(
            delivery["enrollment_id"], assignment["enrollment_id"]
        )
        self.assertEqual(delivery["class_id"], assignment["class_id"])
        self.assertEqual(delivery["purpose"], "question_text")
        self.assertEqual(self._delivery_count(), 1)

    def test_consent_revoked_then_replay_keeps_rows_without_new_delivery(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        grant_id = self._insert_class_grant(
            assignment["enrollment_id"],
            context["child_id"],
            assignment["class_id"],
            "question_text",
            given_by=context["guardian_account_id"],
        )
        first = self._record(
            context,
            pack_id,
            source_event_id="evt-consent",
            assignment_id=assignment["assignment_id"],
        )
        self.assertTrue(first.created)
        self.assertIsNotNone(first.teacher_delivery_id)
        self.assertEqual(self._delivery_count(), 1)

        self.conn.execute(
            "UPDATE class_grants SET revoked_at = now() WHERE id = %s",
            (grant_id,),
        )
        grant_row = self._query_one(
            "SELECT revoked_at FROM class_grants WHERE id = %s",
            (grant_id,),
        )
        self.assertIsNotNone(grant_row["revoked_at"])

        replay = self._record(
            context,
            pack_id,
            source_event_id="evt-consent",
            assignment_id=assignment["assignment_id"],
        )
        self.assertFalse(replay.created)
        self.assertEqual(replay.question_id, first.question_id)
        self.assertIsNone(replay.teacher_delivery_id)
        self.assertEqual(self._delivery_count(), 1)

        # Original question and existing delivery rows remain untouched.
        original_row = self._query_one(
            "SELECT id FROM question_requests WHERE id = %s",
            (first.question_id,),
        )
        self.assertEqual(original_row["id"], first.question_id)
        delivery = self._query_one(
            "SELECT id, grant_id FROM question_teacher_deliveries "
            "WHERE question_id = %s",
            (first.question_id,),
        )
        self.assertEqual(delivery["id"], first.teacher_delivery_id)
        self.assertEqual(delivery["grant_id"], grant_id)

        # A new question after revocation is family-only.
        after_revoke = self._record(
            context,
            pack_id,
            source_event_id="evt-consent-new",
            assignment_id=assignment["assignment_id"],
        )
        self.assertTrue(after_revoke.created)
        self.assertIsNone(after_revoke.teacher_delivery_id)
        self.assertEqual(self._delivery_count(), 1)

    def test_duplicate_never_backfills_delivery_after_consent_granted(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        first = self._record(
            context,
            pack_id,
            source_event_id="evt-backfill",
            assignment_id=assignment["assignment_id"],
        )
        self.assertTrue(first.created)
        self.assertIsNone(first.teacher_delivery_id)
        self.assertEqual(self._delivery_count(), 0)

        self._insert_class_grant(
            assignment["enrollment_id"],
            context["child_id"],
            assignment["class_id"],
            "question_text",
            given_by=context["guardian_account_id"],
        )
        replay = self._record(
            context,
            pack_id,
            source_event_id="evt-backfill",
            assignment_id=assignment["assignment_id"],
        )
        self.assertFalse(replay.created)
        self.assertEqual(replay.question_id, first.question_id)
        self.assertIsNone(replay.teacher_delivery_id)
        self.assertEqual(self._delivery_count(), 0)

        # The newly added consent works for a fresh source event.
        fresh = self._record(
            context,
            pack_id,
            source_event_id="evt-backfill-fresh",
            assignment_id=assignment["assignment_id"],
        )
        self.assertTrue(fresh.created)
        self.assertIsNotNone(fresh.teacher_delivery_id)
        self.assertEqual(self._delivery_count(), 1)

    def test_revoked_capture_grant_cannot_share_after_reauthorization(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        def grant():
            return self._insert_class_grant(assignment["enrollment_id"], context["child_id"],
                assignment["class_id"], "question_text", given_by=context["guardian_account_id"])
        old = grant()
        self.conn.execute("UPDATE class_grants SET revoked_at=now() WHERE id=%s", (old,))
        new = grant()
        stale = self._record(context, pack_id, source_event_id="stale-capture",
            assignment_id=assignment["assignment_id"], teacher_grant_id=old)
        self.assertIsNone(stale.teacher_delivery_id)
        private = self._record(context, pack_id, source_event_id="private-capture",
            assignment_id=assignment["assignment_id"], teacher_grant_id=None)
        self.assertIsNone(private.teacher_delivery_id)
        fresh = self._record(context, pack_id, source_event_id="fresh-capture",
            assignment_id=assignment["assignment_id"], teacher_grant_id=new)
        self.assertIsNotNone(fresh.teacher_delivery_id)

    def test_concurrent_duplicate_requests_create_one_question_and_delivery(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        self._insert_class_grant(
            assignment["enrollment_id"],
            context["child_id"],
            assignment["class_id"],
            "question_text",
            given_by=context["guardian_account_id"],
        )
        connections = [
            _connect(self.url, self.schema),
            _connect(self.url, self.schema),
        ]
        self.addCleanup(lambda: [conn.close() for conn in connections])
        barrier = threading.Barrier(2)

        def worker(index):
            barrier.wait(timeout=10)
            return self._record(
                context,
                pack_id,
                source_event_id="evt-concurrent",
                assignment_id=assignment["assignment_id"],
                question_text="Concurrent question?",
                conn=connections[index],
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker, index) for index in (0, 1)]
            results = [future.result(timeout=30) for future in futures]

        self.assertEqual(results[0].question_id, results[1].question_id)
        self.assertEqual(sum(1 for result in results if result.created), 1)
        self.assertEqual(
            sum(
                1
                for result in results
                if result.teacher_delivery_id is not None
            ),
            1,
        )
        self.assertEqual(
            self._question_count(context["device_id"], "evt-concurrent"), 1
        )
        self.assertEqual(self._delivery_count(), 1)

    def test_concurrent_conflicting_content_creates_one_question(self):
        context = self._setup_context()
        pack_id = self._publish_pack()
        self._insert_device_pack_grant(context["profile_id"], pack_id)
        connections = [
            _connect(self.url, self.schema),
            _connect(self.url, self.schema),
        ]
        self.addCleanup(lambda: [conn.close() for conn in connections])
        barrier = threading.Barrier(2)

        def worker(index, text):
            barrier.wait(timeout=10)
            try:
                result = self._record(
                    context,
                    pack_id,
                    source_event_id="evt-concurrent-conflict",
                    question_text=text,
                    conn=connections[index],
                )
                return ("created", result)
            except intake.QuestionConflict:
                return ("conflict", None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(worker, 0, "First question?"),
                pool.submit(worker, 1, "Second question?"),
            ]
            outcomes = [future.result(timeout=30) for future in futures]

        statuses = sorted(outcome[0] for outcome in outcomes)
        self.assertEqual(statuses, ["conflict", "created"])
        self.assertEqual(
            self._question_count(
                context["device_id"], "evt-concurrent-conflict"
            ),
            1,
        )
        self.assertEqual(self._delivery_count(), 0)

    def test_no_cross_family_references_in_service_or_database(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        other_family = self._create_family("Other Family")
        other_child = self._create_child(other_family, "Other Kid")

        # A question from this device/profile always derives this family and
        # child, regardless of any other family's rows.
        result = self._record(
            context,
            pack_id,
            source_event_id="evt-family-scope",
            assignment_id=assignment["assignment_id"],
        )
        question_row = self._query_one(
            "SELECT child_id, family_id FROM question_requests WHERE id = %s",
            (result.question_id,),
        )
        self.assertEqual(question_row["child_id"], context["child_id"])
        self.assertEqual(question_row["family_id"], context["family_id"])

        # Another family's assignment cannot be used.
        other_context = self._setup_context(family_id=other_family)
        other_pack = self._publish_pack(visibility="family", family_id=other_family)
        self._insert_device_pack_grant(context["profile_id"], other_pack)
        with self.assertRaises(manifest_access.ManifestNotFound):
            self._record(
                context,
                other_pack,
                source_event_id="evt-other-assignment",
                assignment_id=assignment["assignment_id"],
            )
        self.assertEqual(
            self._question_count(context["device_id"], "evt-other-assignment"),
            0,
        )
        self.assertIsNotNone(other_context)

        # Database constraints reject a cross-family child reference.
        with self.assertRaises(psycopg.Error):
            self.conn.execute(
                """
                INSERT INTO question_requests
                    (id, device_id, source_event_id, profile_id, child_id,
                     family_id, pack_id, segment_id, assignment_id,
                     question_text)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NULL, %s)
                """,
                (
                    str(uuid.uuid4()),
                    context["device_id"],
                    "evt-db-cross-family",
                    context["profile_id"],
                    other_child,
                    context["family_id"],
                    pack_id,
                    "seg-1",
                    "Cross family?",
                ),
            )

        # Database constraints reject delivery/family/child/grant mismatches.
        base_delivery = {
            "id": str(uuid.uuid4()),
            "question_id": result.question_id,
            "child_id": context["child_id"],
            "family_id": context["family_id"],
            "pack_id": pack_id,
            "grant_id": assignment["feedback_grant_id"],
            "enrollment_id": assignment["enrollment_id"],
            "class_id": assignment["class_id"],
            "purpose": "question_text",
        }
        bad_deliveries = (
            {"family_id": other_family},
            {"child_id": other_child},
            {"grant_id": str(uuid.uuid4())},
            {"purpose": "task_feedback"},
        )
        for change in bad_deliveries:
            with self.subTest(change=change):
                values = dict(base_delivery)
                values.update(change)
                values["id"] = str(uuid.uuid4())
                with self.assertRaises(psycopg.Error):
                    self.conn.execute(
                        """
                        INSERT INTO question_teacher_deliveries
                            (id, question_id, child_id, family_id, pack_id,
                             grant_id, enrollment_id, class_id, purpose)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            values["id"],
                            values["question_id"],
                            values["child_id"],
                            values["family_id"],
                            values["pack_id"],
                            values["grant_id"],
                            values["enrollment_id"],
                            values["class_id"],
                            values["purpose"],
                        ),
                    )
        self.assertEqual(self._delivery_count(), 0)

    def test_failed_transaction_rolls_back_question_and_delivery(self):
        context, pack_id, assignment = self._setup_assignment_pack()
        self._insert_class_grant(
            assignment["enrollment_id"],
            context["child_id"],
            assignment["class_id"],
            "question_text",
            given_by=context["guardian_account_id"],
        )
        self.conn.execute(
            """
            CREATE FUNCTION fail_question_delivery() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'forced delivery failure';
            END $$;
            """
        )
        self.conn.execute(
            """
            CREATE TRIGGER fail_question_delivery_trigger
                BEFORE INSERT ON question_teacher_deliveries
                FOR EACH ROW EXECUTE FUNCTION fail_question_delivery();
            """
        )
        with self.assertRaises(psycopg.Error):
            self._record(
                context,
                pack_id,
                source_event_id="evt-rollback",
                assignment_id=assignment["assignment_id"],
            )
        self.assertEqual(
            self._question_count(context["device_id"], "evt-rollback"), 0
        )
        self.assertEqual(self._delivery_count(), 0)

        # A caller-managed outer transaction can also roll everything back.
        self.conn.execute(
            "DROP TRIGGER fail_question_delivery_trigger "
            "ON question_teacher_deliveries"
        )
        outer_conn = _connect(self.url, self.schema)
        self.addCleanup(outer_conn.close)

        class _AbortOuter(Exception):
            pass

        with self.assertRaises(_AbortOuter):
            with outer_conn.transaction():
                self._record(
                    context,
                    pack_id,
                    source_event_id="evt-outer-rollback",
                    assignment_id=assignment["assignment_id"],
                    conn=outer_conn,
                )
                raise _AbortOuter()
        self.assertEqual(
            self._question_count(
                context["device_id"], "evt-outer-rollback"
            ),
            0,
        )
        self.assertEqual(self._delivery_count(), 0)


if __name__ == "__main__":
    unittest.main()
