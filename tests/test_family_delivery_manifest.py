"""FD-01 family plan delivery manifest and asset authorization tests.

Non-database route validation tests run without PostgreSQL.  Integration tests
run against an isolated temporary PostgreSQL schema migrated from 001 through
014, an isolated temporary asset store, and only BESIDE_TEST_DATABASE_URL.
All data is synthetic.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
DB_DIR = SERVER_DIR / "db"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

try:
    import psycopg
    from psycopg.conninfo import make_conninfo

    PSYCOPG_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    psycopg = None
    make_conninfo = None
    PSYCOPG_AVAILABLE = False

try:
    from fastapi.testclient import TestClient

    FASTAPI_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    TestClient = None
    FASTAPI_AVAILABLE = False

if PSYCOPG_AVAILABLE and FASTAPI_AVAILABLE:
    try:
        from app import main as app_main  # noqa: E402
        from app.catalog import (  # noqa: E402
            asset_routes,
            manifest_access,
            manifest_routes,
        )
        from app.plans import lifecycle  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        app_main = None
        asset_routes = None
        manifest_access = None
        manifest_routes = None
        lifecycle = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    app_main = None
    asset_routes = None
    manifest_access = None
    manifest_routes = None
    lifecycle = None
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


def _canonical_bytes(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _save_environ(names):
    return {name: os.environ.get(name) for name in names}


def _restore_environ(saved):
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def _connect(url, schema):
    conn = psycopg.connect(url, autocommit=True)
    conn.execute(f'SET search_path TO "{schema}", public')
    return conn


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping family delivery route validation tests",
)
class FamilyDeliveryRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL", "BESIDE_ASSET_STORE"))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("BESIDE_ASSET_STORE", None)
        self.client = TestClient(app_main.app)
        self.token = "A" * 43
        self.pack_id = str(uuid.uuid4())
        self.profile_id = str(uuid.uuid4())
        self.assignment_id = str(uuid.uuid4())
        self.delivery_id = str(uuid.uuid4())
        self.digest = hashlib.sha256(b"family delivery asset").hexdigest()

    def _manifest_path(self):
        return f"/v1/packs/{self.pack_id}/manifest"

    def _asset_path(self):
        return f"/v1/packs/{self.pack_id}/assets/{self.digest}"

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")

    def _bad_queries(self):
        profile = self.profile_id
        assignment = self.assignment_id
        delivery = self.delivery_id
        long_id = "a" * 129
        return (
            f"profile_id={profile}&assignment_id={assignment}"
            f"&delivery_id={delivery}",
            f"profile_id={profile}&assignment_id={assignment}&delivery_id=",
            f"profile_id={profile}&assignment_id=&delivery_id={delivery}",
            f"profile_id={profile}&delivery_id={delivery}"
            f"&delivery_id={delivery}",
            f"profile_id={profile}&delivery_id=",
            f"profile_id={profile}&delivery_id=bad%20id",
            f"profile_id={profile}&delivery_id=bad%09id",
            f"profile_id={profile}&delivery_id=bad%C3%A9id",
            f"profile_id={profile}&delivery_id={long_id}",
            f"profile_id={profile}&delivery_id=bad%00id",
            f"profile_id={profile}&delivery_id={delivery}&unknown=1",
            f"profile_id={profile}&delivery_id={delivery}"
            f"&assignment_id={assignment}",
            f"profile_id={profile}&delivery_id={delivery}"
            f"&delivery_id={delivery}",
        )

    def test_dual_duplicate_unknown_and_invalid_queries_return_400_without_db(
        self,
    ):
        with mock.patch.object(
            manifest_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid input must not touch db"),
        ) as connect:
            for base_path in (self._manifest_path(), self._asset_path()):
                for query in self._bad_queries():
                    with self.subTest(path=base_path, query=query):
                        response = self.client.get(
                            f"{base_path}?{query}",
                            headers={
                                "Authorization": f"Bearer {self.token}"
                            },
                        )
                        self.assertEqual(response.status_code, 400)
                        self._assert_no_store(response)
                        self.assertEqual(
                            response.json(), {"detail": "invalid request"}
                        )
            connect.assert_not_called()

    def test_delivery_parameter_is_registered_as_optional_query_param(self):
        openapi_paths = app_main.app.openapi()["paths"]
        for path in (
            "/v1/packs/{pack_id}/manifest",
            "/v1/packs/{pack_id}/assets/{sha256}",
        ):
            with self.subTest(path=path):
                operation = openapi_paths[path]["get"]
                by_name = {
                    (parameter.get("in"), parameter.get("name")): parameter
                    for parameter in operation.get("parameters", [])
                }
                self.assertIn(("query", "delivery_id"), by_name)
                self.assertFalse(
                    by_name[("query", "delivery_id")].get("required", False)
                )
                self.assertIn(("query", "assignment_id"), by_name)
                self.assertFalse(
                    by_name[("query", "assignment_id")].get(
                        "required", False
                    )
                )
                self.assertIn(("query", "profile_id"), by_name)
                self.assertTrue(
                    by_name[("query", "profile_id")].get("required")
                )


@unittest.skipUnless(
    PSYCOPG_AVAILABLE and FASTAPI_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping family delivery integration tests",
)
class FamilyDeliveryManifestIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL", "BESIDE_ASSET_STORE"))
        self.addCleanup(_restore_environ, self._saved)
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "fd01_" + uuid.uuid4().hex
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
        self.api_url = make_conninfo(
            url, options=f"-csearch_path={schema}"
        )
        os.environ["DATABASE_URL"] = self.api_url

        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root_dir = Path(self.tempdir.name)
        self.store = self.root_dir / "store"
        self.store.mkdir()
        os.environ["BESIDE_ASSET_STORE"] = str(self.store)

        self.conn = _connect(url, schema)
        self.addCleanup(self.conn.close)
        self.client = TestClient(app_main.app)

    @staticmethod
    def _drop_schema(admin, schema):
        try:
            admin.execute("SET search_path TO public")
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        finally:
            admin.close()

    def _create_account(self):
        account_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO accounts (id, auth_subject) VALUES (%s, %s)",
            (account_id, f"user-{uuid.uuid4().hex}"),
        )
        return account_id

    def _create_family(self, label="Delivery Family"):
        family_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, label),
        )
        return family_id

    def _create_child(self, family_id, nickname="Kid"):
        child_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO children (id, family_id, nickname) "
            "VALUES (%s, %s, %s)",
            (child_id, family_id, nickname),
        )
        return child_id

    def _create_member(self, family_id, account_id, *, is_admin=False):
        member_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO family_members
                (id, family_id, account_id, is_admin, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (member_id, family_id, account_id, is_admin, None),
        )
        return member_id

    def _create_guardian_account(self, family_id, child_id):
        account_id = self._create_account()
        member_id = self._create_member(family_id, account_id)
        self.conn.execute(
            """
            INSERT INTO child_access (member_id, child_id, family_id, role)
            VALUES (%s, %s, %s, 'guardian')
            """,
            (member_id, child_id, family_id),
        )
        return account_id, member_id

    def _create_device(self):
        device_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO devices (id, bootstrap_ref, state) "
            "VALUES (%s, %s, 'ready')",
            (device_id, f"boot-{uuid.uuid4().hex}"),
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

    def _create_profile(self, binding_id, child_id, family_id, *, ended=False):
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
        token=None,
        credential_expires_delta=timedelta(hours=1),
        credential_revoked=False,
    ):
        if family_id is None:
            family_id = self._create_family()
        if child_id is None:
            child_id = self._create_child(family_id)
        device_id = self._create_device()
        binding_id = self._create_binding(device_id, family_id)
        profile_id = self._create_profile(
            binding_id, child_id, family_id
        )
        token, credential_id = self._create_credential(
            device_id,
            binding_id,
            token=token,
            expires_delta=credential_expires_delta,
            revoked=credential_revoked,
        )
        return {
            "family_id": family_id,
            "child_id": child_id,
            "device_id": device_id,
            "binding_id": binding_id,
            "profile_id": profile_id,
            "token": token,
            "credential_id": credential_id,
        }

    def _insert_pack(
        self,
        *,
        visibility="public",
        family_id=None,
        expires_at=None,
        manifest=None,
    ):
        pack_id = str(uuid.uuid4())
        if manifest is None:
            manifest = {
                "bookId": "book-" + uuid.uuid4().hex,
                "editionId": "edition-" + uuid.uuid4().hex,
                "packRevision": 1,
            }
        canonical = _canonical_bytes(manifest)
        digest = hashlib.sha256(canonical).hexdigest()
        self.conn.execute(
            """
            INSERT INTO story_packs
                (id, book_id, edition_id, revision, manifest_key)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                pack_id,
                manifest["bookId"],
                manifest["editionId"],
                manifest["packRevision"],
                digest,
            ),
        )
        expiry = (
            expires_at
            if expires_at is not None
            else _now() + timedelta(days=30)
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
                canonical,
                digest,
                visibility,
                family_id,
                "fd01-review",
                expiry,
            ),
        )
        return pack_id, canonical

    def _create_asset_pack(
        self,
        data,
        *,
        visibility="family",
        family_id=None,
        expires_at=None,
    ):
        digest = hashlib.sha256(data).hexdigest()
        (self.store / digest).write_bytes(data)
        manifest = {
            "bookId": "book-" + uuid.uuid4().hex,
            "editionId": "edition-" + uuid.uuid4().hex,
            "packRevision": 1,
            "assets": [
                {
                    "path": "audio/a.bin",
                    "size": len(data),
                    "sha256": digest,
                }
            ],
        }
        pack_id, canonical = self._insert_pack(
            visibility=visibility,
            family_id=family_id,
            expires_at=expires_at,
            manifest=manifest,
        )
        return pack_id, digest, canonical

    def _insert_grant(self, profile_id, pack_id):
        self.conn.execute(
            """
            INSERT INTO device_pack_grants
                (id, profile_id, pack_id, granted_at, revoked_at)
            VALUES (%s, %s, %s, %s, NULL)
            """,
            (
                str(uuid.uuid4()),
                profile_id,
                pack_id,
                _now() - timedelta(minutes=5),
            ),
        )

    def _insert_assignment(self, child_id, pack_id):
        now = _now()
        account_id = self._create_account()
        classroom_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO classrooms (id, school_id, name) "
            "VALUES (%s, %s, %s)",
            (classroom_id, None, "Class"),
        )
        teaching_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO teaching (id, account_id, class_id, role, ended_at)
            VALUES (%s, %s, %s, 'lead', NULL)
            """,
            (teaching_id, account_id, classroom_id),
        )
        task_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO tasks (id, class_id, cancelled_at) "
            "VALUES (%s, %s, NULL)",
            (task_id, classroom_id),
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
            VALUES (%s, %s, %s, 'active')
            """,
            (enrollment_id, child_id, classroom_id),
        )
        grant_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO class_grants
                (id, enrollment_id, child_id, class_id, purpose, given_by,
                 granted_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, 'task_feedback', %s, %s, %s, NULL)
            """,
            (
                grant_id,
                enrollment_id,
                child_id,
                classroom_id,
                account_id,
                now - timedelta(hours=2),
                now + timedelta(hours=1),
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
                classroom_id,
                child_id,
                enrollment_id,
                grant_id,
            ),
        )
        return assignment_id

    def _create_plan(self, family_id, child_id, *, member_id=None):
        if member_id is None:
            _, member_id = self._create_guardian_account(
                family_id, child_id
            )
        plan_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO family_plans
                (id, family_id, child_id, created_by_member_id)
            VALUES (%s, %s, %s, %s)
            """,
            (plan_id, family_id, child_id, member_id),
        )
        return plan_id

    def _insert_revision(
        self, plan_id, family_id, child_id, pack_id, revision=1
    ):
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
                date(2026, 1, 1),
                date(2026, 12, 31),
                json.dumps(
                    {
                        "segmentIds": ["seg-1"],
                        "completion": "all",
                    }
                ),
            ),
        )

    def _insert_delivery(
        self,
        plan_id,
        revision,
        family_id,
        profile_id,
        child_id,
        pack_id,
        *,
        delivery_id=None,
        status="queued",
    ):
        if delivery_id is None:
            delivery_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO family_plan_deliveries
                (id, family_plan_id, revision, family_id, profile_id,
                 child_id, pack_id, status)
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
        return delivery_id

    def _create_family_delivery(
        self,
        context,
        pack_id,
        *,
        family_id=None,
        child_id=None,
        profile_id=None,
        revision=1,
        plan_id=None,
        member_id=None,
    ):
        family_id = family_id or context["family_id"]
        child_id = child_id or context["child_id"]
        profile_id = profile_id or context["profile_id"]
        if plan_id is None:
            plan_id = self._create_plan(
                family_id, child_id, member_id=member_id
            )
        self._insert_revision(
            plan_id, family_id, child_id, pack_id, revision
        )
        delivery_id = self._insert_delivery(
            plan_id,
            revision,
            family_id,
            profile_id,
            child_id,
            pack_id,
        )
        return plan_id, delivery_id

    def _get_manifest(
        self,
        token,
        pack_id,
        profile_id,
        *,
        assignment_id=None,
        delivery_id=None,
    ):
        params = {"profile_id": profile_id}
        if assignment_id is not None:
            params["assignment_id"] = assignment_id
        if delivery_id is not None:
            params["delivery_id"] = delivery_id
        return self.client.get(
            f"/v1/packs/{pack_id}/manifest",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )

    def _get_asset(
        self,
        token,
        pack_id,
        profile_id,
        sha256,
        *,
        assignment_id=None,
        delivery_id=None,
    ):
        params = {"profile_id": profile_id}
        if assignment_id is not None:
            params["assignment_id"] = assignment_id
        if delivery_id is not None:
            params["delivery_id"] = delivery_id
        return self.client.get(
            f"/v1/packs/{pack_id}/assets/{sha256}",
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")

    def _assert_404_sanitized(self, response, token=None):
        self.assertEqual(response.status_code, 404)
        self._assert_no_store(response)
        self.assertEqual(response.json(), {"detail": "not found"})
        if token is not None:
            self.assertNotIn(token, response.text)

    def _start_manifest_reader(self, context, pack_id, delivery_id):
        principal = SimpleNamespace(
            device_id=context["device_id"],
            credential_id=context["credential_id"],
            binding_id=context["binding_id"],
        )
        pid_ready = threading.Event()
        pid_holder = {}
        result_holder = {}

        def worker():
            conn = None
            try:
                conn = _connect(self.url, self.schema)
                pid_holder["pid"] = conn.execute(
                    "SELECT pg_backend_pid()"
                ).fetchone()[0]
                pid_ready.set()
                try:
                    data = manifest_access.read_published_manifest(
                        conn,
                        principal,
                        pack_id=pack_id,
                        profile_id=context["profile_id"],
                        delivery_id=delivery_id,
                    )
                    result_holder["outcome"] = ("ok", data)
                except manifest_access.ManifestNotFound:
                    result_holder["outcome"] = ("not_found", None)
                except BaseException as exc:  # pragma: no cover - failure path
                    result_holder["outcome"] = ("error", exc)
            except BaseException as exc:  # pragma: no cover - failure path
                result_holder["outcome"] = ("error", exc)
            finally:
                pid_ready.set()
                if conn is not None:
                    conn.close()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.assertTrue(
            pid_ready.wait(timeout=10), "manifest reader did not start"
        )
        self.assertIn("pid", pid_holder, result_holder.get("outcome"))
        return thread, pid_holder["pid"], result_holder

    def _assert_reader_waiting_on_lock(self, pid, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            row = self.admin.execute(
                "SELECT state, wait_event_type "
                "FROM pg_stat_activity WHERE pid = %s",
                (pid,),
            ).fetchone()
            if row is not None and row[0] == "active" and row[1] == "Lock":
                return
            time.sleep(0.02)
        self.fail("manifest reader did not block on the plan row lock")

    def _join_reader(self, thread, result_holder, timeout=20.0):
        thread.join(timeout=timeout)
        self.assertFalse(thread.is_alive(), "manifest reader hung")
        self.assertIn("outcome", result_holder, "reader produced no outcome")
        return result_holder["outcome"]

    def test_manifest_context_lock_is_shared_and_still_blocks_context_updates(
        self,
    ):
        context = self._setup_context()
        pack_id, canonical = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        plan_id, delivery_id = self._create_family_delivery(
            context, pack_id
        )
        controller = psycopg.connect(self.api_url, autocommit=False)
        self.addCleanup(controller.close)
        thread = None
        result_holder = {}
        try:
            controller.execute(
                "SELECT id FROM family_plans WHERE id = %s FOR UPDATE",
                (plan_id,),
            ).fetchone()
            thread, pid, result_holder = self._start_manifest_reader(
                context, pack_id, delivery_id
            )
            self._assert_reader_waiting_on_lock(pid)

            probe = _connect(self.url, self.schema)
            try:
                probe.execute("SET lock_timeout = '1s'")
                # This is the shared profile lock shape used by the plan
                # services; it must be compatible with the manifest reader.
                row = probe.execute(
                    """
                    SELECT p.id
                      FROM device_profiles AS p
                      JOIN device_bindings AS b
                        ON b.id = p.binding_id
                       AND b.family_id = p.family_id
                       AND b.ended_at IS NULL
                      JOIN devices AS d
                        ON d.id = b.device_id
                       AND d.state = 'ready'
                     WHERE p.id = %s
                     FOR SHARE OF p, b, d
                    """,
                    (context["profile_id"],),
                ).fetchone()
                self.assertIsNotNone(row)

                # Revocation/context updates must remain blocked until the
                # authorized read transaction finishes.
                probe.execute("SET lock_timeout = '250ms'")
                updates = (
                    (
                        "UPDATE devices SET state = 'lost' WHERE id = %s",
                        (context["device_id"],),
                    ),
                    (
                        "UPDATE device_bindings SET ended_at = now() "
                        "WHERE id = %s",
                        (context["binding_id"],),
                    ),
                    (
                        "UPDATE device_profiles SET ended_at = now() "
                        "WHERE id = %s",
                        (context["profile_id"],),
                    ),
                    (
                        "UPDATE device_credentials SET revoked_at = now() "
                        "WHERE id = %s",
                        (context["credential_id"],),
                    ),
                )
                for sql, params in updates:
                    with self.subTest(sql=sql):
                        with self.assertRaises(psycopg.Error) as raised:
                            probe.execute(sql, params)
                        self.assertEqual(raised.exception.sqlstate, "55P03")
            finally:
                probe.close()
        finally:
            controller.rollback()
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)
        outcome = self._join_reader(thread, result_holder)
        self.assertEqual(outcome, ("ok", canonical))

    def test_credential_expiring_while_waiting_for_plan_lock_is_rejected(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        plan_id, delivery_id = self._create_family_delivery(
            context, pack_id
        )
        controller = psycopg.connect(self.api_url, autocommit=False)
        self.addCleanup(controller.close)
        thread = None
        result_holder = {}
        try:
            controller.execute(
                "SELECT id FROM family_plans WHERE id = %s FOR UPDATE",
                (plan_id,),
            ).fetchone()
            expires_at = self.conn.execute(
                """
                UPDATE device_credentials
                   SET expires_at = clock_timestamp() + interval '1 second'
                 WHERE id = %s
             RETURNING expires_at
                """,
                (context["credential_id"],),
            ).fetchone()[0]
            thread, pid, result_holder = self._start_manifest_reader(
                context, pack_id, delivery_id
            )
            self._assert_reader_waiting_on_lock(pid)
            deadline = time.monotonic() + 5.0
            while not self.admin.execute(
                "SELECT clock_timestamp() >= %s", (expires_at,)
            ).fetchone()[0]:
                if time.monotonic() >= deadline:
                    self.fail("credential did not expire during wait")
                time.sleep(0.01)
            controller.rollback()
            outcome = self._join_reader(thread, result_holder)
            self.assertEqual(outcome[0], "error")
            self.assertIsInstance(
                outcome[1], manifest_access.ManifestCredentialInvalid
            )
            self.assertEqual(str(outcome[1]), "credential is expired")
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)

    def test_concurrent_cancel_does_not_authorize_old_delivery(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        guardian_account, guardian_member = self._create_guardian_account(
            context["family_id"], context["child_id"]
        )
        plan_id, delivery_id = self._create_family_delivery(
            context, pack_id, member_id=guardian_member
        )
        controller = psycopg.connect(self.api_url, autocommit=False)
        self.addCleanup(controller.close)
        thread = None
        result_holder = {}
        try:
            controller.execute(
                "SELECT id FROM family_plans WHERE id = %s FOR UPDATE",
                (plan_id,),
            ).fetchone()
            thread, pid, result_holder = self._start_manifest_reader(
                context, pack_id, delivery_id
            )
            self._assert_reader_waiting_on_lock(pid)
            cancelled = lifecycle.cancel_family_plan(
                controller, guardian_account, plan_id, 1
            )
            self.assertTrue(cancelled.cancelled)
            self.assertIn(delivery_id, cancelled.cancelled_delivery_ids)
            controller.commit()
            outcome = self._join_reader(thread, result_holder)
            self.assertEqual(outcome, ("not_found", None))
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)
        row = self.conn.execute(
            """
            SELECT p.status, d.status
              FROM family_plans AS p
              JOIN family_plan_deliveries AS d
                ON d.family_plan_id = p.id
             WHERE d.id = %s
            """,
            (delivery_id,),
        ).fetchone()
        self.assertEqual(row, ("cancelled", "cancelled"))

    def test_concurrent_revision_update_does_not_authorize_old_delivery(self):
        context = self._setup_context()
        manifest = {
            "bookId": "book-" + uuid.uuid4().hex,
            "editionId": "edition-" + uuid.uuid4().hex,
            "packRevision": 1,
            "segments": [
                {"segmentId": "seg-1", "page": 1},
                {"segmentId": "seg-2", "page": 2},
            ],
        }
        pack_id, _ = self._insert_pack(
            visibility="family",
            family_id=context["family_id"],
            manifest=manifest,
        )
        guardian_account, guardian_member = self._create_guardian_account(
            context["family_id"], context["child_id"]
        )
        plan_id, delivery_id = self._create_family_delivery(
            context, pack_id, member_id=guardian_member
        )
        controller = psycopg.connect(self.api_url, autocommit=False)
        self.addCleanup(controller.close)
        thread = None
        result_holder = {}
        try:
            controller.execute(
                "SELECT id FROM family_plans WHERE id = %s FOR UPDATE",
                (plan_id,),
            ).fetchone()
            thread, pid, result_holder = self._start_manifest_reader(
                context, pack_id, delivery_id
            )
            self._assert_reader_waiting_on_lock(pid)
            revised = lifecycle.update_family_plan(
                controller,
                guardian_account,
                plan_id,
                1,
                pack_id,
                ("seg-1",),
                date(2026, 2, 1),
                date(2026, 2, 28),
            )
            self.assertEqual(revised.revision, 2)
            self.assertIn(delivery_id, revised.cancelled_delivery_ids)
            controller.commit()
            outcome = self._join_reader(thread, result_holder)
            self.assertEqual(outcome, ("not_found", None))
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)
        row = self.conn.execute(
            "SELECT revision, status FROM family_plan_deliveries "
            "WHERE id = %s",
            (delivery_id,),
        ).fetchone()
        self.assertEqual(row, (1, "cancelled"))
        latest = self.conn.execute(
            "SELECT max(revision) FROM family_plan_revisions "
            "WHERE family_plan_id = %s",
            (plan_id,),
        ).fetchone()[0]
        self.assertEqual(latest, 2)

    def test_valid_family_delivery_authorizes_manifest_and_asset_without_grants(
        self,
    ):
        context = self._setup_context()
        data = b"fd01 valid family delivery asset bytes"
        pack_id, digest, canonical = self._create_asset_pack(
            data,
            visibility="family",
            family_id=context["family_id"],
        )
        _, delivery_id = self._create_family_delivery(context, pack_id)

        # No free-reading grant exists; the explicit delivery is required.
        no_delivery = self._get_manifest(
            context["token"], pack_id, context["profile_id"]
        )
        self._assert_404_sanitized(no_delivery, context["token"])

        manifest = self._get_manifest(
            context["token"],
            pack_id,
            context["profile_id"],
            delivery_id=delivery_id,
        )
        self.assertEqual(manifest.status_code, 200)
        self._assert_no_store(manifest)
        self.assertEqual(manifest.content, canonical)
        self.assertNotIn(context["token"], manifest.text)

        no_delivery_asset = self._get_asset(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
        )
        self._assert_404_sanitized(no_delivery_asset, context["token"])

        asset = self._get_asset(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            delivery_id=delivery_id,
        )
        self.assertEqual(asset.status_code, 200)
        self._assert_no_store(asset)
        self.assertEqual(asset.content, data)
        self.assertEqual(asset.headers.get("etag"), f'"{digest}"')

    def test_original_assignment_and_free_reading_paths_remain_unchanged(
        self,
    ):
        context = self._setup_context()
        data = b"fd01 original behavior asset"
        free_pack, free_digest, free_bytes = self._create_asset_pack(
            data, visibility="public"
        )

        ungranted = self._get_manifest(
            context["token"], free_pack, context["profile_id"]
        )
        self._assert_404_sanitized(ungranted)

        self._insert_grant(context["profile_id"], free_pack)
        free_manifest = self._get_manifest(
            context["token"], free_pack, context["profile_id"]
        )
        self.assertEqual(free_manifest.status_code, 200)
        self._assert_no_store(free_manifest)
        self.assertEqual(free_manifest.content, free_bytes)
        free_asset = self._get_asset(
            context["token"],
            free_pack,
            context["profile_id"],
            free_digest,
        )
        self.assertEqual(free_asset.status_code, 200)
        self._assert_no_store(free_asset)
        self.assertEqual(free_asset.content, data)

        class_pack, class_digest, class_bytes = self._create_asset_pack(
            b"fd01 class assignment asset", visibility="public"
        )
        assignment_id = self._insert_assignment(
            context["child_id"], class_pack
        )
        class_manifest = self._get_manifest(
            context["token"],
            class_pack,
            context["profile_id"],
            assignment_id=assignment_id,
        )
        self.assertEqual(class_manifest.status_code, 200)
        self._assert_no_store(class_manifest)
        self.assertEqual(class_manifest.content, class_bytes)
        class_asset = self._get_asset(
            context["token"],
            class_pack,
            context["profile_id"],
            class_digest,
            assignment_id=assignment_id,
        )
        self.assertEqual(class_asset.status_code, 200)
        self._assert_no_store(class_asset)
        self.assertEqual(class_asset.content, b"fd01 class assignment asset")

    def test_invalid_delivery_never_falls_back_to_free_grant_or_assignment(
        self,
    ):
        context = self._setup_context()
        data = b"fd01 no fallback asset"
        pack_id, digest, _ = self._create_asset_pack(
            data, visibility="public"
        )
        self._insert_grant(context["profile_id"], pack_id)
        assignment_id = self._insert_assignment(
            context["child_id"], pack_id
        )
        unknown_delivery = str(uuid.uuid4())

        denied_manifest = self._get_manifest(
            context["token"],
            pack_id,
            context["profile_id"],
            delivery_id=unknown_delivery,
        )
        self._assert_404_sanitized(denied_manifest, context["token"])
        denied_asset = self._get_asset(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            delivery_id=unknown_delivery,
        )
        self._assert_404_sanitized(denied_asset, context["token"])

        # Supplying both selectors is rejected even when both are valid.
        plan_id, delivery_id = self._create_family_delivery(
            context, pack_id
        )
        self.assertIsNotNone(plan_id)
        dual = self.client.get(
            f"/v1/packs/{pack_id}/manifest",
            params={
                "profile_id": context["profile_id"],
                "assignment_id": assignment_id,
                "delivery_id": delivery_id,
            },
            headers={"Authorization": f"Bearer {context['token']}"},
        )
        self.assertEqual(dual.status_code, 400)
        self._assert_no_store(dual)
        self.assertEqual(dual.json(), {"detail": "invalid request"})

    def test_cross_profile_device_child_family_and_pack_are_rejected(self):
        context_one = self._setup_context()
        family_id = context_one["family_id"]
        data = b"fd01 scoped family asset"
        pack_one, digest_one, _ = self._create_asset_pack(
            data, visibility="family", family_id=family_id
        )
        plan_one, delivery_one = self._create_family_delivery(
            context_one, pack_one
        )
        self.assertIsNotNone(plan_one)

        # Another child/profile/device in the same family.
        context_two = self._setup_context(family_id=family_id)
        # Another family with its own device/profile.
        context_three = self._setup_context()

        # Cross profile: same family, different active profile.
        cross_profile = self._get_manifest(
            context_two["token"],
            pack_one,
            context_two["profile_id"],
            delivery_id=delivery_one,
        )
        self._assert_404_sanitized(cross_profile)
        cross_profile_asset = self._get_asset(
            context_two["token"],
            pack_one,
            context_two["profile_id"],
            digest_one,
            delivery_id=delivery_one,
        )
        self._assert_404_sanitized(cross_profile_asset)

        # Cross device: credential of one device claims another device profile.
        cross_device = self._get_manifest(
            context_two["token"],
            pack_one,
            context_one["profile_id"],
            delivery_id=delivery_one,
        )
        self._assert_404_sanitized(cross_device)
        cross_device_asset = self._get_asset(
            context_two["token"],
            pack_one,
            context_one["profile_id"],
            digest_one,
            delivery_id=delivery_one,
        )
        self._assert_404_sanitized(cross_device_asset)

        # Cross child: delivery addressed to the sibling cannot be used here.
        sibling_plan, sibling_delivery = self._create_family_delivery(
            context_two, pack_one
        )
        self.assertIsNotNone(sibling_plan)
        sibling_ok = self._get_manifest(
            context_two["token"],
            pack_one,
            context_two["profile_id"],
            delivery_id=sibling_delivery,
        )
        self.assertEqual(sibling_ok.status_code, 200)
        cross_child = self._get_manifest(
            context_one["token"],
            pack_one,
            context_one["profile_id"],
            delivery_id=sibling_delivery,
        )
        self._assert_404_sanitized(cross_child)

        # Cross family: another family's credential cannot use this delivery,
        # even when the requested pack is public.
        public_pack, public_digest, _ = self._create_asset_pack(
            b"fd01 public pack", visibility="public"
        )
        _, public_delivery = self._create_family_delivery(
            context_one, public_pack
        )
        cross_family = self._get_manifest(
            context_three["token"],
            public_pack,
            context_three["profile_id"],
            delivery_id=public_delivery,
        )
        self._assert_404_sanitized(cross_family)
        cross_family_asset = self._get_asset(
            context_three["token"],
            public_pack,
            context_three["profile_id"],
            public_digest,
            delivery_id=public_delivery,
        )
        self._assert_404_sanitized(cross_family_asset)

        # Cross pack: a valid delivery for one pack cannot authorize another.
        other_pack, other_digest, _ = self._create_asset_pack(
            b"fd01 other family pack",
            visibility="family",
            family_id=family_id,
        )
        cross_pack = self._get_manifest(
            context_one["token"],
            other_pack,
            context_one["profile_id"],
            delivery_id=delivery_one,
        )
        self._assert_404_sanitized(cross_pack)
        cross_pack_asset = self._get_asset(
            context_one["token"],
            other_pack,
            context_one["profile_id"],
            other_digest,
            delivery_id=delivery_one,
        )
        self._assert_404_sanitized(cross_pack_asset)

    def test_cancelled_delivery_and_cancelled_plan_are_rejected(self):
        context = self._setup_context()
        data = b"fd01 cancelled asset"
        pack_id, digest, _ = self._create_asset_pack(
            data, visibility="family", family_id=context["family_id"]
        )

        _, cancelled_delivery = self._create_family_delivery(
            context, pack_id
        )
        self.conn.execute(
            "UPDATE family_plan_deliveries SET status = 'cancelled' "
            "WHERE id = %s",
            (cancelled_delivery,),
        )
        cancelled_manifest = self._get_manifest(
            context["token"],
            pack_id,
            context["profile_id"],
            delivery_id=cancelled_delivery,
        )
        self._assert_404_sanitized(cancelled_manifest, context["token"])
        cancelled_asset = self._get_asset(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            delivery_id=cancelled_delivery,
        )
        self._assert_404_sanitized(cancelled_asset, context["token"])

        cancelled_plan_id, plan_delivery = self._create_family_delivery(
            context, pack_id
        )
        self.conn.execute(
            "UPDATE family_plans SET status = 'cancelled' WHERE id = %s",
            (cancelled_plan_id,),
        )
        cancelled_plan_manifest = self._get_manifest(
            context["token"],
            pack_id,
            context["profile_id"],
            delivery_id=plan_delivery,
        )
        self._assert_404_sanitized(
            cancelled_plan_manifest, context["token"]
        )
        cancelled_plan_asset = self._get_asset(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            delivery_id=plan_delivery,
        )
        self._assert_404_sanitized(cancelled_plan_asset, context["token"])

    def test_stale_revision_is_rejected_and_current_revision_is_allowed(self):
        context = self._setup_context()
        data = b"fd01 revision asset"
        pack_id, digest, canonical = self._create_asset_pack(
            data, visibility="family", family_id=context["family_id"]
        )
        plan_id, old_delivery = self._create_family_delivery(
            context, pack_id, revision=1
        )

        self._insert_revision(
            plan_id,
            context["family_id"],
            context["child_id"],
            pack_id,
            revision=2,
        )

        stale_manifest = self._get_manifest(
            context["token"],
            pack_id,
            context["profile_id"],
            delivery_id=old_delivery,
        )
        self._assert_404_sanitized(stale_manifest, context["token"])
        stale_asset = self._get_asset(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            delivery_id=old_delivery,
        )
        self._assert_404_sanitized(stale_asset, context["token"])

        current_delivery = self._insert_delivery(
            plan_id,
            2,
            context["family_id"],
            context["profile_id"],
            context["child_id"],
            pack_id,
        )
        current_manifest = self._get_manifest(
            context["token"],
            pack_id,
            context["profile_id"],
            delivery_id=current_delivery,
        )
        self.assertEqual(current_manifest.status_code, 200)
        self._assert_no_store(current_manifest)
        self.assertEqual(current_manifest.content, canonical)
        current_asset = self._get_asset(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            delivery_id=current_delivery,
        )
        self.assertEqual(current_asset.status_code, 200)
        self._assert_no_store(current_asset)
        self.assertEqual(current_asset.content, data)

    def test_revoked_credential_is_still_rejected_with_valid_delivery(self):
        context = self._setup_context()
        data = b"fd01 revoked credential asset"
        pack_id, digest, _ = self._create_asset_pack(
            data, visibility="family", family_id=context["family_id"]
        )
        _, delivery_id = self._create_family_delivery(context, pack_id)
        self.conn.execute(
            "UPDATE device_credentials SET revoked_at = now() WHERE id = %s",
            (context["credential_id"],),
        )

        manifest = self._get_manifest(
            context["token"],
            pack_id,
            context["profile_id"],
            delivery_id=delivery_id,
        )
        self.assertEqual(manifest.status_code, 401)
        self.assertEqual(
            manifest.headers.get("www-authenticate"), "Bearer"
        )
        self._assert_no_store(manifest)
        self.assertEqual(manifest.json(), {"detail": "unauthorized"})

        asset = self._get_asset(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            delivery_id=delivery_id,
        )
        self.assertEqual(asset.status_code, 401)
        self._assert_no_store(asset)
        self.assertEqual(asset.json(), {"detail": "unauthorized"})


if __name__ == "__main__":
    unittest.main()
