"""PLAN-04 family plan cancellation service tests.

These integration tests run against a fresh, isolated temporary PostgreSQL
schema migrated from 001 through 014 and use only BESIDE_TEST_DATABASE_URL.
They cover cancellation, idempotent repeats, authorization (cross-family and
revoked guardians), stale revision conflicts, preservation of immutable
revisions and reading sessions, concurrency with revisions and other
cancellations, and failure rollback.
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
    "cancellation tests",
)
class FamilyPlanCancelTests(unittest.TestCase):
    def setUp(self):
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "plan04_" + uuid.uuid4().hex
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
                digest,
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
                "plan04-review",
                expires_at,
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

    def _cancel_plan(
        self,
        account_id,
        plan_id,
        expected_revision,
        *,
        conn=None,
    ):
        if conn is None:
            conn = self.conn
        return lifecycle.cancel_family_plan(
            conn,
            account_id,
            plan_id,
            expected_revision,
        )

    def _create_plan_session(
        self,
        *,
        profile_id,
        child_id,
        pack_id,
        plan_id,
        revision,
        started_at=None,
        ended_at=None,
    ):
        session_id = str(uuid.uuid4())
        if started_at is None:
            started_at = _now()
        self.conn.execute(
            """
            INSERT INTO reading_sessions
                (id, profile_id, child_id, pack_id, assignment_id,
                 family_plan_id, family_plan_revision, started_at, ended_at)
            VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s)
            """,
            (
                session_id,
                profile_id,
                child_id,
                pack_id,
                plan_id,
                revision,
                started_at,
                ended_at,
            ),
        )
        return session_id

    def _snapshot_revisions(self, plan_id):
        return self._query_all(
            """
            SELECT family_plan_id, revision, family_id, child_id, pack_id,
                   start_date, end_date, rules, created_at
              FROM family_plan_revisions
             WHERE family_plan_id = %s
             ORDER BY revision
            """,
            (plan_id,),
        )

    def _snapshot_sessions(self, child_id):
        return self._query_all(
            """
            SELECT id, profile_id, child_id, pack_id, assignment_id,
                   family_plan_id, family_plan_revision, started_at, ended_at
              FROM reading_sessions
             WHERE child_id = %s
             ORDER BY id
            """,
            (child_id,),
        )

    def _snapshot_deliveries(self, plan_id):
        return self._query_all(
            """
            SELECT id, family_plan_id, revision, family_id, profile_id,
                   child_id, pack_id, status, created_at, updated_at
              FROM family_plan_deliveries
             WHERE family_plan_id = %s
             ORDER BY id
            """,
            (plan_id,),
        )

    def test_cancel_marks_plan_cancelled_cancels_all_deliveries_and_preserves_history(
        self,
    ):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, member_id = self._add_guardian_account(
            family_id, child_id
        )
        profile_one = self._create_device_context(family_id, child_id)
        profile_two = self._create_device_context(family_id, child_id)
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
            idempotency_key="cancel-base",
            segment_ids=("seg-1",),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 28),
        )
        self.assertEqual(first.revision, 1)
        self.assertEqual(len(first.delivery_ids), 2)

        session_one = self._create_plan_session(
            profile_id=profile_one["profile_id"],
            child_id=child_id,
            pack_id=pack_one,
            plan_id=first.family_plan_id,
            revision=1,
            started_at=_now() - timedelta(hours=1),
            ended_at=_now() - timedelta(minutes=30),
        )

        updated = self._update_plan(
            account_id,
            first.family_plan_id,
            1,
            pack_two,
            segment_ids=("seg-2", "seg-3"),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        self.assertEqual(updated.revision, 2)
        self.assertEqual(len(updated.delivery_ids), 2)

        # Revision 1 deliveries were cancelled by the revision update.  The
        # revision 2 deliveries are deliberately in several non-cancelled
        # states so cancellation must cover every non-cancelled status.
        revision_two_rows = self._query_all(
            """
            SELECT id, status
              FROM family_plan_deliveries
             WHERE family_plan_id = %s AND revision = 2
             ORDER BY id
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(len(revision_two_rows), 2)
        self.conn.execute(
            "UPDATE family_plan_deliveries SET status = 'received' "
            "WHERE id = %s",
            (revision_two_rows[0]["id"],),
        )
        self.conn.execute(
            "UPDATE family_plan_deliveries SET status = 'downloading' "
            "WHERE id = %s",
            (revision_two_rows[1]["id"],),
        )
        revision_two_ids = tuple(
            sorted(row["id"] for row in revision_two_rows)
        )

        session_two = self._create_plan_session(
            profile_id=profile_two["profile_id"],
            child_id=child_id,
            pack_id=pack_two,
            plan_id=first.family_plan_id,
            revision=2,
        )

        revisions_before = self._snapshot_revisions(first.family_plan_id)
        sessions_before = self._snapshot_sessions(child_id)
        deliveries_before = self._snapshot_deliveries(first.family_plan_id)
        self.assertEqual(len(sessions_before), 2)
        self.assertEqual(len(revisions_before), 2)
        self.assertEqual(len(deliveries_before), 4)
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s AND status = 'cancelled'",
                (first.family_plan_id,),
            ),
            2,
        )
        revision_one_updated_before = {
            row["id"]: row["updated_at"]
            for row in deliveries_before
            if row["revision"] == 1
        }

        result = self._cancel_plan(
            account_id, first.family_plan_id, 2
        )

        self.assertTrue(result.cancelled)
        self.assertTrue(result.updated)
        self.assertFalse(result.duplicate)
        self.assertFalse(result.already_cancelled)
        self.assertTrue(result.is_cancelled)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.family_plan_id, first.family_plan_id)
        self.assertEqual(result.family_id, family_id)
        self.assertEqual(result.child_id, child_id)
        self.assertEqual(result.revision, 2)
        self.assertEqual(result.current_revision, 2)
        self.assertEqual(result.previous_revision, 2)
        self.assertEqual(result.expected_revision, 2)
        self.assertIsNotNone(result.cancelled_at)
        self.assertEqual(
            result.cancelled_delivery_ids, revision_two_ids
        )

        plan_row = self._query_one(
            """
            SELECT family_id, child_id, created_by_member_id, status,
                   cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (first.family_plan_id,),
        )
        self.assertEqual(plan_row["family_id"], family_id)
        self.assertEqual(plan_row["child_id"], child_id)
        self.assertEqual(plan_row["created_by_member_id"], member_id)
        self.assertEqual(plan_row["status"], "cancelled")
        self.assertEqual(plan_row["cancelled_at"], result.cancelled_at)

        # Every delivery row is preserved and every non-cancelled delivery is
        # now cancelled; already cancelled revision 1 rows were not touched.
        deliveries_after = self._snapshot_deliveries(first.family_plan_id)
        self.assertEqual(len(deliveries_after), 4)
        before_identity = {
            row["id"]: (
                row["family_plan_id"],
                row["revision"],
                row["family_id"],
                row["profile_id"],
                row["child_id"],
                row["pack_id"],
                row["created_at"],
            )
            for row in deliveries_before
        }
        for row in deliveries_after:
            self.assertEqual(row["status"], "cancelled")
            self.assertEqual(
                (
                    row["family_plan_id"],
                    row["revision"],
                    row["family_id"],
                    row["profile_id"],
                    row["child_id"],
                    row["pack_id"],
                    row["created_at"],
                ),
                before_identity[row["id"]],
            )
        revision_one_updated_after = {
            row["id"]: row["updated_at"]
            for row in deliveries_after
            if row["revision"] == 1
        }
        self.assertEqual(
            revision_one_updated_after, revision_one_updated_before
        )
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s AND status <> 'cancelled'",
                (first.family_plan_id,),
            ),
            0,
        )

        # Historical revisions and old/new reading sessions are unchanged.
        self.assertEqual(
            self._snapshot_revisions(first.family_plan_id),
            revisions_before,
        )
        sessions_after = self._snapshot_sessions(child_id)
        self.assertEqual(sessions_after, sessions_before)
        self.assertEqual(
            {row["id"] for row in sessions_after},
            {session_one, session_two},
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
                "family_plan_id = %s",
                (first.family_plan_id,),
            ),
            4,
        )

    def test_repeat_cancel_is_idempotent_preserves_timestamp_and_cannot_restore(
        self,
    ):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(
            family_id, child_id
        )
        profile = self._create_device_context(family_id, child_id)
        pack_id = self._publish_pack()
        plan = self._create_plan(
            account_id,
            child_id,
            pack_id,
            idempotency_key="idempotent-cancel",
            segment_ids=("seg-1",),
        )
        session_id = self._create_plan_session(
            profile_id=profile["profile_id"],
            child_id=child_id,
            pack_id=pack_id,
            plan_id=plan.family_plan_id,
            revision=1,
        )

        first = self._cancel_plan(account_id, plan.family_plan_id, 1)
        self.assertTrue(first.cancelled)
        self.assertTrue(first.updated)
        self.assertFalse(first.duplicate)
        self.assertEqual(
            first.cancelled_delivery_ids,
            tuple(sorted(plan.delivery_ids)),
        )
        self.assertIsNotNone(first.cancelled_at)

        plan_after_first = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan.family_plan_id,),
        )
        self.assertEqual(plan_after_first["status"], "cancelled")
        self.assertEqual(
            plan_after_first["cancelled_at"], first.cancelled_at
        )
        deliveries_before_repeat = self._snapshot_deliveries(
            plan.family_plan_id
        )
        revisions_before_repeat = self._snapshot_revisions(
            plan.family_plan_id
        )
        sessions_before_repeat = self._snapshot_sessions(child_id)

        repeat = self._cancel_plan(account_id, plan.family_plan_id, 1)
        self.assertFalse(repeat.cancelled)
        self.assertFalse(repeat.updated)
        self.assertTrue(repeat.duplicate)
        self.assertTrue(repeat.already_cancelled)
        self.assertTrue(repeat.idempotent)
        self.assertFalse(repeat.changed)
        self.assertTrue(repeat.is_cancelled)
        self.assertEqual(repeat.status, "cancelled")
        self.assertEqual(repeat.family_plan_id, plan.family_plan_id)
        self.assertEqual(repeat.family_id, family_id)
        self.assertEqual(repeat.child_id, child_id)
        self.assertEqual(repeat.revision, 1)
        self.assertEqual(repeat.cancelled_delivery_ids, ())
        self.assertEqual(repeat.cancelled_at, first.cancelled_at)

        self.assertEqual(
            self._query_one(
                "SELECT status, cancelled_at FROM family_plans WHERE id = %s",
                (plan.family_plan_id,),
            ),
            plan_after_first,
        )
        self.assertEqual(
            self._snapshot_deliveries(plan.family_plan_id),
            deliveries_before_repeat,
        )
        self.assertEqual(
            self._snapshot_revisions(plan.family_plan_id),
            revisions_before_repeat,
        )
        self.assertEqual(
            self._snapshot_sessions(child_id), sessions_before_repeat
        )
        self.assertEqual(
            {row["id"] for row in sessions_before_repeat}, {session_id}
        )

        # A stale revision is still a conflict for a cancelled plan.
        with self.assertRaises(lifecycle.FamilyPlanRevisionConflict):
            self._cancel_plan(account_id, plan.family_plan_id, 2)

        # Cancellation is terminal: the database rejects restoring the plan
        # and the revision service rejects revising it.
        with self.assertRaises(psycopg.Error):
            self.conn.execute(
                """
                UPDATE family_plans
                   SET status = 'active', cancelled_at = NULL
                 WHERE id = %s
                """,
                (plan.family_plan_id,),
            )
        with self.assertRaises(lifecycle.FamilyPlanRevisionConflict):
            self._update_plan(
                account_id,
                plan.family_plan_id,
                1,
                pack_id,
                segment_ids=("seg-1",),
            )

        restored_check = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan.family_plan_id,),
        )
        self.assertEqual(restored_check, plan_after_first)
        self.assertEqual(
            self._snapshot_deliveries(plan.family_plan_id),
            deliveries_before_repeat,
        )
        self.assertEqual(
            self._snapshot_revisions(plan.family_plan_id),
            revisions_before_repeat,
        )
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            1,
        )

    def test_cross_family_and_revoked_guardians_are_denied_without_changes(
        self,
    ):
        family_one = self._create_family("Family One")
        child_one = self._create_child(family_one)
        account_one, _ = self._add_guardian_account(
            family_one, child_one
        )
        self._create_device_context(family_one, child_one)
        pack_one = self._publish_pack()
        plan = self._create_plan(
            account_one,
            child_one,
            pack_one,
            idempotency_key="deny-base",
            segment_ids=("seg-1",),
        )

        family_two = self._create_family("Family Two")
        child_two = self._create_child(family_two, "Other Kid")
        account_two, _ = self._add_guardian_account(
            family_two, child_two
        )
        sibling_child = self._create_child(family_one, "Sibling")
        sibling_account, _ = self._add_guardian_account(
            family_one, sibling_child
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

        # Two guardians whose access is revoked after it was granted.
        revoked_account, revoked_member = self._add_guardian_account(
            family_one, child_one
        )
        self.conn.execute(
            """
            UPDATE family_members
               SET ended_at = now()
             WHERE id = %s
            """,
            (revoked_member,),
        )
        unlinked_account, unlinked_member = self._add_guardian_account(
            family_one, child_one
        )
        self.conn.execute(
            """
            DELETE FROM child_access
             WHERE member_id = %s AND child_id = %s
            """,
            (unlinked_member, child_one),
        )

        denied_accounts = (
            account_two,
            sibling_account,
            disabled_account,
            companion_account,
            ended_account,
            revoked_account,
            unlinked_account,
            str(uuid.uuid4()),
        )
        for index, account_id in enumerate(denied_accounts):
            with self.subTest(account=index):
                with self.assertRaises(service.FamilyPlanAccessDenied):
                    self._cancel_plan(
                        account_id, plan.family_plan_id, 1
                    )

        with self.assertRaises(service.FamilyPlanAccessDenied):
            self._cancel_plan(
                account_one, str(uuid.uuid4()), 1
            )

        plan_row = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan.family_plan_id,),
        )
        self.assertEqual(plan_row["status"], "active")
        self.assertIsNone(plan_row["cancelled_at"])
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._query_all(
                """
                SELECT status
                  FROM family_plan_deliveries
                 WHERE family_plan_id = %s
                """,
                (plan.family_plan_id,),
            ),
            [{"status": "queued"}],
        )

        # The legitimate guardian can still cancel after all rejected calls.
        result = self._cancel_plan(
            account_one, plan.family_plan_id, 1
        )
        self.assertTrue(result.cancelled)
        self.assertFalse(result.duplicate)
        self.assertEqual(result.status, "cancelled")

    def test_stale_and_invalid_expected_revision_conflict_without_changes(
        self,
    ):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(
            family_id, child_id
        )
        self._create_device_context(family_id, child_id)
        pack_one = self._publish_pack()
        pack_two = self._publish_pack()

        plan = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="stale-base",
            segment_ids=("seg-1",),
        )
        updated = self._update_plan(
            account_id,
            plan.family_plan_id,
            1,
            pack_two,
            segment_ids=("seg-2",),
        )
        self.assertEqual(updated.revision, 2)
        revision_two_deliveries = tuple(
            sorted(updated.delivery_ids)
        )

        for stale_revision in (1, 3):
            with self.subTest(stale_revision=stale_revision):
                with self.assertRaises(
                    lifecycle.FamilyPlanRevisionConflict
                ):
                    self._cancel_plan(
                        account_id,
                        plan.family_plan_id,
                        stale_revision,
                    )

        invalid_revisions = (0, -1, True, "2", None, 2.0)
        for index, expected_revision in enumerate(invalid_revisions):
            with self.subTest(expected_revision=expected_revision):
                with self.assertRaises(service.InvalidFamilyPlanInput):
                    self._cancel_plan(
                        account_id,
                        plan.family_plan_id,
                        expected_revision,
                    )
        with self.assertRaises(service.InvalidFamilyPlanInput):
            self._cancel_plan(
                account_id, plan.family_plan_id + " bad", 2
            )
        with self.assertRaises(service.InvalidFamilyPlanInput):
            self._cancel_plan(
                account_id + " bad", plan.family_plan_id, 2
            )
        with self.assertRaises(service.InvalidFamilyPlanInput):
            self._cancel_plan(account_id, None, 2)

        plan_row = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan.family_plan_id,),
        )
        self.assertEqual(plan_row["status"], "active")
        self.assertIsNone(plan_row["cancelled_at"])
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            2,
        )
        self.assertEqual(
            self._query_all(
                """
                SELECT revision, status
                  FROM family_plan_deliveries
                 WHERE family_plan_id = %s
                 ORDER BY revision, id
                """,
                (plan.family_plan_id,),
            ),
            [
                {"revision": 1, "status": "cancelled"},
                {"revision": 2, "status": "queued"},
            ],
        )

        result = self._cancel_plan(
            account_id, plan.family_plan_id, 2
        )
        self.assertTrue(result.cancelled)
        self.assertTrue(result.updated)
        self.assertFalse(result.duplicate)
        self.assertEqual(result.revision, 2)
        self.assertEqual(
            result.cancelled_delivery_ids, revision_two_deliveries
        )

        # Stale revisions stay conflicting after cancellation, while the
        # matching revision is an idempotent replay.
        for stale_revision in (1, 3):
            with self.subTest(stale_after_cancel=stale_revision):
                with self.assertRaises(
                    lifecycle.FamilyPlanRevisionConflict
                ):
                    self._cancel_plan(
                        account_id,
                        plan.family_plan_id,
                        stale_revision,
                    )
        repeat = self._cancel_plan(
            account_id, plan.family_plan_id, 2
        )
        self.assertTrue(repeat.duplicate)
        self.assertFalse(repeat.updated)
        self.assertEqual(repeat.cancelled_delivery_ids, ())
        self.assertEqual(repeat.cancelled_at, result.cancelled_at)

        self.assertEqual(
            self._query_all(
                """
                SELECT revision, status
                  FROM family_plan_deliveries
                 WHERE family_plan_id = %s
                 ORDER BY revision, id
                """,
                (plan.family_plan_id,),
            ),
            [
                {"revision": 1, "status": "cancelled"},
                {"revision": 2, "status": "cancelled"},
            ],
        )

    def test_concurrent_cancels_are_serialized_and_idempotent(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(
            family_id, child_id
        )
        self._create_device_context(family_id, child_id)
        pack_id = self._publish_pack()
        plan = self._create_plan(
            account_id,
            child_id,
            pack_id,
            idempotency_key="concurrent-cancel",
            segment_ids=("seg-1",),
        )

        connections = [
            _connect(self.url, self.schema),
            _connect(self.url, self.schema),
        ]
        for conn in connections:
            self.addCleanup(conn.close)
        barrier = threading.Barrier(2)

        def worker(index):
            barrier.wait(timeout=10)
            return lifecycle.cancel_family_plan(
                connections[index],
                account_id,
                plan.family_plan_id,
                1,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker, index) for index in (0, 1)]
            results = [future.result(timeout=30) for future in futures]

        self.assertEqual(len(results), 2)
        self.assertEqual(
            sum(1 for result in results if result.duplicate), 1
        )
        self.assertEqual(
            sum(1 for result in results if result.cancelled), 1
        )
        self.assertEqual(
            sum(1 for result in results if result.updated), 1
        )
        for result in results:
            self.assertTrue(result.status == "cancelled")
            self.assertTrue(result.is_cancelled)
            self.assertEqual(result.family_plan_id, plan.family_plan_id)
            self.assertEqual(result.family_id, family_id)
            self.assertEqual(result.child_id, child_id)
            self.assertEqual(result.revision, 1)
            self.assertIsNotNone(result.cancelled_at)
            self.assertEqual(
                result.cancelled_at, results[0].cancelled_at
            )
        winner = next(
            result for result in results if not result.duplicate
        )
        loser = next(result for result in results if result.duplicate)
        self.assertEqual(
            winner.cancelled_delivery_ids,
            tuple(sorted(plan.delivery_ids)),
        )
        self.assertEqual(loser.cancelled_delivery_ids, ())

        plan_row = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan.family_plan_id,),
        )
        self.assertEqual(plan_row["status"], "cancelled")
        self.assertEqual(
            plan_row["cancelled_at"], winner.cancelled_at
        )
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s AND status = 'cancelled'",
                (plan.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            1,
        )

    def test_concurrent_cancel_and_revision_update_are_serialized(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(
            family_id, child_id
        )
        self._create_device_context(family_id, child_id)
        pack_one = self._publish_pack()
        pack_two = self._publish_pack()
        plan = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="concurrent-cancel-update",
            segment_ids=("seg-1",),
        )

        connections = [
            _connect(self.url, self.schema),
            _connect(self.url, self.schema),
        ]
        for conn in connections:
            self.addCleanup(conn.close)
        barrier = threading.Barrier(2)

        def cancel_worker():
            barrier.wait(timeout=10)
            try:
                result = lifecycle.cancel_family_plan(
                    connections[0],
                    account_id,
                    plan.family_plan_id,
                    1,
                )
                return ("cancelled", result)
            except lifecycle.FamilyPlanRevisionConflict:
                return ("conflict", None)

        def update_worker():
            barrier.wait(timeout=10)
            try:
                result = lifecycle.update_family_plan(
                    connections[1],
                    account_id,
                    plan.family_plan_id,
                    1,
                    pack_two,
                    ("seg-2",),
                    date(2026, 6, 1),
                    date(2026, 6, 30),
                )
                return ("updated", result)
            except lifecycle.FamilyPlanRevisionConflict:
                return ("conflict", None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(cancel_worker),
                pool.submit(update_worker),
            ]
            outcomes = [future.result(timeout=30) for future in futures]

        self.assertEqual(
            sum(1 for label, _ in outcomes if label == "conflict"), 1
        )
        self.assertEqual(
            sum(
                1
                for label, _ in outcomes
                if label in ("cancelled", "updated")
            ),
            1,
        )
        labels = {label: payload for label, payload in outcomes}

        if "cancelled" in labels:
            winner = labels["cancelled"]
            self.assertEqual(winner.family_plan_id, plan.family_plan_id)
            self.assertEqual(winner.revision, 1)
            self.assertTrue(winner.cancelled)
            self.assertFalse(winner.duplicate)
            self.assertEqual(
                winner.cancelled_delivery_ids,
                tuple(sorted(plan.delivery_ids)),
            )
            plan_row = self._query_one(
                """
                SELECT status, cancelled_at
                  FROM family_plans
                 WHERE id = %s
                """,
                (plan.family_plan_id,),
            )
            self.assertEqual(plan_row["status"], "cancelled")
            self.assertEqual(
                plan_row["cancelled_at"], winner.cancelled_at
            )
            self.assertEqual(
                self._count(
                    "family_plan_revisions",
                    "family_plan_id = %s",
                    (plan.family_plan_id,),
                ),
                1,
            )
            self.assertEqual(
                self._query_all(
                    """
                    SELECT revision, status, pack_id
                      FROM family_plan_deliveries
                     WHERE family_plan_id = %s
                     ORDER BY revision, id
                    """,
                    (plan.family_plan_id,),
                ),
                [
                    {
                        "revision": 1,
                        "status": "cancelled",
                        "pack_id": pack_one,
                    }
                ],
            )
        else:
            winner = labels["updated"]
            self.assertEqual(winner.family_plan_id, plan.family_plan_id)
            self.assertEqual(winner.revision, 2)
            self.assertEqual(winner.previous_revision, 1)
            plan_row = self._query_one(
                """
                SELECT status, cancelled_at
                  FROM family_plans
                 WHERE id = %s
                """,
                (plan.family_plan_id,),
            )
            self.assertEqual(plan_row["status"], "active")
            self.assertIsNone(plan_row["cancelled_at"])
            self.assertEqual(
                self._count(
                    "family_plan_revisions",
                    "family_plan_id = %s",
                    (plan.family_plan_id,),
                ),
                2,
            )
            self.assertEqual(
                self._query_all(
                    """
                    SELECT revision, status, pack_id
                      FROM family_plan_deliveries
                     WHERE family_plan_id = %s
                     ORDER BY revision, id
                    """,
                    (plan.family_plan_id,),
                ),
                [
                    {
                        "revision": 1,
                        "status": "cancelled",
                        "pack_id": pack_one,
                    },
                    {
                        "revision": 2,
                        "status": "queued",
                        "pack_id": pack_two,
                    },
                ],
            )

    def test_failed_cancel_rolls_back_plan_and_delivery_cancellation(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(
            family_id, child_id
        )
        self._create_device_context(family_id, child_id)
        pack_id = self._publish_pack()
        plan = self._create_plan(
            account_id,
            child_id,
            pack_id,
            idempotency_key="rollback-base",
            segment_ids=("seg-1",),
        )

        self.conn.execute(
            """
            CREATE FUNCTION fail_plan04_delivery() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'forced plan cancellation delivery failure';
            END $$;
            """
        )
        self.conn.execute(
            """
            CREATE TRIGGER fail_plan04_delivery_trigger
                BEFORE UPDATE ON family_plan_deliveries
                FOR EACH ROW EXECUTE FUNCTION fail_plan04_delivery();
            """
        )
        with self.assertRaises(psycopg.Error):
            self._cancel_plan(
                account_id, plan.family_plan_id, 1
            )

        plan_row = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan.family_plan_id,),
        )
        self.assertEqual(plan_row["status"], "active")
        self.assertIsNone(plan_row["cancelled_at"])
        self.assertEqual(
            self._query_all(
                """
                SELECT status, revision, pack_id
                  FROM family_plan_deliveries
                 WHERE family_plan_id = %s
                """,
                (plan.family_plan_id,),
            ),
            [
                {
                    "status": "queued",
                    "revision": 1,
                    "pack_id": pack_id,
                }
            ],
        )
        self.assertEqual(
            self._count(
                "family_plan_revisions",
                "family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            1,
        )
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            1,
        )

        self.conn.execute(
            "DROP TRIGGER fail_plan04_delivery_trigger "
            "ON family_plan_deliveries"
        )

        # A caller-managed outer transaction rolls cancellation back too.
        outer_conn = _connect(self.url, self.schema)
        self.addCleanup(outer_conn.close)

        class _AbortOuter(Exception):
            pass

        with self.assertRaises(_AbortOuter):
            with outer_conn.transaction():
                result = lifecycle.cancel_family_plan(
                    outer_conn,
                    account_id,
                    plan.family_plan_id,
                    1,
                )
                self.assertTrue(result.cancelled)
                raise _AbortOuter()

        plan_row = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan.family_plan_id,),
        )
        self.assertEqual(plan_row["status"], "active")
        self.assertIsNone(plan_row["cancelled_at"])
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            "queued",
        )

        retry = self._cancel_plan(
            account_id, plan.family_plan_id, 1
        )
        self.assertTrue(retry.cancelled)
        self.assertFalse(retry.duplicate)
        self.assertEqual(
            retry.cancelled_delivery_ids,
            tuple(sorted(plan.delivery_ids)),
        )
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plans WHERE id = %s",
                (plan.family_plan_id,),
            ),
            "cancelled",
        )
        self.assertEqual(
            self._scalar(
                "SELECT status FROM family_plan_deliveries "
                "WHERE family_plan_id = %s",
                (plan.family_plan_id,),
            ),
            "cancelled",
        )


if __name__ == "__main__":
    unittest.main()
