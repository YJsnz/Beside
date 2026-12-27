"""PAIR-02 device profile enable/disable endpoint tests.

Non-database route/validation tests run without a database.  Integration tests
run only when BESIDE_TEST_DATABASE_URL is set, using a fresh isolated
PostgreSQL schema with migrations 001 through 009 applied.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import sys
import threading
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
        from app import main as device_main  # noqa: E402
        from app.devices import profile_routes  # noqa: E402
        from app.devices import profiles as device_profiles  # noqa: E402
        from app.reading import events as reading_events  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        device_main = None
        profile_routes = None
        device_profiles = None
        reading_events = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    device_main = None
    profile_routes = None
    device_profiles = None
    reading_events = None
    SERVER_AVAILABLE = False

TEST_DATABASE_URL = os.environ.get("BESIDE_TEST_DATABASE_URL")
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
)
ALL_TABLES = (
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


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping profile route validation tests",
)
class DeviceProfileRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ(("DATABASE_URL",))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        self.client = TestClient(device_main.app)
        self.token = "A" * 43
        self.binding_id = str(uuid.uuid4())
        self.child_id = str(uuid.uuid4())

    def _path(self, binding_id=None, child_id=None):
        return (
            f"/v1/bindings/{binding_id or self.binding_id}"
            f"/profiles/{child_id or self.child_id}"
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
            profile_routes.psycopg,
            "connect",
            side_effect=AssertionError("auth header must not touch db"),
        ) as connect:
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    response = self.client.put(
                        self._path(),
                        headers=headers,
                        json={"enabled": True},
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

    def test_malformed_or_oversized_body_returns_400_413_without_db(self):
        malformed_bodies = (
            b"",
            b" ",
            b"{",
            b"[]",
            b"null",
            b"123",
            b"true",
            b"{}",
            b'{"enabled":true,"x":1}',
            b'{"enabled":true,"enabled":false}',
            b'{"enabled":true,"enabled":true}',
            b'{"enabled":1}',
            b'{"enabled":0}',
            b'{"enabled":"true"}',
            b'{"enabled":null}',
            b'{"enabled":[]}',
            b'{"enabled":{}}',
            b'{"enabled":true}extra',
            b'{"enabled":NaN}',
            b'{"enabled":Infinity}',
            b'{"enabled":\xff}',
            b'{"x":{"enabled":true}}',
        )
        with mock.patch.object(
            profile_routes.psycopg,
            "connect",
            side_effect=AssertionError("malformed body must not touch db"),
        ) as connect:
            for body in malformed_bodies:
                with self.subTest(body=body):
                    response = self.client.put(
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
            oversized = self.client.put(
                self._path(),
                content=b"{" + b" " * 1024 + b"}",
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

    def test_malformed_ids_return_400_without_db(self):
        child_id = self.child_id
        binding_id = self.binding_id
        long_id = "a" * 129
        bad_paths = (
            f"/v1/bindings/bad%20id/profiles/{child_id}",
            f"/v1/bindings/{binding_id}/profiles/bad%20id",
            f"/v1/bindings/{long_id}/profiles/{child_id}",
            f"/v1/bindings/{binding_id}/profiles/{long_id}",
            f"/v1/bindings/bad%09id/profiles/{child_id}",
            f"/v1/bindings/{binding_id}/profiles/bad%C3%A9id",
        )
        with mock.patch.object(
            profile_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid path must not touch db"),
        ) as connect:
            for path in bad_paths:
                with self.subTest(path=path):
                    response = self.client.put(
                        path,
                        headers={
                            "Authorization": f"Bearer {self.token}",
                        },
                        json={"enabled": True},
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.headers.get("cache-control"), "no-store"
                    )
                    self.assertEqual(
                        response.json(), {"detail": "invalid request"}
                    )
            connect.assert_not_called()

    def test_missing_database_url_returns_503_sanitized(self):
        response = self.client.put(
            self._path(),
            headers={"Authorization": f"Bearer {self.token}"},
            json={"enabled": True},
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
            profile_routes.psycopg,
            "connect",
            side_effect=RuntimeError(secret),
        ):
            response = self.client.put(
                self._path(),
                headers={"Authorization": f"Bearer {self.token}"},
                json={"enabled": False},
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

    def test_registers_exactly_one_profile_route(self):
        profile_path = "/v1/bindings/{binding_id}/profiles/{child_id}"
        openapi_paths = device_main.app.openapi()["paths"]
        profile_paths_found = [
            path for path in openapi_paths if path == profile_path
        ]
        self.assertEqual(len(profile_paths_found), 1)
        self.assertIn("put", openapi_paths[profile_path])


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "BESIDE_TEST_DATABASE_URL is not set; skipping PostgreSQL integration tests",
)
@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping PostgreSQL integration tests",
)
class DeviceProfileIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = f"beside_pair02_{uuid.uuid4().hex[:16]}"
        cls.admin = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
        cls.admin.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema))
        )
        cls.admin.execute(
            sql.SQL("SET search_path TO {}").format(
                sql.Identifier(cls.schema)
            )
        )
        for migration in MIGRATIONS:
            script = (DB_DIR / migration).read_text(encoding="utf-8")
            with cls.admin.cursor() as cur:
                cur.execute(script)
                while cur.nextset():
                    pass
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
        self._saved = _save_environ(("DATABASE_URL",))
        self.addCleanup(_restore_environ, self._saved)
        os.environ["DATABASE_URL"] = self.api_database_url
        self.conn = self._connect(autocommit=True)
        self.addCleanup(self.conn.close)
        self.client = TestClient(device_main.app)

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

    def _create_family(self, label="Profile Family"):
        family_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, label),
        )
        return family_id

    def _add_member(
        self,
        family_id,
        account_id,
        *,
        is_admin=True,
        ended=False,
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
                datetime.now(timezone.utc) if ended else None,
            ),
        )
        return member_id

    def _create_child(self, family_id, nickname="Kid"):
        child_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO children (id, family_id, nickname) "
            "VALUES (%s, %s, %s)",
            (child_id, family_id, nickname),
        )
        return child_id

    def _add_child_access(self, family_id, member_id, child_id, role):
        self.conn.execute(
            """
            INSERT INTO child_access (member_id, child_id, family_id, role)
            VALUES (%s, %s, %s, %s)
            """,
            (member_id, child_id, family_id, role),
        )

    def _create_session(
        self,
        account_id,
        application="parent",
        *,
        token=None,
        expires_delta=timedelta(hours=1),
        revoked=False,
    ):
        if token is None:
            token = secrets.token_urlsafe(32)
        credential_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO account_password_credentials
                (id, account_id, algorithm, iterations, salt,
                 password_digest)
            VALUES (%s, %s, 'pbkdf2_sha256', 600000, %s, %s)
            """,
            (credential_id, account_id, bytes(16), bytes(32)),
        )
        now = datetime.now(timezone.utc)
        self.conn.execute(
            """
            INSERT INTO app_sessions
                (id, account_id, password_credential_id, application,
                 token_digest, issued_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                account_id,
                credential_id,
                application,
                _token_digest(token),
                now,
                now + expires_delta,
                now if revoked else None,
            ),
        )
        return token

    def _create_ready_device(self, *, state="ready"):
        device_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO devices (id, bootstrap_ref, state) "
            "VALUES (%s, %s, %s)",
            (device_id, f"boot-{uuid.uuid4().hex}", state),
        )
        return device_id

    def _create_binding(self, device_id, family_id, *, ended=False):
        binding_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        bound_at = now - timedelta(hours=1)
        ended_at = now if ended else None
        self.conn.execute(
            """
            INSERT INTO device_bindings
                (id, device_id, family_id, bound_at, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (binding_id, device_id, family_id, bound_at, ended_at),
        )
        return binding_id

    def _setup_valid(self, *, device_state="ready", binding_ended=False):
        account_id = self._create_account()
        family_id = self._create_family()
        member_id = self._add_member(family_id, account_id, is_admin=True)
        child_id = self._create_child(family_id)
        self._add_child_access(family_id, member_id, child_id, "guardian")
        token = self._create_session(account_id, "parent")
        device_id = self._create_ready_device()
        binding_id = self._create_binding(
            device_id, family_id, ended=binding_ended
        )
        if device_state != "ready":
            # The binding trigger requires a ready device at insert time.
            self.conn.execute(
                "UPDATE devices SET state = %s WHERE id = %s",
                (device_state, device_id),
            )
        return {
            "account_id": account_id,
            "family_id": family_id,
            "member_id": member_id,
            "child_id": child_id,
            "token": token,
            "device_id": device_id,
            "binding_id": binding_id,
        }

    def _path(self, binding_id, child_id):
        return f"/v1/bindings/{binding_id}/profiles/{child_id}"

    def _put(
        self,
        token,
        binding_id,
        child_id,
        body,
        *,
        client=None,
    ):
        client = client or self.client
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if isinstance(body, bytes):
            headers["Content-Type"] = "application/json"
            return client.put(
                self._path(binding_id, child_id),
                content=body,
                headers=headers,
            )
        return client.put(
            self._path(binding_id, child_id),
            json=body,
            headers=headers,
        )

    def _profile_rows(self, binding_id=None, child_id=None):
        query = (
            "SELECT id, binding_id, child_id, family_id, ended_at "
            "FROM device_profiles WHERE TRUE"
        )
        params = []
        if binding_id is not None:
            query += " AND binding_id = %s"
            params.append(binding_id)
        if child_id is not None:
            query += " AND child_id = %s"
            params.append(child_id)
        query += " ORDER BY id"
        return self.conn.execute(query, params).fetchall()

    def _active_profile_count(self, binding_id, child_id):
        return self.conn.execute(
            """
            SELECT count(*)
            FROM device_profiles
            WHERE binding_id = %s
              AND child_id = %s
              AND ended_at IS NULL
            """,
            (binding_id, child_id),
        ).fetchone()[0]

    def test_enable_disable_idempotency_and_reenable_creates_new_id(self):
        state = self._setup_valid()
        binding_id = state["binding_id"]
        child_id = state["child_id"]
        token = state["token"]

        # Disabling an absent profile is idempotent.
        disabled = self._put(
            token, binding_id, child_id, {"enabled": False}
        )
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(
            disabled.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            disabled.json(), {"enabled": False, "profile_id": None}
        )
        self.assertEqual(self._profile_rows(), [])

        first_enable = self._put(
            token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(first_enable.status_code, 200)
        self.assertEqual(
            first_enable.headers.get("cache-control"), "no-store"
        )
        first_payload = first_enable.json()
        self.assertEqual(set(first_payload), {"enabled", "profile_id"})
        self.assertIs(first_payload["enabled"], True)
        first_profile_id = first_payload["profile_id"]
        self.assertIsInstance(first_profile_id, str)
        parsed = uuid.UUID(first_profile_id)
        self.assertEqual(str(parsed), first_profile_id)

        rows = self._profile_rows(binding_id, child_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0],
            (
                first_profile_id,
                binding_id,
                child_id,
                state["family_id"],
                None,
            ),
        )

        # Enabling an active profile returns the same id and creates nothing.
        second_enable = self._put(
            token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(second_enable.status_code, 200)
        self.assertEqual(
            second_enable.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(second_enable.json(), first_payload)
        self.assertEqual(
            len(self._profile_rows(binding_id, child_id)), 1
        )
        self.assertEqual(
            self._active_profile_count(binding_id, child_id), 1
        )

        # Disable ends the active row and returns false/null.
        first_disable = self._put(
            token, binding_id, child_id, {"enabled": False}
        )
        self.assertEqual(first_disable.status_code, 200)
        self.assertEqual(
            first_disable.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            first_disable.json(), {"enabled": False, "profile_id": None}
        )
        rows = self._profile_rows(binding_id, child_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], first_profile_id)
        self.assertIsNotNone(rows[0][4])
        first_ended_at = rows[0][4]
        self.assertEqual(
            self._active_profile_count(binding_id, child_id), 0
        )

        # Disabling again changes nothing and never rewrites the ended row.
        second_disable = self._put(
            token, binding_id, child_id, {"enabled": False}
        )
        self.assertEqual(second_disable.status_code, 200)
        self.assertEqual(
            second_disable.json(), {"enabled": False, "profile_id": None}
        )
        rows = self._profile_rows(binding_id, child_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][4], first_ended_at)

        # Re-enable creates a new id; the old row stays ended forever.
        re_enable = self._put(
            token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(re_enable.status_code, 200)
        self.assertEqual(
            re_enable.headers.get("cache-control"), "no-store"
        )
        re_payload = re_enable.json()
        self.assertEqual(set(re_payload), {"enabled", "profile_id"})
        self.assertIs(re_payload["enabled"], True)
        second_profile_id = re_payload["profile_id"]
        self.assertNotEqual(second_profile_id, first_profile_id)
        self.assertEqual(
            str(uuid.UUID(second_profile_id)), second_profile_id
        )
        rows = self._profile_rows(binding_id, child_id)
        self.assertEqual(len(rows), 2)
        by_id = {row[0]: row for row in rows}
        self.assertEqual(by_id[first_profile_id][4], first_ended_at)
        self.assertIsNone(by_id[second_profile_id][4])
        self.assertEqual(by_id[second_profile_id][1], binding_id)
        self.assertEqual(by_id[second_profile_id][2], child_id)
        self.assertEqual(by_id[second_profile_id][3], state["family_id"])
        self.assertEqual(
            self._active_profile_count(binding_id, child_id), 1
        )

        # Enabling again returns the new active id, never the old one.
        again = self._put(
            token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json(), re_payload)

        # Final disable leaves both rows ended.
        final_disable = self._put(
            token, binding_id, child_id, {"enabled": False}
        )
        self.assertEqual(final_disable.status_code, 200)
        self.assertEqual(
            final_disable.json(), {"enabled": False, "profile_id": None}
        )
        rows = self._profile_rows(binding_id, child_id)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row[4] is not None for row in rows))
        self.assertEqual(
            self._active_profile_count(binding_id, child_id), 0
        )

    def test_authorization_requires_admin_and_guardian(self):
        state = self._setup_valid()
        family_id = state["family_id"]
        binding_id = state["binding_id"]
        child_id = state["child_id"]
        admin_token = state["token"]

        # Active member that is not a family administrator is forbidden even
        # with guardian access.
        non_admin_account = self._create_account()
        non_admin_member = self._add_member(
            family_id, non_admin_account, is_admin=False
        )
        self._add_child_access(
            family_id, non_admin_member, child_id, "guardian"
        )
        non_admin_token = self._create_session(
            non_admin_account, "parent"
        )
        response = self._put(
            non_admin_token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(response.json(), {"detail": "forbidden"})
        self.assertEqual(self._profile_rows(), [])

        # Administrator without guardian access to the specified child.
        other_account = self._create_account()
        other_family = self._create_family("Other Admin Family")
        other_member = self._add_member(
            other_family, other_account, is_admin=True
        )
        other_child = self._create_child(other_family)
        other_token = self._create_session(other_account, "parent")
        other_device = self._create_ready_device()
        other_binding = self._create_binding(other_device, other_family)
        # Guardian access granted to another child only.
        self._add_child_access(
            other_family, other_member, other_child, "guardian"
        )
        response = self._put(
            other_token, other_binding, child_id, {"enabled": True}
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "not found"})

        # Administrator whose access to the child is companion, not guardian.
        companion_account = self._create_account()
        companion_family = self._create_family("Companion Admin Family")
        companion_member = self._add_member(
            companion_family, companion_account, is_admin=True
        )
        companion_child = self._create_child(companion_family)
        self._add_child_access(
            companion_family, companion_member, companion_child, "companion"
        )
        companion_token = self._create_session(
            companion_account, "parent"
        )
        companion_device = self._create_ready_device()
        companion_binding = self._create_binding(
            companion_device, companion_family
        )
        response = self._put(
            companion_token,
            companion_binding,
            companion_child,
            {"enabled": True},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(response.json(), {"detail": "forbidden"})
        self.assertEqual(self._profile_rows(), [])

        # A teacher session is never accepted by this parent endpoint.
        teacher_account = self._create_account()
        teacher_token = self._create_session(teacher_account, "teacher")
        response = self._put(
            teacher_token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(response.json(), {"detail": "unauthorized"})
        self.assertEqual(self._profile_rows(), [])

        # The valid admin + guardian succeeds.
        response = self._put(
            admin_token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        payload = response.json()
        self.assertIs(payload["enabled"], True)
        self.assertIsInstance(payload["profile_id"], str)
        self.assertEqual(
            self._active_profile_count(binding_id, child_id), 1
        )

    def test_cross_family_and_object_state_rejections(self):
        state = self._setup_valid()
        binding_id = state["binding_id"]
        child_id = state["child_id"]
        token = state["token"]
        family_id = state["family_id"]

        # Unknown binding or child is not found.
        response = self._put(
            token, str(uuid.uuid4()), child_id, {"enabled": True}
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(response.json(), {"detail": "not found"})

        response = self._put(
            token, binding_id, str(uuid.uuid4()), {"enabled": True}
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "not found"})

        # A child from another family with this binding is rejected without
        # disclosing that child or creating a cross-family profile.
        other_account = self._create_account()
        other_family = self._create_family("Other Family")
        other_member = self._add_member(
            other_family, other_account, is_admin=True
        )
        other_child = self._create_child(other_family)
        self._add_child_access(
            other_family, other_member, other_child, "guardian"
        )
        other_token = self._create_session(other_account, "parent")
        response = self._put(
            token, binding_id, other_child, {"enabled": True}
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "not found"})
        self.assertEqual(self._profile_rows(), [])

        # A parent administrator/guardian from another family cannot enable or
        # disable profiles on this family's binding/child.
        response = self._put(
            other_token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(response.json(), {"detail": "forbidden"})
        self.assertNotIn(family_id, response.text)
        self.assertEqual(self._profile_rows(), [])

        # Disabled binding is forbidden.
        ended_binding = self._create_binding(
            state["device_id"], family_id, ended=True
        )
        response = self._put(
            token, ended_binding, child_id, {"enabled": True}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "forbidden"})
        self.assertEqual(
            self._active_profile_count(ended_binding, child_id), 0
        )

        # Device not ready is forbidden.
        self.conn.execute(
            "UPDATE devices SET state = 'lost' WHERE id = %s",
            (state["device_id"],),
        )
        response = self._put(
            token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "forbidden"})
        self.assertEqual(self._profile_rows(), [])

    def test_revoked_session_and_guardian_or_member_changes_are_rejected(self):
        # Revoked session token.
        state = self._setup_valid()
        self.conn.execute(
            """
            UPDATE app_sessions
            SET revoked_at = clock_timestamp()
            WHERE token_digest = %s
            """,
            (_token_digest(state["token"]),),
        )
        response = self._put(
            state["token"],
            state["binding_id"],
            state["child_id"],
            {"enabled": True},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "unauthorized"})

        # Expired session token.
        state = self._setup_valid()
        self.conn.execute(
            """
            UPDATE app_sessions
            SET expires_at = clock_timestamp() - interval '1 second'
            WHERE token_digest = %s
            """,
            (_token_digest(state["token"]),),
        )
        response = self._put(
            state["token"],
            state["binding_id"],
            state["child_id"],
            {"enabled": True},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "unauthorized"})

        # Disabled account invalidates its session.
        state = self._setup_valid()
        self.conn.execute(
            """
            UPDATE accounts
            SET disabled_at = clock_timestamp()
            WHERE id = %s
            """,
            (state["account_id"],),
        )
        response = self._put(
            state["token"],
            state["binding_id"],
            state["child_id"],
            {"enabled": True},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "unauthorized"})

        # Guardian access revoked (with another guardian remaining so the
        # database last-guardian trigger allows the deletion).
        state = self._setup_valid()
        second_account = self._create_account()
        second_member = self._add_member(
            state["family_id"], second_account, is_admin=False
        )
        self._add_child_access(
            state["family_id"],
            second_member,
            state["child_id"],
            "guardian",
        )
        self.conn.execute(
            """
            DELETE FROM child_access
            WHERE member_id = %s
              AND child_id = %s
            """,
            (state["member_id"], state["child_id"]),
        )
        response = self._put(
            state["token"],
            state["binding_id"],
            state["child_id"],
            {"enabled": True},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "forbidden"})
        self.assertEqual(self._profile_rows(), [])

        # Guardian role downgraded to companion.
        state = self._setup_valid()
        second_account = self._create_account()
        second_member = self._add_member(
            state["family_id"], second_account, is_admin=False
        )
        self._add_child_access(
            state["family_id"],
            second_member,
            state["child_id"],
            "guardian",
        )
        self.conn.execute(
            """
            UPDATE child_access
            SET role = 'companion'
            WHERE member_id = %s
              AND child_id = %s
            """,
            (state["member_id"], state["child_id"]),
        )
        response = self._put(
            state["token"],
            state["binding_id"],
            state["child_id"],
            {"enabled": True},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "forbidden"})

        # Admin membership ended.
        state = self._setup_valid()
        second_account = self._create_account()
        second_member = self._add_member(
            state["family_id"], second_account, is_admin=False
        )
        self._add_child_access(
            state["family_id"],
            second_member,
            state["child_id"],
            "guardian",
        )
        self.conn.execute(
            """
            UPDATE family_members
            SET ended_at = clock_timestamp()
            WHERE id = %s
            """,
            (state["member_id"],),
        )
        response = self._put(
            state["token"],
            state["binding_id"],
            state["child_id"],
            {"enabled": True},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "forbidden"})

        # Admin demoted while membership remains active.
        state = self._setup_valid()
        self.conn.execute(
            "UPDATE family_members SET is_admin = false WHERE id = %s",
            (state["member_id"],),
        )
        response = self._put(
            state["token"],
            state["binding_id"],
            state["child_id"],
            {"enabled": True},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "forbidden"})

    def test_concurrent_enable_serializes_to_one_active_profile(self):
        state = self._setup_valid()
        binding_id = state["binding_id"]
        child_id = state["child_id"]
        token = state["token"]

        barrier = threading.Barrier(2)
        results = []
        errors = []
        lock = threading.Lock()
        clients = [TestClient(device_main.app) for _ in range(2)]
        for client in clients:
            self.addCleanup(client.close)

        def worker(client):
            try:
                barrier.wait(timeout=10)
                response = self._put(
                    token,
                    binding_id,
                    child_id,
                    {"enabled": True},
                    client=client,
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
                thread.is_alive(), "concurrent enable worker deadlocked"
            )

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual({entry[0] for entry in results}, {200})
        self.assertEqual(
            {entry[1] for entry in results}, {"no-store"}
        )
        payloads = [entry[2] for entry in results]
        self.assertEqual(payloads[0], payloads[1])
        self.assertIs(payloads[0]["enabled"], True)
        profile_id = payloads[0]["profile_id"]
        self.assertIsInstance(profile_id, str)
        self.assertEqual(str(uuid.UUID(profile_id)), profile_id)
        self.assertEqual(
            self._active_profile_count(binding_id, child_id), 1
        )
        rows = self._profile_rows(binding_id, child_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], profile_id)
        self.assertIsNone(rows[0][4])

    def test_old_profile_rejected_by_reading_events(self):
        state = self._setup_valid()
        binding_id = state["binding_id"]
        child_id = state["child_id"]
        device_id = state["device_id"]
        token = state["token"]

        enabled = self._put(
            token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(enabled.status_code, 200)
        old_profile_id = enabled.json()["profile_id"]

        pack_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO story_packs
                (id, book_id, edition_id, revision, manifest_key)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (pack_id, f"book-{pack_id}", "edition-1", 1, "manifest-key"),
        )

        def started_event(profile_id):
            event_id = str(uuid.uuid4())
            return event_id, {
                "event_id": event_id,
                "session_id": str(uuid.uuid4()),
                "profile_id": profile_id,
                "seq": 1,
                "kind": "started",
                "occurred_at": datetime.now(timezone.utc).isoformat(),
                "payload": {"pack_id": pack_id},
            }

        # The active profile is accepted by reading-event ingestion.
        event_id, event = started_event(old_profile_id)
        accepted = reading_events.receive_batch(
            self.conn,
            device_id,
            [event],
            allow_free_pack=lambda *args: True,
        )
        self.assertEqual(
            accepted, [{"event_id": event_id, "status": "accepted"}]
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events WHERE event_id = %s",
                (event_id,),
            ).fetchone()[0],
            1,
        )

        disabled = self._put(
            token, binding_id, child_id, {"enabled": False}
        )
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(
            disabled.json(), {"enabled": False, "profile_id": None}
        )
        self.assertEqual(
            self._active_profile_count(binding_id, child_id), 0
        )

        # The disabled old profile is rejected by reading events.
        rejected_event_id, rejected_event = started_event(old_profile_id)
        rejected = reading_events.receive_batch(
            self.conn,
            device_id,
            [rejected_event],
            allow_free_pack=lambda *args: True,
        )
        self.assertEqual(
            rejected,
            [{"event_id": rejected_event_id, "status": "forbidden"}],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events WHERE event_id = %s",
                (rejected_event_id,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                """
                SELECT count(*)
                FROM reading_sessions
                WHERE profile_id = %s
                """,
                (old_profile_id,),
            ).fetchone()[0],
            1,
        )

        # Re-enabling creates a new profile; the old id is still rejected.
        re_enabled = self._put(
            token, binding_id, child_id, {"enabled": True}
        )
        self.assertEqual(re_enabled.status_code, 200)
        new_profile_id = re_enabled.json()["profile_id"]
        self.assertNotEqual(new_profile_id, old_profile_id)

        old_event_id, old_event = started_event(old_profile_id)
        old_rejected = reading_events.receive_batch(
            self.conn,
            device_id,
            [old_event],
            allow_free_pack=lambda *args: True,
        )
        self.assertEqual(
            old_rejected,
            [{"event_id": old_event_id, "status": "forbidden"}],
        )

        new_event_id, new_event = started_event(new_profile_id)
        new_accepted = reading_events.receive_batch(
            self.conn,
            device_id,
            [new_event],
            allow_free_pack=lambda *args: True,
        )
        self.assertEqual(
            new_accepted,
            [{"event_id": new_event_id, "status": "accepted"}],
        )

    def test_database_failure_returns_sanitized_503(self):
        state = self._setup_valid()
        secret = "secret database detail password"
        with mock.patch.object(
            profile_routes,
            "set_profile_enabled",
            side_effect=RuntimeError(secret),
        ):
            response = self._put(
                state["token"],
                state["binding_id"],
                state["child_id"],
                {"enabled": True},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn(secret, response.text)
        self.assertNotIn("RuntimeError", response.text)
        self.assertNotIn("Traceback", response.text)
        self.assertEqual(self._profile_rows(), [])


if __name__ == "__main__":
    unittest.main()
