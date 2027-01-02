"""PACK-03 authorized content-addressed StoryPack asset download tests.

Non-database route validation tests run without PostgreSQL.  Integration tests
run against an isolated temporary PostgreSQL schema containing migrations 001
through 011, an isolated temporary asset store, and only
BESIDE_TEST_DATABASE_URL.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import secrets
import stat
import sys
import tempfile
import unittest
import uuid
import zipfile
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
        from app.catalog import (  # noqa: E402
            asset_downloads,
            asset_routes,
            manifest_routes,
            publications,
        )

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        app_main = None
        asset_downloads = None
        asset_routes = None
        manifest_routes = None
        publications = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    app_main = None
    asset_downloads = None
    asset_routes = None
    manifest_routes = None
    publications = None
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
    "skipping asset route validation tests",
)
class PackAssetRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(
            ("DATABASE_URL", "BESIDE_ASSET_STORE")
        )
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("BESIDE_ASSET_STORE", None)
        self.client = TestClient(app_main.app)
        self.token = "A" * 43
        self.pack_id = str(uuid.uuid4())
        self.profile_id = str(uuid.uuid4())
        self.assignment_id = str(uuid.uuid4())
        self.digest = hashlib.sha256(b"asset validation bytes").hexdigest()

    def _path(self, pack_id=None, sha256=None):
        pack_id = pack_id or self.pack_id
        sha256 = sha256 or self.digest
        return f"/v1/packs/{pack_id}/assets/{sha256}"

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
            {"Authorization": "Bearer " + "A" * 5000},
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

    def test_malformed_ids_digest_or_query_returns_400_without_db(self):
        long_id = "a" * 129
        digest = self.digest
        profile = self.profile_id
        valid_path = self._path()
        bad_urls = (
            valid_path,
            f"{valid_path}?profile_id=",
            f"{valid_path}?profile_id={profile}&profile_id={profile}",
            f"{valid_path}?profile_id={profile}"
            f"&assignment_id={self.assignment_id}"
            f"&assignment_id={self.assignment_id}",
            f"{valid_path}?profile_id={profile}&unknown=1",
            f"{valid_path}?profile_id={profile}&assignment_id=",
            f"{valid_path}?profile_id={profile}&assignment_id=bad%20id",
            f"{valid_path}?profile_id=bad%20id",
            f"{valid_path}?profile_id=bad%09id",
            f"{valid_path}?profile_id=bad%C3%A9id",
            f"{valid_path}?profile_id={long_id}",
            f"{valid_path}?profile_id=bad%00id",
            f"{self._path(pack_id='bad%20id')}?profile_id={profile}",
            f"{self._path(pack_id='bad%09id')}?profile_id={profile}",
            f"{self._path(pack_id='bad%C3%A9id')}?profile_id={profile}",
            f"{self._path(pack_id=long_id)}?profile_id={profile}",
            f"{self._path(sha256=digest.upper())}?profile_id={profile}",
            f"{self._path(sha256=digest[:-1])}?profile_id={profile}",
            f"{self._path(sha256=digest + '0')}?profile_id={profile}",
            f"{self._path(sha256='g' * 64)}?profile_id={profile}",
            f"{self._path(sha256='..' + 'a' * 62)}?profile_id={profile}",
            f"{self._path(sha256='bad%20digest')}?profile_id={profile}",
            f"{self._path(sha256='..%2F..%2Fsecret')}?profile_id={profile}",
        )
        with mock.patch.object(
            manifest_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid input must not touch db"),
        ) as connect:
            for url in bad_urls:
                with self.subTest(url=url):
                    response = self.client.get(
                        url,
                        headers={"Authorization": f"Bearer {self.token}"},
                    )
                    if "..%2F..%2Fsecret" in url:
                        # Encoded slashes may be rejected by routing itself.
                        self.assertIn(response.status_code, (400, 404))
                        if response.status_code == 400:
                            self._assert_no_store(response)
                            self.assertEqual(
                                response.json(), {"detail": "invalid request"}
                            )
                    else:
                        self.assertEqual(response.status_code, 400)
                        self._assert_no_store(response)
                        self.assertEqual(
                            response.json(), {"detail": "invalid request"}
                        )
            connect.assert_not_called()

    def test_overlong_range_header_returns_400_without_db(self):
        with mock.patch.object(
            manifest_routes.psycopg,
            "connect",
            side_effect=AssertionError("overlong header must not touch db"),
        ) as connect:
            for range_value in (
                "bytes=0-" + "9" * 200,
                "bytes=0-" + "0" * 10000,
            ):
                with self.subTest(length=len(range_value)):
                    response = self.client.get(
                        self._path(),
                        params={"profile_id": self.profile_id},
                        headers={
                            "Authorization": f"Bearer {self.token}",
                            "Range": range_value,
                        },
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

    def test_registers_exactly_one_asset_get_route_and_openapi(self):
        path = "/v1/packs/{pack_id}/assets/{sha256}"
        openapi_paths = app_main.app.openapi()["paths"]
        paths_found = [
            candidate for candidate in openapi_paths if candidate == path
        ]
        self.assertEqual(paths_found, [path])
        operation = openapi_paths[path]
        self.assertEqual(set(operation.keys()), {"get"})
        parameters = operation["get"].get("parameters", [])
        by_name = {
            (parameter.get("in"), parameter.get("name")): parameter
            for parameter in parameters
        }
        self.assertIn(("path", "pack_id"), by_name)
        self.assertTrue(by_name[("path", "pack_id")].get("required"))
        self.assertIn(("path", "sha256"), by_name)
        self.assertTrue(by_name[("path", "sha256")].get("required"))
        self.assertIn(("query", "profile_id"), by_name)
        self.assertTrue(by_name[("query", "profile_id")].get("required"))
        self.assertIn(("query", "assignment_id"), by_name)
        self.assertFalse(
            by_name[("query", "assignment_id")].get("required", False)
        )


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping asset download unit tests",
)
class PackAssetDownloadUnitTests(unittest.TestCase):
    def test_open_verified_asset_rejects_symlink_before_opening(self):
        data = b"mocked symlink asset bytes"
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as tempdir:
            store = Path(tempdir)
            symlink_info = mock.Mock(st_mode=stat.S_IFLNK | 0o777)
            real_lstat = Path.lstat

            def fake_lstat(path):
                if path.name == digest:
                    return symlink_info
                return real_lstat(path)

            with mock.patch.dict(
                os.environ,
                {"BESIDE_ASSET_STORE": str(store)},
                clear=False,
            ), mock.patch.object(
                Path, "lstat", autospec=True, side_effect=fake_lstat
            ), mock.patch.object(
                asset_downloads.os,
                "open",
                side_effect=AssertionError("must not open symlink"),
            ) as open_mock:
                with self.assertRaises(
                    asset_downloads.AssetStoreUnavailable
                ):
                    asset_downloads.open_verified_asset(digest, len(data))
            open_mock.assert_not_called()


@unittest.skipUnless(
    PSYCOPG_AVAILABLE and FASTAPI_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping asset download integration tests",
)
class PackAssetDownloadIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(
            ("DATABASE_URL", "BESIDE_ASSET_STORE")
        )
        self.addCleanup(_restore_environ, self._saved)
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "pack03_" + uuid.uuid4().hex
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

    def _create_family(self, label="Asset Family"):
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

    def _manifest_with_assets(self, assets):
        return {
            "bookId": "book-" + uuid.uuid4().hex,
            "editionId": "edition-" + uuid.uuid4().hex,
            "packRevision": 1,
            "assets": assets,
        }

    def _asset_record(self, data, path="asset.bin", *, size=None, sha256=None):
        return {
            "path": path,
            "size": len(data) if size is None else size,
            "sha256": (
                hashlib.sha256(data).hexdigest()
                if sha256 is None
                else sha256
            ),
        }

    def _put_store(self, data, *, name=None):
        digest = hashlib.sha256(data).hexdigest() if name is None else name
        (self.store / digest).write_bytes(data)
        return digest

    def _create_asset_pack(
        self,
        data,
        *,
        visibility="public",
        family_id=None,
        expires_at=None,
        published=True,
        store=True,
        manifest_size=None,
        manifest_digest=None,
    ):
        digest = hashlib.sha256(data).hexdigest()
        if manifest_digest is None:
            manifest_digest = digest
        if store:
            self._put_store(data, name=digest)
        assets = [
            self._asset_record(
                data,
                size=len(data) if manifest_size is None else manifest_size,
                sha256=manifest_digest,
            )
        ]
        manifest = self._manifest_with_assets(assets)
        pack_id, _ = self._insert_pack(
            visibility=visibility,
            family_id=family_id,
            expires_at=expires_at,
            published=published,
            manifest=manifest,
        )
        return pack_id, digest

    def _get(
        self,
        token,
        pack_id,
        profile_id,
        sha256,
        *,
        assignment_id=None,
        headers=None,
        range_header=None,
    ):
        params = {"profile_id": profile_id}
        if assignment_id is not None:
            params["assignment_id"] = assignment_id
        if headers is None:
            headers = {"Authorization": f"Bearer {token}"}
        else:
            headers = dict(headers)
        if range_header is not None:
            headers["Range"] = range_header
        return self.client.get(
            f"/v1/packs/{pack_id}/assets/{sha256}",
            params=params,
            headers=headers,
        )

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")

    def test_original_three_page_sample_end_to_end_publication_and_download(self):
        builder_path = (
            ROOT / "content" / "storypack" / "compiler" / "build_sample.py"
        )
        module_name = "_p03_03_sample_builder"
        spec = importlib.util.spec_from_file_location(
            module_name, builder_path
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        builder = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = builder
        self.addCleanup(sys.modules.pop, module_name, None)
        spec.loader.exec_module(builder)

        zip_path = self.root_dir / "pond-paper-boat-sample.zip"
        builder.build_sample(
            script_path=builder.DEFAULT_SCRIPT,
            resources_dir=builder.DEFAULT_RESOURCES,
            output_path=zip_path,
        )

        extract_dir = self.root_dir / "sample-extracted"
        extract_dir.mkdir()
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            self.assertIn("manifest.json", names)
            for name in names:
                parts = name.split("/")
                self.assertFalse(name.startswith("/"))
                self.assertNotIn("\\", name)
                self.assertNotIn("", parts)
                self.assertNotIn(".", parts)
                self.assertNotIn("..", parts)
                target = extract_dir.joinpath(*parts)
                if name.endswith("/"):
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(name))

        manifest_path = extract_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["manifestVersion"], 1)
        self.assertEqual(len(manifest["segments"]), 3)
        self.assertEqual(
            sorted(segment["page"] for segment in manifest["segments"]),
            [1, 2, 3],
        )
        self.assertEqual(len(manifest["assets"]), 3)
        canonical_manifest = _canonical_bytes(manifest)

        family_one = self._create_family("Acceptance Family One")
        family_two = self._create_family("Acceptance Family Two")
        context = self._setup_context(family_id=family_one)
        review_reference = (
            "P03-03 human review: original synthetic three-page sample "
            "approved"
        )

        def publish(path=manifest_path, root=extract_dir):
            return publications.publish_story_pack(
                self.conn,
                manifest_path=path,
                asset_root=root,
                store_root=self.store,
                visibility="family",
                family_id=family_one,
                review_reference=review_reference,
            )

        pack_id = publish()
        self.assertIsInstance(pack_id, str)
        self.assertTrue(pack_id)

        assets = []
        for asset in manifest["assets"]:
            data = (extract_dir / asset["path"]).read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            self.assertEqual(digest, asset["sha256"])
            self.assertEqual(len(data), asset["size"])
            assets.append((asset, data))

        # Ungranted download denied.
        for asset, data in assets:
            denied = self._get(
                context["token"],
                pack_id,
                context["profile_id"],
                asset["sha256"],
            )
            self.assertEqual(denied.status_code, 404)
            self._assert_no_store(denied)
            self.assertEqual(denied.json(), {"detail": "not found"})
            self.assertNotIn(data, denied.content)

        self._insert_grant(context["profile_id"], pack_id)

        # Granted manifest and every asset bytes match.
        granted_manifest = self.client.get(
            f"/v1/packs/{pack_id}/manifest",
            params={"profile_id": context["profile_id"]},
            headers={"Authorization": f"Bearer {context['token']}"},
        )
        self.assertEqual(granted_manifest.status_code, 200)
        self._assert_no_store(granted_manifest)
        self.assertEqual(granted_manifest.content, canonical_manifest)
        self.assertEqual(granted_manifest.json(), manifest)

        for asset, data in assets:
            response = self._get(
                context["token"],
                pack_id,
                context["profile_id"],
                asset["sha256"],
            )
            self.assertEqual(response.status_code, 200)
            self._assert_no_store(response)
            self.assertEqual(response.content, data)
            self.assertEqual(
                response.headers.get("content-length"), str(len(data))
            )
            self.assertEqual(
                response.headers.get("etag"), f'"{asset["sha256"]}"'
            )

        # Repeated publish is idempotent.
        self.assertEqual(publish(), pack_id)
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM story_pack_publications "
                "WHERE pack_id = %s",
                (pack_id,),
            )
            self.assertEqual(cur.fetchone()[0], 1)

        # Changed same-revision manifest is rejected.
        changed_manifest = json.loads(json.dumps(manifest))
        changed_manifest["title"] = (
            changed_manifest["title"] + " (changed same revision)"
        )
        changed_path = self.root_dir / "changed-manifest.json"
        changed_path.write_text(
            json.dumps(changed_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self.assertNotEqual(
            _canonical_bytes(changed_manifest), canonical_manifest
        )
        with self.assertRaises(publications.PublicationConflict):
            publish(path=changed_path)

        # Original remains downloadable unchanged.
        original_manifest = self.client.get(
            f"/v1/packs/{pack_id}/manifest",
            params={"profile_id": context["profile_id"]},
            headers={"Authorization": f"Bearer {context['token']}"},
        )
        self.assertEqual(original_manifest.status_code, 200)
        self._assert_no_store(original_manifest)
        self.assertEqual(original_manifest.content, canonical_manifest)
        for asset, data in assets:
            response = self._get(
                context["token"],
                pack_id,
                context["profile_id"],
                asset["sha256"],
            )
            self.assertEqual(response.status_code, 200)
            self._assert_no_store(response)
            self.assertEqual(response.content, data)

        # Other-family access denied even with a device grant.
        other_context = self._setup_context(family_id=family_two)
        self._insert_grant(other_context["profile_id"], pack_id)
        other_manifest = self.client.get(
            f"/v1/packs/{pack_id}/manifest",
            params={"profile_id": other_context["profile_id"]},
            headers={"Authorization": f"Bearer {other_context['token']}"},
        )
        self.assertEqual(other_manifest.status_code, 404)
        self._assert_no_store(other_manifest)
        self.assertEqual(other_manifest.json(), {"detail": "not found"})
        for asset, data in assets:
            other_asset = self._get(
                other_context["token"],
                pack_id,
                other_context["profile_id"],
                asset["sha256"],
            )
            self.assertEqual(other_asset.status_code, 404)
            self._assert_no_store(other_asset)
            self.assertEqual(other_asset.json(), {"detail": "not found"})
            self.assertNotIn(data, other_asset.content)

    def test_full_download_returns_exact_bytes_and_headers(self):
        context = self._setup_context()
        data = bytes(range(256)) * 8
        pack_id, digest = self._create_asset_pack(data)
        self._insert_grant(context["profile_id"], pack_id)

        response = self._get(
            context["token"], pack_id, context["profile_id"], digest
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertEqual(response.content, data)
        self.assertEqual(
            response.headers.get("content-length"), str(len(data))
        )
        self.assertEqual(response.headers.get("etag"), f'"{digest}"')
        self.assertEqual(response.headers.get("accept-ranges"), "bytes")
        self.assertTrue(
            response.headers.get("content-type", "").startswith(
                "application/octet-stream"
            )
        )
        self.assertNotIn(context["token"], response.text)

    def test_single_byte_ranges_return_206_with_exact_slices(self):
        context = self._setup_context()
        data = bytes(range(256))
        pack_id, digest = self._create_asset_pack(data)
        self._insert_grant(context["profile_id"], pack_id)

        cases = (
            ("bytes=0-0", data[0:1], "bytes 0-0/256"),
            ("bytes=10-19", data[10:20], "bytes 10-19/256"),
            ("bytes=250-", data[250:], "bytes 250-255/256"),
            ("bytes=0-255", data, "bytes 0-255/256"),
        )
        for range_header, expected, content_range in cases:
            with self.subTest(range_header=range_header):
                response = self._get(
                    context["token"],
                    pack_id,
                    context["profile_id"],
                    digest,
                    range_header=range_header,
                )
                self.assertEqual(response.status_code, 206)
                self._assert_no_store(response)
                self.assertEqual(response.content, expected)
                self.assertEqual(
                    response.headers.get("content-range"), content_range
                )
                self.assertEqual(
                    response.headers.get("content-length"),
                    str(len(expected)),
                )
                self.assertEqual(response.headers.get("etag"), f'"{digest}"')
                self.assertEqual(
                    response.headers.get("accept-ranges"), "bytes"
                )

    def test_extreme_ranges_and_zero_length_asset(self):
        context = self._setup_context()
        data = bytes(range(256))
        pack_id, digest = self._create_asset_pack(data)
        self._insert_grant(context["profile_id"], pack_id)

        last_byte = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            range_header="bytes=255-255",
        )
        self.assertEqual(last_byte.status_code, 206)
        self.assertEqual(last_byte.content, data[255:256])

        empty_pack_id, empty_digest = self._create_asset_pack(b"")
        self._insert_grant(context["profile_id"], empty_pack_id)
        full_empty = self._get(
            context["token"],
            empty_pack_id,
            context["profile_id"],
            empty_digest,
        )
        self.assertEqual(full_empty.status_code, 200)
        self._assert_no_store(full_empty)
        self.assertEqual(full_empty.content, b"")
        self.assertEqual(full_empty.headers.get("content-length"), "0")

        empty_range = self._get(
            context["token"],
            empty_pack_id,
            context["profile_id"],
            empty_digest,
            range_header="bytes=0-0",
        )
        self.assertEqual(empty_range.status_code, 416)
        self._assert_no_store(empty_range)
        self.assertEqual(empty_range.headers.get("content-range"), "bytes */0")

    def test_invalid_and_multipart_ranges_return_416(self):
        context = self._setup_context()
        data = b"0123456789" * 10
        pack_id, digest = self._create_asset_pack(data)
        self._insert_grant(context["profile_id"], pack_id)

        bad_ranges = (
            "bytes=0-1,3-4",
            "bytes=100-101",
            "bytes=50-101",
            "bytes=20-10",
            "bytes=-5",
            "bytes=",
            "items=0-1",
            "bytes= 0-1",
            "bytes=abc",
            "bytes=0-1 ",
            "bytes=0",
        )
        for range_header in bad_ranges:
            with self.subTest(range_header=range_header):
                response = self._get(
                    context["token"],
                    pack_id,
                    context["profile_id"],
                    digest,
                    range_header=range_header,
                )
                self.assertEqual(response.status_code, 416)
                self._assert_no_store(response)
                self.assertEqual(
                    response.headers.get("content-range"),
                    f"bytes */{len(data)}",
                )
                self.assertEqual(
                    response.headers.get("accept-ranges"), "bytes"
                )
                self.assertEqual(response.headers.get("etag"), f'"{digest}"')
                self.assertNotIn(data, response.content)
                self.assertEqual(
                    response.json(), {"detail": "range not satisfiable"}
                )

    def test_unlisted_and_unknown_digests_return_404_without_exposure(self):
        context = self._setup_context()
        listed_data = b"listed asset bytes"
        pack_id, listed_digest = self._create_asset_pack(listed_data)
        self._insert_grant(context["profile_id"], pack_id)

        unlisted_data = b"secret unlisted store file"
        unlisted_digest = self._put_store(unlisted_data)
        unlisted = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            unlisted_digest,
        )
        self.assertEqual(unlisted.status_code, 404)
        self._assert_no_store(unlisted)
        self.assertEqual(unlisted.json(), {"detail": "not found"})
        self.assertNotIn(unlisted_data, unlisted.content)

        unknown_digest = hashlib.sha256(b"never stored").hexdigest()
        unknown = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            unknown_digest,
        )
        self.assertEqual(unknown.status_code, 404)
        self._assert_no_store(unknown)

        listed = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            listed_digest,
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.content, listed_data)

        hidden_data = b"hidden store content"
        hidden_digest = self._put_store(hidden_data)
        no_assets_pack, _ = self._insert_pack()
        self._insert_grant(context["profile_id"], no_assets_pack)
        hidden = self._get(
            context["token"],
            no_assets_pack,
            context["profile_id"],
            hidden_digest,
        )
        self.assertEqual(hidden.status_code, 404)
        self._assert_no_store(hidden)
        self.assertNotIn(hidden_data, hidden.content)

    def test_traversal_inputs_cannot_read_outside_store(self):
        context = self._setup_context()
        pack_id, digest = self._create_asset_pack(b"authorized asset")
        self._insert_grant(context["profile_id"], pack_id)
        secret_data = b"outside secret bytes"
        secret_path = self.root_dir / "secret.bin"
        secret_path.write_bytes(secret_data)

        malformed = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            ".." + "a" * 62,
        )
        self.assertEqual(malformed.status_code, 400)
        self._assert_no_store(malformed)
        self.assertNotIn(secret_data, malformed.content)

        traversal_url = (
            f"/v1/packs/{pack_id}/assets/..%2Fsecret.bin"
        )
        traversal = self.client.get(
            traversal_url,
            params={"profile_id": context["profile_id"]},
            headers={"Authorization": f"Bearer {context['token']}"},
        )
        self.assertIn(traversal.status_code, (400, 404))
        self.assertNotIn(secret_data, traversal.content)

        encoded = self.client.get(
            f"/v1/packs/{pack_id}/assets/%2e%2e%2fsecret.bin",
            params={"profile_id": context["profile_id"]},
            headers={"Authorization": f"Bearer {context['token']}"},
        )
        self.assertIn(encoded.status_code, (400, 404))
        self.assertNotIn(secret_data, encoded.content)

        valid_again = self._get(
            context["token"], pack_id, context["profile_id"], digest
        )
        self.assertEqual(valid_again.status_code, 200)

    def test_store_symlink_is_not_followed(self):
        context = self._setup_context()
        secret_data = b"symlink target secret"
        digest = hashlib.sha256(secret_data).hexdigest()
        outside = self.root_dir / "outside-secret.bin"
        outside.write_bytes(secret_data)
        link = self.store / digest
        try:
            os.symlink(str(outside), str(link))
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlinks are unavailable: {exc}")

        manifest = self._manifest_with_assets(
            [self._asset_record(secret_data)]
        )
        pack_id, _ = self._insert_pack(manifest=manifest)
        self._insert_grant(context["profile_id"], pack_id)

        response = self._get(
            context["token"], pack_id, context["profile_id"], digest
        )
        self.assertEqual(response.status_code, 503)
        self._assert_no_store(response)
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn(secret_data, response.content)
        self.assertNotIn(str(outside), response.text)

    def test_corrupt_or_missing_store_fails_sanitized_503(self):
        context = self._setup_context()
        cases = (
            "missing file",
            "wrong content",
            "wrong size",
            "directory at digest path",
            "manifest size mismatch",
        )
        for label in cases:
            with self.subTest(case=label):
                data = (f"asset for {label}").encode("utf-8")
                digest = hashlib.sha256(data).hexdigest()
                store = self.store
                if label == "wrong content":
                    (store / digest).write_bytes(b"\x00" * len(data))
                elif label == "wrong size":
                    (store / digest).write_bytes(data[:-1])
                elif label == "directory at digest path":
                    (store / digest).mkdir()
                elif label == "manifest size mismatch":
                    (store / digest).write_bytes(data)
                assets = [
                    self._asset_record(
                        data,
                        size=(
                            len(data) + 1
                            if label == "manifest size mismatch"
                            else len(data)
                        ),
                    )
                ]
                manifest = self._manifest_with_assets(assets)
                pack_id, _ = self._insert_pack(manifest=manifest)
                self._insert_grant(context["profile_id"], pack_id)

                response = self._get(
                    context["token"], pack_id, context["profile_id"], digest
                )
                self.assertEqual(response.status_code, 503)
                self._assert_no_store(response)
                self.assertEqual(
                    response.json(), {"detail": "service unavailable"}
                )
                self.assertNotIn(context["token"], response.text)
                self.assertNotIn(str(self.store), response.text)
                self.assertNotIn(data, response.content)

        data = b"store env failure bytes"
        pack_id, digest = self._create_asset_pack(data)
        self._insert_grant(context["profile_id"], pack_id)

        for label, value in (
            ("empty", ""),
            ("missing path", str(self.root_dir / "missing-store")),
            ("file path", str(self._make_store_file())),
        ):
            with self.subTest(env=label):
                with mock.patch.dict(
                    os.environ,
                    {"BESIDE_ASSET_STORE": value},
                    clear=False,
                ):
                    response = self._get(
                        context["token"],
                        pack_id,
                        context["profile_id"],
                        digest,
                    )
                self.assertEqual(response.status_code, 503)
                self._assert_no_store(response)
                self.assertEqual(
                    response.json(), {"detail": "service unavailable"}
                )

        original = os.environ.pop("BESIDE_ASSET_STORE", None)
        try:
            response = self._get(
                context["token"], pack_id, context["profile_id"], digest
            )
        finally:
            if original is not None:
                os.environ["BESIDE_ASSET_STORE"] = original
        self.assertEqual(response.status_code, 503)
        self._assert_no_store(response)
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )

    def _make_store_file(self):
        path = self.root_dir / "not-a-directory"
        path.write_bytes(b"not a directory")
        return path

    def test_revoked_credentials_grants_and_assignments(self):
        data = b"revoked access asset"
        context = self._setup_context()
        pack_id, digest = self._create_asset_pack(data)
        grant_id = self._insert_grant(context["profile_id"], pack_id)

        unknown_token = secrets.token_urlsafe(32)
        invalid = self._get(
            unknown_token, pack_id, context["profile_id"], digest
        )
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(
            invalid.headers.get("www-authenticate"), "Bearer"
        )
        self._assert_no_store(invalid)
        self.assertEqual(invalid.json(), {"detail": "unauthorized"})

        self.conn.execute(
            "UPDATE device_pack_grants SET revoked_at = now() WHERE id = %s",
            (grant_id,),
        )
        revoked_grant = self._get(
            context["token"], pack_id, context["profile_id"], digest
        )
        self.assertEqual(revoked_grant.status_code, 404)
        self._assert_no_store(revoked_grant)
        self.assertEqual(revoked_grant.json(), {"detail": "not found"})

        revoked_context = self._setup_context(credential_revoked=True)
        revoked_pack, revoked_digest = self._create_asset_pack(
            b"revoked credential asset"
        )
        self._insert_grant(revoked_context["profile_id"], revoked_pack)
        revoked = self._get(
            revoked_context["token"],
            revoked_pack,
            revoked_context["profile_id"],
            revoked_digest,
        )
        self.assertEqual(revoked.status_code, 401)
        self._assert_no_store(revoked)

        expired_context = self._setup_context(
            credential_expires_delta=-timedelta(minutes=5)
        )
        expired_pack, expired_digest = self._create_asset_pack(
            b"expired credential asset"
        )
        self._insert_grant(expired_context["profile_id"], expired_pack)
        expired = self._get(
            expired_context["token"],
            expired_pack,
            expired_context["profile_id"],
            expired_digest,
        )
        self.assertEqual(expired.status_code, 401)
        self._assert_no_store(expired)

        assignment_context = self._setup_context()
        assignment_pack, assignment_digest = self._create_asset_pack(
            b"assignment asset"
        )
        revoked_assignment, _ = self._insert_assignment(
            assignment_context["child_id"],
            assignment_pack,
            grant_revoked=True,
        )
        revoked_assignment_response = self._get(
            assignment_context["token"],
            assignment_pack,
            assignment_context["profile_id"],
            assignment_digest,
            assignment_id=revoked_assignment,
        )
        self.assertEqual(revoked_assignment_response.status_code, 404)
        self._assert_no_store(revoked_assignment_response)

        expired_assignment, _ = self._insert_assignment(
            assignment_context["child_id"],
            assignment_pack,
            grant_expires_delta=-timedelta(hours=1),
        )
        expired_assignment_response = self._get(
            assignment_context["token"],
            assignment_pack,
            assignment_context["profile_id"],
            assignment_digest,
            assignment_id=expired_assignment,
        )
        self.assertEqual(expired_assignment_response.status_code, 404)
        self._assert_no_store(expired_assignment_response)

        self._insert_grant(
            assignment_context["profile_id"], assignment_pack
        )
        unknown_assignment_response = self._get(
            assignment_context["token"],
            assignment_pack,
            assignment_context["profile_id"],
            assignment_digest,
            assignment_id=str(uuid.uuid4()),
        )
        self.assertEqual(unknown_assignment_response.status_code, 404)
        self._assert_no_store(unknown_assignment_response)

        after_auth_context = self._setup_context()
        after_auth_pack, after_auth_digest = self._create_asset_pack(
            b"after auth revocation asset"
        )
        self._insert_grant(after_auth_context["profile_id"], after_auth_pack)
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
            after_auth = self._get(
                after_auth_context["token"],
                after_auth_pack,
                after_auth_context["profile_id"],
                after_auth_digest,
            )
        self.assertEqual(after_auth.status_code, 401)
        self._assert_no_store(after_auth)

    def test_valid_assignment_allows_download_without_free_grant(self):
        context = self._setup_context()
        data = b"assignment download asset"
        pack_id, digest = self._create_asset_pack(data)
        assignment_id, _ = self._insert_assignment(
            context["child_id"], pack_id
        )
        response = self._get(
            context["token"],
            pack_id,
            context["profile_id"],
            digest,
            assignment_id=assignment_id,
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertEqual(response.content, data)

    def test_cross_family_assets_return_404(self):
        family_one = self._create_family("Family One")
        family_two = self._create_family("Family Two")
        context = self._setup_context(family_id=family_one)
        data = b"family scoped asset"

        own_pack, own_digest = self._create_asset_pack(
            data, visibility="family", family_id=family_one
        )
        self._insert_grant(context["profile_id"], own_pack)
        own_response = self._get(
            context["token"], own_pack, context["profile_id"], own_digest
        )
        self.assertEqual(own_response.status_code, 200)
        self._assert_no_store(own_response)
        self.assertEqual(own_response.content, data)

        other_pack, other_digest = self._create_asset_pack(
            b"other family asset", visibility="family", family_id=family_two
        )
        self._insert_grant(context["profile_id"], other_pack)
        other_response = self._get(
            context["token"],
            other_pack,
            context["profile_id"],
            other_digest,
        )
        self.assertEqual(other_response.status_code, 404)
        self._assert_no_store(other_response)
        self.assertEqual(other_response.json(), {"detail": "not found"})

    def test_expired_unpublished_and_inactive_access_return_404_or_401(self):
        context = self._setup_context()
        unpublished_pack, unpublished_digest = self._create_asset_pack(
            b"unpublished asset", published=False
        )
        self._insert_grant(context["profile_id"], unpublished_pack)
        unpublished = self._get(
            context["token"],
            unpublished_pack,
            context["profile_id"],
            unpublished_digest,
        )
        self.assertEqual(unpublished.status_code, 404)
        self._assert_no_store(unpublished)

        expired_pack, expired_digest = self._create_asset_pack(
            b"expired asset", expires_at=_now() - timedelta(hours=1)
        )
        self._insert_grant(context["profile_id"], expired_pack)
        expired = self._get(
            context["token"],
            expired_pack,
            context["profile_id"],
            expired_digest,
        )
        self.assertEqual(expired.status_code, 404)
        self._assert_no_store(expired)

        inactive_cases = (
            ("device", {"device_state": "wipe_pending"}, 401),
            ("binding", {"binding_ended": True}, 401),
            ("profile", {"profile_ended": True}, 404),
        )
        for label, kwargs, expected_status in inactive_cases:
            with self.subTest(context=label):
                inactive = self._setup_context(**kwargs)
                data = (f"inactive {label} asset").encode("utf-8")
                pack_id, digest = self._create_asset_pack(data)
                self._insert_grant(inactive["profile_id"], pack_id)
                response = self._get(
                    inactive["token"],
                    pack_id,
                    inactive["profile_id"],
                    digest,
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


if __name__ == "__main__":
    unittest.main()
