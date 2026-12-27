"""PLAN-01 family plan creation service tests.

These integration tests run against a fresh, isolated temporary PostgreSQL
schema migrated from 001 through 014 and use only BESIDE_TEST_DATABASE_URL.
They exercise real authorization, publication verification, idempotency,
concurrency, rollback and delivery behavior through the internal service.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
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
        from app.catalog import publications
        from app.plans import service

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        publications = None
        service = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    publications = None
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
    "creation tests",
)
class FamilyPlanCreateTests(unittest.TestCase):
    def setUp(self):
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "plan01_" + uuid.uuid4().hex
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

    def _scalar(self, sql, params=()):
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()[0]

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
        expires_at="2099-12-31T23:59:59Z",
    ):
        if pages is None:
            pages = tuple(range(1, len(segment_ids) + 1))
        else:
            pages = tuple(pages)
            if len(pages) != len(segment_ids):
                raise ValueError("pages must match segment_ids")
        asset_bytes = b"plan01-fixture-audio-" + uuid.uuid4().bytes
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
            "title": "PLAN-01 published fixture",
            "rights": {
                "scope": "family" if visibility == "family" else "public",
                "expiresAt": expires_at,
                "reviewReference": "plan01-review",
            },
            "sources": [
                {"id": "src-1", "provenance": "PLAN-01 test fixture"}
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
                    "page": pages[index],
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
            review_reference="plan01-review",
        )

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

    def _insert_row(self, table, values):
        columns = list(values)
        quoted_columns = ", ".join(
            '"' + column.replace('"', '""') + '"'
            for column in columns
        )
        placeholders = ", ".join(["%s"] * len(columns))
        self.conn.execute(
            f"INSERT INTO {table} ({quoted_columns}) "
            f"VALUES ({placeholders})",
            tuple(values[column] for column in columns),
        )

    def _create_expired_pack(self):
        valid_pack_id = self._publish_pack()
        pack_row = self._query_one(
            "SELECT * FROM story_packs WHERE id = %s",
            (valid_pack_id,),
        )
        publication_row = self._query_one(
            "SELECT * FROM story_pack_publications WHERE pack_id = %s",
            (valid_pack_id,),
        )
        expired_pack_id = str(uuid.uuid4())

        pack_values = dict(pack_row)
        pack_values["id"] = expired_pack_id
        pack_values["book_id"] = "book-expired-" + uuid.uuid4().hex
        pack_values["edition_id"] = "edition-expired-" + uuid.uuid4().hex
        self._insert_row("story_packs", pack_values)

        clock = self._query_one(
            """
            SELECT now() - interval '2 days' AS earlier,
                   now() - interval '1 day' AS past,
                   now() - interval '1 minute' AS expired
            """
        )
        publication_values = dict(publication_row)
        publication_values["pack_id"] = expired_pack_id
        publication_values["expires_at"] = clock["expired"]
        if "published_at" in publication_values:
            publication_values["published_at"] = clock["past"]
        if "created_at" in publication_values:
            publication_values["created_at"] = clock["earlier"]
        if "updated_at" in publication_values:
            publication_values["updated_at"] = clock["past"]
        self._insert_row("story_pack_publications", publication_values)
        return expired_pack_id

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

    def _count(self, table, where="", params=()):
        sql = f"SELECT count(*) FROM {table}"
        if where:
            sql += " WHERE " + where
        return self._scalar(sql, params)

    def test_create_plan_deliveries_only_for_effective_child_profiles(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, member_id = self._add_guardian_account(
            family_id, child_id
        )
        pack_id = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3")
        )

        active = self._create_device_context(family_id, child_id)
        self._create_device_context(
            family_id, child_id, profile_ended=True
        )
        self._create_device_context(
            family_id, child_id, binding_ended=True
        )
        lost_device = self._create_device_context(family_id, child_id)
        self.conn.execute(
            "UPDATE devices SET state = 'lost' WHERE id = %s",
            (lost_device["device_id"],),
        )
        sibling_id = self._create_child(family_id, "Sibling")
        self._create_device_context(family_id, sibling_id)
        other_family_id = self._create_family("Other Family")
        other_child_id = self._create_child(other_family_id, "Other Kid")
        self._create_device_context(other_family_id, other_child_id)

        result = self._create_plan(
            account_id,
            child_id,
            pack_id,
            idempotency_key="effective-profiles",
            segment_ids=("seg-1", "seg-3"),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 28),
        )
        self.assertTrue(result.created)
        self.assertFalse(result.duplicate)
        self.assertEqual(result.revision, 1)
        self.assertEqual(result.family_id, family_id)
        self.assertEqual(result.child_id, child_id)
        self.assertEqual(result.pack_id, pack_id)
        self.assertEqual(len(result.delivery_ids), 1)

        plan_row = self._query_one(
            """
            SELECT family_id, child_id, created_by_member_id, status
              FROM family_plans
             WHERE id = %s
            """,
            (result.family_plan_id,),
        )
        self.assertEqual(plan_row["family_id"], family_id)
        self.assertEqual(plan_row["child_id"], child_id)
        self.assertEqual(plan_row["created_by_member_id"], member_id)
        self.assertEqual(plan_row["status"], "active")

        revision = self._query_one(
            """
            SELECT family_id, child_id, pack_id, start_date, end_date, rules
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 1
            """,
            (result.family_plan_id,),
        )
        self.assertEqual(revision["family_id"], family_id)
        self.assertEqual(revision["child_id"], child_id)
        self.assertEqual(revision["pack_id"], pack_id)
        self.assertEqual(revision["start_date"], date(2026, 2, 1))
        self.assertEqual(revision["end_date"], date(2026, 2, 28))
        self.assertEqual(
            revision["rules"],
            {"segmentIds": ["seg-1", "seg-3"], "completion": "all"},
        )

        delivery = self._query_one(
            """
            SELECT family_plan_id, revision, family_id, profile_id,
                   child_id, pack_id, status
              FROM family_plan_deliveries
             WHERE id = %s
            """,
            (result.delivery_ids[0],),
        )
        self.assertEqual(delivery["family_plan_id"], result.family_plan_id)
        self.assertEqual(delivery["revision"], 1)
        self.assertEqual(delivery["family_id"], family_id)
        self.assertEqual(delivery["profile_id"], active["profile_id"])
        self.assertEqual(delivery["child_id"], child_id)
        self.assertEqual(delivery["pack_id"], pack_id)
        self.assertEqual(delivery["status"], "queued")
        self.assertEqual(
            self._count("family_plan_deliveries"), 1
        )

        request_row = self._query_one(
            """
            SELECT account_id, idempotency_key, request_fingerprint,
                   family_plan_id
              FROM family_plan_requests
             WHERE account_id = %s AND idempotency_key = %s
            """,
            (account_id, "effective-profiles"),
        )
        self.assertEqual(request_row["family_plan_id"], result.family_plan_id)
        self.assertEqual(len(request_row["request_fingerprint"]), 64)

        # A child with no effective device profile still gets a plan.
        second_child_id = self._create_child(family_id, "No Device")
        self._add_child_access(
            member_id, second_child_id, family_id, role="guardian"
        )
        no_device = self._create_plan(
            account_id,
            second_child_id,
            pack_id,
            idempotency_key="no-device",
            segment_ids=("seg-2",),
            start_date=date(2026, 3, 1),
            end_date=date(2026, 3, 1),
        )
        self.assertTrue(no_device.created)
        self.assertEqual(no_device.delivery_ids, ())
        self.assertEqual(
            self._count(
                "family_plan_deliveries",
                "family_plan_id = %s",
                (no_device.family_plan_id,),
            ),
            0,
        )
        self.assertEqual(
            self._count(
                "family_plans", "child_id = %s", (second_child_id,)
            ),
            1,
        )

    def test_authorization_requires_active_account_and_guardian_relationship(self):
        pack_id = self._publish_pack()
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        other_family_id = self._create_family("Other Family")
        other_child_id = self._create_child(other_family_id, "Other Kid")

        disabled_account, _ = self._add_guardian_account(
            family_id, child_id, disabled=True
        )
        companion_account, _ = self._add_guardian_account(
            family_id, child_id, role="companion"
        )
        ended_account, _ = self._add_guardian_account(
            family_id, child_id, ended_member=True
        )
        other_family_account, _ = self._add_guardian_account(
            other_family_id, other_child_id
        )
        sibling_id = self._create_child(family_id, "Sibling")
        sibling_account, _ = self._add_guardian_account(
            family_id, sibling_id
        )

        bad_accounts = (
            disabled_account,
            companion_account,
            ended_account,
            other_family_account,
            sibling_account,
            str(uuid.uuid4()),
        )
        for index, account_id in enumerate(bad_accounts):
            with self.subTest(account=index):
                with self.assertRaises(service.FamilyPlanAccessDenied):
                    self._create_plan(
                        account_id,
                        child_id,
                        pack_id,
                        idempotency_key=f"bad-auth-{index}",
                    )
        self.assertEqual(self._count("family_plans"), 0)
        self.assertEqual(self._count("family_plan_requests"), 0)

    def test_cross_family_pack_scope_and_same_family_private_pack(self):
        family_one = self._create_family("Family One")
        child_one = self._create_child(family_one)
        account_one, _ = self._add_guardian_account(
            family_one, child_one
        )
        family_two = self._create_family("Family Two")
        child_two = self._create_child(family_two)
        account_two, _ = self._add_guardian_account(
            family_two, child_two
        )

        private_two = self._publish_pack(
            visibility="family", family_id=family_two
        )
        with self.assertRaises(service.FamilyPlanPackUnavailable):
            self._create_plan(
                account_one,
                child_one,
                private_two,
                idempotency_key="cross-family-pack",
            )
        self.assertEqual(self._count("family_plans"), 0)

        private_one = self._publish_pack(
            visibility="family", family_id=family_one
        )
        result = self._create_plan(
            account_one,
            child_one,
            private_one,
            idempotency_key="same-family-pack",
            segment_ids=("seg-2",),
        )
        self.assertTrue(result.created)
        # The other family can use its own private pack.
        other_result = self._create_plan(
            account_two,
            child_two,
            private_two,
            idempotency_key="other-family-pack",
        )
        self.assertTrue(other_result.created)

    def test_manifest_allows_same_page_segments_and_rejects_descending_pages(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        pack_id = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3"),
            pages=(1, 1, 2),
        )

        result = self._create_plan(
            account_id,
            child_id,
            pack_id,
            idempotency_key="same-page-segments",
            segment_ids=("seg-1", "seg-2"),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 2, 28),
        )
        self.assertTrue(result.created)
        self.assertEqual(
            result.rules,
            {"segmentIds": ["seg-1", "seg-2"], "completion": "all"},
        )
        revision = self._query_one(
            """
            SELECT rules
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 1
            """,
            (result.family_plan_id,),
        )
        self.assertEqual(
            revision["rules"],
            {"segmentIds": ["seg-1", "seg-2"], "completion": "all"},
        )

        with self.assertRaises(service.FamilyPlanManifestIntegrityError):
            service._manifest_segment_ids(
                {
                    "segments": [
                        {"segmentId": "seg-a", "page": 2},
                        {"segmentId": "seg-b", "page": 1},
                    ]
                }
            )

    def test_invalid_segments_and_dates_are_rejected_without_rows(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        pack_id = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3")
        )

        invalid_segment_cases = (
            [],
            ["seg-1", "seg-1"],
            ["seg-missing"],
            ["seg-2", "seg-1"],
            ["seg-1", 123],
            "seg-1",
            None,
        )
        for index, segments in enumerate(invalid_segment_cases):
            with self.subTest(segments=segments):
                with self.assertRaises(service.InvalidFamilyPlanInput):
                    self._create_plan(
                        account_id,
                        child_id,
                        pack_id,
                        idempotency_key=f"bad-segments-{index}",
                        segment_ids=segments,
                    )

        invalid_date_cases = (
            (date(2026, 2, 2), date(2026, 2, 1)),
            (datetime(2026, 2, 1, 12, 0), date(2026, 2, 2)),
            ("2026-02-01", date(2026, 2, 2)),
            (date(2026, 2, 1), None),
        )
        for index, (start_date, end_date) in enumerate(
            invalid_date_cases
        ):
            with self.subTest(dates=(start_date, end_date)):
                with self.assertRaises(service.InvalidFamilyPlanInput):
                    self._create_plan(
                        account_id,
                        child_id,
                        pack_id,
                        idempotency_key=f"bad-dates-{index}",
                        start_date=start_date,
                        end_date=end_date,
                    )

        self.assertEqual(self._count("family_plans"), 0)
        self.assertEqual(self._count("family_plan_revisions"), 0)
        self.assertEqual(self._count("family_plan_deliveries"), 0)
        self.assertEqual(self._count("family_plan_requests"), 0)

    def test_unpublished_and_expired_story_packs_are_rejected(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        self._create_device_context(family_id, child_id)

        unpublished_pack = self._create_unpublished_pack()
        with self.assertRaises(service.FamilyPlanAccessDenied):
            self._create_plan(
                account_id,
                child_id,
                unpublished_pack,
                idempotency_key="unpublished-pack",
            )

        expired_pack = self._create_expired_pack()
        with self.assertRaises(service.FamilyPlanAccessDenied):
            self._create_plan(
                account_id,
                child_id,
                expired_pack,
                idempotency_key="expired-pack",
            )
        self.assertEqual(self._count("family_plans"), 0)
        self.assertEqual(self._count("family_plan_requests"), 0)

    def test_duplicate_returns_original_and_conflict_is_rejected(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, member_id = self._add_guardian_account(
            family_id, child_id
        )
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
            idempotency_key="duplicate-key",
            segment_ids=("seg-1", "seg-2"),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        self.assertTrue(first.created)
        self.assertFalse(first.duplicate)

        replay = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="duplicate-key",
            segment_ids=("seg-1", "seg-2"),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        self.assertFalse(replay.created)
        self.assertTrue(replay.duplicate)
        self.assertEqual(replay.family_plan_id, first.family_plan_id)
        self.assertEqual(replay.delivery_ids, first.delivery_ids)
        self.assertEqual(self._count("family_plans"), 1)
        self.assertEqual(self._count("family_plan_revisions"), 1)
        self.assertEqual(self._count("family_plan_deliveries"), 1)
        self.assertEqual(self._count("family_plan_requests"), 1)

        conflicts = (
            {
                "pack_id": pack_one,
                "segment_ids": ("seg-1", "seg-2", "seg-3"),
                "start_date": date(2026, 4, 1),
                "end_date": date(2026, 4, 30),
            },
            {
                "pack_id": pack_one,
                "segment_ids": ("seg-1", "seg-2"),
                "start_date": date(2026, 4, 2),
                "end_date": date(2026, 4, 30),
            },
            {
                "pack_id": pack_two,
                "segment_ids": ("seg-1", "seg-2"),
                "start_date": date(2026, 4, 1),
                "end_date": date(2026, 4, 30),
            },
        )
        for index, change in enumerate(conflicts):
            with self.subTest(conflict=index):
                with self.assertRaises(
                    service.FamilyPlanIdempotencyConflict
                ):
                    self._create_plan(
                        account_id,
                        child_id,
                        change["pack_id"],
                        idempotency_key="duplicate-key",
                        segment_ids=change["segment_ids"],
                        start_date=change["start_date"],
                        end_date=change["end_date"],
                    )
        self.assertEqual(self._count("family_plans"), 1)
        self.assertEqual(self._count("family_plan_requests"), 1)

        # The same content with a fresh key creates a separate plan.
        fresh = self._create_plan(
            account_id,
            child_id,
            pack_one,
            idempotency_key="duplicate-key-2",
            segment_ids=("seg-1", "seg-2"),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        self.assertTrue(fresh.created)
        self.assertNotEqual(fresh.family_plan_id, first.family_plan_id)
        self.assertEqual(self._count("family_plans"), 2)

        # A replay must revalidate current permissions. Keep another active
        # guardian before ending the original member.
        self._add_guardian_account(family_id, child_id)
        self.conn.execute(
            """
            UPDATE family_members
               SET ended_at = now()
             WHERE id = %s
            """,
            (member_id,),
        )
        with self.assertRaises(service.FamilyPlanAccessDenied):
            self._create_plan(
                account_id,
                child_id,
                pack_one,
                idempotency_key="duplicate-key",
                segment_ids=("seg-1", "seg-2"),
                start_date=date(2026, 4, 1),
                end_date=date(2026, 4, 30),
            )
        self.assertEqual(self._count("family_plans"), 2)
        self.assertEqual(self._count("family_plan_requests"), 2)

    def test_concurrent_identical_and_conflicting_requests_are_safe(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        self._create_device_context(family_id, child_id)
        pack_id = self._publish_pack(
            segment_ids=("seg-1", "seg-2", "seg-3")
        )

        connections = [
            _connect(self.url, self.schema),
            _connect(self.url, self.schema),
        ]
        self.addCleanup(lambda: [conn.close() for conn in connections])
        barrier = threading.Barrier(2)

        def identical_worker(index):
            barrier.wait(timeout=10)
            return self._create_plan(
                account_id,
                child_id,
                pack_id,
                idempotency_key="concurrent-same",
                segment_ids=("seg-1", "seg-2"),
                start_date=date(2026, 5, 1),
                end_date=date(2026, 5, 31),
                conn=connections[index],
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(identical_worker, index)
                for index in (0, 1)
            ]
            results = [future.result(timeout=30) for future in futures]

        self.assertEqual(
            results[0].family_plan_id, results[1].family_plan_id
        )
        self.assertEqual(
            sum(1 for result in results if result.created), 1
        )
        self.assertEqual(
            sum(1 for result in results if result.duplicate), 1
        )
        self.assertEqual(self._count("family_plans"), 1)
        self.assertEqual(self._count("family_plan_revisions"), 1)
        self.assertEqual(self._count("family_plan_deliveries"), 1)
        self.assertEqual(self._count("family_plan_requests"), 1)

        conflict_connections = [
            _connect(self.url, self.schema),
            _connect(self.url, self.schema),
        ]
        self.addCleanup(
            lambda: [conn.close() for conn in conflict_connections]
        )
        conflict_barrier = threading.Barrier(2)

        def conflict_worker(index, segment_ids):
            conflict_barrier.wait(timeout=10)
            try:
                result = self._create_plan(
                    account_id,
                    child_id,
                    pack_id,
                    idempotency_key="concurrent-conflict",
                    segment_ids=segment_ids,
                    start_date=date(2026, 6, 1),
                    end_date=date(2026, 6, 30),
                    conn=conflict_connections[index],
                )
                return ("created", result)
            except service.FamilyPlanIdempotencyConflict:
                return ("conflict", None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(conflict_worker, 0, ("seg-1",)),
                pool.submit(conflict_worker, 1, ("seg-2",)),
            ]
            outcomes = [future.result(timeout=30) for future in futures]

        self.assertEqual(
            sorted(outcome[0] for outcome in outcomes),
            ["conflict", "created"],
        )
        self.assertEqual(self._count("family_plans"), 2)
        self.assertEqual(self._count("family_plan_revisions"), 2)
        self.assertEqual(self._count("family_plan_deliveries"), 2)
        self.assertEqual(self._count("family_plan_requests"), 2)

    def test_failed_transaction_rolls_back_plan_revision_delivery_and_request(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, _ = self._add_guardian_account(family_id, child_id)
        self._create_device_context(family_id, child_id)
        pack_id = self._publish_pack()

        self.conn.execute(
            """
            CREATE FUNCTION fail_plan01_delivery() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'forced plan delivery failure';
            END $$;
            """
        )
        self.conn.execute(
            """
            CREATE TRIGGER fail_plan01_delivery_trigger
                BEFORE INSERT ON family_plan_deliveries
                FOR EACH ROW EXECUTE FUNCTION fail_plan01_delivery();
            """
        )
        with self.assertRaises(psycopg.Error):
            self._create_plan(
                account_id,
                child_id,
                pack_id,
                idempotency_key="rollback-delivery",
            )
        self.assertEqual(self._count("family_plans"), 0)
        self.assertEqual(self._count("family_plan_revisions"), 0)
        self.assertEqual(self._count("family_plan_deliveries"), 0)
        self.assertEqual(self._count("family_plan_requests"), 0)

        self.conn.execute(
            "DROP TRIGGER fail_plan01_delivery_trigger "
            "ON family_plan_deliveries"
        )
        # The failed key is not poisoned and succeeds once the failure is gone.
        retry = self._create_plan(
            account_id,
            child_id,
            pack_id,
            idempotency_key="rollback-delivery",
        )
        self.assertTrue(retry.created)
        self.assertEqual(self._count("family_plans"), 1)
        self.assertEqual(self._count("family_plan_requests"), 1)

        self.conn.execute(
            """
            CREATE FUNCTION fail_plan01_request() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'forced plan request failure';
            END $$;
            """
        )
        self.conn.execute(
            """
            CREATE TRIGGER fail_plan01_request_trigger
                BEFORE INSERT ON family_plan_requests
                FOR EACH ROW EXECUTE FUNCTION fail_plan01_request();
            """
        )
        with self.assertRaises(psycopg.Error):
            self._create_plan(
                account_id,
                child_id,
                pack_id,
                idempotency_key="rollback-request",
            )
        self.assertEqual(self._count("family_plans"), 1)
        self.assertEqual(self._count("family_plan_revisions"), 1)
        self.assertEqual(self._count("family_plan_deliveries"), 1)
        self.assertEqual(self._count("family_plan_requests"), 1)

        self.conn.execute(
            "DROP TRIGGER fail_plan01_request_trigger "
            "ON family_plan_requests"
        )

        # A caller-managed outer transaction can roll everything back too.
        outer_conn = _connect(self.url, self.schema)
        self.addCleanup(outer_conn.close)

        class _AbortOuter(Exception):
            pass

        with self.assertRaises(_AbortOuter):
            with outer_conn.transaction():
                self._create_plan(
                    account_id,
                    child_id,
                    pack_id,
                    idempotency_key="rollback-outer",
                    conn=outer_conn,
                )
                raise _AbortOuter()
        self.assertEqual(self._count("family_plans"), 1)
        self.assertEqual(self._count("family_plan_revisions"), 1)
        self.assertEqual(self._count("family_plan_deliveries"), 1)
        self.assertEqual(self._count("family_plan_requests"), 1)


if __name__ == "__main__":
    unittest.main()
