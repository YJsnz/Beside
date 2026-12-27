"""PAIR-03 device unbinding endpoint tests.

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
        from app import main as unbinding_main  # noqa: E402
        from app.catalog import device_grants  # noqa: E402
        from app.devices import credentials as device_credentials  # noqa: E402
        from app.devices import profiles as device_profiles  # noqa: E402
        from app.devices import unbinding  # noqa: E402
        from app.devices import unbinding_routes  # noqa: E402
        from app.devices import wipe_confirmation  # noqa: E402
        from app.pairing import credentials as pairing_credentials  # noqa: E402
        from app.pairing import service as pairing_service  # noqa: E402
        from app.reading import events as reading_events  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        unbinding_main = None
        device_grants = None
        device_credentials = None
        device_profiles = None
        unbinding = None
        unbinding_routes = None
        wipe_confirmation = None
        pairing_credentials = None
        pairing_service = None
        reading_events = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    unbinding_main = None
    device_grants = None
    device_credentials = None
    device_profiles = None
    unbinding = None
    unbinding_routes = None
    wipe_confirmation = None
    pairing_credentials = None
    pairing_service = None
    reading_events = None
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
    "skipping unbinding validation tests",
)
class DeviceUnbindingValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ((*HMAC_ENV_NAMES, "DATABASE_URL"))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        for name in HMAC_ENV_NAMES:
            os.environ.pop(name, None)
        self.client = TestClient(unbinding_main.app)
        self.token = "A" * 43
        self.binding_id = str(uuid.uuid4())

    def _path(self, binding_id=None):
        return f"/v1/bindings/{binding_id or self.binding_id}"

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
            unbinding_routes.psycopg,
            "connect",
            side_effect=AssertionError("auth header must not touch db"),
        ) as connect:
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    response = self.client.request(
                        "DELETE", self._path(), headers=headers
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
            "/v1/bindings/bad%20id",
            f"/v1/bindings/{long_id}",
            "/v1/bindings/bad%09id",
            "/v1/bindings/bad%C3%A9id",
            "/v1/bindings/a%00b",
        )
        with mock.patch.object(
            unbinding_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid path must not touch db"),
        ) as connect:
            for path in bad_paths:
                with self.subTest(path=path):
                    response = self.client.request(
                        "DELETE",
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
            unbinding_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid body must not touch db"),
        ) as connect:
            for body in nonempty_bodies:
                with self.subTest(body=body):
                    response = self.client.request(
                        "DELETE",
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
            oversized = self.client.request(
                "DELETE",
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
        response = self.client.request(
            "DELETE",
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
            unbinding_routes.psycopg,
            "connect",
            side_effect=RuntimeError(secret),
        ):
            response = self.client.request(
                "DELETE",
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

    def test_service_validation_uses_bounded_opaque_profile_id(self):
        self.assertIs(unbinding.validate_id, device_profiles.validate_id)
        for bad in (None, 123, "", "bad id", "x" * 129, "x\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(unbinding.InvalidUnbindingInput):
                    unbinding.unbind_device(None, "account-1", bad)
        with self.assertRaises(unbinding.InvalidUnbindingInput):
            unbinding.unbind_device(None, "bad id", "binding-1")

    def test_registers_exactly_one_unbinding_route_via_openapi(self):
        unbinding_path = "/v1/bindings/{binding_id}"
        openapi_paths = unbinding_main.app.openapi()["paths"]
        matching_paths = [
            path for path in openapi_paths if path == unbinding_path
        ]
        self.assertEqual(len(matching_paths), 1)
        operations = openapi_paths[unbinding_path]
        self.assertEqual(set(operations), {"delete"})


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "BESIDE_TEST_DATABASE_URL is not set; skipping PostgreSQL integration tests",
)
@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping PostgreSQL integration tests",
)
class DeviceUnbindingIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = f"beside_pair03_{uuid.uuid4().hex[:16]}"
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
        self._saved = _save_environ((*HMAC_ENV_NAMES, "DATABASE_URL"))
        self.addCleanup(_restore_environ, self._saved)
        for name in HMAC_ENV_NAMES:
            os.environ.pop(name, None)
        os.environ["PAIRING_CODE_HMAC_KEY"] = TEST_HMAC_KEY
        os.environ["DATABASE_URL"] = self.api_database_url
        self.conn = self._connect(autocommit=True)
        self.addCleanup(self.conn.close)
        self.client = TestClient(unbinding_main.app)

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

    def _create_family(self, label="Unbinding Family"):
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

    def _add_child_access(self, family_id, member_id, child_id):
        self.conn.execute(
            """
            INSERT INTO child_access (member_id, child_id, family_id, role)
            VALUES (%s, %s, %s, 'guardian')
            """,
            (member_id, child_id, family_id),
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
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                account_id,
                credential_id,
                application,
                _token_digest(token),
                now - timedelta(minutes=5),
                now + expires_delta,
                now - timedelta(minutes=1) if revoked else None,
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

    def _create_profile(self, binding_id, child_id, family_id, *, ended_at=None):
        profile_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO device_profiles
                (id, binding_id, child_id, family_id, ended_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (profile_id, binding_id, child_id, family_id, ended_at),
        )
        return profile_id

    def _create_credential(
        self,
        device_id,
        binding_id,
        *,
        token=None,
        revoked_at=None,
    ):
        credential_id = str(uuid.uuid4())
        if token is None:
            token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        self.conn.execute(
            """
            INSERT INTO device_credentials
                (id, device_id, binding_id, token_digest,
                 issued_at, expires_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                credential_id,
                device_id,
                binding_id,
                _token_digest(token),
                now - timedelta(hours=1),
                now + timedelta(days=30),
                revoked_at,
            ),
        )
        return credential_id, token

    def _create_pack(self, pack_id=None):
        if pack_id is None:
            pack_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO story_packs
                (id, book_id, edition_id, revision, manifest_key)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                pack_id,
                f"book-{pack_id}",
                "edition-1",
                1,
                f"manifest-{pack_id}",
            ),
        )
        return pack_id

    def _create_grant(
        self,
        profile_id,
        pack_id,
        *,
        grant_id=None,
        granted_at=None,
        revoked_at=None,
    ):
        if grant_id is None:
            grant_id = str(uuid.uuid4())
        if granted_at is None:
            granted_at = datetime.now(timezone.utc) - timedelta(hours=1)
        self.conn.execute(
            """
            INSERT INTO device_pack_grants
                (id, profile_id, pack_id, granted_at, revoked_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (grant_id, profile_id, pack_id, granted_at, revoked_at),
        )
        return grant_id

    def _create_challenge(
        self,
        device_id,
        *,
        challenge_id=None,
        claimed_by=None,
        consumed_at=None,
        invalidated_at=None,
        created_at=None,
    ):
        if challenge_id is None:
            challenge_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        if created_at is None:
            created_at = now - timedelta(minutes=1)
        self.conn.execute(
            """
            INSERT INTO pairing_challenges
                (id, device_id, code_digest, expires_at, failures,
                 claimed_by, consumed_at, confirmation_token_digest,
                 created_at, invalidated_at)
            VALUES (%s, %s, %s, %s, 0, %s, %s, %s, %s, %s)
            """,
            (
                challenge_id,
                device_id,
                "a" * 64,
                now + timedelta(minutes=2),
                claimed_by,
                consumed_at,
                "b" * 64,
                created_at,
                invalidated_at,
            ),
        )
        return challenge_id

    def _setup_valid(self, *, guardian=False):
        now = datetime.now(timezone.utc)
        account_id = self._create_account()
        family_id = self._create_family()
        member_id = self._add_member(family_id, account_id, is_admin=True)
        child1 = self._create_child(family_id, "Kid One")
        child2 = self._create_child(family_id, "Kid Two")
        if guardian:
            self._add_child_access(family_id, member_id, child1)
            self._add_child_access(family_id, member_id, child2)
        token = self._create_session(account_id, "parent")
        device_id = self._create_device()

        bound_at = now - timedelta(hours=1)
        binding_id = self._create_binding(
            device_id, family_id, bound_at=bound_at
        )
        historical_profile_ended_at = now - timedelta(minutes=30)
        profile_hist = self._create_profile(
            binding_id,
            child1,
            family_id,
            ended_at=historical_profile_ended_at,
        )
        profile_active1 = self._create_profile(
            binding_id, child1, family_id
        )
        profile_active2 = self._create_profile(
            binding_id, child2, family_id
        )

        cred_active1, token_active1 = self._create_credential(
            device_id, binding_id
        )
        cred_active2, token_active2 = self._create_credential(
            device_id, binding_id
        )
        historical_credential_revoked_at = now - timedelta(minutes=30)
        cred_hist, token_hist = self._create_credential(
            device_id,
            binding_id,
            revoked_at=historical_credential_revoked_at,
        )

        old_binding_ended_at = now - timedelta(hours=2)
        old_binding = self._create_binding(
            device_id,
            family_id,
            bound_at=now - timedelta(hours=3),
            ended_at=old_binding_ended_at,
        )
        old_profile = self._create_profile(
            old_binding, child1, family_id, ended_at=None
        )
        old_cred, _ = self._create_credential(
            device_id, old_binding, revoked_at=None
        )

        pack1 = self._create_pack()
        pack2 = self._create_pack()
        grant_active1 = self._create_grant(
            profile_active1, pack1, granted_at=now - timedelta(hours=1)
        )
        grant_active_on_hist_profile = self._create_grant(
            profile_hist, pack2, granted_at=now - timedelta(hours=1)
        )
        historical_grant_revoked_at = now - timedelta(minutes=30)
        grant_hist = self._create_grant(
            profile_active1,
            pack2,
            granted_at=now - timedelta(hours=2),
            revoked_at=historical_grant_revoked_at,
        )
        grant_old = self._create_grant(
            old_profile, pack1, granted_at=now - timedelta(hours=2)
        )

        challenge_live = self._create_challenge(
            device_id,
            created_at=now - timedelta(minutes=1),
        )
        challenge_consumed = self._create_challenge(
            device_id,
            claimed_by=member_id,
            consumed_at=now - timedelta(hours=2),
            created_at=now - timedelta(hours=3),
        )
        historical_challenge_invalidated_at = now - timedelta(hours=3)
        challenge_invalidated = self._create_challenge(
            device_id,
            invalidated_at=historical_challenge_invalidated_at,
            created_at=now - timedelta(hours=4),
        )
        self.conn.execute(
            """
            INSERT INTO pairing_confirmations
                (challenge_id, binding_id, credential_id, created_at)
            VALUES (%s, %s, %s, %s)
            """,
            (
                challenge_consumed,
                binding_id,
                cred_active1,
                now - timedelta(hours=2),
            ),
        )

        return {
            "account_id": account_id,
            "family_id": family_id,
            "member_id": member_id,
            "child1": child1,
            "child2": child2,
            "token": token,
            "device_id": device_id,
            "binding_id": binding_id,
            "bound_at": bound_at,
            "profile_hist": profile_hist,
            "profile_active1": profile_active1,
            "profile_active2": profile_active2,
            "historical_profile_ended_at": historical_profile_ended_at,
            "cred_active1": cred_active1,
            "token_active1": token_active1,
            "cred_active2": cred_active2,
            "token_active2": token_active2,
            "cred_hist": cred_hist,
            "token_hist": token_hist,
            "historical_credential_revoked_at": (
                historical_credential_revoked_at
            ),
            "old_binding": old_binding,
            "old_binding_ended_at": old_binding_ended_at,
            "old_profile": old_profile,
            "old_cred": old_cred,
            "pack1": pack1,
            "pack2": pack2,
            "grant_active1": grant_active1,
            "grant_active_on_hist_profile": grant_active_on_hist_profile,
            "grant_hist": grant_hist,
            "historical_grant_revoked_at": historical_grant_revoked_at,
            "grant_old": grant_old,
            "challenge_live": challenge_live,
            "challenge_consumed": challenge_consumed,
            "challenge_invalidated": challenge_invalidated,
            "historical_challenge_invalidated_at": (
                historical_challenge_invalidated_at
            ),
        }

    def _path(self, binding_id):
        return f"/v1/bindings/{binding_id}"

    def _delete(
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
            return client.request(
                "DELETE", self._path(binding_id), headers=headers
            )
        headers["Content-Type"] = "application/json"
        return client.request(
            "DELETE",
            self._path(binding_id),
            content=body,
            headers=headers,
        )

    def _put_profile(self, token, binding_id, child_id, enabled):
        return self.client.put(
            f"/v1/bindings/{binding_id}/profiles/{child_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={"enabled": enabled},
        )

    def _snapshot(self, state):
        device_id = state["device_id"]
        binding_id = state["binding_id"]
        return {
            "device_state": self.conn.execute(
                "SELECT state FROM devices WHERE id = %s", (device_id,)
            ).fetchone()[0],
            "binding": self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (binding_id,),
            ).fetchone()[0],
            "profiles": self.conn.execute(
                """
                SELECT id, ended_at
                FROM device_profiles
                WHERE binding_id = %s
                ORDER BY id
                """,
                (binding_id,),
            ).fetchall(),
            "credentials": self.conn.execute(
                """
                SELECT id, revoked_at
                FROM device_credentials
                WHERE binding_id = %s
                ORDER BY id
                """,
                (binding_id,),
            ).fetchall(),
            "grants": self.conn.execute(
                """
                SELECT g.id, g.revoked_at
                FROM device_pack_grants AS g
                JOIN device_profiles AS p ON p.id = g.profile_id
                WHERE p.binding_id = %s
                ORDER BY g.id
                """,
                (binding_id,),
            ).fetchall(),
            "challenges": self.conn.execute(
                """
                SELECT id, consumed_at, invalidated_at
                FROM pairing_challenges
                WHERE device_id = %s
                ORDER BY id
                """,
                (device_id,),
            ).fetchall(),
            "old_binding_ended_at": self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (state["old_binding"],),
            ).fetchone()[0],
            "old_cred_revoked_at": self.conn.execute(
                "SELECT revoked_at FROM device_credentials WHERE id = %s",
                (state["old_cred"],),
            ).fetchone()[0],
            "confirmations_count": self.conn.execute(
                "SELECT count(*) FROM pairing_confirmations"
            ).fetchone()[0],
            "counts": {
                table: self.conn.execute(
                    f"SELECT count(*) FROM {table}"
                ).fetchone()[0]
                for table in (
                    "device_bindings",
                    "device_profiles",
                    "device_credentials",
                    "device_pack_grants",
                    "pairing_challenges",
                    "pairing_confirmations",
                )
            },
        }

    def test_unauthorized_and_cross_family_rejected_without_changes(self):
        state = self._setup_valid(guardian=False)
        binding_id = state["binding_id"]
        before = self._snapshot(state)

        # Teacher sessions are never accepted by this parent endpoint.
        teacher_account = self._create_account()
        teacher_token = self._create_session(teacher_account, "teacher")
        response = self._delete(teacher_token, binding_id)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.json(), {"detail": "unauthorized"})

        # A parent admin from another family is forbidden.
        other_account = self._create_account()
        other_family = self._create_family("Other Family")
        self._add_member(other_family, other_account, is_admin=True)
        other_token = self._create_session(other_account, "parent")
        response = self._delete(other_token, binding_id)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.json(), {"detail": "forbidden"})
        self.assertNotIn(state["family_id"], response.text)

        # A parent with an account but no membership in the binding family.
        outsider_account = self._create_account()
        outsider_token = self._create_session(outsider_account, "parent")
        response = self._delete(outsider_token, binding_id)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.json(), {"detail": "forbidden"})

        # An active member without administrator rights is forbidden.
        non_admin_account = self._create_account()
        self._add_member(
            state["family_id"], non_admin_account, is_admin=False
        )
        non_admin_token = self._create_session(
            non_admin_account, "parent"
        )
        response = self._delete(non_admin_token, binding_id)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.json(), {"detail": "forbidden"})

        # Unknown binding is not found.
        response = self._delete(state["token"], str(uuid.uuid4()))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(response.json(), {"detail": "not found"})

        self.assertEqual(self._snapshot(state), before)

        # Revoked, expired and disabled-account sessions are unauthorized.
        for mutation in ("revoked", "expired", "disabled"):
            with self.subTest(mutation=mutation):
                fresh = self._setup_valid(guardian=False)
                fresh_before = self._snapshot(fresh)
                if mutation == "revoked":
                    self.conn.execute(
                        "UPDATE app_sessions SET revoked_at = clock_timestamp() "
                        "WHERE token_digest = %s",
                        (_token_digest(fresh["token"]),),
                    )
                elif mutation == "expired":
                    self.conn.execute(
                        "UPDATE app_sessions "
                        "SET expires_at = clock_timestamp() - interval '1 second' "
                        "WHERE token_digest = %s",
                        (_token_digest(fresh["token"]),),
                    )
                else:
                    self.conn.execute(
                        "UPDATE accounts "
                        "SET disabled_at = clock_timestamp() "
                        "WHERE id = %s",
                        (fresh["account_id"],),
                    )
                response = self._delete(fresh["token"], fresh["binding_id"])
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
                self.assertEqual(self._snapshot(fresh), fresh_before)

        # Admin membership ended or demoted is forbidden.
        for mutation in ("ended", "demoted"):
            with self.subTest(mutation=mutation):
                fresh = self._setup_valid(guardian=False)
                fresh_before = self._snapshot(fresh)
                if mutation == "ended":
                    self.conn.execute(
                        "UPDATE family_members "
                        "SET ended_at = clock_timestamp() "
                        "WHERE id = %s",
                        (fresh["member_id"],),
                    )
                else:
                    self.conn.execute(
                        "UPDATE family_members SET is_admin = false "
                        "WHERE id = %s",
                        (fresh["member_id"],),
                    )
                response = self._delete(fresh["token"], fresh["binding_id"])
                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertEqual(
                    response.json(), {"detail": "forbidden"}
                )
                self.assertEqual(self._snapshot(fresh), fresh_before)

        # A bound device that is not ready is a conflict with no changes.
        fresh = self._setup_valid(guardian=False)
        self.conn.execute(
            "UPDATE devices SET state = 'lost' WHERE id = %s",
            (fresh["device_id"],),
        )
        fresh_before = self._snapshot(fresh)
        response = self._delete(fresh["token"], fresh["binding_id"])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(
            response.json(), {"detail": "device not ready"}
        )
        self.assertEqual(self._snapshot(fresh), fresh_before)

    def test_valid_unbind_updates_only_active_state_and_preserves_history(self):
        state = self._setup_valid(guardian=False)
        binding_id = state["binding_id"]
        device_id = state["device_id"]
        before_clock = self.conn.execute(
            "SELECT clock_timestamp()"
        ).fetchone()[0]
        response = self._delete(state["token"], binding_id)
        after_clock = self.conn.execute(
            "SELECT clock_timestamp()"
        ).fetchone()[0]

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(
            response.json(),
            {"binding_id": binding_id, "state": "wipe_pending"},
        )

        device_state = self.conn.execute(
            "SELECT state FROM devices WHERE id = %s", (device_id,)
        ).fetchone()[0]
        self.assertEqual(device_state, "wipe_pending")

        binding_row = self.conn.execute(
            "SELECT bound_at, ended_at FROM device_bindings WHERE id = %s",
            (binding_id,),
        ).fetchone()
        bound_at, ended_at = binding_row
        self.assertIsNotNone(ended_at)
        self.assertGreaterEqual(ended_at, bound_at)
        self.assertGreaterEqual(ended_at, before_clock)
        self.assertLessEqual(ended_at, after_clock)

        # All active profiles ended at the same database wall-clock instant;
        # the historical ended profile is unchanged.
        rows = dict(
            self.conn.execute(
                """
                SELECT id, ended_at
                FROM device_profiles
                WHERE binding_id = %s
                """,
                (binding_id,),
            ).fetchall()
        )
        self.assertEqual(rows[state["profile_active1"]], ended_at)
        self.assertEqual(rows[state["profile_active2"]], ended_at)
        self.assertEqual(
            rows[state["profile_hist"]],
            state["historical_profile_ended_at"],
        )
        active_profiles = self.conn.execute(
            """
            SELECT count(*)
            FROM device_profiles
            WHERE binding_id = %s AND ended_at IS NULL
            """,
            (binding_id,),
        ).fetchone()[0]
        self.assertEqual(active_profiles, 0)

        cred_rows = dict(
            self.conn.execute(
                """
                SELECT id, revoked_at
                FROM device_credentials
                WHERE binding_id = %s
                """,
                (binding_id,),
            ).fetchall()
        )
        self.assertEqual(cred_rows[state["cred_active1"]], ended_at)
        self.assertEqual(cred_rows[state["cred_active2"]], ended_at)
        self.assertEqual(
            cred_rows[state["cred_hist"]],
            state["historical_credential_revoked_at"],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT revoked_at FROM device_credentials WHERE id = %s",
                (state["old_cred"],),
            ).fetchone()[0],
            None,
        )

        # Grants on all profiles of this binding are revoked; historical
        # revoked grants and another binding's grants are untouched.
        grant_rows = dict(
            self.conn.execute(
                """
                SELECT g.id, g.revoked_at
                FROM device_pack_grants AS g
                JOIN device_profiles AS p ON p.id = g.profile_id
                WHERE p.binding_id = %s
                """,
                (binding_id,),
            ).fetchall()
        )
        self.assertEqual(grant_rows[state["grant_active1"]], ended_at)
        self.assertEqual(
            grant_rows[state["grant_active_on_hist_profile"]], ended_at
        )
        self.assertEqual(
            grant_rows[state["grant_hist"]],
            state["historical_grant_revoked_at"],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT revoked_at FROM device_pack_grants WHERE id = %s",
                (state["grant_old"],),
            ).fetchone()[0],
            None,
        )

        # Only the outstanding challenge is invalidated; consumed and
        # previously invalidated challenges are unchanged.
        challenge_rows = {
            row[0]: (row[1], row[2])
            for row in self.conn.execute(
                """
                SELECT id, consumed_at, invalidated_at
                FROM pairing_challenges
                WHERE device_id = %s
                """,
                (device_id,),
            ).fetchall()
        }
        self.assertEqual(
            challenge_rows[state["challenge_live"]][1], ended_at
        )
        self.assertIsNone(challenge_rows[state["challenge_live"]][0])
        self.assertEqual(
            challenge_rows[state["challenge_consumed"]][1], None
        )
        self.assertIsNotNone(
            challenge_rows[state["challenge_consumed"]][0]
        )
        self.assertEqual(
            challenge_rows[state["challenge_invalidated"]][1],
            state["historical_challenge_invalidated_at"],
        )
        self.assertIsNone(
            challenge_rows[state["challenge_invalidated"]][0]
        )

        # No history is deleted or rewritten.
        self.assertEqual(
            self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (state["old_binding"],),
            ).fetchone()[0],
            state["old_binding_ended_at"],
        )
        self.assertIsNone(
            self.conn.execute(
                "SELECT ended_at FROM device_profiles WHERE id = %s",
                (state["old_profile"],),
            ).fetchone()[0]
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM pairing_confirmations"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT id, device_id, family_id, bound_at, ended_at "
                "FROM device_bindings WHERE id = %s",
                (binding_id,),
            ).fetchone(),
            (binding_id, device_id, state["family_id"], bound_at, ended_at),
        )

    def test_old_credential_profile_events_and_grants_are_rejected(self):
        state = self._setup_valid(guardian=True)
        binding_id = state["binding_id"]
        device_id = state["device_id"]

        # Before unbinding the active profile is usable and the free-pack
        # grant authorizes the profile/pack pair.
        before_profile = self._put_profile(
            state["token"], binding_id, state["child1"], True
        )
        self.assertEqual(before_profile.status_code, 200)
        self.assertEqual(
            before_profile.json()["profile_id"], state["profile_active1"]
        )
        self.assertTrue(
            device_grants.check_device_pack_grant(
                self.conn,
                device_id,
                state["profile_active1"],
                state["pack1"],
            )
        )

        session_id = str(uuid.uuid4())
        accepted_event_id = str(uuid.uuid4())
        accepted_event = {
            "event_id": accepted_event_id,
            "session_id": session_id,
            "profile_id": state["profile_active1"],
            "seq": 1,
            "kind": "started",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "payload": {"pack_id": state["pack1"]},
        }
        accepted = reading_events.receive_batch(
            self.conn,
            device_id,
            [accepted_event],
            allow_free_pack=device_grants.check_device_pack_grant,
            credential_id=state["cred_active1"],
        )
        self.assertEqual(
            accepted,
            [{"event_id": accepted_event_id, "status": "accepted"}],
        )

        response = self._delete(state["token"], binding_id)
        self.assertEqual(response.status_code, 200)

        # Old device credentials no longer authenticate.
        self.assertIsNone(
            device_credentials.authenticate_device(
                self.conn, state["token_active1"]
            )
        )
        self.assertIsNone(
            device_credentials.authenticate_device(
                self.conn, state["token_active2"]
            )
        )
        self.assertIsNone(
            device_credentials.authenticate_device(
                self.conn, state["token_hist"]
            )
        )

        # Revoked profile pack grants no longer authorize.
        for profile_id, pack_id in (
            (state["profile_active1"], state["pack1"]),
            (state["profile_hist"], state["pack2"]),
        ):
            self.assertFalse(
                device_grants.check_device_pack_grant(
                    self.conn, device_id, profile_id, pack_id
                )
            )

        # The old profile cannot be enabled again after unbinding.
        after_profile = self._put_profile(
            state["token"], binding_id, state["child1"], True
        )
        self.assertEqual(after_profile.status_code, 403)
        self.assertEqual(
            after_profile.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(after_profile.json(), {"detail": "forbidden"})

        # Old profile events are rejected and existing history is untouched.
        rejected_event_id = str(uuid.uuid4())
        rejected_event = {
            "event_id": rejected_event_id,
            "session_id": session_id,
            "profile_id": state["profile_active1"],
            "seq": 2,
            "kind": "progress",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "payload": {
                "segment_id": "segment-1",
                "offset_ms": 10,
                "effective_ms": 10,
            },
        }
        rejected = reading_events.receive_batch(
            self.conn,
            device_id,
            [rejected_event],
            allow_free_pack=device_grants.check_device_pack_grant,
            credential_id=state["cred_active1"],
        )
        self.assertEqual(
            rejected,
            [{"event_id": rejected_event_id, "status": "forbidden"}],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events WHERE event_id = %s",
                (accepted_event_id,),
            ).fetchone()[0],
            1,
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
                "SELECT count(*) FROM reading_sessions WHERE id = %s",
                (session_id,),
            ).fetchone()[0],
            1,
        )

    def test_no_new_pairing_or_confirmation_while_wipe_pending(self):
        state = self._setup_valid(guardian=False)
        device_id = state["device_id"]
        factory_token = pairing_service.issue_factory_credential(
            self.conn, device_id
        )
        response = self._delete(state["token"], state["binding_id"])
        self.assertEqual(response.status_code, 200)

        # Existing device pairing issuance rejects the wipe_pending device.
        issued = self.client.post(
            "/v1/pairings",
            headers={"Authorization": f"Bearer {factory_token}"},
        )
        self.assertEqual(issued.status_code, 409)
        self.assertEqual(issued.headers.get("cache-control"), "no-store")
        self.assertEqual(issued.json(), {"detail": "device not pairable"})

        with self.assertRaises(pairing_service.DeviceNotPairable):
            pairing_service.issue_pairing_challenge(self.conn, device_id)

        with self.assertRaises(pairing_service.DeviceNotPairable):
            pairing_service.claim_pairing_code(
                self.conn,
                device_id,
                "01234567",
                state["member_id"],
            )

        # Confirmation also rejects before consuming its challenge.
        with self.assertRaises(pairing_service.DeviceNotPairable):
            pairing_service.confirm_pairing_challenge(
                self.conn,
                device_id,
                state["challenge_consumed"],
                "A" * 43,
            )

    def test_repeat_unbind_and_ended_binding_with_subsequent_binding(self):
        state = self._setup_valid(guardian=False)
        binding_id = state["binding_id"]
        device_id = state["device_id"]

        first = self._delete(state["token"], binding_id)
        self.assertEqual(first.status_code, 200)
        first_snapshot = self._snapshot(state)

        # Repeating the unbind conflicts and modifies nothing.
        repeat = self._delete(state["token"], binding_id)
        self.assertEqual(repeat.status_code, 409)
        self.assertEqual(repeat.headers.get("cache-control"), "no-store")
        self.assertEqual(repeat.json(), {"detail": "binding ended"})
        self.assertEqual(self._snapshot(state), first_snapshot)

        # Complete the PAIR-04 wipe confirmation so the device is validly
        # ready for a later recovery/new binding.  Ensure the ended old
        # binding is still rejected without touching the subsequent active
        # binding.
        factory_token = pairing_service.issue_factory_credential(
            self.conn, device_id
        )
        factory_principal = (
            pairing_credentials.authenticate_factory_credential(
                self.conn, factory_token
            )
        )
        self.assertIsNotNone(factory_principal)
        wipe_confirmation.confirm_device_wipe(
            self.conn,
            device_id,
            factory_principal.credential_id,
            binding_id,
        )
        now = datetime.now(timezone.utc)
        subsequent_binding = self._create_binding(
            device_id,
            state["family_id"],
            bound_at=now,
        )
        subsequent_profile = self._create_profile(
            subsequent_binding, state["child1"], state["family_id"]
        )
        subsequent_cred, _ = self._create_credential(
            device_id, subsequent_binding
        )
        subsequent_grant = self._create_grant(
            subsequent_profile, state["pack1"], granted_at=now
        )
        subsequent_challenge = self._create_challenge(
            device_id, created_at=now
        )

        rejected = self._delete(state["token"], binding_id)
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.headers.get("cache-control"), "no-store")
        self.assertEqual(rejected.json(), {"detail": "binding ended"})

        self.assertEqual(
            self.conn.execute(
                "SELECT state FROM devices WHERE id = %s", (device_id,)
            ).fetchone()[0],
            "ready",
        )
        self.assertIsNone(
            self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (subsequent_binding,),
            ).fetchone()[0]
        )
        self.assertIsNone(
            self.conn.execute(
                "SELECT ended_at FROM device_profiles WHERE id = %s",
                (subsequent_profile,),
            ).fetchone()[0]
        )
        self.assertIsNone(
            self.conn.execute(
                "SELECT revoked_at FROM device_credentials WHERE id = %s",
                (subsequent_cred,),
            ).fetchone()[0]
        )
        self.assertIsNone(
            self.conn.execute(
                "SELECT revoked_at FROM device_pack_grants WHERE id = %s",
                (subsequent_grant,),
            ).fetchone()[0]
        )
        self.assertIsNone(
            self.conn.execute(
                "SELECT invalidated_at FROM pairing_challenges WHERE id = %s",
                (subsequent_challenge,),
            ).fetchone()[0]
        )

        # The subsequent binding itself can still be validly unbound.
        second = self._delete(state["token"], subsequent_binding)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(
            second.json(),
            {
                "binding_id": subsequent_binding,
                "state": "wipe_pending",
            },
        )

    def test_concurrent_unbind_has_single_winner_and_one_conflict(self):
        state = self._setup_valid(guardian=False)
        binding_id = state["binding_id"]
        device_id = state["device_id"]

        barrier = threading.Barrier(2)
        results = []
        errors = []
        lock = threading.Lock()
        clients = [TestClient(unbinding_main.app) for _ in range(2)]
        for client in clients:
            self.addCleanup(client.close)

        def worker(client):
            try:
                barrier.wait(timeout=10)
                response = self._delete(
                    state["token"], binding_id, client=client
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
                thread.is_alive(), "concurrent unbind worker deadlocked"
            )

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(
            sorted(entry[0] for entry in results), [200, 409]
        )
        self.assertEqual(
            {entry[1] for entry in results}, {"no-store"}
        )
        winner = [entry for entry in results if entry[0] == 200]
        loser = [entry for entry in results if entry[0] == 409]
        self.assertEqual(len(winner), 1)
        self.assertEqual(len(loser), 1)
        self.assertEqual(
            winner[0][2],
            {"binding_id": binding_id, "state": "wipe_pending"},
        )
        self.assertEqual(loser[0][2], {"detail": "binding ended"})

        self.assertEqual(
            self.conn.execute(
                "SELECT state FROM devices WHERE id = %s", (device_id,)
            ).fetchone()[0],
            "wipe_pending",
        )
        self.assertIsNotNone(
            self.conn.execute(
                "SELECT ended_at FROM device_bindings WHERE id = %s",
                (binding_id,),
            ).fetchone()[0]
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_profiles "
                "WHERE binding_id = %s AND ended_at IS NULL",
                (binding_id,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_credentials "
                "WHERE binding_id = %s AND revoked_at IS NULL",
                (binding_id,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                """
                SELECT count(*)
                FROM device_pack_grants AS g
                JOIN device_profiles AS p ON p.id = g.profile_id
                WHERE p.binding_id = %s AND g.revoked_at IS NULL
                """,
                (binding_id,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                """
                SELECT count(*)
                FROM pairing_challenges
                WHERE device_id = %s
                  AND invalidated_at IS NULL
                  AND consumed_at IS NULL
                """,
                (device_id,),
            ).fetchone()[0],
            0,
        )

    def test_mid_transaction_failure_rolls_back_all_updates(self):
        state = self._setup_valid(guardian=False)
        binding_id = state["binding_id"]
        before = self._snapshot(state)
        secret_message = "injected unbind failure secret"
        self.conn.execute(
            """
            CREATE OR REPLACE FUNCTION beside_test_fail_grant_update()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION '%s';
            END $$;
            """
            % secret_message
        )
        self.conn.execute(
            """
            CREATE TRIGGER beside_test_fail_grant_update
            BEFORE UPDATE ON device_pack_grants
            FOR EACH ROW EXECUTE FUNCTION beside_test_fail_grant_update()
            """
        )
        try:
            response = self._delete(state["token"], binding_id)
        finally:
            self.conn.execute(
                "DROP TRIGGER IF EXISTS beside_test_fail_grant_update "
                "ON device_pack_grants"
            )
            self.conn.execute(
                "DROP FUNCTION IF EXISTS beside_test_fail_grant_update()"
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn(secret_message, response.text)
        self.assertNotIn("Traceback", response.text)
        self.assertEqual(self._snapshot(state), before)


if __name__ == "__main__":
    unittest.main()
