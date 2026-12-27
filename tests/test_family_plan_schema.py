"""P01-01 family plan data foundation schema tests.

These integration tests run against a fresh, isolated temporary PostgreSQL
schema migrated from 001 through 013 and use only BESIDE_TEST_DATABASE_URL.
They verify the database-level family-plan contracts directly, including
unchanged classroom assignment and free-reading session behavior.
"""

from __future__ import annotations

import os
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "software" / "server" / "db"

try:
    import psycopg
    from psycopg.rows import dict_row

    PSYCOPG_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    psycopg = None
    dict_row = None
    PSYCOPG_AVAILABLE = False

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
    PSYCOPG_AVAILABLE,
    "psycopg test dependencies are not installed; skipping family plan "
    "schema tests",
)
class FamilyPlanSchemaTests(unittest.TestCase):
    def setUp(self):
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "p0101_" + uuid.uuid4().hex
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

    def _create_account(self):
        account_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO accounts (id, auth_subject, disabled_at)
            VALUES (%s, %s, NULL)
            """,
            (account_id, f"user-{uuid.uuid4().hex}"),
        )
        return account_id

    def _create_family(self, label="Family"):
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

    def _create_member(self, family_id):
        account_id = self._create_account()
        member_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO family_members
                (id, family_id, account_id, is_admin, ended_at)
            VALUES (%s, %s, %s, false, NULL)
            """,
            (member_id, family_id, account_id),
        )
        return member_id

    def _create_pack(self, label="pack"):
        pack_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO story_packs
                (id, book_id, edition_id, revision, manifest_key)
            VALUES (%s, %s, %s, 1, %s)
            """,
            (
                pack_id,
                f"book-{label}-{uuid.uuid4().hex}",
                f"edition-{label}-{uuid.uuid4().hex}",
                f"manifest/{uuid.uuid4().hex}.json",
            ),
        )
        return pack_id

    def _create_device_context(
        self,
        family_id,
        child_id,
        *,
        profile_ended=False,
        binding_ended=False,
        device_state="ready",
    ):
        device_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO devices (id, bootstrap_ref, state)
            VALUES (%s, %s, %s)
            """,
            (device_id, f"boot-{uuid.uuid4().hex}", device_state),
        )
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
                now if binding_ended else None,
            ),
        )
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
                now if profile_ended else None,
            ),
        )
        return {
            "device_id": device_id,
            "binding_id": binding_id,
            "profile_id": profile_id,
        }

    def _create_family_scope(self):
        family_id = self._create_family("Scope Family")
        child_id = self._create_child(family_id)
        member_id = self._create_member(family_id)
        other_family_id = self._create_family("Other Family")
        other_child_id = self._create_child(other_family_id, "Other Kid")
        other_member_id = self._create_member(other_family_id)
        sibling_id = self._create_child(family_id, "Sibling")
        return {
            "family_id": family_id,
            "child_id": child_id,
            "member_id": member_id,
            "other_family_id": other_family_id,
            "other_child_id": other_child_id,
            "other_member_id": other_member_id,
            "sibling_id": sibling_id,
        }

    def _create_plan(
        self,
        scope,
        *,
        plan_id=None,
        family_id=None,
        child_id=None,
        created_by_member_id=None,
    ):
        if plan_id is None:
            plan_id = str(uuid.uuid4())
        if family_id is None:
            family_id = scope["family_id"]
        if child_id is None:
            child_id = scope["child_id"]
        if created_by_member_id is None:
            created_by_member_id = scope["member_id"]
        self.conn.execute(
            """
            INSERT INTO family_plans
                (id, family_id, child_id, created_by_member_id)
            VALUES (%s, %s, %s, %s)
            """,
            (plan_id, family_id, child_id, created_by_member_id),
        )
        return plan_id

    def _create_revision(
        self,
        plan_id,
        scope,
        pack_id,
        *,
        revision=1,
        start_date=None,
        end_date=None,
        rules="{}",
        include_scope=True,
        family_id=None,
        child_id=None,
    ):
        if start_date is None:
            start_date = date(2026, 1, 1)
        if end_date is None:
            end_date = date(2026, 12, 31)
        if include_scope:
            if family_id is None:
                family_id = scope["family_id"]
            if child_id is None:
                child_id = scope["child_id"]
            self.conn.execute(
                """
                INSERT INTO family_plan_revisions
                    (family_plan_id, revision, family_id, child_id, pack_id,
                     start_date, end_date, rules)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    plan_id,
                    revision,
                    family_id,
                    child_id,
                    pack_id,
                    start_date,
                    end_date,
                    rules,
                ),
            )
        else:
            self.conn.execute(
                """
                INSERT INTO family_plan_revisions
                    (family_plan_id, revision, pack_id, start_date, end_date,
                     rules)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    plan_id,
                    revision,
                    pack_id,
                    start_date,
                    end_date,
                    rules,
                ),
            )

    def _create_delivery(
        self,
        *,
        plan_id,
        revision,
        scope,
        profile_id,
        pack_id,
        status="queued",
        delivery_id=None,
        child_id=None,
        family_id=None,
        include_scope=True,
        include_family_id=True,
    ):
        if delivery_id is None:
            delivery_id = str(uuid.uuid4())
        if child_id is None:
            child_id = scope["child_id"]
        if family_id is None:
            family_id = scope["family_id"]
        if include_scope and include_family_id:
            self.conn.execute(
                """
                INSERT INTO family_plan_deliveries
                    (id, family_plan_id, revision, family_id,
                     profile_id, child_id, pack_id, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    delivery_id,
                    plan_id,
                    revision,
                    family_id,
                    profile_id,
                    child_id,
                    pack_id,
                    status,
                ),
            )
        elif include_scope:
            self.conn.execute(
                """
                INSERT INTO family_plan_deliveries
                    (id, family_plan_id, revision, profile_id,
                     child_id, pack_id, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    delivery_id,
                    plan_id,
                    revision,
                    profile_id,
                    child_id,
                    pack_id,
                    status,
                ),
            )
        else:
            self.conn.execute(
                """
                INSERT INTO family_plan_deliveries
                    (id, family_plan_id, revision, profile_id, status)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    delivery_id,
                    plan_id,
                    revision,
                    profile_id,
                    status,
                ),
            )
        return delivery_id

    def _create_assignment(self, child_id, pack_id):
        teacher_account_id = self._create_account()
        class_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO classrooms (id, school_id, name)
            VALUES (%s, NULL, 'Class')
            """,
            (class_id,),
        )
        teaching_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO teaching (id, account_id, class_id, role, ended_at)
            VALUES (%s, %s, %s, 'lead', NULL)
            """,
            (teaching_id, teacher_account_id, class_id),
        )
        task_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO tasks (id, class_id, cancelled_at) VALUES (%s, %s, NULL)",
            (task_id, class_id),
        )
        self.conn.execute(
            """
            INSERT INTO task_revisions
                (task_id, revision, class_id, author_teaching_id, pack_id,
                 rules)
            VALUES (%s, 1, %s, %s, %s, '{}'::jsonb)
            """,
            (task_id, class_id, teaching_id, pack_id),
        )
        enrollment_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO enrollments (id, child_id, class_id, status)
            VALUES (%s, %s, %s, 'active')
            """,
            (enrollment_id, child_id, class_id),
        )
        grant_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO class_grants
                (id, enrollment_id, child_id, class_id, purpose, given_by)
            VALUES (%s, %s, %s, %s, 'task_feedback', %s)
            """,
            (
                grant_id,
                enrollment_id,
                child_id,
                class_id,
                teacher_account_id,
            ),
        )
        assignment_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO assignments
                (id, task_id, revision, pack_id, class_id, child_id,
                 enrollment_id, feedback_grant_id, status)
            VALUES (%s, %s, 1, %s, %s, %s, %s, %s, 'pending')
            """,
            (
                assignment_id,
                task_id,
                pack_id,
                class_id,
                child_id,
                enrollment_id,
                grant_id,
            ),
        )
        return assignment_id

    def _create_session(
        self,
        *,
        profile_id,
        child_id,
        pack_id,
        assignment_id=None,
        family_plan_id=None,
        family_plan_revision=None,
    ):
        session_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO reading_sessions
                (id, profile_id, child_id, pack_id, assignment_id,
                 family_plan_id, family_plan_revision, started_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                session_id,
                profile_id,
                child_id,
                pack_id,
                assignment_id,
                family_plan_id,
                family_plan_revision,
                _now(),
            ),
        )
        return session_id

    def _assert_rejected(self, sql, params=()):
        with self.assertRaises(psycopg.Error):
            self.conn.execute(sql, params)

    def test_empty_database_migration_is_classroom_independent(self):
        columns = self._query_all(
            """
            SELECT table_name, column_name
              FROM information_schema.columns
             WHERE table_schema = %s
               AND table_name IN (
                   'family_plans',
                   'family_plan_revisions',
                   'family_plan_deliveries'
               )
            """,
            (self.schema,),
        )
        column_names = {row["column_name"] for row in columns}
        self.assertTrue(column_names)
        self.assertNotIn("class_id", column_names)
        self.assertNotIn("classroom_id", column_names)
        self.assertNotIn("teaching_id", column_names)
        self.assertNotIn("enrollment_id", column_names)

        columns_by_table = {}
        for row in columns:
            columns_by_table.setdefault(row["table_name"], set()).add(
                row["column_name"]
            )
        self.assertIn(
            "created_by_member_id", columns_by_table["family_plans"]
        )
        self.assertNotIn("creator_member_id", columns_by_table["family_plans"])
        self.assertIn("revision", columns_by_table["family_plan_revisions"])
        self.assertIn("start_date", columns_by_table["family_plan_revisions"])
        self.assertIn("end_date", columns_by_table["family_plan_revisions"])
        self.assertNotIn("starts_on", columns_by_table["family_plan_revisions"])
        self.assertNotIn("ends_on", columns_by_table["family_plan_revisions"])
        self.assertIn("revision", columns_by_table["family_plan_deliveries"])
        self.assertNotIn(
            "family_plan_revision", columns_by_table["family_plan_deliveries"]
        )

        scope = self._create_family_scope()
        pack_id = self._create_pack("no-class")
        device = self._create_device_context(
            scope["family_id"], scope["child_id"]
        )
        plan_id = self._create_plan(scope)
        self._create_revision(plan_id, scope, pack_id)
        self._create_delivery(
            plan_id=plan_id,
            revision=1,
            scope=scope,
            profile_id=device["profile_id"],
            pack_id=pack_id,
        )
        self._create_session(
            profile_id=device["profile_id"],
            child_id=scope["child_id"],
            pack_id=pack_id,
            family_plan_id=plan_id,
            family_plan_revision=1,
        )
        self.assertEqual(
            self._scalar("SELECT count(*) FROM classrooms"), 0
        )
        self.assertEqual(
            self._scalar("SELECT count(*) FROM family_plan_deliveries"), 1
        )

    def test_plan_foreign_keys_reject_cross_family_creator_and_child(self):
        scope = self._create_family_scope()
        valid_plan_id = self._create_plan(scope)
        self.assertIsNotNone(valid_plan_id)

        # A same-family member who is not a guardian may still be the creator;
        # the database only requires family membership.
        member_without_access = self._create_member(scope["family_id"])
        self._create_plan(scope, created_by_member_id=member_without_access)

        self._assert_rejected(
            """
            INSERT INTO family_plans
                (id, family_id, child_id, created_by_member_id)
            VALUES (%s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                scope["family_id"],
                scope["other_child_id"],
                scope["member_id"],
            ),
        )
        self._assert_rejected(
            """
            INSERT INTO family_plans
                (id, family_id, child_id, created_by_member_id)
            VALUES (%s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                scope["family_id"],
                scope["child_id"],
                scope["other_member_id"],
            ),
        )
        self._assert_rejected(
            """
            INSERT INTO family_plans
                (id, family_id, child_id, created_by_member_id)
            VALUES (%s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                scope["other_family_id"],
                scope["other_child_id"],
                scope["member_id"],
            ),
        )

    def test_revision_pins_pack_dates_object_rules_and_same_scope(self):
        scope = self._create_family_scope()
        pack_id = self._create_pack("revision")
        other_pack_id = self._create_pack("other")
        plan_id = self._create_plan(scope)

        self._create_revision(
            plan_id,
            scope,
            pack_id,
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 1),
            rules='{"dailyMinutes": 20}',
        )
        row = self._query_one(
            """
            SELECT pack_id, start_date, end_date, rules
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 1
            """,
            (plan_id,),
        )
        self.assertEqual(row["pack_id"], pack_id)
        self.assertEqual(row["start_date"], date(2026, 2, 1))
        self.assertEqual(row["end_date"], date(2026, 2, 1))
        self.assertEqual(row["rules"], {"dailyMinutes": 20})

        # Scope columns can be derived from the plan when omitted.
        self._create_revision(
            plan_id, scope, pack_id, revision=2, include_scope=False
        )
        derived = self._query_one(
            """
            SELECT family_id, child_id
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 2
            """,
            (plan_id,),
        )
        self.assertEqual(derived["family_id"], scope["family_id"])
        self.assertEqual(derived["child_id"], scope["child_id"])

        invalid_revisions = (
            # End before start.
            (
                scope["family_id"],
                scope["child_id"],
                pack_id,
                date(2026, 2, 2),
                date(2026, 2, 1),
                "{}",
            ),
            # Pack must exist.
            (
                scope["family_id"],
                scope["child_id"],
                str(uuid.uuid4()),
                date(2026, 2, 1),
                date(2026, 2, 2),
                "{}",
            ),
            # Cross-family or cross-child scope.
            (
                scope["other_family_id"],
                scope["child_id"],
                pack_id,
                date(2026, 2, 1),
                date(2026, 2, 2),
                "{}",
            ),
            (
                scope["family_id"],
                scope["sibling_id"],
                pack_id,
                date(2026, 2, 1),
                date(2026, 2, 2),
                "{}",
            ),
            # Rules must be a JSON object.
            (
                scope["family_id"],
                scope["child_id"],
                pack_id,
                date(2026, 2, 1),
                date(2026, 2, 2),
                "[]",
            ),
            (
                scope["family_id"],
                scope["child_id"],
                pack_id,
                date(2026, 2, 1),
                date(2026, 2, 2),
                '"rules"',
            ),
            (
                scope["family_id"],
                scope["child_id"],
                pack_id,
                date(2026, 2, 1),
                date(2026, 2, 2),
                "null",
            ),
        )
        for index, values in enumerate(invalid_revisions):
            with self.subTest(index=index):
                self._assert_rejected(
                    """
                    INSERT INTO family_plan_revisions
                        (family_plan_id, revision, family_id, child_id, pack_id,
                         start_date, end_date, rules)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    """,
                    (plan_id, index + 10) + values,
                )
        self.assertEqual(
            self._scalar(
                "SELECT count(*) FROM family_plan_revisions "
                "WHERE family_plan_id = %s",
                (plan_id,),
            ),
            2,
        )
        self.assertIsNotNone(other_pack_id)

    def test_revisions_are_immutable_and_cannot_be_deleted(self):
        scope = self._create_family_scope()
        pack_id = self._create_pack("immutable")
        plan_id = self._create_plan(scope)
        self._create_revision(plan_id, scope, pack_id)

        for sql, params in (
            (
                """
                UPDATE family_plan_revisions
                   SET rules = '{"changed": true}'::jsonb
                 WHERE family_plan_id = %s AND revision = 1
                """,
                (plan_id,),
            ),
            (
                """
                UPDATE family_plan_revisions
                   SET start_date = date '2027-01-01'
                 WHERE family_plan_id = %s AND revision = 1
                """,
                (plan_id,),
            ),
            (
                """
                DELETE FROM family_plan_revisions
                 WHERE family_plan_id = %s AND revision = 1
                """,
                (plan_id,),
            ),
        ):
            with self.subTest(sql=sql.strip().split()[0]):
                self._assert_rejected(sql, params)

        row = self._query_one(
            """
            SELECT pack_id, start_date, end_date, rules
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 1
            """,
            (plan_id,),
        )
        self.assertEqual(row["pack_id"], pack_id)
        self.assertEqual(row["start_date"], date(2026, 1, 1))
        self.assertEqual(row["end_date"], date(2026, 12, 31))
        self.assertEqual(row["rules"], {})

    def test_delivery_dedup_scope_status_and_cancelled_history(self):
        scope = self._create_family_scope()
        pack_id = self._create_pack("delivery")
        other_pack_id = self._create_pack("other-delivery")
        plan_id = self._create_plan(scope)
        self._create_revision(plan_id, scope, pack_id, revision=1)
        self._create_revision(plan_id, scope, pack_id, revision=2)

        device_one = self._create_device_context(
            scope["family_id"], scope["child_id"]
        )
        device_two = self._create_device_context(
            scope["family_id"], scope["child_id"]
        )
        device_three = self._create_device_context(
            scope["family_id"], scope["child_id"]
        )
        sibling_device = self._create_device_context(
            scope["family_id"], scope["sibling_id"]
        )
        ended_device = self._create_device_context(
            scope["family_id"],
            scope["child_id"],
            profile_ended=True,
        )
        other_device = self._create_device_context(
            scope["other_family_id"], scope["other_child_id"]
        )

        delivery_id = self._create_delivery(
            plan_id=plan_id,
            revision=1,
            scope=scope,
            profile_id=device_one["profile_id"],
            pack_id=pack_id,
        )

        # The same revision/profile pair cannot be delivered twice.
        self._assert_rejected(
            """
            INSERT INTO family_plan_deliveries
                (id, family_plan_id, revision, family_id,
                 profile_id, child_id, pack_id, status)
            VALUES (%s, %s, 1, %s, %s, %s, %s, 'queued')
            """,
            (
                str(uuid.uuid4()),
                plan_id,
                scope["family_id"],
                device_one["profile_id"],
                scope["child_id"],
                pack_id,
            ),
        )
        # The same canonical pair deduplicates even when scope is derived.
        self._assert_rejected(
            """
            INSERT INTO family_plan_deliveries
                (id, family_plan_id, revision, profile_id, status)
            VALUES (%s, %s, 1, %s, 'received')
            """,
            (
                str(uuid.uuid4()),
                plan_id,
                device_one["profile_id"],
            ),
        )

        # A different active profile, or a different revision, is distinct.
        self._create_delivery(
            plan_id=plan_id,
            revision=1,
            scope=scope,
            profile_id=device_two["profile_id"],
            pack_id=pack_id,
        )
        self._create_delivery(
            plan_id=plan_id,
            revision=2,
            scope=scope,
            profile_id=device_one["profile_id"],
            pack_id=pack_id,
            status="received",
        )
        # Derived family/child/pack values can be omitted on insert.
        self._create_delivery(
            plan_id=plan_id,
            revision=2,
            scope=scope,
            profile_id=device_two["profile_id"],
            pack_id=pack_id,
            include_scope=False,
        )

        bad_deliveries = (
            # Wrong pack for the pinned revision.
            {
                "child_id": scope["child_id"],
                "profile_id": device_one["profile_id"],
                "pack_id": other_pack_id,
                "family_id": scope["family_id"],
            },
            # Wrong child/profile for the revision.
            {
                "child_id": scope["sibling_id"],
                "profile_id": sibling_device["profile_id"],
                "pack_id": pack_id,
                "family_id": scope["family_id"],
            },
            # Profile belongs to another child.
            {
                "child_id": scope["child_id"],
                "profile_id": other_device["profile_id"],
                "pack_id": pack_id,
                "family_id": scope["family_id"],
            },
            # Wrong family on the delivery.
            {
                "child_id": scope["child_id"],
                "profile_id": device_one["profile_id"],
                "pack_id": pack_id,
                "family_id": scope["other_family_id"],
            },
            # Ended profile is not effective.
            {
                "child_id": scope["child_id"],
                "profile_id": ended_device["profile_id"],
                "pack_id": pack_id,
                "family_id": scope["family_id"],
            },
        )
        for index, values in enumerate(bad_deliveries):
            with self.subTest(case=index):
                self._assert_rejected(
                    """
                    INSERT INTO family_plan_deliveries
                        (id, family_plan_id, revision, family_id,
                         profile_id, child_id, pack_id, status)
                    VALUES (%s, %s, 1, %s, %s, %s, %s, 'queued')
                    """,
                    (
                        str(uuid.uuid4()),
                        plan_id,
                        values["family_id"],
                        values["profile_id"],
                        values["child_id"],
                        values["pack_id"],
                    ),
                )

        # Only the documented delivery states are accepted, and status updates
        # retain the same delivery row (cancellation preserves history).
        for status in (
            "received",
            "downloading",
            "ready",
            "failed",
            "queued",
        ):
            self.conn.execute(
                """
                UPDATE family_plan_deliveries
                   SET status = %s
                 WHERE id = %s
                """,
                (status, delivery_id),
            )
            row = self._query_one(
                "SELECT status FROM family_plan_deliveries WHERE id = %s",
                (delivery_id,),
            )
            self.assertEqual(row["status"], status)

        self._assert_rejected(
            """
            UPDATE family_plan_deliveries
               SET status = 'pending'
             WHERE id = %s
            """,
            (delivery_id,),
        )
        self.conn.execute(
            """
            UPDATE family_plan_deliveries
               SET status = 'cancelled'
             WHERE id = %s
            """,
            (delivery_id,),
        )
        cancelled_delivery = self._query_one(
            "SELECT status FROM family_plan_deliveries WHERE id = %s",
            (delivery_id,),
        )
        self.assertEqual(cancelled_delivery["status"], "cancelled")
        # A cancelled delivery cannot be restored or changed.
        for status in ("queued", "received"):
            with self.subTest(restore_delivery=status):
                self._assert_rejected(
                    """
                    UPDATE family_plan_deliveries
                       SET status = %s
                     WHERE id = %s
                    """,
                    (status, delivery_id),
                )

        # Cancelling the plan marks it cancelled without deleting history.
        self.conn.execute(
            "UPDATE family_plans SET status = 'cancelled' WHERE id = %s",
            (plan_id,),
        )
        plan_row = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan_id,),
        )
        self.assertEqual(plan_row["status"], "cancelled")
        self.assertIsNotNone(plan_row["cancelled_at"])
        cancelled_at = plan_row["cancelled_at"]
        self.assertEqual(
            self._scalar(
                "SELECT count(*) FROM family_plan_revisions "
                "WHERE family_plan_id = %s",
                (plan_id,),
            ),
            2,
        )
        self.assertEqual(
            self._scalar(
                "SELECT count(*) FROM family_plan_deliveries "
                "WHERE family_plan_id = %s",
                (plan_id,),
            ),
            4,
        )

        # A cancelled plan is terminal and cannot be restored.
        for sql in (
            "UPDATE family_plans SET status = 'active' WHERE id = %s",
            "UPDATE family_plans SET status = 'active', cancelled_at = NULL "
            "WHERE id = %s",
            "UPDATE family_plans SET cancelled_at = NULL WHERE id = %s",
            "UPDATE family_plans SET status = 'cancelled', cancelled_at = NULL "
            "WHERE id = %s",
        ):
            with self.subTest(restore_plan=sql):
                self._assert_rejected(sql, (plan_id,))
        still_cancelled = self._query_one(
            """
            SELECT status, cancelled_at
              FROM family_plans
             WHERE id = %s
            """,
            (plan_id,),
        )
        self.assertEqual(still_cancelled["status"], "cancelled")
        self.assertEqual(still_cancelled["cancelled_at"], cancelled_at)

        # A cancelled plan cannot receive new deliveries for any profile.
        self._assert_rejected(
            """
            INSERT INTO family_plan_deliveries
                (id, family_plan_id, revision, family_id, profile_id,
                 child_id, pack_id, status)
            VALUES (%s, %s, 2, %s, %s, %s, %s, 'queued')
            """,
            (
                str(uuid.uuid4()),
                plan_id,
                scope["family_id"],
                device_three["profile_id"],
                scope["child_id"],
                pack_id,
            ),
        )
        self.assertEqual(
            self._scalar(
                "SELECT count(*) FROM family_plan_deliveries "
                "WHERE family_plan_id = %s",
                (plan_id,),
            ),
            4,
        )

    def test_reading_sessions_plan_pair_scope_and_legacy_sources(self):
        scope = self._create_family_scope()
        pack_id = self._create_pack("session")
        other_pack_id = self._create_pack("other-session")
        plan_id = self._create_plan(scope)
        self._create_revision(plan_id, scope, pack_id)
        device = self._create_device_context(
            scope["family_id"], scope["child_id"]
        )
        sibling_device = self._create_device_context(
            scope["family_id"], scope["sibling_id"]
        )

        # Family-plan session uses the revision and pins the same child/pack.
        plan_session_id = self._create_session(
            profile_id=device["profile_id"],
            child_id=scope["child_id"],
            pack_id=pack_id,
            family_plan_id=plan_id,
            family_plan_revision=1,
        )
        plan_session = self._query_one(
            """
            SELECT assignment_id, family_plan_id, family_plan_revision
              FROM reading_sessions
             WHERE id = %s
            """,
            (plan_session_id,),
        )
        self.assertIsNone(plan_session["assignment_id"])
        self.assertEqual(plan_session["family_plan_id"], plan_id)
        self.assertEqual(plan_session["family_plan_revision"], 1)

        # Existing free-reading sessions keep both sources null.
        free_session_id = self._create_session(
            profile_id=device["profile_id"],
            child_id=scope["child_id"],
            pack_id=pack_id,
        )
        free_session = self._query_one(
            """
            SELECT assignment_id, family_plan_id, family_plan_revision
              FROM reading_sessions
             WHERE id = %s
            """,
            (free_session_id,),
        )
        self.assertIsNone(free_session["assignment_id"])
        self.assertIsNone(free_session["family_plan_id"])
        self.assertIsNone(free_session["family_plan_revision"])

        # Existing classroom assignment sessions remain valid unchanged.
        assignment_id = self._create_assignment(
            scope["child_id"], pack_id
        )
        assignment_session_id = self._create_session(
            profile_id=device["profile_id"],
            child_id=scope["child_id"],
            pack_id=pack_id,
            assignment_id=assignment_id,
        )
        assignment_session = self._query_one(
            """
            SELECT assignment_id, family_plan_id, family_plan_revision
              FROM reading_sessions
             WHERE id = %s
            """,
            (assignment_session_id,),
        )
        self.assertEqual(
            assignment_session["assignment_id"], assignment_id
        )
        self.assertIsNone(assignment_session["family_plan_id"])
        self.assertIsNone(assignment_session["family_plan_revision"])

        # Paired columns cannot be half null.
        for family_plan_id, revision in (
            (plan_id, None),
            (None, 1),
        ):
            with self.subTest(plan=family_plan_id, revision=revision):
                self._assert_rejected(
                    """
                    INSERT INTO reading_sessions
                        (id, profile_id, child_id, pack_id, assignment_id,
                         family_plan_id, family_plan_revision, started_at)
                    VALUES (%s, %s, %s, %s, NULL, %s, %s, %s)
                    """,
                    (
                        str(uuid.uuid4()),
                        device["profile_id"],
                        scope["child_id"],
                        pack_id,
                        family_plan_id,
                        revision,
                        _now(),
                    ),
                )

        # Assignment and family-plan sources are mutually exclusive.
        self._assert_rejected(
            """
            INSERT INTO reading_sessions
                (id, profile_id, child_id, pack_id, assignment_id,
                 family_plan_id, family_plan_revision, started_at)
            VALUES (%s, %s, %s, %s, %s, %s, 1, %s)
            """,
            (
                str(uuid.uuid4()),
                device["profile_id"],
                scope["child_id"],
                pack_id,
                assignment_id,
                plan_id,
                _now(),
            ),
        )

        # Composite foreign key rejects wrong pack, wrong child and unknown
        # revision.
        bad_sessions = (
            {
                "profile_id": device["profile_id"],
                "child_id": scope["child_id"],
                "pack_id": other_pack_id,
                "family_plan_revision": 1,
            },
            {
                "profile_id": sibling_device["profile_id"],
                "child_id": scope["sibling_id"],
                "pack_id": pack_id,
                "family_plan_revision": 1,
            },
            {
                "profile_id": device["profile_id"],
                "child_id": scope["child_id"],
                "pack_id": pack_id,
                "family_plan_revision": 99,
            },
        )
        for index, values in enumerate(bad_sessions):
            with self.subTest(case=index):
                self._assert_rejected(
                    """
                    INSERT INTO reading_sessions
                        (id, profile_id, child_id, pack_id, assignment_id,
                         family_plan_id, family_plan_revision, started_at)
                    VALUES (%s, %s, %s, %s, NULL, %s, %s, %s)
                    """,
                    (
                        str(uuid.uuid4()),
                        values["profile_id"],
                        values["child_id"],
                        values["pack_id"],
                        plan_id,
                        values["family_plan_revision"],
                        _now(),
                    ),
                )

        self.assertEqual(
            self._scalar(
                "SELECT count(*) FROM reading_sessions WHERE child_id = %s",
                (scope["child_id"],),
            ),
            3,
        )


if __name__ == "__main__":
    unittest.main()
