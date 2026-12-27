"""PLAN-03 family plan revision service tests.

These integration tests run against a fresh, isolated temporary PostgreSQL
schema migrated from 001 through 014 and use only BESIDE_TEST_DATABASE_URL.
They cover real authorization, publication checks, immutable revisions,
delivery cancellation/queueing, unchanged reading sessions, concurrency,
rollback, cross-family rejection and cancelled plans.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
DB_DIR = SERVER_DIR / "db"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

try:
    import psycopg
    from psycopg.rows import dict_row

    PSYCOPG_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    psycopg = None
    dict_row = None
    PSYCOPG_AVAILABLE = False

if PSYCOPG_AVAILABLE:
    try:
        from app.plans import lifecycle, service

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        lifecycle = None
        service = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    lifecycle = None
    service = None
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
)


def _database_url():
    value = os.environ.get("BESIDE_TEST_DATABASE_URL")
    if value is not None and value.strip():
        return value.strip()
    return None


def _now():
    return datetime.now(timezone.utc)


def _connect(url, schema):
    conn = psycopg.connect(url, autocommit=True)
    conn.execute(f'SET search_path TO "{schema}", public')
    return conn


@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg test dependencies are not installed; skipping family plan "
    "revision tests",
)
class FamilyPlanRevisionTests(unittest.TestCase):
    def setUp(self):
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "plan03_" + uuid.uuid4().hex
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

    def _scalar(self, sql, params=()):
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()[0]

    def _count(self, table, where="", params=()):
        sql = f"SELECT count(*) FROM {table}"
        if where:
            sql += " WHERE " + where
        return self._scalar(sql, params)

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

    def _create_family(self, label="Plan Family"):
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

    def _add_guardian_account(
        self,
        family_id,
        child_id,
        *,
        role="guardian",
        disabled=False,
        ended_member=False,
    ):
        account_id = self._create_account(disabled=disabled)
        member_id = self._create_member(
            family_id, account_id, ended=ended_member
        )
        if role is not None:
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

    def _create_device_context(
        self,
        family_id,
        child_id,
        *,
        device_state="ready",
        binding_ended=False,
        profile_ended=False,
    ):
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
        return {
            "device_id": device_id,
            "binding_id": binding_id,
            "profile_id": profile_id,
        }

    def _publish_pack(
        self,
        *,
        segment_ids=("seg-1", "seg-2", "seg-3"),
        pages=None,
        visibility="public",
        family_id=None,
        expires_at=None,
        manifest_key_override=None,
    ):
        if pages is None:
            pages = tuple(range(1, len(segment_ids) + 1))
        else:
            pages = tuple(pages)
            if len(pages) != len(segment_ids):
                raise ValueError("pages must match segment_ids")
        if expires_at is None:
            expires_at = _now() + timedelta(days=3650)
        manifest = {
            "manifestVersion": 1,
            "segments": [
                {"segmentId": segment_id, "page": pages[index]}
                for index, segment_id in enumerate(segment_ids)
            ],
        }
        manifest_bytes = json.dumps(
            manifest,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        digest = hashlib.sha256(manifest_bytes).hexdigest()
        pack_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO story_packs
                (id, book_id, edition_id, revision, manifest_key)
            VALUES (%s, %s, %s, 1, %s)
            """,
            (
                pack_id,
                f"book-{uuid.uuid4().hex}",
                f"edition-{uuid.uuid4().hex}",
                manifest_key_override
                if manifest_key_override is not None
                else digest,
            ),
        )
        self.conn.execute(
            """
            INSERT INTO story_pack_publications
                (pack_id, manifest_bytes, manifest_sha256, visibility,
                 family_id, review_reference, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                pack_id,
                manifest_bytes,
                digest,
                visibility,
                family_id,
                "plan03-review",
                expires_at,
            ),
        )
        return pack_id

    def _create_unpublished_pack(self):
        pack_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO story_packs
                (id, book_id, edition_id, revision, manifest_key)
            VALUES (%s, %s, %s, 1, %s)
            """,
            (
                pack_id,
                f"book-unpublished-{uuid.uuid4().hex}",
                f"edition-unpublished-{uuid.uuid4().hex}",
                f"manifest/{uuid.uuid4().hex}.json",
            ),
        )
        return pack_id

    def _create_plan(
        self,
        account_id,
        child_id,
        pack_id,
        *,
        idempotency_key="plan-key-1",
        segment_ids=("seg-1",),
        start_date=date(2026, 2, 1),
        end_date=date(2026, 2, 28),
        conn=None,
    ):
        if conn is None:
            conn = self.conn
        return service.create_family_plan(
            conn,
            account_id,
            idempotency_key,
            child_id,
            pack_id,
            segment_ids,
            start_date,
            end_date,
        )

    def _update_plan(
        self,
        account_id,
        plan_id,
        expected_revision,
        pack_id,
        *,
        segment_ids=("seg-2",),
        start_date=date(2026, 3, 1),
        end_date=date(2026, 3, 31),
        conn=None,
    ):
        if conn is None:
            conn = self.conn
        return lifecycle.update_family_plan(
            conn,
            account_id,
            plan_id,
            expected_revision,
            pack_id,
            segment_ids,
            start_date,
            end_date,
        )

    def _create_plan_session(
        self,
        *,
        profile_id,
        child_id,
        pack_id,
        plan_id,
        revision,
    ):
        session_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO reading_sessions
                (id, profile_id, child_id, pack_id, assignment_id,
                 family_plan_id, family_plan_revision, started_at)
            VALUES (%s, %s, %s, %s, NULL, %s, %s, %s)
            """,
            (
                session_id,
                profile_id,
                child_id,
                pack_id,
                plan_id,
                revision,
                _now(),
            ),
        )
        return session_id

    def test_update_creates_immutable_revision_cancels_old_deliveries_and_preserves_sessions(
        self,
    ):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, member_id = self._add_guardian_account(
            family_id, child_id
        )
        pack_one = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3")
        )
        profile_one = self._create_device_context(family_id, child_id)
        profile_two = self._create_device_context(family_id, child_id)

        first = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="revision-base",
            segment_ids=("seg-1", "seg-2"),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 28),
        )
        self.assertEqual(first.revision, 1)
        self.assertEqual(len(first.delivery_ids), 2)

        old_deliveries = self._query_all(
            """
            SELECT id, profile_id, status
              FROM family_plan_deliveries
             WHERE family_plan_id = %s AND revision = 1
            """,
            (first.family_plan_id,),
        )
        by_profile = {
            row["profile_id"]: row for row in old_deliveries
        }
        old_one = by_profile[profile_one["profile_id"]]["id"]
        old_two = by_profile[profile_two["profile_id"]]["id"]
        self.conn.execute(
            "UPDATE family_plan_deliveries SET status = 'received' "
            "WHERE id = %s",
            (old_one,),
        )
        self.conn.execute(
            "UPDATE family_plan_deliveries SET status = 'cancelled' "
            "WHERE id = %s",
            (old_two,),
        )

        session_id = self._create_plan_session(
            profile_id=profile_one["profile_id"],
            child_id=child_id,
            pack_id=pack_one,
            plan_id=first.family_plan_id,
            revision=1,
        )
        session_before = self._query_one(
            """
            SELECT family_plan_id, family_plan_revision, pack_id,
                   profile_id, assignment_id, started_at, ended_at
              FROM reading_sessions
             WHERE id = %s
            """,
            (session_id,),
        )
        revision_one_before = self._query_one(
            """
            SELECT family_id, child_id, pack_id, start_date, end_date,
                   rules, created_at
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 1
            """,
            (first.family_plan_id,),
        )

        # Change the set of effective profiles before revising: profile two is
        # no longer effective and profile three becomes effective.
        profile_three = self._create_device_context(family_id, child_id)
        self.conn.execute(
            "UPDATE device_profiles SET ended_at = now() WHERE id = %s",
            (profile_two["profile_id"],),
        )

        pack_two = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3")
        )
        result = self._update_plan(
            account_id,
            first.family_plan_id,
            1,
            pack_two,
            segment_ids=("seg-2", "seg-3"),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        self.assertTrue(result.updated)
        self.assertEqual(result.family_plan_id, first.family_plan_id)
        self.assertEqual(result.family_id, family_id)
        self.assertEqual(result.child_id, child_id)
        self.assertEqual(result.pack_id, pack_two)
        self.assertEqual(result.previous_revision, 1)
        self.assertEqual(result.revision, 2)
        self.assertEqual(result.start_date, date(2026, 4, 1))
        self.assertEqual(result.end_date, date(2026, 4, 30))
        self.assertEqual(
            result.rules,
            {"segmentIds": ["seg-2", "seg-3"], "completion": "all"},
        )
        self.assertEqual(result.cancelled_delivery_ids, (old_one,))
        self.assertEqual(len(result.delivery_ids), 2)

        # Both immutable revisions exist and the original revision is intact.
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            2,
        )
        revision_one_after = self._query_one(
            """
            SELECT family_id, child_id, pack_id, start_date, end_date,
                   rules, created_at
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 1
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(revision_one_after, revision_one_before)

        revision_two = self._query_one(
            """
            SELECT family_id, child_id, pack_id, start_date, end_date, rules
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 2
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(revision_two["family_id"], family_id)
        self.assertEqual(revision_two["child_id"], child_id)
        self.assertEqual(revision_two["pack_id"], pack_two)
        self.assertEqual(revision_two["start_date"], date(2026, 4, 1))
        self.assertEqual(revision_two["end_date"], date(2026, 4, 30))
        self.assertEqual(
            revision_two["rules"],
            {"segmentIds": ["seg-2", "seg-3"], "completion": "all"},
        )

        # Old deliveries keep their identity/history but are now cancelled.
        old_one_row = self._query_one(
            """
            SELECT family_plan_id, revision, family_id, profile_id,
                   child_id, pack_id, status
              FROM family_plan_deliveries
             WHERE id = %s
            """,
            (old_one,),
        )
        self.assertEqual(old_one_row["family_plan_id"], first.family_plan_id)
        self.assertEqual(old_one_row["revision"], 1)
        self.assertEqual(old_one_row["family_id"], family_id)
        self.assertEqual(
            old_one_row["profile_id"], profile_one["profile_id"]
        )
        self.assertEqual(old_one_row["child_id"], child_id)
        self.assertEqual(old_one_row["pack_id"], pack_one)
        self.assertEqual(old_one_row["status"], "cancelled")

        old_two_row = self._query_one(
            "SELECT status, revision FROM family_plan_deliveries "
            "WHERE id = %s",
            (old_two,),
        )
        self.assertEqual(old_two_row["status"], "cancelled")
        self.assertEqual(old_two_row["revision"], 1)

        # New revision deliveries target only currently effective profiles.
        new_rows = self._query_all(
            """
            SELECT id, revision, family_id, profile_id, child_id, pack_id,
                   status
              FROM family_plan_deliveries
             WHERE family_plan_id = %s AND revision = 2
             ORDER BY profile_id
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(len(new_rows), 2)
        self.assertEqual(
            {row["id"] for row in new_rows}, set(result.delivery_ids)
        )
        self.assertEqual(
            {row["profile_id"] for row in new_rows},
            {
                profile_one["profile_id"],
                profile_three["profile_id"],
            },
        )
        for row in new_rows:
            self.assertEqual(row["revision"], 2)
            self.assertEqual(row["family_id"], family_id)
            self.assertEqual(row["child_id"], child_id)
            self.assertEqual(row["pack_id"], pack_two)
            self.assertEqual(row["status"], "queued")
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            4,
        )

        # The old reading session and immutable plan identity are unchanged.
        session_after = self._query_one(
            """
            SELECT family_plan_id, family_plan_revision, pack_id,
                   profile_id, assignment_id, started_at, ended_at
              FROM reading_sessions
             WHERE id = %s
            """,
            (session_id,),
        )
        self.assertEqual(session_after, session_before)
        self.assertEqual(session_after["family_plan_revision"], 1)
        self.assertEqual(session_after["pack_id"], pack_one)

        plan_row = self._query_one(
            """
            SELECT family_id, child_id, created_by_member_id, status
              FROM family_plans
             WHERE id = %s
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(plan_row["family_id"], family_id)
        self.assertEqual(plan_row["child_id"], child_id)
        self.assertEqual(plan_row["created_by_member_id"], member_id)
        self.assertEqual(plan_row["status"], "active")

    def test_stale_expected_revision_and_cancelled_plan_conflict_without_changes(
        self,
    ):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        self._create_device_context(family_id, child_id)
        pack_one = self._publish_pack()
        pack_two = self._publish_pack()
        pack_three = self._publish_pack()

        first = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="stale-base",
            segment_ids=("seg-1",),
        )

        # A future revision number is stale/conflicting before any update.
        with self.assertRaises(lifecycle.FamilyPlanRevisionConflict):
            self._update_plan(
                account_id,
                first.family_plan_id,
                2,
                pack_two,
                segment_ids=("seg-2",),
            )
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s AND revision = 1",
                (first.family_plan_id,),
            ),
            "queued",
        )

        updated = self._update_plan(
            account_id,
            first.family_plan_id,
            1,
            pack_two,
            segment_ids=("seg-2",),
        )
        self.assertEqual(updated.revision, 2)

        # Reusing expected_revision=1 after revision 2 exists is a conflict
        # and leaves revision 2 and its deliveries untouched.
        with self.assertRaises(lifecycle.FamilyPlanRevisionConflict):
            self._update_plan(
                account_id,
                first.family_plan_id,
                1,
                pack_three,
                segment_ids=("seg-3",),
            )
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            2,
        )
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s AND revision = 2 AND status = 'queued'",
                (first.family_plan_id,),
            ),
            1,
        )

        # A cancelled plan is terminal and cannot be revised.
        second = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="cancelled-base",
            segment_ids=("seg-1",),
        )
        self.conn.execute(
            "UPDATE family_plans SET status = 'cancelled' WHERE id = %s",
            (second.family_plan_id,),
        )
        with self.assertRaises(lifecycle.FamilyPlanRevisionConflict):
            self._update_plan(
                account_id,
                second.family_plan_id,
                1,
                pack_two,
                segment_ids=("seg-2",),
            )
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (second.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s AND revision = 1",
                (second.family_plan_id,),
            ),
            "queued",
        )
        cancelled_plan = self._query_one(
            "SELECT status, cancelled_at FROM family_plans WHERE id = %s",
            (second.family_plan_id,),
        )
        self.assertEqual(cancelled_plan["status"], "cancelled")
        self.assertIsNotNone(cancelled_plan["cancelled_at"])

    def test_cross_family_and_authorization_rejections_leave_plan_unchanged(
        self,
    ):
        family_one = self._create_family("Family One")
        child_one = self._create_child(family_one)
        account_one, _ = self._add_guardian_account(
            family_one, child_one
        )
        sibling_one = self._create_child(family_one, "Sibling One")
        sibling_account, _ = self._add_guardian_account(
            family_one, sibling_one
        )
        self._create_device_context(family_one, child_one)
        pack_one = self._publish_pack()
        pack_two = self._publish_pack()

        first = self._create_plan(
            account_one,
            child_one,
            pack_one,
            idempotency_key="auth-base",
            segment_ids=("seg-1",),
        )

        family_two = self._create_family("Family Two")
        child_two = self._create_child(family_two)
        account_two, _ = self._add_guardian_account(
            family_two, child_two
        )
        private_two = self._publish_pack(
            visibility="family", family_id=family_two
        )
        disabled_account, _ = self._add_guardian_account(
            family_one, child_one, disabled=True
        )
        companion_account, _ = self._add_guardian_account(
            family_one, child_one, role="companion"
        )
        ended_account, _ = self._add_guardian_account(
            family_one, child_one, ended_member=True
        )

        denied_accounts = (
            account_two,
            sibling_account,
            disabled_account,
            companion_account,
            ended_account,
            str(uuid.uuid4()),
        )
        for index, account_id in enumerate(denied_accounts):
            with self.subTest(account=index):
                with self.assertRaises(service.FamilyPlanAccessDenied):
                    self._update_plan(
                        account_id,
                        first.family_plan_id,
                        1,
                        pack_two,
                        segment_ids=("seg-2",),
                    )

        # An unknown plan is also unavailable.
        with self.assertRaises(service.FamilyPlanAccessDenied):
            self._update_plan(
                account_one,
                str(uuid.uuid4()),
                1,
                pack_two,
                segment_ids=("seg-2",),
            )

        # A same-family guardian cannot use another family's private pack.
        with self.assertRaises(service.FamilyPlanPackUnavailable):
            self._update_plan(
                account_one,
                first.family_plan_id,
                1,
                private_two,
                segment_ids=("seg-2",),
            )

        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s AND revision = 1",
                (first.family_plan_id,),
            ),
            "queued",
        )

        # The legitimate family guardian can still revise with a public pack.
        result = self._update_plan(
            account_one,
            first.family_plan_id,
            1,
            pack_two,
            segment_ids=("seg-2",),
        )
        self.assertEqual(result.revision, 2)

    def test_validation_and_publication_checks_reuse_creation_rules_without_side_effects(
        self,
    ):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        self._create_device_context(family_id, child_id)
        pack_one = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3")
        )
        first = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="validation-base",
            segment_ids=("seg-1",),
        )

        invalid_segments = (
            ([], service.InvalidFamilyPlanSegments),
            (["seg-1", "seg-1"], service.InvalidFamilyPlanSegments),
            (["seg-missing"], service.InvalidFamilyPlanSegments),
            (["seg-3", "seg-2"], service.InvalidFamilyPlanSegments),
            (["seg-1", 123], service.InvalidFamilyPlanSegments),
            ("seg-1", service.InvalidFamilyPlanSegments),
            (None, service.InvalidFamilyPlanSegments),
        )
        for index, (segments, expected_error) in enumerate(
            invalid_segments
        ):
            with self.subTest(segments=segments):
                with self.assertRaises(expected_error):
                    self._update_plan(
                        account_id,
                        first.family_plan_id,
                        1,
                        pack_one,
                        segment_ids=segments,
                    )

        invalid_dates = (
            (date(2026, 5, 2), date(2026, 5, 1)),
            (datetime(2026, 5, 1, 12, 0), date(2026, 5, 2)),
            ("2026-05-01", date(2026, 5, 2)),
            (date(2026, 5, 1), None),
        )
        for index, (start_date, end_date) in enumerate(invalid_dates):
            with self.subTest(dates=(start_date, end_date)):
                with self.assertRaises(service.InvalidFamilyPlanDates):
                    self._update_plan(
                        account_id,
                        first.family_plan_id,
                        1,
                        pack_one,
                        segment_ids=("seg-1",),
                        start_date=start_date,
                        end_date=end_date,
                    )

        for index, expected_revision in enumerate(
            (0, -1, True, "1", None, 1.0)
        ):
            with self.subTest(expected_revision=expected_revision):
                with self.assertRaises(service.InvalidFamilyPlanInput):
                    self._update_plan(
                        account_id,
                        first.family_plan_id,
                        expected_revision,
                        pack_one,
                        segment_ids=("seg-1",),
                    )

        with self.assertRaises(service.InvalidFamilyPlanInput):
            self._update_plan(
                account_id,
                first.family_plan_id + " bad",
                1,
                pack_one,
                segment_ids=("seg-1",),
            )

        unpublished_pack = self._create_unpublished_pack()
        expired_pack = self._publish_pack(
            expires_at=_now() - timedelta(hours=1)
        )
        bad_key_pack = self._publish_pack(
            manifest_key_override="0" * 64
        )
        descending_pages_pack = self._publish_pack(
            segment_ids=("seg-a", "seg-b"), pages=(2, 1)
        )

        pack_errors = (
            (unpublished_pack, service.FamilyPlanPackUnavailable),
            (expired_pack, service.FamilyPlanPackUnavailable),
            (bad_key_pack, service.FamilyPlanManifestIntegrityError),
            (
                descending_pages_pack,
                service.FamilyPlanManifestIntegrityError,
            ),
        )
        for index, (pack_id, expected_error) in enumerate(pack_errors):
            with self.subTest(pack=index):
                with self.assertRaises(expected_error):
                    self._update_plan(
                        account_id,
                        first.family_plan_id,
                        1,
                        pack_id,
                        segment_ids=("seg-1",),
                    )

        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s",
                (first.family_plan_id,),
            ),
            "queued",
        )

        result = self._update_plan(
            account_id,
            first.family_plan_id,
            1,
            pack_one,
            segment_ids=("seg-2", "seg-3"),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
        )
        self.assertEqual(result.revision, 2)
        self.assertEqual(
            result.rules,
            {"segmentIds": ["seg-2", "seg-3"], "completion": "all"},
        )

    def test_concurrent_same_expected_revision_only_succeeds_once(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        self._create_device_context(family_id, child_id)
        pack_one = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3")
        )
        pack_two = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3")
        )
        first = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="concurrent-base",
            segment_ids=("seg-1",),
        )

        connections = [
            _connect(self.url, self.schema),
            _connect(self.url, self.schema),
        ]
        self.addCleanup(lambda: [conn.close() for conn in connections])
        barrier = threading.Barrier(2)

        def worker(index, segment_ids):
            barrier.wait(timeout=10)
            try:
                result = lifecycle.update_family_plan(
                    connections[index],
                    account_id,
                    first.family_plan_id,
                    1,
                    pack_two,
                    segment_ids,
                    date(2026, 6, 1),
                    date(2026, 6, 30),
                )
                return ("updated", result)
            except lifecycle.FamilyPlanRevisionConflict:
                return ("conflict", None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(worker, 0, ("seg-1",)),
                pool.submit(worker, 1, ("seg-2", "seg-3")),
            ]
            outcomes = [future.result(timeout=30) for future in futures]

        self.assertEqual(
            sorted(outcome[0] for outcome in outcomes),
            ["conflict", "updated"],
        )
        winner = next(
            outcome[1] for outcome in outcomes if outcome[0] == "updated"
        )
        self.assertEqual(winner.revision, 2)
        self.assertEqual(winner.previous_revision, 1)

        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            2,
        )
        revision_one = self._query_one(
            """
            SELECT pack_id, rules
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 1
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(revision_one["pack_id"], pack_one)
        self.assertEqual(
            revision_one["rules"],
            {"segmentIds": ["seg-1"], "completion": "all"},
        )
        revision_two = self._query_one(
            """
            SELECT pack_id, start_date, end_date, rules
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 2
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(revision_two["pack_id"], pack_two)
        self.assertEqual(revision_two["start_date"], date(2026, 6, 1))
        self.assertEqual(revision_two["end_date"], date(2026, 6, 30))
        self.assertEqual(revision_two["rules"], winner.rules)

        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s AND revision = 1",
                (first.family_plan_id,),
            ),
            "cancelled",
        )
        new_rows = self._query_all(
            """
            SELECT id, status, pack_id
              FROM family_plan_deliveries
             WHERE family_plan_id = %s AND revision = 2
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(len(new_rows), 1)
        self.assertEqual(new_rows[0]["id"], winner.delivery_ids[0])
        self.assertEqual(new_rows[0]["status"], "queued")
        self.assertEqual(new_rows[0]["pack_id"], pack_two)
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            2,
        )

    def test_failed_update_rolls_back_revision_cancellation_and_new_deliveries(
        self,
    ):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        active_profile = self._create_device_context(
            family_id, child_id
        )
        pack_one = self._publish_pack()
        pack_two = self._publish_pack()
        pack_three = self._publish_pack()
        first = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="rollback-base",
            segment_ids=("seg-1",),
        )

        self.conn.execute(
            """
            CREATE FUNCTION fail_plan03_delivery() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'forced plan revision delivery failure';
            END $$;
            """
        )
        self.conn.execute(
            """
            CREATE TRIGGER fail_plan03_delivery_trigger
                BEFORE INSERT ON family_plan_deliveries
                FOR EACH ROW EXECUTE FUNCTION fail_plan03_delivery();
            """
        )

        with self.assertRaises(psycopg.Error):
            self._update_plan(
                account_id,
                first.family_plan_id,
                1,
                pack_two,
                segment_ids=("seg-2",),
            )
        # Revision insertion and old-delivery cancellation both roll back.
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            1,
        )
        failed_state = self._query_one(
            """
            SELECT status, revision, profile_id, pack_id
              FROM family_plan_deliveries
             WHERE family_plan_id = %s
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(failed_state["status"], "queued")
        self.assertEqual(failed_state["revision"], 1)
        self.assertEqual(
            failed_state["profile_id"], active_profile["profile_id"]
        )
        self.assertEqual(failed_state["pack_id"], pack_one)

        self.conn.execute(
            "DROP TRIGGER fail_plan03_delivery_trigger "
            "ON family_plan_deliveries"
        )
        # The failed revision number is not poisoned and succeeds on retry.
        retry = self._update_plan(
            account_id,
            first.family_plan_id,
            1,
            pack_two,
            segment_ids=("seg-2",),
        )
        self.assertEqual(retry.revision, 2)
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            2,
        )
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s AND revision = 1",
                (first.family_plan_id,),
            ),
            "cancelled",
        )
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s AND revision = 2",
                (first.family_plan_id,),
            ),
            "queued",
        )

        # A caller-managed outer transaction rolls the second revision back
        # together with cancellation of revision 2's deliveries.
        outer_conn = _connect(self.url, self.schema)
        self.addCleanup(outer_conn.close)

        class _AbortOuter(Exception):
            pass

        with self.assertRaises(_AbortOuter):
            with outer_conn.transaction():
                lifecycle.update_family_plan(
                    outer_conn,
                    account_id,
                    first.family_plan_id,
                    2,
                    pack_three,
                    ("seg-3",),
                    date(2026, 7, 1),
                    date(2026, 7, 31),
                )
                raise _AbortOuter()

        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            2,
        )
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            2,
        )
        revision_two_row = self._query_one(
            """
            SELECT status, pack_id
              FROM family_plan_deliveries
             WHERE family_plan_id = %s AND revision = 2
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(revision_two_row["status"], "queued")
        self.assertEqual(revision_two_row["pack_id"], pack_two)


if __name__ == "__main__":
    unittest.main()
