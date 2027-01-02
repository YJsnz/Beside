"""PACK-02 authenticated published manifest download tests.

Non-database route validation tests run without PostgreSQL.  Integration tests
run against an isolated temporary PostgreSQL schema containing migrations 001
through 011 and use only BESIDE_TEST_DATABASE_URL.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
import unittest
import uuid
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
        from app.catalog import manifest_routes  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        app_main = None
        manifest_routes = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    app_main = None
    manifest_routes = None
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
    "060_class_story_publications.sql",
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
    "skipping manifest route validation tests",
)
class PublishedManifestRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL",))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        self.client = TestClient(app_main.app)
        self.token = "A" * 43
        self.pack_id = str(uuid.uuid4())
        self.profile_id = str(uuid.uuid4())
        self.assignment_id = str(uuid.uuid4())

    def _path(self, pack_id=None):
        pack_id = pack_id or self.pack_id
        return f"/v1/packs/{pack_id}/manifest"

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")

    def test_missing_or_malformed_bearer_returns_401_without_db(self):
        bad_headers = (
            {},
            {"Authorization": ""},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer a b"},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer    "},
            {"Authorization": "Bearer short"},
            {"Authorization": "Bearer " + "A" * 42},
            {"Authorization": "Bearer " + "A" * 44},
            {"Authorization": "Bearer " + "!" * 43},
        )
        with mock.patch.object(
            manifest_routes.psycopg,
            "connect",
            side_effect=AssertionError("auth header must not touch db"),
        ) as connect:
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    response = self.client.get(
                        self._path(),
                        params={"profile_id": self.profile_id},
                        headers=headers,
                    )
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(
                        response.headers.get("www-authenticate"), "Bearer"
                    )
                    self._assert_no_store(response)
                    self.assertEqual(
                        response.json(), {"detail": "unauthorized"}
                    )
            connect.assert_not_called()

    def test_malformed_ids_duplicate_or_unknown_query_returns_400_without_db(
        self,
    ):
        long_id = "a" * 129
        valid_path = self._path()
        bad_requests = (
            (valid_path, {}, ""),
            (valid_path, {}, "profile_id="),
            (valid_path, {}, f"profile_id={self.profile_id}&profile_id={self.profile_id}"),
            (
                valid_path,
                {},
                f"profile_id={self.profile_id}&assignment_id={self.assignment_id}"
                f"&assignment_id={self.assignment_id}",
            ),
            (valid_path, {}, f"profile_id={self.profile_id}&unknown=1"),
            (valid_path, {}, f"profile_id={self.profile_id}&assignment_id="),
            (
                valid_path,
                {},
                f"profile_id={self.profile_id}&assignment_id=bad%20id",
            ),
            (valid_path, {}, "profile_id=bad%20id"),
            (valid_path, {}, "profile_id=bad%09id"),
            (valid_path, {}, "profile_id=bad%C3%A9id"),
            (valid_path, {}, f"profile_id={long_id}"),
            (valid_path, {}, "profile_id=bad%00id"),
            (self._path("bad%20id"), {}, f"profile_id={self.profile_id}"),
            (self._path("bad%09id"), {}, f"profile_id={self.profile_id}"),
            (self._path("bad%C3%A9id"), {}, f"profile_id={self.profile_id}"),
            (self._path(long_id), {}, f"profile_id={self.profile_id}"),
        )
        with mock.patch.object(
            manifest_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid input must not touch db"),
        ) as connect:
            for path, params, raw_query in bad_requests:
                with self.subTest(path=path, params=params, raw=raw_query):
                    url = path if raw_query is None else f"{path}?{raw_query}"
                    response = self.client.get(
                        url,
                        params=params if raw_query is None else None,
                        headers={"Authorization": f"Bearer {self.token}"},
                    )
                    self.assertEqual(response.status_code, 400)
                    self._assert_no_store(response)
                    self.assertEqual(
                        response.json(), {"detail": "invalid request"}
                    )
            connect.assert_not_called()

    def test_missing_database_url_returns_503_sanitized(self):
        response = self.client.get(
            self._path(),
            params={"profile_id": self.profile_id},
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(response.status_code, 503)
        self._assert_no_store(response)
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn("DATABASE_URL", response.text)

    def test_connection_error_returns_503_sanitized(self):
        secret = "postgresql://user:super-secret@db/internal"
        with mock.patch.object(
            manifest_routes.psycopg,
            "connect",
            side_effect=RuntimeError(secret),
        ):
            response = self.client.get(
                self._path(),
                params={"profile_id": self.profile_id},
                headers={"Authorization": f"Bearer {self.token}"},
            )
        self.assertEqual(response.status_code, 503)
        self._assert_no_store(response)
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn("super-secret", response.text)
        self.assertNotIn(secret, response.text)

    def test_registers_exactly_one_manifest_get_route_and_openapi(self):
        path = "/v1/packs/{pack_id}/manifest"
        openapi_paths = app_main.app.openapi()["paths"]
        paths_found = [candidate for candidate in openapi_paths if candidate == path]
        self.assertEqual(len(paths_found), 1)
        operation = openapi_paths[path]
        self.assertEqual(set(operation.keys()), {"get"})
        parameters = operation["get"].get("parameters", [])
        by_name = {
            (parameter.get("in"), parameter.get("name")): parameter
            for parameter in parameters
        }
        self.assertIn(("path", "pack_id"), by_name)
        self.assertTrue(by_name[("path", "pack_id")].get("required"))
        self.assertIn(("query", "profile_id"), by_name)
        self.assertTrue(by_name[("query", "profile_id")].get("required"))
        self.assertIn(("query", "assignment_id"), by_name)
        self.assertFalse(
            by_name[("query", "assignment_id")].get("required", False)
        )


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping manifest canonical bytes tests",
)
class PublishedManifestCanonicalBytesTests(unittest.TestCase):
    def test_noncanonical_json_bytes_are_rejected(self):
        from app.catalog.manifest_access import (
            ManifestIntegrityError,
            _canonical_manifest_bytes,
        )

        manifest = {
            "bookId": "book-1",
            "editionId": "edition-1",
            "packRevision": 1,
        }
        canonical = _canonical_bytes(manifest)
        noncanonical = json.dumps(
            manifest,
            sort_keys=True,
            separators=(",", ": "),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
        self.assertNotEqual(noncanonical, canonical)
        with self.assertRaises(ManifestIntegrityError):
            _canonical_manifest_bytes(noncanonical)
        self.assertEqual(
            _canonical_manifest_bytes(canonical),
            canonical,
        )


@unittest.skipUnless(
    PSYCOPG_AVAILABLE and FASTAPI_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping published manifest integration tests",
)
class PublishedManifestIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL",))
        self.addCleanup(_restore_environ, self._saved)
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "pack02_" + uuid.uuid4().hex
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
        self.admin = admin
        self.api_url = make_conninfo(
            url, options=f"-csearch_path={schema}"
        )
        os.environ["DATABASE_URL"] = self.api_url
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

    def _create_family(self, label="Manifest Family"):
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
        token=None,
        credential_expires_delta=timedelta(hours=1),
        credential_revoked=False,
        device_state="ready",
        binding_ended=False,
        profile_ended=False,
    ):
        if family_id is None:
            family_id = self._create_family()
        child_id = self._create_child(family_id)
        device_id = self._create_device()
        binding_id = self._create_binding(
            device_id, family_id, ended=binding_ended
        )
        profile_id = self._create_profile(
            binding_id, child_id, family_id, ended=profile_ended
        )
        if device_state != "ready":
            self.conn.execute(
                "UPDATE devices SET state = %s WHERE id = %s",
                (device_state, device_id),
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
        published=True,
        manifest=None,
        manifest_bytes=None,
        manifest_sha256=None,
        manifest_key=None,
    ):
        pack_id = str(uuid.uuid4())
        if manifest is None:
            manifest = {
                "bookId": "book-" + uuid.uuid4().hex,
                "editionId": "edition-" + uuid.uuid4().hex,
                "packRevision": 1,
            }
        canonical = _canonical_bytes(manifest)
        stored = canonical if manifest_bytes is None else manifest_bytes
        actual_sha256 = hashlib.sha256(stored).hexdigest()
        key = actual_sha256 if manifest_key is None else manifest_key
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
                key,
            ),
        )
        if published:
            sha256 = (
                actual_sha256
                if manifest_sha256 is None
                else manifest_sha256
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
                    stored,
                    sha256,
                    visibility,
                    family_id,
                    "review-test",
                    expiry,
                ),
            )
        return pack_id, canonical

    def _insert_grant(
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
            revoked_at = _now()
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

    def _insert_assignment(
        self,
        child_id,
        pack_id,
        *,
        assignment_id=None,
        status="pending",
        task_cancelled=False,
        enrollment_status="active",
        grant_expires_delta=timedelta(hours=1),
        grant_revoked=False,
    ):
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
            "VALUES (%s, %s, %s)",
            (task_id, classroom_id, now if task_cancelled else None),
        )
        self.conn.execute(
            """
            INSERT INTO task_revisions
                (task_id, revision, class_id, author_teaching_id, pack_id,
                 rules)
            VALUES (%s, 1, %s, %s, %s,
                (SELECT jsonb_build_object('segmentIds', jsonb_agg(s->'segmentId'))
                 FROM story_pack_publications p,
                 LATERAL jsonb_array_elements(convert_from(p.manifest_bytes,'UTF8')::jsonb->'segments') s
                 WHERE p.pack_id=%s))
            """,
            (task_id, classroom_id, teaching_id, pack_id, pack_id),
        )
        enrollment_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO enrollments (id, child_id, class_id, status)
            VALUES (%s, %s, %s, %s)
            """,
            (enrollment_id, child_id, classroom_id, enrollment_status),
        )
        grant_id = str(uuid.uuid4())
        granted_at = now - timedelta(hours=2)
        expires_at = (
            None
            if grant_expires_delta is None
            else now + grant_expires_delta
        )
        self.conn.execute(
            """
            INSERT INTO class_grants
                (id, enrollment_id, child_id, class_id, purpose, given_by,
                 granted_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, 'task_feedback', %s, %s, %s, %s)
            """,
            (
                grant_id,
                enrollment_id,
                child_id,
                classroom_id,
                account_id,
                granted_at,
                expires_at,
                now - timedelta(minutes=1) if grant_revoked else None,
            ),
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
                child_id,
                enrollment_id,
                grant_id,
                status,
            ),
        )
        return assignment_id, grant_id

    def _get(
        self,
        token,
        pack_id,
        profile_id,
        *,
        assignment_id=None,
        headers=None,
    ):
        params = {"profile_id": profile_id}
        if assignment_id is not None:
            params["assignment_id"] = assignment_id
        if headers is None:
            headers = {"Authorization": f"Bearer {token}"}
        return self.client.get(
            f"/v1/packs/{pack_id}/manifest",
            params=params,
            headers=headers,
        )

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")

    def test_public_manifest_requires_active_grant_and_returns_bytes(self):
        context = self._setup_context()
        pack_id, canonical = self._insert_pack(visibility="public")

        denied = self._get(
            context["token"], pack_id, context["profile_id"]
        )
        self.assertEqual(denied.status_code, 404)
        self._assert_no_store(denied)
        self.assertEqual(denied.json(), {"detail": "not found"})

        self._insert_grant(context["profile_id"], pack_id)
        allowed = self._get(
            context["token"], pack_id, context["profile_id"]
        )
        self.assertEqual(allowed.status_code, 200)
        self._assert_no_store(allowed)
        self.assertEqual(allowed.content, canonical)
        self.assertTrue(
            allowed.headers.get("content-type", "").startswith(
                "application/json"
            )
        )
        self.assertEqual(
            hashlib.sha256(allowed.content).hexdigest(),
            hashlib.sha256(canonical).hexdigest(),
        )
        self.assertNotIn(context["token"], allowed.text)

    def test_family_manifest_scope_matches_binding_family(self):
        family_one = self._create_family("Family One")
        family_two = self._create_family("Family Two")
        context = self._setup_context(family_id=family_one)

        own_pack, own_bytes = self._insert_pack(
            visibility="family", family_id=family_one
        )
        self._insert_grant(context["profile_id"], own_pack)
        own_response = self._get(
            context["token"], own_pack, context["profile_id"]
        )
        self.assertEqual(own_response.status_code, 200)
        self._assert_no_store(own_response)
        self.assertEqual(own_response.content, own_bytes)

        other_pack, _ = self._insert_pack(
            visibility="family", family_id=family_two
        )
        self._insert_grant(context["profile_id"], other_pack)
        other_response = self._get(
            context["token"], other_pack, context["profile_id"]
        )
        self.assertEqual(other_response.status_code, 404)
        self._assert_no_store(other_response)
        self.assertEqual(other_response.json(), {"detail": "not found"})

        missing_scope_pack, missing_bytes = self._insert_pack(
            visibility="public"
        )
        self._insert_grant(context["profile_id"], missing_scope_pack)
        public_response = self._get(
            context["token"], missing_scope_pack, context["profile_id"]
        )
        self.assertEqual(public_response.status_code, 200)
        self.assertEqual(public_response.content, missing_bytes)

    def test_unpublished_and_expired_publications_return_404(self):
        context = self._setup_context()
        unpublished_id, _ = self._insert_pack(published=False)
        self._insert_grant(context["profile_id"], unpublished_id)
        unpublished = self._get(
            context["token"], unpublished_id, context["profile_id"]
        )
        self.assertEqual(unpublished.status_code, 404)
        self._assert_no_store(unpublished)

        expired_at = _now() - timedelta(hours=1)
        expired_id, _ = self._insert_pack(expires_at=expired_at)
        self._insert_grant(context["profile_id"], expired_id)
        expired = self._get(
            context["token"], expired_id, context["profile_id"]
        )
        self.assertEqual(expired.status_code, 404)
        self._assert_no_store(expired)
        self.assertEqual(expired.json(), {"detail": "not found"})

    def test_invalid_revoked_and_expired_credentials_return_401(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack()
        self._insert_grant(context["profile_id"], pack_id)

        unknown_token = secrets.token_urlsafe(32)
        invalid = self._get(
            unknown_token, pack_id, context["profile_id"]
        )
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(
            invalid.headers.get("www-authenticate"), "Bearer"
        )
        self._assert_no_store(invalid)
        self.assertEqual(invalid.json(), {"detail": "unauthorized"})

        revoked_context = self._setup_context(credential_revoked=True)
        revoked_pack, _ = self._insert_pack()
        self._insert_grant(revoked_context["profile_id"], revoked_pack)
        revoked = self._get(
            revoked_context["token"],
            revoked_pack,
            revoked_context["profile_id"],
        )
        self.assertEqual(revoked.status_code, 401)
        self._assert_no_store(revoked)
        self.assertEqual(revoked.json(), {"detail": "unauthorized"})

        expired_context = self._setup_context(
            credential_expires_delta=-timedelta(minutes=5)
        )
        expired_pack, _ = self._insert_pack()
        self._insert_grant(expired_context["profile_id"], expired_pack)
        expired = self._get(
            expired_context["token"],
            expired_pack,
            expired_context["profile_id"],
        )
        self.assertEqual(expired.status_code, 401)
        self._assert_no_store(expired)
        self.assertEqual(expired.json(), {"detail": "unauthorized"})

    def test_inactive_device_or_binding_returns_401_and_inactive_profile_returns_404(
        self,
    ):
        cases = (
            ("device", {"device_state": "wipe_pending"}, 401),
            ("binding", {"binding_ended": True}, 401),
            ("profile", {"profile_ended": True}, 404),
        )
        for label, kwargs, expected_status in cases:
            with self.subTest(context=label):
                context = self._setup_context(**kwargs)
                pack_id, _ = self._insert_pack()
                self._insert_grant(context["profile_id"], pack_id)
                response = self._get(
                    context["token"], pack_id, context["profile_id"]
                )
                self.assertEqual(response.status_code, expected_status)
                self._assert_no_store(response)
                if expected_status == 401:
                    self.assertEqual(
                        response.headers.get("www-authenticate"), "Bearer"
                    )
                    self.assertEqual(
                        response.json(), {"detail": "unauthorized"}
                    )
                else:
                    self.assertEqual(
                        response.json(), {"detail": "not found"}
                    )

    def test_invalid_revoked_or_future_free_grant_returns_404(self):
        context = self._setup_context()

        revoked_pack, _ = self._insert_pack()
        self._insert_grant(
            context["profile_id"],
            revoked_pack,
            granted_at=_now() - timedelta(hours=1),
            revoked_at=True,
        )
        revoked = self._get(
            context["token"], revoked_pack, context["profile_id"]
        )
        self.assertEqual(revoked.status_code, 404)
        self._assert_no_store(revoked)

        future_pack, _ = self._insert_pack()
        self._insert_grant(
            context["profile_id"],
            future_pack,
            granted_at=_now() + timedelta(hours=1),
        )
        future = self._get(
            context["token"], future_pack, context["profile_id"]
        )
        self.assertEqual(future.status_code, 404)
        self._assert_no_store(future)

        wrong_profile_pack, _ = self._insert_pack()
        other_context = self._setup_context()
        self._insert_grant(other_context["profile_id"], wrong_profile_pack)
        wrong_profile = self._get(
            context["token"],
            wrong_profile_pack,
            context["profile_id"],
        )
        self.assertEqual(wrong_profile.status_code, 404)
        self._assert_no_store(wrong_profile)

    def test_cross_device_profile_request_returns_404(self):
        first = self._setup_context()
        second = self._setup_context()
        pack_id, _ = self._insert_pack()
        self._insert_grant(first["profile_id"], pack_id)

        cross_device = self._get(
            second["token"], pack_id, first["profile_id"]
        )
        self.assertEqual(cross_device.status_code, 404)
        self._assert_no_store(cross_device)
        self.assertEqual(cross_device.json(), {"detail": "not found"})

        cross_profile = self._get(
            first["token"], pack_id, second["profile_id"]
        )
        self.assertEqual(cross_profile.status_code, 404)
        self._assert_no_store(cross_profile)

    def test_valid_assignment_allows_access_without_free_grant(self):
        context = self._setup_context()
        pack_id, canonical = self._insert_pack()
        assignment_id, _ = self._insert_assignment(
            context["child_id"], pack_id
        )

        response = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=assignment_id,
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertEqual(response.content, canonical)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )

    def test_invalid_assignment_never_falls_back_to_free_grant(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack()
        self._insert_grant(context["profile_id"], pack_id)

        unknown_assignment = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=str(uuid.uuid4()),
        )
        self.assertEqual(unknown_assignment.status_code, 404)
        self._assert_no_store(unknown_assignment)

        revoked_id, _ = self._insert_assignment(
            context["child_id"], pack_id, grant_revoked=True
        )
        revoked = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=revoked_id,
        )
        self.assertEqual(revoked.status_code, 404)
        self._assert_no_store(revoked)

        expired_id, _ = self._insert_assignment(
            context["child_id"],
            pack_id,
            grant_expires_delta=-timedelta(hours=1),
        )
        expired = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=expired_id,
        )
        self.assertEqual(expired.status_code, 404)
        self._assert_no_store(expired)

        cancelled_task_id, _ = self._insert_assignment(
            context["child_id"], pack_id, task_cancelled=True
        )
        cancelled_task = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=cancelled_task_id,
        )
        self.assertEqual(cancelled_task.status_code, 404)
        self._assert_no_store(cancelled_task)

        ended_enrollment_id, _ = self._insert_assignment(
            context["child_id"], pack_id, enrollment_status="ended"
        )
        ended_enrollment = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=ended_enrollment_id,
        )
        self.assertEqual(ended_enrollment.status_code, 404)
        self._assert_no_store(ended_enrollment)

        completed_id, _ = self._insert_assignment(
            context["child_id"], pack_id, status="completed"
        )
        completed = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=completed_id,
        )
        self.assertEqual(completed.status_code, 404)
        self._assert_no_store(completed)

        other_child = self._create_child(context["family_id"], "Other Kid")
        wrong_child_id, _ = self._insert_assignment(
            other_child, pack_id
        )
        wrong_child = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=wrong_child_id,
        )
        self.assertEqual(wrong_child.status_code, 404)
        self._assert_no_store(wrong_child)

    def test_assignment_grant_without_expiry_is_allowed(self):
        context = self._setup_context()
        pack_id, canonical = self._insert_pack()
        assignment_id, _ = self._insert_assignment(
            context["child_id"],
            pack_id,
            grant_expires_delta=None,
        )
        response = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            assignment_id=assignment_id,
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertEqual(response.content, canonical)

    def test_corrupted_publication_fails_closed_with_sanitized_503(self):
        context = self._setup_context()
        labels = (
            "metadata mismatch",
            "manifest key mismatch",
            "invalid json bytes with matching hashes",
            "noncanonical json bytes with matching hashes",
        )
        for label in labels:
            with self.subTest(case=label):
                manifest = {
                    "bookId": "book-" + uuid.uuid4().hex,
                    "editionId": "edition-" + uuid.uuid4().hex,
                    "packRevision": 1,
                }
                canonical = _canonical_bytes(manifest)
                digest = hashlib.sha256(canonical).hexdigest()
                other_digest = hashlib.sha256(
                    ("different-" + label).encode("utf-8")
                ).hexdigest()
                if label == "metadata mismatch":
                    options = {
                        "manifest_bytes": canonical,
                        "manifest_sha256": other_digest,
                        "manifest_key": digest,
                    }
                elif label == "manifest key mismatch":
                    options = {
                        "manifest_bytes": canonical,
                        "manifest_sha256": digest,
                        "manifest_key": other_digest,
                    }
                elif label == "invalid json bytes with matching hashes":
                    bad_bytes = b"not-json"
                    bad_digest = hashlib.sha256(bad_bytes).hexdigest()
                    options = {
                        "manifest_bytes": bad_bytes,
                        "manifest_sha256": bad_digest,
                        "manifest_key": bad_digest,
                    }
                else:
                    noncanonical = json.dumps(
                        manifest,
                        sort_keys=True,
                        separators=(",", ": "),
                        ensure_ascii=False,
                        allow_nan=False,
                    ).encode("utf-8")
                    self.assertNotEqual(noncanonical, canonical)
                    options = {
                        "manifest_bytes": noncanonical,
                    }
                pack_id, _ = self._insert_pack(
                    manifest=manifest, **options
                )
                self._insert_grant(context["profile_id"], pack_id)
                response = self._get(
                    context["token"], pack_id, context["profile_id"]
                )
                self.assertEqual(response.status_code, 503)
                self._assert_no_store(response)
                self.assertEqual(
                    response.json(), {"detail": "service unavailable"}
                )
                self.assertNotIn(context["token"], response.text)
                self.assertNotIn("manifest", response.text)

    def test_credential_revocation_after_authentication_is_rejected(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack()
        self._insert_grant(context["profile_id"], pack_id)
        real_authenticate = manifest_routes.authenticate_device

        def authenticate_then_revoke(conn, token):
            principal = real_authenticate(conn, token)
            if principal is not None:
                self.conn.execute(
                    "UPDATE device_credentials SET revoked_at = now() "
                    "WHERE id = %s",
                    (principal.credential_id,),
                )
            return principal

        with mock.patch.object(
            manifest_routes,
            "authenticate_device",
            side_effect=authenticate_then_revoke,
        ):
            response = self._get(
                context["token"], pack_id, context["profile_id"]
            )
        self.assertEqual(response.status_code, 401)
        self._assert_no_store(response)
        self.assertEqual(response.json(), {"detail": "unauthorized"})

    def test_grant_revocation_after_authentication_is_rejected(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack()
        self._insert_grant(context["profile_id"], pack_id)
        real_authenticate = manifest_routes.authenticate_device

        def authenticate_then_revoke(conn, token):
            principal = real_authenticate(conn, token)
            if principal is not None:
                self.conn.execute(
                    "UPDATE device_pack_grants SET revoked_at = now() "
                    "WHERE profile_id = %s AND pack_id = %s",
                    (context["profile_id"], pack_id),
                )
            return principal

        with mock.patch.object(
            manifest_routes,
            "authenticate_device",
            side_effect=authenticate_then_revoke,
        ):
            response = self._get(
                context["token"], pack_id, context["profile_id"]
            )
        self.assertEqual(response.status_code, 404)
        self._assert_no_store(response)
        self.assertEqual(response.json(), {"detail": "not found"})

    def test_database_error_during_access_returns_sanitized_503(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack()
        self._insert_grant(context["profile_id"], pack_id)
        secret = "token-secret-value-must-not-leak"
        with mock.patch.object(
            manifest_routes,
            "read_published_manifest",
            side_effect=RuntimeError(secret),
        ):
            response = self._get(
                context["token"], pack_id, context["profile_id"]
            )
        self.assertEqual(response.status_code, 503)
        self._assert_no_store(response)
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn(secret, response.text)
        self.assertNotIn(context["token"], response.text)


if __name__ == "__main__":
    unittest.main()
