"""FD-03 family plan delivery readiness acknowledgement tests.

Non-database route validation and error-mapping tests run without PostgreSQL.
Integration tests run against an isolated temporary PostgreSQL schema migrated
from 001 through 014 and only ``BESIDE_TEST_DATABASE_URL``.  All data is
synthetic; the helpers and migration list mirror
``tests/test_family_delivery_manifest.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sys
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

CORE_AVAILABLE = False
APP_AVAILABLE = False
if PSYCOPG_AVAILABLE and FASTAPI_AVAILABLE:
    try:
        from app.catalog import manifest_access  # noqa: E402
        from app.devices.credentials import (  # noqa: E402
            DevicePrincipal,
            authenticate_device,
        )
        from app.plans import delivery, delivery_routes, lifecycle  # noqa: E402

        CORE_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        manifest_access = None
        DevicePrincipal = None
        authenticate_device = None
        delivery = None
        delivery_routes = None
        lifecycle = None
    try:
        from app import main as app_main  # noqa: E402

        APP_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        app_main = None
else:  # pragma: no cover - depends on test environment
    manifest_access = None
    DevicePrincipal = None
    authenticate_device = None
    delivery = None
    delivery_routes = None
    lifecycle = None
    app_main = None

SERVER_AVAILABLE = APP_AVAILABLE and CORE_AVAILABLE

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


class _FakeTransaction:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        self.connection.transactions.append("begin")
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None and self.connection.fail_commit:
            raise RuntimeError("commit failed secret-db-detail")
        self.connection.transactions.append(
            "commit" if exc_type is None else "rollback"
        )
        return False


class _FakeConnection:
    def __init__(self):
        self.closed = False
        self.close_error = None
        self.fail_commit = False
        self.transactions: list[str] = []

    def transaction(self):
        return _FakeTransaction(self)

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def _ack_result(*, duplicate=False):
    return delivery.FamilyDeliveryAckResult(
        delivery_id="delivery-1",
        family_plan_id="plan-1",
        revision=1,
        family_id="family-1",
        child_id="child-1",
        profile_id="profile-1",
        pack_id="pack-1",
        status="ready",
        previous_status="ready" if duplicate else "queued",
        updated_at=datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc),
        duplicate=duplicate,
        changed=not duplicate,
    )


def _auth_headers(token="A" * 43):
    return {"Authorization": f"Bearer {token}"}


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg/server modules are not installed; skipping family "
    "delivery ack route validation tests",
)
class FamilyDeliveryAckRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL", "BESIDE_ASSET_STORE"))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("BESIDE_ASSET_STORE", None)
        self.client = TestClient(app_main.app)
        self.token = "A" * 43
        self.delivery_id = str(uuid.uuid4())
        self.profile_id = str(uuid.uuid4())
        self.pack_id = str(uuid.uuid4())
        self.valid_body = json.dumps(
            {"profile_id": self.profile_id, "pack_id": self.pack_id},
            separators=(",", ":"),
        ).encode("utf-8")

    def _path(self, delivery_id=None):
        if delivery_id is None:
            delivery_id = self.delivery_id
        return f"/v1/family-plan-deliveries/{delivery_id}/ack"

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")

    def _assert_error(self, response, status_code, detail):
        self.assertEqual(response.status_code, status_code)
        self._assert_no_store(response)
        self.assertEqual(response.json(), {"detail": detail})
        self.assertNotIn(self.token.encode("ascii"), response.content)

    def test_main_app_registers_route_and_requires_bearer(self):
        paths = app_main.app.openapi()["paths"]
        self.assertIn(
            "/v1/family-plan-deliveries/{delivery_id}/ack", paths
        )
        self.assertIn("post", paths[
            "/v1/family-plan-deliveries/{delivery_id}/ack"
        ])

        with mock.patch.object(
            delivery_routes.psycopg,
            "connect",
            side_effect=AssertionError("missing auth must not touch db"),
        ) as connect:
            response = self.client.post(
                self._path(), content=self.valid_body
            )
            self._assert_error(response, 401, "unauthorized")
            self.assertEqual(
                response.headers.get("www-authenticate"), "Bearer"
            )

            for authorization in (
                "Basic abc",
                "Bearer",
                "Bearer a b",
                "",
            ):
                with self.subTest(authorization=authorization):
                    response = self.client.post(
                        self._path(),
                        content=self.valid_body,
                        headers={"Authorization": authorization},
                    )
                    self.assertEqual(response.status_code, 401)
                    self._assert_no_store(response)
                    self.assertEqual(
                        response.json(), {"detail": "unauthorized"}
                    )
            connect.assert_not_called()

    def test_invalid_inputs_rejected_before_db(self):
        invalid_bodies = [
            json.dumps(
                {
                    "profile_id": self.profile_id,
                    "pack_id": self.pack_id,
                    "extra": "x",
                }
            ).encode("utf-8"),
            b'{"profile_id":"' + self.profile_id.encode() + b'"}',
            json.dumps({"pack_id": self.pack_id}).encode("utf-8"),
            (
                b'{"profile_id":"'
                + self.profile_id.encode()
                + b'","profile_id":"'
                + self.profile_id.encode()
                + b'","pack_id":"'
                + self.pack_id.encode()
                + b'"}'
            ),
            b'{"profile_id":"' + self.profile_id.encode() + b'","pack_id":1}',
            b'{"profile_id":null,"pack_id":"' + self.pack_id.encode() + b'"}',
            b'{"profile_id":true,"pack_id":"' + self.pack_id.encode() + b'"}',
            b'{"profile_id":"bad id","pack_id":"' + self.pack_id.encode() + b'"}',
            b'{"profile_id":"' + (b"a" * 129) + b'","pack_id":"' + self.pack_id.encode() + b'"}',
            b'{"profile_id":"bad\\u0000id","pack_id":"' + self.pack_id.encode() + b'"}',
            b'{"profile_id":"' + self.profile_id.encode() + b'","pack_id":NaN}',
            self.valid_body + b" trailing",
            b"not-json",
            b"[]",
            b"null",
            b"",
            b"\xff\xfe",
        ]
        oversized = self.valid_body + b" " * (4097 - len(self.valid_body))

        with mock.patch.object(
            delivery_routes,
            "_open_connection",
            side_effect=AssertionError("invalid request must not touch db"),
        ) as open_mock:
            for index, body in enumerate(invalid_bodies):
                with self.subTest(case=f"invalid_body_{index}"):
                    response = self.client.post(
                        self._path(),
                        content=body,
                        headers=_auth_headers(self.token),
                    )
                    self._assert_error(response, 400, "invalid request")

            response = self.client.post(
                self._path(),
                content=oversized,
                headers=_auth_headers(self.token),
            )
            self._assert_error(response, 400, "invalid request")

            response = self.client.post(
                f"{self._path()}?debug=1",
                content=self.valid_body,
                headers=_auth_headers(self.token),
            )
            self._assert_error(response, 400, "invalid request")

            for path in (
                "/v1/family-plan-deliveries/bad%20id/ack",
                "/v1/family-plan-deliveries/bad%C3%A9id/ack",
                "/v1/family-plan-deliveries/" + "a" * 129 + "/ack",
            ):
                with self.subTest(path=path):
                    response = self.client.post(
                        path,
                        content=self.valid_body,
                        headers=_auth_headers(self.token),
                    )
                    self._assert_error(response, 400, "invalid request")

            open_mock.assert_not_called()

    def test_body_at_limit_is_accepted(self):
        body = self.valid_body + b" " * (4096 - len(self.valid_body))
        self.assertEqual(len(body), 4096)
        with mock.patch.object(
            delivery_routes, "_open_connection", return_value=None
        ):
            response = self.client.post(
                self._path(),
                content=body,
                headers=_auth_headers(self.token),
            )
        self._assert_error(response, 503, "service unavailable")

    def test_successful_route_response_is_sanitized_and_no_store(self):
        connection = _FakeConnection()
        with (
            mock.patch.object(
                delivery_routes,
                "_open_connection",
                return_value=connection,
            ),
            mock.patch.object(
                delivery_routes,
                "authenticate_device",
                return_value=SimpleNamespace(
                    device_id="device-1",
                    binding_id="binding-1",
                    credential_id="credential-1",
                ),
            ),
            mock.patch.object(
                delivery_routes,
                "ack_family_plan_delivery",
                return_value=_ack_result(),
            ) as ack_mock,
        ):
            response = self.client.post(
                self._path(),
                content=self.valid_body,
                headers=_auth_headers(self.token),
            )

        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertEqual(
            response.json(),
            {"delivery_id": "delivery-1", "status": "ready"},
        )
        self.assertNotIn(self.token.encode("ascii"), response.content)
        self.assertTrue(connection.closed)
        self.assertEqual(connection.transactions, ["begin", "commit"])
        ack_mock.assert_called_once()
        self.assertEqual(ack_mock.call_args.args[2:], (
            self.delivery_id,
            self.profile_id,
            self.pack_id,
        ))

    def test_error_mapping_is_sanitized_and_connection_is_closed(self):
        errors = (
            (manifest_access.InvalidManifestInput("bad input secret"), 400, "invalid request"),
            (manifest_access.ManifestCredentialInvalid("credential secret"), 401, "unauthorized"),
            (manifest_access.ManifestNotFound("authorization secret"), 404, "not found"),
            (manifest_access.ManifestIntegrityError("hash secret"), 503, "service unavailable"),
            (RuntimeError("database exploded secret"), 503, "service unavailable"),
        )
        for error, status_code, detail in errors:
            with self.subTest(error=type(error).__name__):
                connection = _FakeConnection()
                with (
                    mock.patch.object(
                        delivery_routes,
                        "_open_connection",
                        return_value=connection,
                    ),
                    mock.patch.object(
                        delivery_routes,
                        "authenticate_device",
                        return_value=SimpleNamespace(
                            device_id="device-1",
                            binding_id="binding-1",
                            credential_id="credential-1",
                        ),
                    ),
                    mock.patch.object(
                        delivery_routes,
                        "ack_family_plan_delivery",
                        side_effect=error,
                    ),
                ):
                    response = self.client.post(
                        self._path(),
                        content=self.valid_body,
                        headers=_auth_headers(self.token),
                    )
                self._assert_error(response, status_code, detail)
                self.assertNotIn(b"secret", response.content)
                self.assertTrue(connection.closed)
                self.assertEqual(
                    connection.transactions, ["begin", "commit"]
                )
                if status_code == 401:
                    self.assertEqual(
                        response.headers.get("www-authenticate"), "Bearer"
                    )

    def test_authentication_and_connection_failures_are_sanitized(self):
        connection = _FakeConnection()
        with (
            mock.patch.object(
                delivery_routes,
                "_open_connection",
                return_value=connection,
            ),
            mock.patch.object(
                delivery_routes,
                "authenticate_device",
                return_value=None,
            ),
        ):
            response = self.client.post(
                self._path(),
                content=self.valid_body,
                headers=_auth_headers(self.token),
            )
        self._assert_error(response, 401, "unauthorized")
        self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        self.assertTrue(connection.closed)

        connection = _FakeConnection()
        with (
            mock.patch.object(
                delivery_routes,
                "_open_connection",
                return_value=connection,
            ),
            mock.patch.object(
                delivery_routes,
                "authenticate_device",
                side_effect=RuntimeError("auth secret"),
            ),
        ):
            response = self.client.post(
                self._path(),
                content=self.valid_body,
                headers=_auth_headers(self.token),
            )
        self._assert_error(response, 503, "service unavailable")
        self.assertNotIn(b"secret", response.content)
        self.assertTrue(connection.closed)

        with mock.patch.object(
            delivery_routes,
            "_open_connection",
            side_effect=RuntimeError("connect secret"),
        ):
            response = self.client.post(
                self._path(),
                content=self.valid_body,
                headers=_auth_headers(self.token),
            )
        self._assert_error(response, 503, "service unavailable")
        self.assertNotIn(b"connect secret", response.content)

        connection = _FakeConnection()
        connection.fail_commit = True
        with (
            mock.patch.object(
                delivery_routes,
                "_open_connection",
                return_value=connection,
            ),
            mock.patch.object(
                delivery_routes,
                "authenticate_device",
                return_value=SimpleNamespace(
                    device_id="device-1",
                    binding_id="binding-1",
                    credential_id="credential-1",
                ),
            ),
            mock.patch.object(
                delivery_routes,
                "ack_family_plan_delivery",
                return_value=_ack_result(),
            ),
        ):
            response = self.client.post(
                self._path(),
                content=self.valid_body,
                headers=_auth_headers(self.token),
            )
        self._assert_error(response, 503, "service unavailable")
        self.assertNotIn(b"commit failed", response.content)
        self.assertTrue(connection.closed)

    def test_connection_close_error_does_not_change_success(self):
        connection = _FakeConnection()
        connection.close_error = RuntimeError("close secret")
        with (
            mock.patch.object(
                delivery_routes,
                "_open_connection",
                return_value=connection,
            ),
            mock.patch.object(
                delivery_routes,
                "authenticate_device",
                return_value=SimpleNamespace(
                    device_id="device-1",
                    binding_id="binding-1",
                    credential_id="credential-1",
                ),
            ),
            mock.patch.object(
                delivery_routes,
                "ack_family_plan_delivery",
                return_value=_ack_result(),
            ),
        ):
            response = self.client.post(
                self._path(),
                content=self.valid_body,
                headers=_auth_headers(self.token),
            )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertTrue(connection.closed)
        self.assertNotIn(b"close secret", response.content)


@unittest.skipUnless(
    PSYCOPG_AVAILABLE and FASTAPI_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI/server modules are not installed; skipping family "
    "delivery ack PostgreSQL integration tests",
)
class FamilyDeliveryAckIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL",))
        self.addCleanup(_restore_environ, self._saved)
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "fd03_" + uuid.uuid4().hex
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

    def _create_family(self, label="Delivery Ack Family"):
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
                "fd03-review",
                expiry,
            ),
        )
        return pack_id, canonical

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
        status="queued",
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
            status=status,
        )
        return plan_id, delivery_id

    def _ack(self, token, delivery_id, profile_id, pack_id):
        return self.client.post(
            f"/v1/family-plan-deliveries/{delivery_id}/ack",
            json={"profile_id": profile_id, "pack_id": pack_id},
            headers={"Authorization": f"Bearer {token}"},
        )

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")

    def _assert_rejected(self, response, status_code, detail, token=None):
        self.assertEqual(response.status_code, status_code)
        self._assert_no_store(response)
        self.assertEqual(response.json(), {"detail": detail})
        if token is not None:
            self.assertNotIn(token, response.text)

    def _delivery_row(self, delivery_id):
        return self.conn.execute(
            """
            SELECT status, updated_at, revision
              FROM family_plan_deliveries
             WHERE id = %s
            """,
            (delivery_id,),
        ).fetchone()

    def _start_ack_worker(self, context, pack_id, delivery_id):
        principal = DevicePrincipal(
            device_id=context["device_id"],
            binding_id=context["binding_id"],
            credential_id=context["credential_id"],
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
                    result = delivery.ack_family_plan_delivery(
                        conn,
                        principal,
                        delivery_id,
                        context["profile_id"],
                        pack_id,
                    )
                    result_holder["outcome"] = ("ok", result)
                except manifest_access.ManifestNotFound:
                    result_holder["outcome"] = ("not_found", None)
                except manifest_access.ManifestCredentialInvalid:
                    result_holder["outcome"] = ("unauthorized", None)
                except BaseException as exc:  # pragma: no cover
                    result_holder["outcome"] = ("error", exc)
            except BaseException as exc:  # pragma: no cover
                result_holder["outcome"] = ("error", exc)
            finally:
                pid_ready.set()
                if conn is not None:
                    conn.close()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.assertTrue(
            pid_ready.wait(timeout=10), "ack worker did not start"
        )
        self.assertIn("pid", pid_holder, result_holder.get("outcome"))
        return thread, pid_holder["pid"], result_holder

    def _assert_worker_waiting_on_lock(self, pid, timeout=10.0):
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
        self.fail("ack worker did not block on the plan row lock")

    def _join_worker(self, thread, result_holder, timeout=20.0):
        thread.join(timeout=timeout)
        self.assertFalse(thread.is_alive(), "ack worker hung")
        self.assertIn("outcome", result_holder, "ack worker produced no outcome")
        return result_holder["outcome"]

    def test_ack_marks_ready_and_repeat_is_idempotent(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        _, delivery_id = self._create_family_delivery(context, pack_id)
        self.assertEqual(self._delivery_row(delivery_id)[0], "queued")

        response = self._ack(
            context["token"],
            delivery_id,
            context["profile_id"],
            pack_id,
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertEqual(
            response.json(),
            {"delivery_id": delivery_id, "status": "ready"},
        )
        self.assertNotIn(context["token"], response.text)
        first = self._delivery_row(delivery_id)
        self.assertEqual(first[0], "ready")
        first_updated_at = first[1]

        replay = self._ack(
            context["token"],
            delivery_id,
            context["profile_id"],
            pack_id,
        )
        self.assertEqual(replay.status_code, 200)
        self._assert_no_store(replay)
        self.assertEqual(
            replay.json(),
            {"delivery_id": delivery_id, "status": "ready"},
        )
        replay_row = self._delivery_row(delivery_id)
        self.assertEqual(replay_row[0], "ready")
        self.assertEqual(replay_row[1], first_updated_at)

    def test_concurrent_duplicate_acks_do_not_deadlock_or_touch_time(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        _, delivery_id = self._create_family_delivery(context, pack_id)
        principal = DevicePrincipal(
            device_id=context["device_id"],
            binding_id=context["binding_id"],
            credential_id=context["credential_id"],
        )
        worker_count = 3
        barrier = threading.Barrier(worker_count)
        outcomes = []
        errors = []
        lock = threading.Lock()

        def worker():
            conn = None
            try:
                conn = _connect(self.url, self.schema)
                barrier.wait(timeout=10)
                result = delivery.ack_family_plan_delivery(
                    conn,
                    principal,
                    delivery_id,
                    context["profile_id"],
                    pack_id,
                )
                with lock:
                    outcomes.append(result)
            except BaseException as exc:  # pragma: no cover
                with lock:
                    errors.append(exc)
            finally:
                if conn is not None:
                    conn.close()

        threads = [
            threading.Thread(target=worker, daemon=True)
            for _ in range(worker_count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive(), "ack worker hung")

        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), worker_count)
        for result in outcomes:
            self.assertEqual(result.delivery_id, delivery_id)
            self.assertEqual(result.status, "ready")
        self.assertEqual(sum(1 for result in outcomes if not result.duplicate), 1)
        self.assertEqual(sum(1 for result in outcomes if result.duplicate), worker_count - 1)
        updated_at_values = {result.updated_at for result in outcomes}
        self.assertEqual(len(updated_at_values), 1)
        status, updated_at, _revision = self._delivery_row(delivery_id)
        self.assertEqual(status, "ready")
        self.assertEqual(updated_at, next(iter(updated_at_values)))

    def test_cancelled_delivery_and_cancelled_plan_cannot_be_restored(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        _, cancelled_delivery = self._create_family_delivery(
            context, pack_id
        )
        self.conn.execute(
            "UPDATE family_plan_deliveries SET status = 'cancelled' "
            "WHERE id = %s",
            (cancelled_delivery,),
        )
        before = self._delivery_row(cancelled_delivery)
        response = self._ack(
            context["token"],
            cancelled_delivery,
            context["profile_id"],
            pack_id,
        )
        self._assert_rejected(
            response, 404, "not found", context["token"]
        )
        after = self._delivery_row(cancelled_delivery)
        self.assertEqual(after[0], "cancelled")
        self.assertEqual(after[1], before[1])

        guardian_account, guardian_member = self._create_guardian_account(
            context["family_id"], context["child_id"]
        )
        plan_id, plan_delivery = self._create_family_delivery(
            context, pack_id, member_id=guardian_member
        )
        cancelled = lifecycle.cancel_family_plan(
            self.conn, guardian_account, plan_id, 1
        )
        self.assertIn(plan_delivery, cancelled.cancelled_delivery_ids)
        plan_response = self._ack(
            context["token"],
            plan_delivery,
            context["profile_id"],
            pack_id,
        )
        self._assert_rejected(
            plan_response, 404, "not found", context["token"]
        )
        row = self._delivery_row(plan_delivery)
        self.assertEqual(row[0], "cancelled")

    def test_stale_revision_is_rejected_and_current_revision_is_accepted(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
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
        stale = self._ack(
            context["token"],
            old_delivery,
            context["profile_id"],
            pack_id,
        )
        self._assert_rejected(stale, 404, "not found", context["token"])
        self.assertEqual(self._delivery_row(old_delivery)[0], "queued")

        current_delivery = self._insert_delivery(
            plan_id,
            2,
            context["family_id"],
            context["profile_id"],
            context["child_id"],
            pack_id,
        )
        current = self._ack(
            context["token"],
            current_delivery,
            context["profile_id"],
            pack_id,
        )
        self.assertEqual(current.status_code, 200)
        self._assert_no_store(current)
        self.assertEqual(
            current.json(),
            {"delivery_id": current_delivery, "status": "ready"},
        )

    def test_concurrent_cancel_rejects_ack_and_preserves_cancellation(self):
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
            thread, pid, result_holder = self._start_ack_worker(
                context, pack_id, delivery_id
            )
            self._assert_worker_waiting_on_lock(pid)
            cancelled = lifecycle.cancel_family_plan(
                controller, guardian_account, plan_id, 1
            )
            self.assertTrue(cancelled.cancelled)
            self.assertIn(delivery_id, cancelled.cancelled_delivery_ids)
            controller.commit()
            outcome = self._join_worker(thread, result_holder)
            self.assertEqual(outcome, ("not_found", None))
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)
        row = self._delivery_row(delivery_id)
        self.assertEqual(row[0], "cancelled")
        plan_status = self.conn.execute(
            "SELECT status FROM family_plans WHERE id = %s",
            (plan_id,),
        ).fetchone()[0]
        self.assertEqual(plan_status, "cancelled")

    def test_concurrent_revision_update_rejects_ack(self):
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
            thread, pid, result_holder = self._start_ack_worker(
                context, pack_id, delivery_id
            )
            self._assert_worker_waiting_on_lock(pid)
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
            outcome = self._join_worker(thread, result_holder)
            self.assertEqual(outcome, ("not_found", None))
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)
        row = self._delivery_row(delivery_id)
        self.assertEqual(row[2], 1)
        self.assertEqual(row[0], "cancelled")

    def test_cross_device_profile_child_family_and_pack_are_rejected(self):
        context_one = self._setup_context()
        family_id = context_one["family_id"]
        pack_one, _ = self._insert_pack(
            visibility="family", family_id=family_id
        )
        _, delivery_one = self._create_family_delivery(
            context_one, pack_one
        )
        context_two = self._setup_context(family_id=family_id)
        context_three = self._setup_context()
        other_pack, _ = self._insert_pack(
            visibility="family", family_id=family_id
        )

        # Cross profile/child within the same family.
        cross_profile = self._ack(
            context_two["token"],
            delivery_one,
            context_two["profile_id"],
            pack_one,
        )
        self._assert_rejected(cross_profile, 404, "not found")

        # Cross device: another device's credential claims profile_one.
        cross_device = self._ack(
            context_two["token"],
            delivery_one,
            context_one["profile_id"],
            pack_one,
        )
        self._assert_rejected(cross_device, 404, "not found")

        # Cross family.
        cross_family = self._ack(
            context_three["token"],
            delivery_one,
            context_three["profile_id"],
            pack_one,
        )
        self._assert_rejected(cross_family, 404, "not found")

        # Cross pack: the delivery belongs to pack_one, not other_pack.
        cross_pack = self._ack(
            context_one["token"],
            delivery_one,
            context_one["profile_id"],
            other_pack,
        )
        self._assert_rejected(cross_pack, 404, "not found")

        self.assertEqual(self._delivery_row(delivery_one)[0], "queued")
        still_valid = self._ack(
            context_one["token"],
            delivery_one,
            context_one["profile_id"],
            pack_one,
        )
        self.assertEqual(still_valid.status_code, 200)

    def test_revoked_credential_is_rejected_with_valid_delivery(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        _, delivery_id = self._create_family_delivery(context, pack_id)
        self.conn.execute(
            "UPDATE device_credentials SET revoked_at = now() WHERE id = %s",
            (context["credential_id"],),
        )
        response = self._ack(
            context["token"],
            delivery_id,
            context["profile_id"],
            pack_id,
        )
        self._assert_rejected(
            response, 401, "unauthorized", context["token"]
        )
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(self._delivery_row(delivery_id)[0], "queued")

    def test_expired_publication_and_expired_credential_are_rejected(self):
        context = self._setup_context()
        expired_pack, _ = self._insert_pack(
            visibility="family",
            family_id=context["family_id"],
            expires_at=_now() - timedelta(minutes=1),
        )
        _, expired_delivery = self._create_family_delivery(
            context, expired_pack
        )
        expired_publication = self._ack(
            context["token"],
            expired_delivery,
            context["profile_id"],
            expired_pack,
        )
        self._assert_rejected(
            expired_publication, 404, "not found", context["token"]
        )
        self.assertEqual(self._delivery_row(expired_delivery)[0], "queued")

        expired_context = self._setup_context(
            credential_expires_delta=timedelta(seconds=-1)
        )
        pack_id, _ = self._insert_pack(
            visibility="family",
            family_id=expired_context["family_id"],
        )
        _, delivery_id = self._create_family_delivery(
            expired_context, pack_id
        )
        expired_credential = self._ack(
            expired_context["token"],
            delivery_id,
            expired_context["profile_id"],
            pack_id,
        )
        self._assert_rejected(
            expired_credential, 401, "unauthorized", expired_context["token"]
        )
        self.assertEqual(
            expired_credential.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(self._delivery_row(delivery_id)[0], "queued")

    def test_credential_expiring_while_waiting_for_plan_lock_is_rejected(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        _, delivery_id = self._create_family_delivery(context, pack_id)
        controller = psycopg.connect(self.api_url, autocommit=False)
        self.addCleanup(controller.close)
        thread = None
        result_holder = {}
        try:
            plan_id = self.conn.execute(
                "SELECT family_plan_id FROM family_plan_deliveries "
                "WHERE id = %s",
                (delivery_id,),
            ).fetchone()[0]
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
            thread, pid, result_holder = self._start_ack_worker(
                context, pack_id, delivery_id
            )
            self._assert_worker_waiting_on_lock(pid)
            deadline = time.monotonic() + 5.0
            while not self.admin.execute(
                "SELECT clock_timestamp() >= %s", (expires_at,)
            ).fetchone()[0]:
                if time.monotonic() >= deadline:
                    self.fail("credential did not expire during wait")
                time.sleep(0.01)
            controller.rollback()
            outcome = self._join_worker(thread, result_holder)
            self.assertEqual(outcome, ("unauthorized", None))
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)
        self.assertEqual(self._delivery_row(delivery_id)[0], "queued")


if __name__ == "__main__":
    unittest.main()
