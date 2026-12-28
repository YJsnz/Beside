"""FD-06 family plan delivery discovery list tests.

Non-database route validation and error-mapping tests run without PostgreSQL.
Integration tests run against an isolated temporary PostgreSQL schema migrated
from 001 through 014 and only ``BESIDE_TEST_DATABASE_URL``.  All data is
synthetic; the helpers and migration list mirror the existing family delivery
ack/manifest tests.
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
        from app.plans import delivery, delivery_routes  # noqa: E402

        CORE_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        manifest_access = None
        DevicePrincipal = None
        authenticate_device = None
        delivery = None
        delivery_routes = None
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


def _auth_headers(token="A" * 43):
    return {"Authorization": f"Bearer {token}"}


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


def _list_result(*, next_cursor=None):
    return delivery.FamilyDeliveryListResult(
        items=[
            delivery.FamilyDeliveryListItem(
                delivery_id="delivery-1", pack_id="pack-1"
            ),
            delivery.FamilyDeliveryListItem(
                delivery_id="delivery-2", pack_id="pack-2"
            ),
        ],
        next_cursor=next_cursor,
    )


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg/server modules are not installed; skipping family "
    "delivery list route validation tests",
)
class FamilyDeliveryListRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL", "BESIDE_ASSET_STORE"))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("BESIDE_ASSET_STORE", None)
        self.client = TestClient(app_main.app)
        self.token = "A" * 43
        self.profile_id = str(uuid.uuid4())

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.headers.get("pragma"), "no-cache")

    def _assert_error(self, response, status_code, detail):
        self.assertEqual(response.status_code, status_code)
        self._assert_no_store(response)
        self.assertEqual(response.json(), {"detail": detail})
        self.assertNotIn(self.token.encode("ascii"), response.content)

    def test_main_app_registers_list_route_and_requires_bearer(self):
        operation = app_main.app.openapi()["paths"][
            "/v1/family-plan-deliveries"
        ]["get"]
        by_name = {
            (parameter.get("in"), parameter.get("name")): parameter
            for parameter in operation.get("parameters", [])
        }
        self.assertIn(("query", "profile_id"), by_name)
        self.assertTrue(by_name[("query", "profile_id")].get("required"))
        self.assertIn(("query", "cursor"), by_name)
        self.assertFalse(by_name[("query", "cursor")].get("required", False))
        self.assertIn(("query", "limit"), by_name)
        self.assertFalse(by_name[("query", "limit")].get("required", False))
        schema = by_name[("query", "limit")]["schema"]
        self.assertEqual(schema.get("default"), 50)
        self.assertEqual(schema.get("maximum"), 100)

        with mock.patch.object(
            delivery_routes.psycopg,
            "connect",
            side_effect=AssertionError("missing auth must not touch db"),
        ) as connect:
            response = self.client.get(
                "/v1/family-plan-deliveries",
                params={"profile_id": self.profile_id},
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
                    response = self.client.get(
                        "/v1/family-plan-deliveries",
                        params={"profile_id": self.profile_id},
                        headers={"Authorization": authorization},
                    )
                    self._assert_error(response, 401, "unauthorized")
                    self.assertEqual(
                        response.headers.get("www-authenticate"), "Bearer"
                    )
            connect.assert_not_called()

    def test_invalid_queries_are_rejected_before_db(self):
        profile = self.profile_id
        long_id = "a" * 129
        cursor = delivery.encode_delivery_cursor("d-1")
        bad_queries = (
            "",
            f"cursor={cursor}",
            f"profile_id=",
            f"profile_id=bad%20id",
            f"profile_id=bad%09id",
            f"profile_id=bad%C3%A9id",
            f"profile_id={long_id}",
            f"profile_id=bad%00id",
            f"profile_id={profile}&profile_id={profile}",
            f"profile_id={profile}&unknown=1",
            f"profile_id={profile}&cursor=",
            f"profile_id={profile}&cursor=bad-cursor",
            f"profile_id={profile}&cursor=AAAA",
            f"profile_id={profile}&cursor=" + "A" * 300,
            f"profile_id={profile}&cursor={cursor}&cursor={cursor}",
            f"profile_id={profile}&limit=0",
            f"profile_id={profile}&limit=101",
            f"profile_id={profile}&limit=1000",
            f"profile_id={profile}&limit=-1",
            f"profile_id={profile}&limit=abc",
            f"profile_id={profile}&limit=",
            f"profile_id={profile}&limit=1.5",
            f"profile_id={profile}&limit=01",
            f"profile_id={profile}&limit=50&limit=50",
            f"profile_id={profile}&limit=50&debug=1",
        )
        with mock.patch.object(
            delivery_routes,
            "_open_connection",
            side_effect=AssertionError("invalid query must not touch db"),
        ) as open_mock:
            for query in bad_queries:
                with self.subTest(query=query):
                    response = self.client.get(
                        f"/v1/family-plan-deliveries?{query}",
                        headers=_auth_headers(self.token),
                    )
                    self._assert_error(response, 400, "invalid request")
            open_mock.assert_not_called()

    def test_valid_limit_boundary_is_accepted(self):
        with mock.patch.object(
            delivery_routes, "_open_connection", return_value=None
        ):
            for limit in ("1", "50", "100"):
                with self.subTest(limit=limit):
                    response = self.client.get(
                        "/v1/family-plan-deliveries",
                        params={
                            "profile_id": self.profile_id,
                            "limit": limit,
                        },
                        headers=_auth_headers(self.token),
                    )
                    self._assert_error(
                        response, 503, "service unavailable"
                    )

    def test_successful_route_response_is_sanitized_no_store_and_paged(self):
        connection = _FakeConnection()
        next_cursor = delivery.encode_delivery_cursor("delivery-1")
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
                "list_family_plan_deliveries",
                return_value=_list_result(next_cursor=next_cursor),
            ) as list_mock,
        ):
            response = self.client.get(
                "/v1/family-plan-deliveries",
                params={
                    "profile_id": self.profile_id,
                    "cursor": next_cursor,
                    "limit": "2",
                },
                headers=_auth_headers(self.token),
            )

        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertEqual(
            response.json(),
            {
                "items": [
                    {"delivery_id": "delivery-1", "pack_id": "pack-1"},
                    {"delivery_id": "delivery-2", "pack_id": "pack-2"},
                ],
                "next_cursor": next_cursor,
            },
        )
        for item in response.json()["items"]:
            self.assertEqual(set(item.keys()), {"delivery_id", "pack_id"})
        self.assertNotIn(self.token.encode("ascii"), response.content)
        self.assertTrue(connection.closed)
        self.assertEqual(connection.transactions, ["begin", "commit"])
        list_mock.assert_called_once()
        self.assertEqual(
            list_mock.call_args.args[2:],
            (self.profile_id, next_cursor, 2),
        )

    def test_default_limit_and_last_page_cursor(self):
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
                "list_family_plan_deliveries",
                return_value=_list_result(next_cursor=None),
            ) as list_mock,
        ):
            response = self.client.get(
                "/v1/family-plan-deliveries",
                params={"profile_id": self.profile_id},
                headers=_auth_headers(self.token),
            )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertIsNone(response.json()["next_cursor"])
        self.assertEqual(
            list_mock.call_args.args[2:],
            (self.profile_id, None, 50),
        )

    def test_error_mapping_is_sanitized_and_connection_is_closed(self):
        errors = (
            (
                manifest_access.InvalidManifestInput("bad input secret"),
                400,
                "invalid request",
            ),
            (
                manifest_access.ManifestCredentialInvalid("credential secret"),
                401,
                "unauthorized",
            ),
            (
                manifest_access.ManifestNotFound("authorization secret"),
                404,
                "not found",
            ),
            (
                manifest_access.ManifestIntegrityError("hash secret"),
                503,
                "service unavailable",
            ),
            (
                RuntimeError("database exploded secret"),
                503,
                "service unavailable",
            ),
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
                        "list_family_plan_deliveries",
                        side_effect=error,
                    ),
                ):
                    response = self.client.get(
                        "/v1/family-plan-deliveries",
                        params={"profile_id": self.profile_id},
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
            response = self.client.get(
                "/v1/family-plan-deliveries",
                params={"profile_id": self.profile_id},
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
            response = self.client.get(
                "/v1/family-plan-deliveries",
                params={"profile_id": self.profile_id},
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
            response = self.client.get(
                "/v1/family-plan-deliveries",
                params={"profile_id": self.profile_id},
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
                "list_family_plan_deliveries",
                return_value=_list_result(),
            ),
        ):
            response = self.client.get(
                "/v1/family-plan-deliveries",
                params={"profile_id": self.profile_id},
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
                "list_family_plan_deliveries",
                return_value=_list_result(),
            ),
        ):
            response = self.client.get(
                "/v1/family-plan-deliveries",
                params={"profile_id": self.profile_id},
                headers=_auth_headers(self.token),
            )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertTrue(connection.closed)
        self.assertNotIn(b"close secret", response.content)


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg/server modules are not installed; skipping family "
    "delivery list service validation tests",
)
class FamilyDeliveryListServiceValidationTests(unittest.TestCase):
    class _NoTouchConnection:
        def transaction(self):
            raise AssertionError("invalid service input must not touch db")

    def setUp(self):
        self.conn = self._NoTouchConnection()
        self.principal = DevicePrincipal(
            device_id="device-1",
            binding_id="binding-1",
            credential_id="credential-1",
        )
        self.profile_id = "profile-1"

    def test_defaults_and_cursor_helpers(self):
        self.assertEqual(delivery.DEFAULT_LIST_LIMIT, 50)
        self.assertEqual(delivery.MAX_LIST_LIMIT, 100)
        cursor = delivery.encode_delivery_cursor("delivery-1")
        self.assertNotEqual(cursor, "delivery-1")
        self.assertNotIn("delivery-1", cursor)
        self.assertEqual(
            delivery.decode_delivery_cursor(cursor), "delivery-1"
        )
        for bad in (
            None,
            "",
            "bad cursor",
            "AAAA",
            "a" * 300,
            cursor + "=",
            "!!!",
        ):
            with self.subTest(cursor=bad):
                with self.assertRaises(
                    manifest_access.InvalidManifestInput
                ):
                    delivery.decode_delivery_cursor(bad)

    def test_invalid_service_inputs_rejected_before_transaction(self):
        cases = (
            ({"profile_id": None}, manifest_access.InvalidManifestInput),
            (
                {"profile_id": "bad id"},
                manifest_access.InvalidManifestInput,
            ),
            (
                {"profile_id": self.profile_id, "cursor": "bad-cursor"},
                manifest_access.InvalidManifestInput,
            ),
            (
                {"profile_id": self.profile_id, "limit": 0},
                manifest_access.InvalidManifestInput,
            ),
            (
                {"profile_id": self.profile_id, "limit": 101},
                manifest_access.InvalidManifestInput,
            ),
            (
                {"profile_id": self.profile_id, "limit": True},
                manifest_access.InvalidManifestInput,
            ),
            (
                {"profile_id": self.profile_id, "limit": "50"},
                manifest_access.InvalidManifestInput,
            ),
        )
        for kwargs, expected in cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(expected):
                    delivery.list_family_plan_deliveries(
                        self.conn, self.principal, **kwargs
                    )

        with self.assertRaises(manifest_access.ManifestCredentialInvalid):
            delivery.list_family_plan_deliveries(
                self.conn,
                SimpleNamespace(
                    device_id=None, binding_id="b", credential_id="c"
                ),
                self.profile_id,
            )


@unittest.skipUnless(
    PSYCOPG_AVAILABLE and FASTAPI_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI/server modules are not installed; skipping family "
    "delivery list PostgreSQL integration tests",
)
class FamilyDeliveryListIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL",))
        self.addCleanup(_restore_environ, self._saved)
        url = _database_url()
        if url is None:
            self.skipTest("BESIDE_TEST_DATABASE_URL is required")
        schema = "fd06_" + uuid.uuid4().hex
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

    def _create_family(self, label="Delivery List Family"):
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
        profile_ended=False,
    ):
        if family_id is None:
            family_id = self._create_family()
        if child_id is None:
            child_id = self._create_child(family_id)
        device_id = self._create_device()
        binding_id = self._create_binding(device_id, family_id)
        profile_id = self._create_profile(
            binding_id,
            child_id,
            family_id,
            ended=profile_ended,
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
                "fd06-review",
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
        publication = self.conn.execute("SELECT manifest_bytes FROM story_pack_publications WHERE pack_id=%s",
                                        (pack_id,)).fetchone()
        manifest = json.loads(bytes(publication[0])) if publication else {}
        segments = manifest.get("segments", [])
        first_segment = segments[0]["segmentId"] if segments else "seg-1"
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
                        "segmentIds": [first_segment],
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
        delivery_id=None,
        delivery_status=None,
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
            delivery_id=delivery_id,
            status=delivery_status or status,
        )
        return plan_id, delivery_id

    def _list(
        self,
        token,
        profile_id,
        *,
        cursor=None,
        limit=None,
        raw_query=None,
    ):
        headers = {"Authorization": f"Bearer {token}"}
        if raw_query is not None:
            return self.client.get(
                f"/v1/family-plan-deliveries?{raw_query}",
                headers=headers,
            )
        params = {"profile_id": profile_id}
        if cursor is not None:
            params["cursor"] = cursor
        if limit is not None:
            params["limit"] = limit
        return self.client.get(
            "/v1/family-plan-deliveries",
            params=params,
            headers=headers,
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

    def _delivery_snapshot(self):
        return self.conn.execute(
            """
            SELECT id, status, updated_at, revision
              FROM family_plan_deliveries
             ORDER BY id
            """
        ).fetchall()

    def test_pagination_sorted_items_only_fields_and_no_state_change(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        statuses = {
            "d-01": "queued",
            "d-02": "ready",
            "d-03": "received",
            "d-04": "downloading",
            "d-05": "failed",
        }
        for delivery_id, status in statuses.items():
            self._create_family_delivery(
                context,
                pack_id,
                delivery_id=delivery_id,
                status=status,
            )
        self._create_family_delivery(
            context,
            pack_id,
            delivery_id="d-06",
            status="cancelled",
        )

        before = self._delivery_snapshot()
        collected = []
        cursor = None
        for expected_ids, expected_cursor in (
            (["d-01", "d-02"], True),
            (["d-03", "d-04"], True),
            (["d-05"], False),
        ):
            response = self._list(
                context["token"],
                context["profile_id"],
                cursor=cursor,
                limit=2,
            )
            self.assertEqual(response.status_code, 200)
            self._assert_no_store(response)
            self.assertNotIn(context["token"], response.text)
            payload = response.json()
            self.assertEqual(set(payload.keys()), {"items", "next_cursor"})
            self.assertEqual(
                [item["delivery_id"] for item in payload["items"]],
                expected_ids,
            )
            for item in payload["items"]:
                self.assertEqual(set(item.keys()), {"delivery_id", "pack_id"})
                self.assertEqual(item["pack_id"], pack_id)
            if expected_cursor:
                self.assertIsInstance(payload["next_cursor"], str)
                self.assertTrue(payload["next_cursor"])
            else:
                self.assertIsNone(payload["next_cursor"])
            collected.extend(
                item["delivery_id"] for item in payload["items"]
            )
            cursor = payload["next_cursor"]

        self.assertEqual(collected, sorted(statuses))
        self.assertEqual(self._delivery_snapshot(), before)

    def test_default_limit_returns_all_small_result_set(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        for delivery_id in ("list-002", "list-001", "list-003"):
            self._create_family_delivery(
                context, pack_id, delivery_id=delivery_id
            )
        response = self._list(
            context["token"], context["profile_id"]
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        payload = response.json()
        self.assertEqual(
            [item["delivery_id"] for item in payload["items"]],
            ["list-001", "list-002", "list-003"],
        )
        self.assertIsNone(payload["next_cursor"])

    def test_device_profile_and_family_isolation(self):
        context_one = self._setup_context()
        family_id = context_one["family_id"]
        pack_one, _ = self._insert_pack(
            visibility="family", family_id=family_id
        )
        _, delivery_one = self._create_family_delivery(
            context_one, pack_one
        )
        context_two = self._setup_context(family_id=family_id)
        _, delivery_two = self._create_family_delivery(
            context_two, pack_one
        )
        context_other = self._setup_context()
        other_pack, _ = self._insert_pack(
            visibility="family", family_id=context_other["family_id"]
        )
        _, delivery_other = self._create_family_delivery(
            context_other, other_pack
        )

        response_one = self._list(
            context_one["token"], context_one["profile_id"]
        )
        self.assertEqual(response_one.status_code, 200)
        self.assertEqual(
            [item["delivery_id"] for item in response_one.json()["items"]],
            [delivery_one],
        )

        response_two = self._list(
            context_two["token"], context_two["profile_id"]
        )
        self.assertEqual(response_two.status_code, 200)
        self.assertEqual(
            [item["delivery_id"] for item in response_two.json()["items"]],
            [delivery_two],
        )

        response_other = self._list(
            context_other["token"], context_other["profile_id"]
        )
        self.assertEqual(response_other.status_code, 200)
        self.assertEqual(
            [item["delivery_id"] for item in response_other.json()["items"]],
            [delivery_other],
        )

        # One device's credential cannot enumerate another profile.
        cross_device = self._list(
            context_two["token"], context_one["profile_id"]
        )
        self._assert_rejected(
            cross_device, 404, "not found", context_two["token"]
        )
        # A profile from another family is not visible here either.
        cross_family = self._list(
            context_one["token"], context_other["profile_id"]
        )
        self._assert_rejected(
            cross_family, 404, "not found", context_one["token"]
        )

    def test_inactive_profile_binding_and_device_states(self):
        ended_context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=ended_context["family_id"]
        )
        self._create_family_delivery(ended_context, pack_id)
        self.conn.execute(
            "UPDATE device_profiles SET ended_at = now() WHERE id = %s",
            (ended_context["profile_id"],),
        )
        response = self._list(
            ended_context["token"], ended_context["profile_id"]
        )
        self._assert_rejected(
            response, 404, "not found", ended_context["token"]
        )

        not_ready = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=not_ready["family_id"]
        )
        _, delivery_id = self._create_family_delivery(not_ready, pack_id)
        self.conn.execute(
            "UPDATE devices SET state = 'lost' WHERE id = %s",
            (not_ready["device_id"],),
        )
        response = self._list(not_ready["token"], not_ready["profile_id"])
        self._assert_rejected(response, 401, "unauthorized", not_ready["token"])
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )

        # Direct service revalidation also rejects an inactive device/profile.
        principal = DevicePrincipal(
            device_id=not_ready["device_id"],
            binding_id=not_ready["binding_id"],
            credential_id=not_ready["credential_id"],
        )
        with self.assertRaises(manifest_access.ManifestNotFound):
            delivery.list_family_plan_deliveries(
                self.conn, principal, not_ready["profile_id"]
            )

        ended_binding = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=ended_binding["family_id"]
        )
        self._create_family_delivery(ended_binding, pack_id)
        self.conn.execute(
            "UPDATE device_bindings SET ended_at = now() WHERE id = %s",
            (ended_binding["binding_id"],),
        )
        response = self._list(
            ended_binding["token"], ended_binding["profile_id"]
        )
        self._assert_rejected(
            response, 401, "unauthorized", ended_binding["token"]
        )
        principal = DevicePrincipal(
            device_id=ended_binding["device_id"],
            binding_id=ended_binding["binding_id"],
            credential_id=ended_binding["credential_id"],
        )
        with self.assertRaises(manifest_access.ManifestNotFound):
            delivery.list_family_plan_deliveries(
                self.conn, principal, ended_binding["profile_id"]
            )

    def test_revoked_and_expired_credentials_are_rejected(self):
        revoked = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=revoked["family_id"]
        )
        self._create_family_delivery(revoked, pack_id)
        self.conn.execute(
            "UPDATE device_credentials SET revoked_at = now() WHERE id = %s",
            (revoked["credential_id"],),
        )
        response = self._list(revoked["token"], revoked["profile_id"])
        self._assert_rejected(
            response, 401, "unauthorized", revoked["token"]
        )
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )

        expired = self._setup_context(
            credential_expires_delta=timedelta(seconds=-1)
        )
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=expired["family_id"]
        )
        self._create_family_delivery(expired, pack_id)
        response = self._list(expired["token"], expired["profile_id"])
        self._assert_rejected(
            response, 401, "unauthorized", expired["token"]
        )
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )

        # Service direct revalidation rejects a revoked credential with 401
        # semantics as well.
        valid = self._setup_context(credential_revoked=True)
        principal = DevicePrincipal(
            device_id=valid["device_id"],
            binding_id=valid["binding_id"],
            credential_id=valid["credential_id"],
        )
        with self.assertRaises(manifest_access.ManifestCredentialInvalid):
            delivery.list_family_plan_deliveries(
                self.conn, principal, valid["profile_id"]
            )

    def test_current_revision_ready_cancelled_and_cancelled_plan(self):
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
        new_delivery = self._insert_delivery(
            plan_id,
            2,
            context["family_id"],
            context["profile_id"],
            context["child_id"],
            pack_id,
        )
        plan_cancelled, delivery_cancelled = self._create_family_delivery(
            context, pack_id
        )
        self.conn.execute(
            "UPDATE family_plans SET status = 'cancelled' WHERE id = %s",
            (plan_cancelled,),
        )
        plan_delivery_cancelled, cancelled_delivery = (
            self._create_family_delivery(context, pack_id)
        )
        self.conn.execute(
            "UPDATE family_plan_deliveries SET status = 'cancelled' "
            "WHERE id = %s",
            (cancelled_delivery,),
        )
        plan_ready, ready_delivery = self._create_family_delivery(
            context, pack_id
        )

        principal = DevicePrincipal(
            device_id=context["device_id"],
            binding_id=context["binding_id"],
            credential_id=context["credential_id"],
        )
        ack = delivery.ack_family_plan_delivery(
            self.conn,
            principal,
            ready_delivery,
            context["profile_id"],
            pack_id,
        )
        self.assertEqual(ack.status, "ready")

        response = self._list(
            context["token"], context["profile_id"], limit=100
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        payload = response.json()
        self.assertEqual(
            [item["delivery_id"] for item in payload["items"]],
            sorted([new_delivery, ready_delivery]),
        )
        self.assertEqual(
            payload["items"],
            [
                {"delivery_id": delivery_id, "pack_id": pack_id}
                for delivery_id in sorted([new_delivery, ready_delivery])
            ],
        )
        self.assertNotIn(old_delivery, [item["delivery_id"] for item in payload["items"]])
        self.assertNotIn(delivery_cancelled, [item["delivery_id"] for item in payload["items"]])
        self.assertNotIn(cancelled_delivery, [item["delivery_id"] for item in payload["items"]])
        status = self.conn.execute(
            "SELECT status FROM family_plan_deliveries WHERE id = %s",
            (ready_delivery,),
        ).fetchone()[0]
        self.assertEqual(status, "ready")

    def test_expired_and_mismatched_publications_are_excluded(self):
        context = self._setup_context()
        family_id = context["family_id"]
        other_family = self._create_family("Other Publication Family")

        expired_pack, _ = self._insert_pack(
            visibility="family",
            family_id=family_id,
            expires_at=_now() - timedelta(minutes=1),
        )
        wrong_family_pack, _ = self._insert_pack(
            visibility="family", family_id=other_family
        )
        family_pack, _ = self._insert_pack(
            visibility="family", family_id=family_id
        )
        public_pack, _ = self._insert_pack(visibility="public")

        excluded = []
        for pack_id in (
            expired_pack,
            wrong_family_pack,
        ):
            _, delivery_id = self._create_family_delivery(context, pack_id)
            excluded.append(delivery_id)

        included = []
        for pack_id in (family_pack, public_pack):
            _, delivery_id = self._create_family_delivery(context, pack_id)
            included.append(delivery_id)

        response = self._list(
            context["token"], context["profile_id"], limit=100
        )
        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        payload = response.json()
        self.assertEqual(
            [item["delivery_id"] for item in payload["items"]],
            sorted(included),
        )
        for delivery_id in excluded:
            self.assertNotIn(
                delivery_id,
                [item["delivery_id"] for item in payload["items"]],
            )
        self.assertIsNone(payload["next_cursor"])

    def test_unpublished_pack_is_excluded(self):
        context = self._setup_context()
        pack_id = str(uuid.uuid4())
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
        self._create_family_delivery(context, pack_id)
        response = self._list(context["token"], context["profile_id"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"items": [], "next_cursor": None})

    def _start_list_worker(self, context, profile_id, *, cursor=None, limit=50):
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
                    result = delivery.list_family_plan_deliveries(
                        conn,
                        principal,
                        profile_id,
                        cursor,
                        limit,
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
            pid_ready.wait(timeout=10), "list worker did not start"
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
        self.fail("list worker did not block on the plan row lock")

    def _join_worker(self, thread, result_holder, timeout=20.0):
        thread.join(timeout=timeout)
        self.assertFalse(thread.is_alive(), "list worker hung")
        self.assertIn("outcome", result_holder, "list worker produced no outcome")
        return result_holder["outcome"]

    def test_concurrent_cancel_and_revision_update_do_not_leak_old_delivery(self):
        for mode in ("cancel", "revise"):
            with self.subTest(mode=mode):
                context = self._setup_context()
                pack_id, _ = self._insert_pack(
                    visibility="family", family_id=context["family_id"]
                )
                plan_id, old_delivery = self._create_family_delivery(
                    context, pack_id, revision=1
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
                    thread, pid, result_holder = self._start_list_worker(
                        context, context["profile_id"]
                    )
                    self._assert_worker_waiting_on_lock(pid)
                    if mode == "cancel":
                        controller.execute(
                            "UPDATE family_plan_deliveries SET status = "
                            "'cancelled' WHERE family_plan_id = %s",
                            (plan_id,),
                        )
                        controller.execute(
                            "UPDATE family_plans SET status = 'cancelled' "
                            "WHERE id = %s",
                            (plan_id,),
                        )
                    else:
                        controller.execute(
                            """
                            INSERT INTO family_plan_revisions
                                (family_plan_id, revision, family_id, child_id,
                                 pack_id, start_date, end_date, rules)
                            VALUES (%s, 2, %s, %s, %s, %s, %s, %s::jsonb)
                            """,
                            (
                                plan_id,
                                context["family_id"],
                                context["child_id"],
                                pack_id,
                                date(2026, 2, 1),
                                date(2026, 2, 28),
                                json.dumps(
                                    {
                                        "segmentIds": ["seg-1"],
                                        "completion": "all",
                                    }
                                ),
                            ),
                        )
                        controller.execute(
                            "UPDATE family_plan_deliveries SET status = "
                            "'cancelled' WHERE family_plan_id = %s",
                            (plan_id,),
                        )
                    controller.commit()
                    outcome = self._join_worker(thread, result_holder)
                    self.assertEqual(outcome[0], "ok")
                    result = outcome[1]
                    self.assertEqual(result.items, [])
                    self.assertIsNone(result.next_cursor)
                    self.assertNotIn(
                        old_delivery,
                        [item.delivery_id for item in result.items],
                    )
                finally:
                    try:
                        controller.rollback()
                    except Exception:
                        pass
                    if thread is not None and thread.is_alive():
                        thread.join(timeout=20)

    def test_filtered_candidates_advance_cursor_past_last_scanned(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        plans = {}
        for index in range(1, 6):
            delivery_id = f"filter-{index:02d}"
            plan_id, _ = self._create_family_delivery(
                context, pack_id, delivery_id=delivery_id
            )
            plans[delivery_id] = plan_id

        principal = DevicePrincipal(
            device_id=context["device_id"],
            binding_id=context["binding_id"],
            credential_id=context["credential_id"],
        )
        controller = psycopg.connect(self.api_url, autocommit=False)
        self.addCleanup(controller.close)
        thread = None
        result_holder = {}
        try:
            controller.execute(
                "SELECT id FROM family_plans WHERE id = %s FOR UPDATE",
                (plans["filter-01"],),
            ).fetchone()
            thread, pid, result_holder = self._start_list_worker(
                context, context["profile_id"], limit=2
            )
            self._assert_worker_waiting_on_lock(pid)
            # The worker's unlocked snapshot selected filter-01, filter-02
            # and filter-03.  Cancel filter-01 and the filter-03 probe while
            # it waits, leaving filter-02 as the only valid scanned row.
            controller.execute(
                "UPDATE family_plan_deliveries SET status = 'cancelled' "
                "WHERE id IN (%s, %s)",
                ("filter-01", "filter-03"),
            )
            controller.commit()
            outcome = self._join_worker(thread, result_holder)
            self.assertEqual(outcome[0], "ok")
            first = outcome[1]
            self.assertEqual(
                [item.delivery_id for item in first.items],
                ["filter-02"],
            )
            self.assertIsNotNone(first.next_cursor)
            self.assertEqual(
                delivery.decode_delivery_cursor(first.next_cursor),
                "filter-03",
            )

            second = delivery.list_family_plan_deliveries(
                self.conn,
                principal,
                context["profile_id"],
                first.next_cursor,
                2,
            )
            self.assertEqual(
                [item.delivery_id for item in second.items],
                ["filter-04", "filter-05"],
            )
            self.assertIsNone(second.next_cursor)
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)

    def test_pagination_locks_only_plans_in_candidate_window(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        plans = {}
        for index in range(1, 7):
            delivery_id = f"bounded-{index:02d}"
            plan_id, _ = self._create_family_delivery(
                context, pack_id, delivery_id=delivery_id
            )
            plans[delivery_id] = plan_id

        controller = psycopg.connect(self.api_url, autocommit=False)
        self.addCleanup(controller.close)
        thread = None
        result_holder = {}
        try:
            # Lock a plan far beyond the limit+1 candidate window.  The list
            # query must not wait on it because it only locks page plans.
            controller.execute(
                "SELECT id FROM family_plans WHERE id = %s FOR UPDATE",
                (plans["bounded-06"],),
            ).fetchone()
            thread, _pid, result_holder = self._start_list_worker(
                context, context["profile_id"], limit=2
            )
            thread.join(timeout=10)
            self.assertFalse(
                thread.is_alive(),
                "list waited on an out-of-page plan lock",
            )
            outcome = self._join_worker(
                thread, result_holder, timeout=0.1
            )
            self.assertEqual(outcome[0], "ok")
            result = outcome[1]
            self.assertEqual(
                [item.delivery_id for item in result.items],
                ["bounded-01", "bounded-02"],
            )
            self.assertIsNotNone(result.next_cursor)
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)

    def test_credential_expiring_while_waiting_for_plan_lock_is_rejected(self):
        context = self._setup_context()
        pack_id, _ = self._insert_pack(
            visibility="family", family_id=context["family_id"]
        )
        plan_id, _ = self._create_family_delivery(context, pack_id)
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
            thread, pid, result_holder = self._start_list_worker(
                context, context["profile_id"]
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
            self.assertEqual(outcome[0], "unauthorized")
        finally:
            try:
                controller.rollback()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=20)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
