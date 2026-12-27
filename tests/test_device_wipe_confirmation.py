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
        from app.catalog import device_grants  # noqa: E402
        from app.devices import profiles as device_profiles  # noqa: E402
        from app.devices import unbinding  # noqa: E402
        from app.devices import wipe_confirmation  # noqa: E402
        from app.devices import wipe_routes  # noqa: E402
        from app.pairing import credentials as pairing_credentials  # noqa: E402
        from app.pairing import service as pairing_service  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        wipe_main = None
        device_grants = None
        device_profiles = None
        unbinding = None
        wipe_confirmation = None
        wipe_routes = None
        pairing_credentials = None
        pairing_service = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    wipe_main = None
    device_grants = None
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

    def _create_child(self, family_id, nickname):
        child_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO children (id, family_id, nickname) "
            "VALUES (%s, %s, %s)",
            (child_id, family_id, nickname),
        )
        return child_id

    def _add_guardian(self, member_id, child_id, family_id):
        self.conn.execute(
            "INSERT INTO child_access "
            "(member_id, child_id, family_id, role) "
            "VALUES (%s, %s, %s, 'guardian')",
            (member_id, child_id, family_id),
        )

    def _create_story_pack(self):
        pack_id = str(uuid.uuid4())
        suffix = uuid.uuid4().hex
        self.conn.execute(
            "INSERT INTO story_packs "
            "(id, book_id, edition_id, revision, manifest_key) "
            "VALUES (%s, %s, %s, 1, %s)",
            (
                pack_id,
                f"book-{suffix}",
                f"edition-{suffix}",
                f"manifest-{suffix}",
            ),
        )
        return pack_id

    def _post_events(self, token, events, *, client=None):
        client = client or self.client
        return client.post(
            "/v1/events/batches",
            headers={"Authorization": f"Bearer {token}"},
            json={"events": events},
        )

    def _create_queued_delivery(
        self, account_id, child_id, profile_id, pack_id
    ):
        suffix = uuid.uuid4().hex
        school_id = f"school-{suffix}"
        classroom_id = f"classroom-{suffix}"
        teaching_id = f"teaching-{suffix}"
        task_id = f"task-{suffix}"
        enrollment_id = f"enrollment-{suffix}"
        class_grant_id = f"class-grant-{suffix}"
        assignment_id = f"assignment-{suffix}"
        delivery_id = f"delivery-{suffix}"
        self.conn.execute(
            "INSERT INTO schools (id, name) VALUES (%s, %s)",
            (school_id, "Move School"),
        )
        self.conn.execute(
            "INSERT INTO classrooms (id, school_id, name) "
            "VALUES (%s, %s, %s)",
            (classroom_id, school_id, "Move Classroom"),
        )
        self.conn.execute(
            "INSERT INTO teaching (id, account_id, class_id, role) "
            "VALUES (%s, %s, %s, 'lead')",
            (teaching_id, account_id, classroom_id),
        )
        self.conn.execute(
            "INSERT INTO tasks (id, class_id) VALUES (%s, %s)",
            (task_id, classroom_id),
        )
        self.conn.execute(
            "INSERT INTO task_revisions "
            "(task_id, revision, class_id, author_teaching_id, "
            "pack_id, rules) "
            "VALUES (%s, 1, %s, %s, %s, %s::jsonb)",
            (task_id, classroom_id, teaching_id, pack_id, "{}"),
        )
        self.conn.execute(
            "INSERT INTO enrollments (id, child_id, class_id, status) "
            "VALUES (%s, %s, %s, 'active')",
            (enrollment_id, child_id, classroom_id),
        )
        self.conn.execute(
            "INSERT INTO class_grants "
            "(id, enrollment_id, child_id, class_id, purpose, given_by) "
            "VALUES (%s, %s, %s, %s, 'task_feedback', %s)",
            (
                class_grant_id,
                enrollment_id,
                child_id,
                classroom_id,
                account_id,
            ),
        )
        self.conn.execute(
            "INSERT INTO assignments "
            "(id, task_id, revision, pack_id, class_id, child_id, "
            "enrollment_id, feedback_grant_id) "
            "VALUES (%s, %s, 1, %s, %s, %s, %s, %s)",
            (
                assignment_id,
                task_id,
                pack_id,
                classroom_id,
                child_id,
                enrollment_id,
                class_grant_id,
            ),
        )
        self.conn.execute(
            "INSERT INTO deliveries "
            "(id, assignment_id, profile_id, child_id, pack_id, status) "
            "VALUES (%s, %s, %s, %s, %s, 'queued')",
            (delivery_id, assignment_id, profile_id, child_id, pack_id),
        )
        return delivery_id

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

    def test_complete_device_move_between_families_preserves_history_and_isolation(
        self,
    ):
        # Family A: administrator, guardian child, active device binding,
        # credential, active profile, free pack grant, event and queues.
        account_a = self._create_account()
        family_a = self._create_family("Move Family A")
        admin_a = self._add_member(family_a, account_a, is_admin=True)
        child_a = self._create_child(family_a, "Child A")
        self._add_guardian(admin_a, child_a, family_a)
        session_a = self._create_session(account_a, "parent")
        device_id = self._create_device()
        binding_a = self._create_binding(device_id, family_a)
        old_credential_id, old_token = self._create_device_credential(
            device_id, binding_a
        )
        factory_token = self._issue_factory(device_id)

        profile_a_response = self.client.put(
            f"/v1/bindings/{binding_a}/profiles/{child_a}",
            headers={"Authorization": f"Bearer {session_a}"},
            json={"enabled": True},
        )
        self.assertEqual(profile_a_response.status_code, 200)
        self.assertEqual(
            profile_a_response.headers.get("cache-control"), "no-store"
        )
        self.assertIs(profile_a_response.json()["enabled"], True)
        old_profile_id = profile_a_response.json()["profile_id"]
        self.assertEqual(
            self.conn.execute(
                "SELECT binding_id, child_id, family_id, ended_at "
                "FROM device_profiles WHERE id = %s",
                (old_profile_id,),
            ).fetchone(),
            (binding_a, child_a, family_a, None),
        )

        pack_id = self._create_story_pack()
        old_pack_grant_id = str(uuid.uuid4())
        device_grants.grant_device_pack(
            self.conn, old_pack_grant_id, old_profile_id, pack_id
        )
        old_session_id = str(uuid.uuid4())
        old_event_id = str(uuid.uuid4())
        started_event = {
            "event_id": old_event_id,
            "session_id": old_session_id,
            "profile_id": old_profile_id,
            "seq": 1,
            "kind": "started",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "payload": {"pack_id": pack_id},
        }
        event_response = self._post_events(old_token, [started_event])
        self.assertEqual(event_response.status_code, 200)
        self.assertEqual(
            event_response.json(),
            {"results": [{"event_id": old_event_id, "status": "accepted"}]},
        )

        delivery_id = self._create_queued_delivery(
            account_a, child_a, old_profile_id, pack_id
        )
        queue_scope_a = family_a
        notification_id = f"notification-{uuid.uuid4().hex}"
        self.conn.execute(
            "INSERT INTO sync_heads (scope_id, last_cursor) VALUES (%s, 1)",
            (queue_scope_a,),
        )
        self.conn.execute(
            "INSERT INTO changes "
            "(scope_id, cursor_value, kind, resource_id, operation) "
            "VALUES (%s, 1, 'device_profile', %s, 'upsert')",
            (queue_scope_a, old_profile_id),
        )
        self.conn.execute(
            "INSERT INTO notification_outbox "
            "(id, scope_id, cursor_value) VALUES (%s, %s, 1)",
            (notification_id, queue_scope_a),
        )
        historical_before_unbind = {
            "session": self.conn.execute(
                "SELECT id, profile_id, child_id, pack_id, assignment_id, "
                "started_at, ended_at FROM reading_sessions WHERE id = %s",
                (old_session_id,),
            ).fetchone(),
            "events": self.conn.execute(
                "SELECT device_id, event_id, session_id, profile_id, seq, "
                "kind, occurred_at, payload FROM reading_events "
                "WHERE device_id = %s ORDER BY event_id",
                (device_id,),
            ).fetchall(),
            "delivery": self.conn.execute(
                "SELECT id, assignment_id, profile_id, child_id, pack_id, "
                "status FROM deliveries WHERE id = %s",
                (delivery_id,),
            ).fetchone(),
            "sync_head": self.conn.execute(
                "SELECT scope_id, last_cursor FROM sync_heads "
                "WHERE scope_id = %s",
                (queue_scope_a,),
            ).fetchone(),
            "change": self.conn.execute(
                "SELECT scope_id, cursor_value, kind, resource_id, operation "
                "FROM changes WHERE scope_id = %s",
                (queue_scope_a,),
            ).fetchall(),
            "outbox": self.conn.execute(
                "SELECT id, scope_id, cursor_value, sent_at "
                "FROM notification_outbox WHERE id = %s",
                (notification_id,),
            ).fetchone(),
        }
        self.assertIsNotNone(historical_before_unbind["session"])
        self.assertIsNotNone(historical_before_unbind["delivery"])
        self.assertIsNotNone(historical_before_unbind["sync_head"])
        self.assertEqual(len(historical_before_unbind["events"]), 1)
        self.assertEqual(len(historical_before_unbind["change"]), 1)

        # Unbind A using the real HTTP route.
        unbind_response = self.client.delete(
            f"/v1/bindings/{binding_a}",
            headers={"Authorization": f"Bearer {session_a}"},
        )
        self.assertEqual(unbind_response.status_code, 200)
        self.assertEqual(
            unbind_response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            unbind_response.json(),
            {"binding_id": binding_a, "state": "wipe_pending"},
        )
        self.assertEqual(self._device_state(device_id), "wipe_pending")
        wipe_request_a = self._request_row(binding_a)
        self.assertIsNotNone(wipe_request_a)
        self.assertIsNone(wipe_request_a[3])
        old_binding_after_unbind = self.conn.execute(
            "SELECT id, device_id, family_id, bound_at, ended_at "
            "FROM device_bindings WHERE id = %s",
            (binding_a,),
        ).fetchone()
        self.assertEqual(old_binding_after_unbind[0], binding_a)
        self.assertEqual(old_binding_after_unbind[1], device_id)
        self.assertEqual(old_binding_after_unbind[2], family_a)
        self.assertIsNotNone(old_binding_after_unbind[4])
        old_profile_after_unbind = self.conn.execute(
            "SELECT binding_id, child_id, family_id, ended_at "
            "FROM device_profiles WHERE id = %s",
            (old_profile_id,),
        ).fetchone()
        self.assertEqual(
            old_profile_after_unbind[:3], (binding_a, child_a, family_a)
        )
        self.assertIsNotNone(old_profile_after_unbind[3])
        old_credential_after_unbind = self.conn.execute(
            "SELECT id, device_id, binding_id, token_digest, issued_at, "
            "expires_at, revoked_at FROM device_credentials WHERE id = %s",
            (old_credential_id,),
        ).fetchone()
        self.assertEqual(old_credential_after_unbind[2], binding_a)
        self.assertIsNotNone(old_credential_after_unbind[6])
        old_grant_after_unbind = self.conn.execute(
            "SELECT profile_id, pack_id, granted_at, revoked_at "
            "FROM device_pack_grants WHERE id = %s",
            (old_pack_grant_id,),
        ).fetchone()
        self.assertEqual(
            old_grant_after_unbind[:2], (old_profile_id, pack_id)
        )
        self.assertIsNotNone(old_grant_after_unbind[3])

        # Old credential, ended profile and old event access are rejected.
        rejected_old_credential = self._post_events(
            old_token,
            [
                {
                    "event_id": str(uuid.uuid4()),
                    "session_id": str(uuid.uuid4()),
                    "profile_id": old_profile_id,
                    "seq": 1,
                    "kind": "started",
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "payload": {"pack_id": pack_id},
                }
            ],
        )
        self.assertEqual(rejected_old_credential.status_code, 401)
        self.assertEqual(
            rejected_old_credential.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(
            rejected_old_credential.json(), {"detail": "unauthorized"}
        )
        rejected_old_profile = self.client.put(
            f"/v1/bindings/{binding_a}/profiles/{child_a}",
            headers={"Authorization": f"Bearer {session_a}"},
            json={"enabled": True},
        )
        self.assertEqual(rejected_old_profile.status_code, 403)
        self.assertEqual(
            rejected_old_profile.headers.get("cache-control"), "no-store"
        )
        old_progress_event = {
            "event_id": str(uuid.uuid4()),
            "session_id": old_session_id,
            "profile_id": old_profile_id,
            "seq": 2,
            "kind": "progress",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "payload": {
                "segment_id": "segment-1",
                "offset_ms": 100,
                "effective_ms": 100,
            },
        }
        rejected_old_event = self._post_events(
            old_token, [old_progress_event]
        )
        self.assertEqual(rejected_old_event.status_code, 401)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_profiles "
                "WHERE binding_id = %s AND child_id = %s AND ended_at IS NULL",
                (binding_a, child_a),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events WHERE device_id = %s",
                (device_id,),
            ).fetchone()[0],
            1,
        )

        # Pairing issuance is blocked until the wipe is confirmed.
        blocked_pairing = self.client.post(
            "/v1/pairings",
            headers={"Authorization": f"Bearer {factory_token}"},
        )
        self.assertEqual(blocked_pairing.status_code, 409)
        self.assertEqual(
            blocked_pairing.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            blocked_pairing.json(), {"detail": "device not pairable"}
        )

        # Confirm the wipe with the factory credential.
        wipe_confirmed = self._post_confirm(factory_token, binding_a)
        self.assertEqual(wipe_confirmed.status_code, 200)
        self.assertEqual(
            wipe_confirmed.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            wipe_confirmed.json(),
            {"binding_id": binding_a, "confirmed": True},
        )
        self.assertEqual(self._device_state(device_id), "ready")
        confirmed_wipe_request_a = self._request_row(binding_a)
        self.assertEqual(
            confirmed_wipe_request_a[:3], wipe_request_a[:3]
        )
        self.assertIsNotNone(confirmed_wipe_request_a[3])

        old_binding_snapshot = self.conn.execute(
            "SELECT id, device_id, family_id, bound_at, ended_at "
            "FROM device_bindings WHERE id = %s",
            (binding_a,),
        ).fetchone()
        old_profile_snapshot = self.conn.execute(
            "SELECT id, binding_id, child_id, family_id, ended_at "
            "FROM device_profiles WHERE id = %s",
            (old_profile_id,),
        ).fetchone()
        old_credential_snapshot = self.conn.execute(
            "SELECT id, device_id, binding_id, token_digest, issued_at, "
            "expires_at, revoked_at FROM device_credentials WHERE id = %s",
            (old_credential_id,),
        ).fetchone()
        old_wipe_snapshot = self._request_row(binding_a)
        old_grant_snapshot = self.conn.execute(
            "SELECT id, profile_id, pack_id, granted_at, revoked_at "
            "FROM device_pack_grants WHERE id = %s",
            (old_pack_grant_id,),
        ).fetchone()

        # Create a distinct family B administrator and guardian child.
        account_b = self._create_account()
        family_b = self._create_family("Move Family B")
        admin_b = self._add_member(family_b, account_b, is_admin=True)
        child_b = self._create_child(family_b, "Child B")
        self._add_guardian(admin_b, child_b, family_b)
        session_b = self._create_session(account_b, "parent")
        self.assertNotEqual(account_b, account_a)
        self.assertNotEqual(family_b, family_a)
        self.assertNotEqual(admin_b, admin_a)
        self.assertNotEqual(child_b, child_a)

        # Pair the device to B through the actual issuance, claim and confirm
        # endpoints.
        paired = self.client.post(
            "/v1/pairings",
            headers={"Authorization": f"Bearer {factory_token}"},
        )
        self.assertEqual(paired.status_code, 201)
        self.assertEqual(paired.headers.get("cache-control"), "no-store")
        challenge = paired.json()
        self.assertEqual(
            set(challenge),
            {"challenge_id", "code", "expires_at", "confirmation_token"},
        )
        claimed = self.client.post(
            "/v1/pairings/claim",
            headers={"Authorization": f"Bearer {session_b}"},
            json={
                "family_id": family_b,
                "device_id": device_id,
                "code": challenge["code"],
            },
        )
        self.assertEqual(claimed.status_code, 200)
        self.assertEqual(claimed.headers.get("cache-control"), "no-store")
        self.assertEqual(
            claimed.json(),
            {
                "challenge_id": challenge["challenge_id"],
                "device_id": device_id,
                "family_id": family_b,
                "admin_member_id": admin_b,
                "claimed_by": admin_b,
            },
        )
        paired_confirmation = self.client.post(
            f"/v1/pairings/{challenge['challenge_id']}/confirm",
            headers={"Authorization": f"Bearer {factory_token}"},
            json={"confirmation_token": challenge["confirmation_token"]},
        )
        self.assertEqual(paired_confirmation.status_code, 200)
        self.assertEqual(
            paired_confirmation.headers.get("cache-control"), "no-store"
        )
        pairing_payload = paired_confirmation.json()
        self.assertEqual(
            set(pairing_payload),
            {
                "challenge_id",
                "device_id",
                "family_id",
                "binding_id",
                "credential_id",
                "device_token",
                "expires_at",
            },
        )
        self.assertEqual(
            pairing_payload["challenge_id"], challenge["challenge_id"]
        )
        self.assertEqual(pairing_payload["device_id"], device_id)
        self.assertEqual(pairing_payload["family_id"], family_b)
        new_binding_id = pairing_payload["binding_id"]
        new_credential_id = pairing_payload["credential_id"]
        new_device_token = pairing_payload["device_token"]
        self.assertNotEqual(new_binding_id, binding_a)
        self.assertNotEqual(new_credential_id, old_credential_id)
        self.assertNotEqual(new_device_token, old_token)
        self.assertIsInstance(pairing_payload["expires_at"], str)
        self.assertEqual(
            self.conn.execute(
                "SELECT device_id, family_id, ended_at "
                "FROM device_bindings WHERE id = %s",
                (new_binding_id,),
            ).fetchone(),
            (device_id, family_b, None),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT device_id, binding_id, revoked_at "
                "FROM device_credentials WHERE id = %s",
                (new_credential_id,),
            ).fetchone(),
            (device_id, new_binding_id, None),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT token_digest FROM device_credentials WHERE id = %s",
                (new_credential_id,),
            ).fetchone()[0],
            _token_digest(new_device_token),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id FROM device_bindings "
                "WHERE device_id = %s AND ended_at IS NULL",
                (device_id,),
            ).fetchall(),
            [(new_binding_id,)],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id FROM device_credentials "
                "WHERE device_id = %s AND revoked_at IS NULL",
                (device_id,),
            ).fetchall(),
            [(new_credential_id,)],
        )

        # Enable the B child profile on the new B binding.
        profile_b_response = self.client.put(
            f"/v1/bindings/{new_binding_id}/profiles/{child_b}",
            headers={"Authorization": f"Bearer {session_b}"},
            json={"enabled": True},
        )
        self.assertEqual(profile_b_response.status_code, 200)
        self.assertEqual(
            profile_b_response.headers.get("cache-control"), "no-store"
        )
        self.assertIs(profile_b_response.json()["enabled"], True)
        new_profile_id = profile_b_response.json()["profile_id"]
        self.assertNotEqual(new_profile_id, old_profile_id)
        self.assertEqual(
            self.conn.execute(
                "SELECT binding_id, child_id, family_id, ended_at "
                "FROM device_profiles WHERE id = %s",
                (new_profile_id,),
            ).fetchone(),
            (new_binding_id, child_b, family_b, None),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT p.id, p.child_id, p.family_id, b.family_id "
                "FROM device_profiles AS p "
                "JOIN device_bindings AS b ON b.id = p.binding_id "
                "WHERE b.device_id = %s AND p.ended_at IS NULL",
                (device_id,),
            ).fetchall(),
            [(new_profile_id, child_b, family_b, family_b)],
        )

        # A child cannot be enabled on the B binding, and an A administrator
        # cannot manage the B binding.
        enable_a_child_on_b = self.client.put(
            f"/v1/bindings/{new_binding_id}/profiles/{child_a}",
            headers={"Authorization": f"Bearer {session_b}"},
            json={"enabled": True},
        )
        self.assertIn(enable_a_child_on_b.status_code, (403, 404))
        self.assertEqual(
            enable_a_child_on_b.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_profiles "
                "WHERE binding_id = %s AND child_id = %s",
                (new_binding_id, child_a),
            ).fetchone()[0],
            0,
        )
        cross_admin = self.client.put(
            f"/v1/bindings/{new_binding_id}/profiles/{child_b}",
            headers={"Authorization": f"Bearer {session_a}"},
            json={"enabled": True},
        )
        self.assertIn(cross_admin.status_code, (403, 404))
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_profiles "
                "WHERE binding_id = %s AND child_id = %s AND ended_at IS NULL",
                (new_binding_id, child_b),
            ).fetchone()[0],
            1,
        )

        # The old A credential cannot access events even with the new profile.
        old_cred_new_profile = self._post_events(
            old_token,
            [
                {
                    "event_id": str(uuid.uuid4()),
                    "session_id": str(uuid.uuid4()),
                    "profile_id": new_profile_id,
                    "seq": 1,
                    "kind": "started",
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "payload": {"pack_id": pack_id},
                }
            ],
        )
        self.assertEqual(old_cred_new_profile.status_code, 401)
        self.assertEqual(
            old_cred_new_profile.json(), {"detail": "unauthorized"}
        )

        # The new B credential cannot use the old A profile or old A session.
        forbidden_event_id = str(uuid.uuid4())
        forbidden_session_id = str(uuid.uuid4())
        new_cred_old_profile = self._post_events(
            new_device_token,
            [
                {
                    "event_id": forbidden_event_id,
                    "session_id": forbidden_session_id,
                    "profile_id": old_profile_id,
                    "seq": 1,
                    "kind": "started",
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "payload": {"pack_id": pack_id},
                }
            ],
        )
        self.assertEqual(new_cred_old_profile.status_code, 200)
        self.assertEqual(
            new_cred_old_profile.json(),
            {
                "results": [
                    {"event_id": forbidden_event_id, "status": "forbidden"}
                ]
            },
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events WHERE event_id = %s",
                (forbidden_event_id,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_sessions WHERE id = %s",
                (forbidden_session_id,),
            ).fetchone()[0],
            0,
        )
        old_session_attempt_event_id = str(uuid.uuid4())
        new_cred_old_session = self._post_events(
            new_device_token,
            [
                {
                    "event_id": old_session_attempt_event_id,
                    "session_id": old_session_id,
                    "profile_id": new_profile_id,
                    "seq": 2,
                    "kind": "progress",
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "payload": {
                        "segment_id": "segment-1",
                        "offset_ms": 50,
                        "effective_ms": 50,
                    },
                }
            ],
        )
        self.assertEqual(new_cred_old_session.status_code, 200)
        self.assertEqual(
            new_cred_old_session.json(),
            {
                "results": [
                    {
                        "event_id": old_session_attempt_event_id,
                        "status": "forbidden",
                    }
                ]
            },
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events WHERE event_id = %s",
                (old_session_attempt_event_id,),
            ).fetchone()[0],
            0,
        )

        # Historical A rows are preserved exactly.
        self.assertEqual(
            self.conn.execute(
                "SELECT id, device_id, family_id, bound_at, ended_at "
                "FROM device_bindings WHERE id = %s",
                (binding_a,),
            ).fetchone(),
            old_binding_snapshot,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id, binding_id, child_id, family_id, ended_at "
                "FROM device_profiles WHERE id = %s",
                (old_profile_id,),
            ).fetchone(),
            old_profile_snapshot,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id, device_id, binding_id, token_digest, issued_at, "
                "expires_at, revoked_at FROM device_credentials "
                "WHERE id = %s",
                (old_credential_id,),
            ).fetchone(),
            old_credential_snapshot,
        )
        self.assertEqual(self._request_row(binding_a), old_wipe_snapshot)
        self.assertEqual(
            self.conn.execute(
                "SELECT id, profile_id, pack_id, granted_at, revoked_at "
                "FROM device_pack_grants WHERE id = %s",
                (old_pack_grant_id,),
            ).fetchone(),
            old_grant_snapshot,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id, profile_id, child_id, pack_id, assignment_id, "
                "started_at, ended_at FROM reading_sessions WHERE id = %s",
                (old_session_id,),
            ).fetchone(),
            historical_before_unbind["session"],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT device_id, event_id, session_id, profile_id, seq, "
                "kind, occurred_at, payload FROM reading_events "
                "WHERE device_id = %s ORDER BY event_id",
                (device_id,),
            ).fetchall(),
            historical_before_unbind["events"],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT child_id, family_id, role FROM child_access "
                "WHERE member_id = %s AND child_id = %s",
                (admin_a, child_a),
            ).fetchone(),
            (child_a, family_a, "guardian"),
        )

        # Old A queues are preserved and were not transferred to B.
        self.assertEqual(
            self.conn.execute(
                "SELECT id, assignment_id, profile_id, child_id, pack_id, "
                "status FROM deliveries WHERE id = %s",
                (delivery_id,),
            ).fetchone(),
            historical_before_unbind["delivery"],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM deliveries "
                "WHERE profile_id = %s OR child_id = %s",
                (new_profile_id, child_b),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT scope_id, last_cursor FROM sync_heads "
                "WHERE scope_id = %s",
                (queue_scope_a,),
            ).fetchone(),
            historical_before_unbind["sync_head"],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT scope_id, cursor_value, kind, resource_id, operation "
                "FROM changes WHERE scope_id = %s",
                (queue_scope_a,),
            ).fetchall(),
            historical_before_unbind["change"],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id, scope_id, cursor_value, sent_at "
                "FROM notification_outbox WHERE id = %s",
                (notification_id,),
            ).fetchone(),
            historical_before_unbind["outbox"],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM sync_heads WHERE scope_id = %s",
                (family_b,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM changes "
                "WHERE scope_id = %s OR resource_id IN (%s, %s)",
                (family_b, new_binding_id, new_profile_id),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM notification_outbox "
                "WHERE scope_id = %s",
                (family_b,),
            ).fetchone()[0],
            0,
        )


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
