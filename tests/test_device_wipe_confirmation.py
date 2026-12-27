"""PAIR-04 device wipe confirmation tests.

Non-database route/validation tests run without a database.  Integration tests
run only when BESIDE_TEST_DATABASE_URL is set, using fresh isolated PostgreSQL
schemas with migrations 001 through 010 applied.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sys
import threading
import time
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
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    PSYCOPG_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on test environment
    psycopg = None
    sql = None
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
        from app import main as wipe_main  # noqa: E402
        from app.devices import profiles as device_profiles  # noqa: E402
        from app.devices import unbinding  # noqa: E402
        from app.devices import wipe_confirmation  # noqa: E402
        from app.devices import wipe_routes  # noqa: E402
        from app.pairing import credentials as pairing_credentials  # noqa: E402
        from app.pairing import service as pairing_service  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        wipe_main = None
        device_profiles = None
        unbinding = None
        wipe_confirmation = None
        wipe_routes = None
        pairing_credentials = None
        pairing_service = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    wipe_main = None
    device_profiles = None
    unbinding = None
    wipe_confirmation = None
    wipe_routes = None
    pairing_credentials = None
    pairing_service = None
    SERVER_AVAILABLE = False

TEST_DATABASE_URL = os.environ.get("BESIDE_TEST_DATABASE_URL")
TEST_HMAC_KEY = "0123456789abcdef" * 4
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
)
MIGRATIONS_BEFORE_010 = MIGRATIONS[:-1]
ALL_TABLES = (
    "device_wipe_requests",
    "pairing_confirmations",
    "device_factory_credentials",
    "family_creation_requests",
    "auth_login_attempts",
    "app_sessions",
    "account_password_credentials",
    "reviewed_reader_knowledge_questions",
    "reviewed_reader_knowledge",
    "reviewed_reader_segments",
    "device_pack_grants",
    "device_credentials",
    "reading_session_summaries",
    "notification_outbox",
    "changes",
    "sync_heads",
    "reading_events",
    "reading_sessions",
    "deliveries",
    "assignments",
    "task_revisions",
    "tasks",
    "class_grants",
    "enrollments",
    "class_invites",
    "invitation_children",
    "family_invitations",
    "device_profiles",
    "device_bindings",
    "pairing_challenges",
    "devices",
    "child_access",
    "children",
    "family_members",
    "families",
    "accounts",
    "teaching",
    "classrooms",
    "schools",
    "story_packs",
)
HMAC_ENV_NAMES = (
    "PAIRING_CODE_HMAC_KEY",
    "PAIRING_HMAC_KEY",
    "BESIDE_PAIRING_CODE_HMAC_KEY",
    "BESIDE_PAIRING_HMAC_KEY",
    "FAM05_PAIRING_HMAC_KEY",
    "PAIRING_CHALLENGE_HMAC_KEY",
    "PAIRING_CODE_HMAC_SECRET",
    "PAIRING_HMAC_SECRET",
    "BESIDE_PAIRING_HMAC_SECRET",
    "PAIRING_CODE_SECRET",
    "PAIRING_CODE_KEY",
    "BESIDE_PAIRING_CODE_KEY",
)
ENDPOINT_PATH = "/v1/bindings/{binding_id}/wipe-confirmation"


def _restore_environ(saved):
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def _save_environ(names):
    return {name: os.environ.get(name) for name in names}


def _token_digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _apply_migrations(conn, schema, migrations):
    conn.execute(
        sql.SQL("SET search_path TO {}").format(sql.Identifier(schema))
    )
    for migration in migrations:
        script = (DB_DIR / migration).read_text(encoding="utf-8")
        with conn.cursor() as cur:
            cur.execute(script)
            while cur.nextset():
                pass


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping wipe confirmation validation tests",
)
class DeviceWipeConfirmationValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ((*HMAC_ENV_NAMES, "DATABASE_URL"))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        for name in HMAC_ENV_NAMES:
            os.environ.pop(name, None)
        self.client = TestClient(wipe_main.app)
        self.token = "A" * 43
        self.binding_id = str(uuid.uuid4())

    def _path(self, binding_id=None):
        return (
            f"/v1/bindings/{binding_id or self.binding_id}/wipe-confirmation"
        )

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
            wipe_routes.psycopg,
            "connect",
            side_effect=AssertionError("auth header must not touch db"),
        ) as connect:
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    response = self.client.post(
                        self._path(), headers=headers
                    )
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(
                        response.headers.get("www-authenticate"), "Bearer"
                    )
                    self.assertEqual(
                        response.headers.get("cache-control"), "no-store"
                    )
                    self.assertEqual(
                        response.json(), {"detail": "unauthorized"}
                    )
            connect.assert_not_called()

    def test_malformed_binding_id_returns_400_without_db(self):
        long_id = "a" * 129
        bad_paths = (
            "/v1/bindings/bad%20id/wipe-confirmation",
            f"/v1/bindings/{long_id}/wipe-confirmation",
            "/v1/bindings/bad%09id/wipe-confirmation",
            "/v1/bindings/bad%C3%A9id/wipe-confirmation",
            "/v1/bindings/a%00b/wipe-confirmation",
        )
        with mock.patch.object(
            wipe_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid path must not touch db"),
        ) as connect:
            for path in bad_paths:
                with self.subTest(path=path):
                    response = self.client.post(
                        path,
                        headers={"Authorization": f"Bearer {self.token}"},
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.headers.get("cache-control"), "no-store"
                    )
                    self.assertEqual(
                        response.json(), {"detail": "invalid request"}
                    )
            connect.assert_not_called()

    def test_nonempty_or_oversized_body_returns_400_413_without_db(self):
        nonempty_bodies = (
            b"{}",
            b" ",
            b"\n",
            b"null",
            b"[]",
            b"x",
            b'{"binding_id":"x"}',
        )
        with mock.patch.object(
            wipe_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid body must not touch db"),
        ) as connect:
            for body in nonempty_bodies:
                with self.subTest(body=body):
                    response = self.client.post(
                        self._path(),
                        content=body,
                        headers={
                            "Authorization": f"Bearer {self.token}",
                            "Content-Type": "application/json",
                        },
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.headers.get("cache-control"), "no-store"
                    )
                    self.assertEqual(
                        response.json(), {"detail": "invalid request"}
                    )
            oversized = self.client.post(
                self._path(),
                content=b"x" * 1025,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(oversized.status_code, 413)
            self.assertEqual(
                oversized.headers.get("cache-control"), "no-store"
            )
            self.assertEqual(
                oversized.json(), {"detail": "payload too large"}
            )
            connect.assert_not_called()

    def test_missing_database_url_returns_503_sanitized(self):
        response = self.client.post(
            self._path(),
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn("DATABASE_URL", response.text)

    def test_connection_error_returns_503_sanitized(self):
        secret = "postgresql://user:super-secret@db/internal"
        with mock.patch.object(
            wipe_routes.psycopg,
            "connect",
            side_effect=RuntimeError(secret),
        ):
            response = self.client.post(
                self._path(),
                headers={"Authorization": f"Bearer {self.token}"},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn("super-secret", response.text)
        self.assertNotIn(secret, response.text)

    def test_service_validation_uses_bounded_opaque_ids(self):
        self.assertIs(
            wipe_confirmation.profiles.validate_id,
            device_profiles.validate_id,
        )
        valid = str(uuid.uuid4())
        for bad in (None, 123, "", "bad id", "x" * 129, "x\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(
                    wipe_confirmation.InvalidWipeInput
                ):
                    wipe_confirmation.confirm_device_wipe(
                        None, bad, valid, valid
                    )
                with self.assertRaises(
                    wipe_confirmation.InvalidWipeInput
                ):
                    wipe_confirmation.confirm_device_wipe(
                        None, valid, bad, valid
                    )
                with self.assertRaises(
                    wipe_confirmation.InvalidWipeInput
                ):
                    wipe_confirmation.confirm_device_wipe(
                        None, valid, valid, bad
                    )

    def test_registers_exactly_one_wipe_confirmation_route_via_openapi(self):
        openapi_paths = wipe_main.app.openapi()["paths"]
        matching_paths = [
            path for path in openapi_paths if path == ENDPOINT_PATH
        ]
        self.assertEqual(len(matching_paths), 1)
        operations = openapi_paths[ENDPOINT_PATH]
        self.assertEqual(set(operations), {"post"})

        # The pre-existing unbind route remains exactly DELETE only.
        self.assertEqual(
            set(openapi_paths["/v1/bindings/{binding_id}"]), {"delete"}
        )


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "BESIDE_TEST_DATABASE_URL is not set; skipping PostgreSQL integration tests",
)
@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping PostgreSQL integration tests",
)
class DeviceWipeConfirmationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = f"beside_pair04_{uuid.uuid4().hex[:16]}"
        cls.admin = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
        cls.admin.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema))
        )
        _apply_migrations(cls.admin, cls.schema, MIGRATIONS)
        cls.api_database_url = make_conninfo(
            TEST_DATABASE_URL,
            options=f"-csearch_path={cls.schema}",
        )

    @classmethod
    def tearDownClass(cls):
        admin = getattr(cls, "admin", None)
        if admin is None:
            return
        try:
            admin.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(cls.schema)
                )
            )
        finally:
            admin.close()

    def setUp(self):
        self.admin.execute(
            sql.SQL("SET search_path TO {}").format(
                sql.Identifier(self.schema)
            )
        )
        self.admin.execute(
            "TRUNCATE TABLE "
            + ", ".join(ALL_TABLES)
            + " RESTART IDENTITY CASCADE"
        )
        self._saved = _save_environ((*HMAC_ENV_NAMES, "DATABASE_URL"))
        self.addCleanup(_restore_environ, self._saved)
        for name in HMAC_ENV_NAMES:
            os.environ.pop(name, None)
        os.environ["PAIRING_CODE_HMAC_KEY"] = TEST_HMAC_KEY
        os.environ["DATABASE_URL"] = self.api_database_url
        self.conn = self._connect(autocommit=True)
        self.addCleanup(self.conn.close)
        self.client = TestClient(wipe_main.app)

    def _connect(self, *, autocommit: bool = True):
        conn = psycopg.connect(TEST_DATABASE_URL, autocommit=autocommit)
        conn.execute(
            sql.SQL("SET search_path TO {}").format(
                sql.Identifier(self.schema)
            )
        )
        if not autocommit:
            conn.commit()
        return conn

    def _create_account(self, *, disabled=False):
        account_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO accounts (id, auth_subject, disabled_at) "
            "VALUES (%s, %s, %s)",
            (
                account_id,
                f"user-{uuid.uuid4().hex}",
                datetime.now(timezone.utc) if disabled else None,
            ),
        )
        return account_id

    def _create_family(self, label="Wipe Family"):
        family_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, label),
        )
        return family_id

    def _add_member(self, family_id, account_id, *, is_admin=True):
        member_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO family_members
                (id, family_id, account_id, is_admin, ended_at)
            VALUES (%s, %s, %s, %s, NULL)
            """,
            (member_id, family_id, account_id, is_admin),
        )
        return member_id

    def _create_session(self, account_id, application="parent"):
        token = secrets.token_urlsafe(32)
        credential_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        self.conn.execute(
            """
            INSERT INTO account_password_credentials
                (id, account_id, algorithm, iterations, salt,
                 password_digest, created_at)
            VALUES (%s, %s, 'pbkdf2_sha256', 600000, %s, %s, %s)
            """,
            (
                credential_id,
                account_id,
                bytes(16),
                bytes(32),
                now - timedelta(hours=2),
            ),
        )
        self.conn.execute(
            """
            INSERT INTO app_sessions
                (id, account_id, password_credential_id, application,
                 token_digest, issued_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, NULL)
            """,
            (
                str(uuid.uuid4()),
                account_id,
                credential_id,
                application,
                _token_digest(token),
                now - timedelta(minutes=5),
                now + timedelta(hours=1),
            ),
        )
        return token

    def _create_device(self, *, state="ready"):
        device_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO devices (id, bootstrap_ref, state) "
            "VALUES (%s, %s, %s)",
            (device_id, f"boot-{uuid.uuid4().hex}", state),
        )
        return device_id

    def _create_binding(
        self,
        device_id,
        family_id,
        *,
        bound_at=None,
        ended_at=None,
    ):
        binding_id = str(uuid.uuid4())
        if bound_at is None:
            bound_at = datetime.now(timezone.utc) - timedelta(hours=1)
        self.conn.execute(
            """
            INSERT INTO device_bindings
                (id, device_id, family_id, bound_at, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (binding_id, device_id, family_id, bound_at, ended_at),
        )
        return binding_id

    def _create_device_credential(self, device_id, binding_id):
        credential_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        self.conn.execute(
            """
            INSERT INTO device_credentials
                (id, device_id, binding_id, token_digest,
                 issued_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s, %s, NULL)
            """,
            (
                credential_id,
                device_id,
                binding_id,
                _token_digest(token),
                now - timedelta(hours=1),
                now + timedelta(days=30),
            ),
        )
        return credential_id, token

    def _setup_bound_device(self, *, with_credential=False):
        account_id = self._create_account()
        family_id = self._create_family()
        member_id = self._add_member(family_id, account_id, is_admin=True)
        device_id = self._create_device()
        binding_id = self._create_binding(device_id, family_id)
        credential = None
        if with_credential:
            credential = self._create_device_credential(
                device_id, binding_id
            )
        return {
            "account_id": account_id,
            "family_id": family_id,
            "member_id": member_id,
            "device_id": device_id,
            "binding_id": binding_id,
            "credential": credential,
        }

    def _issue_factory(self, device_id, *, expires_at=None):
        return pairing_credentials.issue_factory_credential(
            self.conn, device_id, expires_at
        )

    def _create_factory_credential(
        self,
        device_id,
        *,
        token=None,
        expires_at=None,
        revoked=False,
    ):
        if token is None:
            token = secrets.token_urlsafe(32)
        credential_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        issued_at = now - timedelta(hours=1)
        if expires_at is None:
            expires_at = now + timedelta(days=30)
        revoked_at = None
        if revoked:
            revoked_at = self.conn.execute(
                "SELECT clock_timestamp()"
            ).fetchone()[0]
        self.conn.execute(
            """
            INSERT INTO device_factory_credentials
                (id, device_id, token_digest, issued_at,
                 expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                credential_id,
                device_id,
                _token_digest(token),
                issued_at,
                expires_at,
                revoked_at,
            ),
        )
        return token, credential_id

    def _unbind(self, state):
        return unbinding.unbind_device(
            self.conn, state["account_id"], state["binding_id"]
        )

    def _path(self, binding_id):
        return f"/v1/bindings/{binding_id}/wipe-confirmation"

    def _post_confirm(
        self,
        token,
        binding_id,
        *,
        client=None,
        body=None,
    ):
        client = client or self.client
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is None:
            return client.post(self._path(binding_id), headers=headers)
        headers["Content-Type"] = "application/json"
        return client.post(
            self._path(binding_id), content=body, headers=headers
        )

    def _request_row(self, binding_id):
        return self.conn.execute(
            """
            SELECT binding_id, device_id, requested_at, confirmed_at
            FROM device_wipe_requests
            WHERE binding_id = %s
            """,
            (binding_id,),
        ).fetchone()

    def _device_state(self, device_id):
        return self.conn.execute(
            "SELECT state FROM devices WHERE id = %s", (device_id,)
        ).fetchone()[0]

    def _request_count(self):
        return self.conn.execute(
            "SELECT count(*) FROM device_wipe_requests"
        ).fetchone()[0]

    def test_unbind_creates_durable_request_and_confirmation_flow(self):
        state = self._setup_bound_device()
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        factory_token = self._issue_factory(device_id)

        before_clock = self.conn.execute("SELECT clock_timestamp()").fetchone()[0]
        self._unbind(state)
        after_clock = self.conn.execute("SELECT clock_timestamp()").fetchone()[0]

        ended_at = self.conn.execute(
            "SELECT ended_at FROM device_bindings WHERE id = %s",
            (binding_id,),
        ).fetchone()[0]
        request = self._request_row(binding_id)
        self.assertIsNotNone(request)
        self.assertEqual(request[0], binding_id)
        self.assertEqual(request[1], device_id)
        self.assertEqual(request[2], ended_at)
        self.assertIsNone(request[3])
        self.assertGreaterEqual(ended_at, before_clock)
        self.assertLessEqual(ended_at, after_clock)
        self.assertEqual(self._device_state(device_id), "wipe_pending")

        response = self._post_confirm(factory_token, binding_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        payload = response.json()
        self.assertEqual(set(payload), {"binding_id", "confirmed"})
        self.assertEqual(payload["binding_id"], binding_id)
        self.assertIs(payload["confirmed"], True)

        row = self._request_row(binding_id)
        self.assertEqual(row[0], binding_id)
        self.assertEqual(row[1], device_id)
        self.assertEqual(row[2], ended_at)
        self.assertIsNotNone(row[3])
        self.assertGreaterEqual(row[3], row[2])
        self.assertEqual(self._device_state(device_id), "ready")

        # Historical replay returns the same success without any write.
        replay = self._post_confirm(factory_token, binding_id)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(
            replay.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(replay.json(), payload)
        self.assertEqual(self._request_row(binding_id), row)
        self.assertEqual(self._device_state(device_id), "ready")

    def test_unbind_rolls_back_request_when_later_write_fails(self):
        state = self._setup_bound_device(with_credential=True)
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        secret_message = "injected unbind credential failure secret"
        self.conn.execute(
            """
            CREATE OR REPLACE FUNCTION beside_test_fail_credential_update()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION '%s';
            END $$;
            """
            % secret_message
        )
        self.conn.execute(
            """
            CREATE TRIGGER beside_test_fail_credential_update
            BEFORE UPDATE ON device_credentials
            FOR EACH ROW EXECUTE FUNCTION beside_test_fail_credential_update()
            """
        )
        try:
            with self.assertRaises(Exception):
                self._unbind(state)
        finally:
            self.conn.execute(
                "DROP TRIGGER IF EXISTS beside_test_fail_credential_update "
                "ON device_credentials"
            )
            self.conn.execute(
                "DROP FUNCTION IF EXISTS beside_test_fail_credential_update()"
            )
        self.assertEqual(self._request_count(), 0)
        self.assertEqual(self._device_state(device_id), "ready")
        self.assertIsNone(
            self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (binding_id,),
            ).fetchone()[0]
        )

    def test_factory_authentication_revocation_expiry_and_app_users(self):
        state = self._setup_bound_device()
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        self._unbind(state)
        before = self._request_row(binding_id)

        # A valid parent session is never a factory credential.
        parent_token = self._create_session(state["account_id"], "parent")
        response = self._post_confirm(parent_token, binding_id)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.json(), {"detail": "unauthorized"})

        # Unknown valid-shape token, revoked credential, and expired credential.
        bogus = "B" * 43
        revoked_token, _ = self._create_factory_credential(
            device_id, revoked=True
        )
        expired_token, _ = self._create_factory_credential(
            device_id,
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        issued_token = self._issue_factory(device_id)
        principal = pairing_credentials.authenticate_factory_credential(
            self.conn, issued_token
        )
        self.assertIsNotNone(principal)
        self.assertTrue(
            pairing_credentials.revoke_factory_credential(
                self.conn, principal.credential_id
            )
        )
        for token in (bogus, revoked_token, expired_token, issued_token):
            with self.subTest(token_kind=token[:6]):
                response = self._post_confirm(token, binding_id)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    response.headers.get("www-authenticate"), "Bearer"
                )
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertEqual(
                    response.json(), {"detail": "unauthorized"}
                )
        self.assertEqual(self._request_row(binding_id), before)
        self.assertEqual(self._device_state(device_id), "wipe_pending")

    def test_cross_device_request_is_404_without_changes(self):
        state = self._setup_bound_device()
        other = self._setup_bound_device()
        self._unbind(state)
        self._unbind(other)
        other_token = self._issue_factory(other["device_id"])
        before_own = self._request_row(state["binding_id"])
        before_other = self._request_row(other["binding_id"])

        response = self._post_confirm(
            other_token, state["binding_id"]
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.json(), {"detail": "not found"})
        self.assertEqual(self._request_row(state["binding_id"]), before_own)
        self.assertEqual(self._request_row(other["binding_id"]), before_other)
        self.assertEqual(
            self._device_state(state["device_id"]), "wipe_pending"
        )
        self.assertEqual(
            self._device_state(other["device_id"]), "wipe_pending"
        )

        # A missing request/binding is also 404.
        missing = self._post_confirm(other_token, str(uuid.uuid4()))
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.headers.get("cache-control"), "no-store")
        self.assertEqual(missing.json(), {"detail": "not found"})

    def test_credential_rechecked_with_actual_clock_after_device_lock(self):
        state = self._setup_bound_device()
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        self._unbind(state)
        # Expire shortly after initial authentication but while the device
        # row lock is held by another transaction.
        expires_at = self.conn.execute(
            "SELECT clock_timestamp() + interval '1.5 seconds'"
        ).fetchone()[0]
        token, _ = self._create_factory_credential(
            device_id, expires_at=expires_at
        )
        locker = self._connect(autocommit=False)
        self.addCleanup(locker.close)
        locker.execute(
            "SELECT id FROM devices WHERE id = %s FOR UPDATE", (device_id,)
        )
        result = {}
        errors = []

        def worker():
            try:
                result["response"] = self._post_confirm(token, binding_id)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        time.sleep(0.3)
        # Ensure the credential has expired using real elapsed time, then let
        # the waiting confirmation acquire the device lock.
        time.sleep(1.4)
        locker.rollback()
        thread.join(timeout=30)
        self.assertFalse(thread.is_alive(), "confirmation worker deadlocked")
        self.assertEqual(errors, [])
        response = result["response"]
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.json(), {"detail": "unauthorized"})
        self.assertEqual(self._device_state(device_id), "wipe_pending")
        self.assertIsNone(self._request_row(binding_id)[3])

    def test_concurrent_confirmation_is_idempotent_single_confirmation(self):
        state = self._setup_bound_device()
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        factory_token = self._issue_factory(device_id)
        self._unbind(state)
        requested_at = self._request_row(binding_id)[2]

        barrier = threading.Barrier(2)
        results = []
        errors = []
        lock = threading.Lock()
        clients = [TestClient(wipe_main.app) for _ in range(2)]
        for client in clients:
            self.addCleanup(client.close)

        def worker(client):
            try:
                barrier.wait(timeout=10)
                response = self._post_confirm(
                    factory_token, binding_id, client=client
                )
                with lock:
                    results.append(
                        (
                            response.status_code,
                            response.headers.get("cache-control"),
                            response.json(),
                        )
                    )
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(client,))
            for client in clients
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(
                thread.is_alive(), "concurrent confirmation worker deadlocked"
            )

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(sorted(entry[0] for entry in results), [200, 200])
        self.assertEqual(
            {entry[1] for entry in results}, {"no-store"}
        )
        self.assertEqual(results[0][2], results[1][2])
        payload = results[0][2]
        self.assertEqual(
            payload, {"binding_id": binding_id, "confirmed": True}
        )
        row = self._request_row(binding_id)
        self.assertEqual(row[2], requested_at)
        self.assertIsNotNone(row[3])
        self.assertEqual(self._device_state(device_id), "ready")

    def test_confirmation_rollback_leaves_request_pending_and_device_blocked(
        self,
    ):
        state = self._setup_bound_device()
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        factory_token = self._issue_factory(device_id)
        self._unbind(state)
        before = self._request_row(binding_id)
        secret_message = "injected wipe confirmation failure secret"
        self.conn.execute(
            """
            CREATE OR REPLACE FUNCTION beside_test_fail_wipe_ready()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION '%s';
            END $$;
            """
            % secret_message
        )
        self.conn.execute(
            """
            CREATE TRIGGER beside_test_fail_wipe_ready
            BEFORE UPDATE ON devices
            FOR EACH ROW
            WHEN (NEW.state = 'ready')
            EXECUTE FUNCTION beside_test_fail_wipe_ready()
            """
        )
        try:
            response = self._post_confirm(factory_token, binding_id)
        finally:
            self.conn.execute(
                "DROP TRIGGER IF EXISTS beside_test_fail_wipe_ready "
                "ON devices"
            )
            self.conn.execute(
                "DROP FUNCTION IF EXISTS beside_test_fail_wipe_ready()"
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn(secret_message, response.text)
        self.assertNotIn("Traceback", response.text)
        self.assertEqual(self._request_row(binding_id), before)
        self.assertEqual(self._device_state(device_id), "wipe_pending")

    def test_pairing_blocked_until_confirmed_and_valid_repair_flow(self):
        state = self._setup_bound_device()
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        factory_token = self._issue_factory(device_id)
        self._unbind(state)

        # Pairing issuance is blocked while wipe_pending.
        blocked = self.client.post(
            "/v1/pairings",
            headers={"Authorization": f"Bearer {factory_token}"},
        )
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.headers.get("cache-control"), "no-store")
        self.assertEqual(
            blocked.json(), {"detail": "device not pairable"}
        )
        with self.assertRaises(pairing_service.DeviceNotPairable):
            pairing_service.issue_pairing_challenge(
                self.conn, device_id
            )

        confirmed = self._post_confirm(factory_token, binding_id)
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(self._device_state(device_id), "ready")

        # A valid re-pair now succeeds and leaves history untouched.
        issued = self.client.post(
            "/v1/pairings",
            headers={"Authorization": f"Bearer {factory_token}"},
        )
        self.assertEqual(issued.status_code, 201)
        challenge = issued.json()
        claim = pairing_service.claim_pairing_code(
            self.conn,
            device_id,
            challenge["code"],
            state["member_id"],
        )
        self.assertEqual(claim.device_id, device_id)
        repaired = self.client.post(
            f"/v1/pairings/{challenge['challenge_id']}/confirm",
            headers={"Authorization": f"Bearer {factory_token}"},
            json={"confirmation_token": challenge["confirmation_token"]},
        )
        self.assertEqual(repaired.status_code, 200)
        repaired_payload = repaired.json()
        new_binding_id = repaired_payload["binding_id"]
        self.assertNotEqual(new_binding_id, binding_id)
        self.assertEqual(
            self.conn.execute(
                "SELECT device_id, family_id, ended_at "
                "FROM device_bindings WHERE id = %s",
                (new_binding_id,),
            ).fetchone(),
            (device_id, state["family_id"], None),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_bindings "
                "WHERE device_id = %s AND ended_at IS NULL",
                (device_id,),
            ).fetchone()[0],
            1,
        )
        # Original request remains confirmed history.
        row = self._request_row(binding_id)
        self.assertIsNotNone(row[3])

    def test_old_confirmation_replay_after_later_binding_and_wipe(self):
        state = self._setup_bound_device()
        account_id = state["account_id"]
        family_id = state["family_id"]
        device_id = state["device_id"]
        first_binding = state["binding_id"]
        factory_token = self._issue_factory(device_id)

        self._unbind(state)
        first = self._post_confirm(factory_token, first_binding)
        self.assertEqual(first.status_code, 200)
        first_payload = first.json()
        first_row = self._request_row(first_binding)
        first_binding_ended_at = self.conn.execute(
            "SELECT ended_at FROM device_bindings WHERE id = %s",
            (first_binding,),
        ).fetchone()[0]

        # Re-pair directly to create a later active binding for the same
        # device, then replay the old confirmed request.
        now = datetime.now(timezone.utc)
        second_binding = self._create_binding(
            device_id, family_id, bound_at=now
        )
        replay_with_active = self._post_confirm(
            factory_token, first_binding
        )
        self.assertEqual(replay_with_active.status_code, 200)
        self.assertEqual(replay_with_active.headers.get("cache-control"), "no-store")
        self.assertEqual(replay_with_active.json(), first_payload)
        self.assertEqual(self._device_state(device_id), "ready")
        self.assertIsNone(
            self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (second_binding,),
            ).fetchone()[0]
        )
        self.assertEqual(self._request_row(first_binding), first_row)

        # Unbind the later binding: a new pending wipe exists.  Replaying the
        # old confirmed request must succeed historically without unlocking
        # the new pending state.
        unbinding.unbind_device(self.conn, account_id, second_binding)
        second_row = self._request_row(second_binding)
        self.assertIsNotNone(second_row)
        self.assertIsNone(second_row[3])
        second_binding_ended_at = self.conn.execute(
            "SELECT ended_at FROM device_bindings WHERE id = %s",
            (second_binding,),
        ).fetchone()[0]
        self.assertEqual(self._device_state(device_id), "wipe_pending")

        replay_with_new_wipe = self._post_confirm(
            factory_token, first_binding
        )
        self.assertEqual(replay_with_new_wipe.status_code, 200)
        self.assertEqual(
            replay_with_new_wipe.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(replay_with_new_wipe.json(), first_payload)
        self.assertEqual(
            set(replay_with_new_wipe.json()), {"binding_id", "confirmed"}
        )
        self.assertIs(replay_with_new_wipe.json()["confirmed"], True)
        self.assertEqual(self._device_state(device_id), "wipe_pending")
        self.assertEqual(self._request_row(second_binding), second_row)
        self.assertEqual(self._request_row(first_binding), first_row)
        self.assertEqual(
            self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (second_binding,),
            ).fetchone()[0],
            second_binding_ended_at,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (first_binding,),
            ).fetchone()[0],
            first_binding_ended_at,
        )

        # The new request itself still confirms normally.
        second = self._post_confirm(factory_token, second_binding)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(
            second.json(),
            {"binding_id": second_binding, "confirmed": True},
        )
        self.assertEqual(self._device_state(device_id), "ready")
        self.assertIsNotNone(self._request_row(second_binding)[3])
        self.assertEqual(self._request_row(first_binding), first_row)

        # Replaying the old request again after the new confirmation is still
        # historical success and changes nothing.
        replay_after_second = self._post_confirm(
            factory_token, first_binding
        )
        self.assertEqual(replay_after_second.status_code, 200)
        self.assertEqual(replay_after_second.json(), first_payload)
        self.assertEqual(self._device_state(device_id), "ready")

    def test_revoked_credential_cannot_replay_confirmed_request(self):
        state = self._setup_bound_device()
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        token, credential_id = self._create_factory_credential(device_id)
        self._unbind(state)
        first = self._post_confirm(token, binding_id)
        self.assertEqual(first.status_code, 200)
        before_row = self._request_row(binding_id)
        self.assertTrue(
            pairing_credentials.revoke_factory_credential(
                self.conn, credential_id
            )
        )
        replay = self._post_confirm(token, binding_id)
        self.assertEqual(replay.status_code, 401)
        self.assertEqual(replay.headers.get("cache-control"), "no-store")
        self.assertEqual(replay.json(), {"detail": "unauthorized"})
        self.assertEqual(self._request_row(binding_id), before_row)
        self.assertEqual(self._device_state(device_id), "ready")


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "BESIDE_TEST_DATABASE_URL is not set; skipping PostgreSQL migration tests",
)
@unittest.skipUnless(
    PSYCOPG_AVAILABLE,
    "psycopg test dependencies are not installed; skipping migration tests",
)
class DeviceWipeMigrationTests(unittest.TestCase):
    def _new_schema(self):
        schema = f"beside_pair04_mig_{uuid.uuid4().hex[:16]}"
        conn = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
        self.addCleanup(conn.close)
        self.addCleanup(self._drop_schema, conn, schema)
        conn.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema))
        )
        _apply_migrations(conn, schema, MIGRATIONS_BEFORE_010)
        return schema, conn, conn

    @staticmethod
    def _drop_schema(conn, schema):
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        try:
            conn.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema)
                )
            )
        except Exception:
            pass

    def _insert_family_device_binding(
        self,
        conn,
        *,
        state="ready",
        create_binding=True,
        ended_at=None,
        bound_at=None,
    ):
        family_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, "Migration Family"),
        )
        device_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO devices (id, bootstrap_ref, state) "
            "VALUES (%s, %s, 'ready')",
            (device_id, f"boot-{uuid.uuid4().hex}"),
        )
        binding_id = None
        if create_binding:
            binding_id = str(uuid.uuid4())
            now = datetime.now(timezone.utc)
            if bound_at is None:
                bound_at = now - timedelta(hours=2)
            conn.execute(
                """
                INSERT INTO device_bindings
                    (id, device_id, family_id, bound_at, ended_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (binding_id, device_id, family_id, bound_at, ended_at),
            )
        if state != "ready":
            conn.execute(
                "UPDATE devices SET state = %s WHERE id = %s",
                (state, device_id),
            )
        return family_id, device_id, binding_id

    def test_migration_backfills_only_unambiguous_wipe_pending_devices(self):
        schema, admin, conn = self._new_schema()
        now = datetime.now(timezone.utc)

        family_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, "Backfill Family"),
        )

        def add_device(state, bindings):
            device_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO devices (id, bootstrap_ref, state) "
                "VALUES (%s, %s, 'ready')",
                (device_id, f"boot-{uuid.uuid4().hex}"),
            )
            binding_ids = []
            for bound_at, ended_at in bindings:
                binding_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO device_bindings
                        (id, device_id, family_id, bound_at, ended_at)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        binding_id,
                        device_id,
                        family_id,
                        bound_at,
                        ended_at,
                    ),
                )
                binding_ids.append(binding_id)
            if state != "ready":
                conn.execute(
                    "UPDATE devices SET state = %s WHERE id = %s",
                    (state, device_id),
                )
            return device_id, binding_ids

        single_ended = now - timedelta(hours=1)
        multi_old_ended = now - timedelta(hours=3)
        multi_latest_ended = now - timedelta(minutes=30)
        nonpending_ended = now - timedelta(hours=1)

        d_single, [b_single] = add_device(
            "wipe_pending",
            [
                (now - timedelta(hours=2), single_ended),
            ],
        )
        d_multi, [b_multi_old, b_multi_latest] = add_device(
            "wipe_pending",
            [
                (now - timedelta(hours=4), multi_old_ended),
                (now - timedelta(hours=2), multi_latest_ended),
            ],
        )
        d_ready, [b_ready] = add_device(
            "ready",
            [
                (now - timedelta(hours=2), nonpending_ended),
            ],
        )
        d_ready_active, [b_ready_active] = add_device(
            "ready",
            [
                (now - timedelta(hours=2), None),
            ],
        )
        d_lost, [b_lost] = add_device(
            "lost",
            [
                (now - timedelta(hours=2), nonpending_ended),
            ],
        )

        self._apply_010(conn)

        rows = conn.execute(
            """
            SELECT binding_id, device_id, requested_at, confirmed_at
            FROM device_wipe_requests
            ORDER BY device_id, binding_id
            """
        ).fetchall()
        expected = {
            (b_single, d_single, single_ended, None),
            (b_multi_latest, d_multi, multi_latest_ended, None),
        }
        self.assertEqual(set(rows), expected)
        self.assertEqual(len(rows), 2)

        # Existing non-pending devices are untouched and have no request.
        self.assertEqual(
            conn.execute(
                "SELECT state FROM devices WHERE id = %s", (d_ready,)
            ).fetchone()[0],
            "ready",
        )
        self.assertEqual(
            conn.execute(
                "SELECT state FROM devices WHERE id = %s", (d_lost,)
            ).fetchone()[0],
            "lost",
        )
        for binding_id in (b_ready, b_ready_active, b_lost):
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM device_wipe_requests "
                    "WHERE binding_id = %s",
                    (binding_id,),
                ).fetchone()
            )

        # History is preserved exactly.
        self.assertEqual(
            conn.execute(
                "SELECT id, device_id, family_id, bound_at, ended_at "
                "FROM device_bindings WHERE id = %s",
                (b_multi_old,),
            ).fetchone()[4],
            multi_old_ended,
        )
        self.assertEqual(
            conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (b_multi_latest,),
            ).fetchone()[0],
            multi_latest_ended,
        )

    def test_migration_constraints_identity_terminal_and_unique_pending(self):
        schema, admin, conn = self._new_schema()
        now = datetime.now(timezone.utc)
        family_id = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, "Constraints Family"),
        )
        device_id = str(uuid.uuid4())
        other_device_id = str(uuid.uuid4())
        for did in (device_id, other_device_id):
            conn.execute(
                "INSERT INTO devices (id, bootstrap_ref, state) "
                "VALUES (%s, %s, 'ready')",
                (did, f"boot-{uuid.uuid4().hex}"),
            )
        b_old = str(uuid.uuid4())
        b_latest = str(uuid.uuid4())
        b_other = str(uuid.uuid4())
        for binding_id, did, bound_at, ended_at in (
            (b_old, device_id, now - timedelta(hours=4), now - timedelta(hours=3)),
            (
                b_latest,
                device_id,
                now - timedelta(hours=2),
                now - timedelta(hours=1),
            ),
            (
                b_other,
                other_device_id,
                now - timedelta(hours=2),
                now - timedelta(hours=1),
            ),
        ):
            conn.execute(
                """
                INSERT INTO device_bindings
                    (id, device_id, family_id, bound_at, ended_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (binding_id, did, family_id, bound_at, ended_at),
            )
        conn.execute(
            "UPDATE devices SET state = 'wipe_pending' WHERE id = %s",
            (device_id,),
        )
        self._apply_010(conn)
        row = conn.execute(
            "SELECT binding_id, device_id, requested_at, confirmed_at "
            "FROM device_wipe_requests"
        ).fetchone()
        self.assertEqual(row[0], b_latest)
        self.assertEqual(row[1], device_id)
        self.assertIsNone(row[3])

        # Composite FK rejects a binding/device mismatch.
        with self.assertRaises(Exception):
            conn.execute(
                """
                INSERT INTO device_wipe_requests
                    (binding_id, device_id, requested_at, confirmed_at)
                VALUES (%s, %s, %s, NULL)
                """,
                (b_other, device_id, now),
            )

        # Timestamp ordering constraint rejects confirmed < requested.
        with self.assertRaises(Exception):
            conn.execute(
                """
                INSERT INTO device_wipe_requests
                    (binding_id, device_id, requested_at, confirmed_at)
                VALUES (%s, %s, %s, %s)
                """,
                (b_other, other_device_id, now, now - timedelta(seconds=1)),
            )

        # Unique pending request per device rejects a second pending row.
        with self.assertRaises(Exception):
            conn.execute(
                """
                INSERT INTO device_wipe_requests
                    (binding_id, device_id, requested_at, confirmed_at)
                VALUES (%s, %s, %s, NULL)
                """,
                (b_old, device_id, now),
            )

        # Identity columns are immutable.
        with self.assertRaises(Exception):
            conn.execute(
                "UPDATE device_wipe_requests SET requested_at = %s "
                "WHERE binding_id = %s",
                (now, b_latest),
            )
        with self.assertRaises(Exception):
            conn.execute(
                "UPDATE device_wipe_requests SET binding_id = %s "
                "WHERE binding_id = %s",
                (b_old, b_latest),
            )
        with self.assertRaises(Exception):
            conn.execute(
                "UPDATE device_wipe_requests SET device_id = %s "
                "WHERE binding_id = %s",
                (other_device_id, b_latest),
            )

        # Confirming is allowed once, and then the row is terminal and
        # undeletable.
        confirmed_at = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        conn.execute(
            "UPDATE device_wipe_requests SET confirmed_at = %s "
            "WHERE binding_id = %s",
            (confirmed_at, b_latest),
        )
        with self.assertRaises(Exception):
            conn.execute(
                "UPDATE device_wipe_requests SET confirmed_at = %s "
                "WHERE binding_id = %s",
                (confirmed_at + timedelta(seconds=1), b_latest),
            )
        with self.assertRaises(Exception):
            conn.execute(
                "DELETE FROM device_wipe_requests WHERE binding_id = %s",
                (b_latest,),
            )

    def _apply_010(self, conn):
        script = (
            DB_DIR / "010_device_wipe_requests.sql"
        ).read_text(encoding="utf-8")
        with conn.cursor() as cur:
            cur.execute(script)
            while cur.nextset():
                pass

    def test_migration_fails_closed_for_active_missing_or_ambiguous_history(
        self,
    ):
        now = datetime.now(timezone.utc)
        cases = ("active_binding", "missing_history", "tied_latest")
        for case in cases:
            with self.subTest(case=case):
                schema, admin, conn = self._new_schema()
                family_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO families (id, label) VALUES (%s, %s)",
                    (family_id, "Ambiguous Family"),
                )
                device_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO devices (id, bootstrap_ref, state) "
                    "VALUES (%s, %s, 'ready')",
                    (device_id, f"boot-{uuid.uuid4().hex}"),
                )

                def add_binding(bound_at, ended_at):
                    binding_id = str(uuid.uuid4())
                    conn.execute(
                        """
                        INSERT INTO device_bindings
                            (id, device_id, family_id, bound_at, ended_at)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (
                            binding_id,
                            device_id,
                            family_id,
                            bound_at,
                            ended_at,
                        ),
                    )
                    return binding_id

                if case == "active_binding":
                    add_binding(now - timedelta(hours=1), None)
                elif case == "missing_history":
                    pass
                else:
                    tied_ended = now - timedelta(hours=1)
                    add_binding(now - timedelta(hours=2), tied_ended)
                    add_binding(now - timedelta(hours=3), tied_ended)

                conn.execute(
                    "UPDATE devices SET state = 'wipe_pending' WHERE id = %s",
                    (device_id,),
                )
                with self.assertRaises(Exception):
                    self._apply_010(conn)
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                # The failed migration is rolled back completely.
                self.assertIsNone(
                    conn.execute(
                        "SELECT to_regclass('device_wipe_requests')"
                    ).fetchone()[0]
                )
                try:
                    conn.execute(
                        sql.SQL("DROP SCHEMA {} CASCADE").format(
                            sql.Identifier(schema)
                        )
                    )
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
