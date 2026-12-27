"""PAIR-01 pairing claim and device confirmation tests.

Non-database crypto/validation/route tests run without a database.  Integration
tests run only when BESIDE_TEST_DATABASE_URL is set, using a fresh isolated
PostgreSQL schema with migrations 001 through 009 applied.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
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
        from app import main as pairing_main  # noqa: E402
        from app.devices import credentials as device_credentials  # noqa: E402
        from app.pairing import credentials as pairing_credentials  # noqa: E402
        from app.pairing import routes as pairing_routes  # noqa: E402
        from app.pairing import service as pairing_service  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        pairing_main = None
        device_credentials = None
        pairing_credentials = None
        pairing_routes = None
        pairing_service = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    pairing_main = None
    device_credentials = None
    pairing_credentials = None
    pairing_routes = None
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
    "skipping non-database pairing confirmation tests",
)
class PairingConfirmationValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ((*HMAC_ENV_NAMES, "DATABASE_URL"))
        self.addCleanup(_restore_environ, self._saved)

    def test_derive_device_token_is_deterministic_hmac_base64url(self):
        token = "A" * 43
        other_token = "B" * 43
        challenge_id = str(uuid.uuid4())
        other_challenge = str(uuid.uuid4())

        derived = pairing_service.derive_device_token(
            token, challenge_id
        )
        self.assertRegex(derived, r"^[A-Za-z0-9_-]{43}$")
        expected_digest = hmac.new(
            token.encode("ascii"),
            pairing_service.DEVICE_TOKEN_PURPOSE.encode("ascii")
            + b"\x00"
            + challenge_id.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        expected = (
            base64.urlsafe_b64encode(expected_digest)
            .rstrip(b"=")
            .decode("ascii")
        )
        self.assertEqual(derived, expected)
        self.assertEqual(len(derived), 43)

        self.assertEqual(
            derived,
            pairing_service.derive_device_token(token, challenge_id),
        )
        self.assertNotEqual(
            derived,
            pairing_service.derive_device_token(token, other_challenge),
        )
        self.assertNotEqual(
            derived,
            pairing_service.derive_device_token(other_token, challenge_id),
        )
        self.assertEqual(
            pairing_service.compute_device_token_digest(derived),
            hashlib.sha256(derived.encode("ascii")).hexdigest(),
        )

    def test_confirmation_token_validation_is_strict(self):
        valid = "A" * 43
        self.assertEqual(
            pairing_service.validate_confirmation_token(valid), valid
        )
        for bad in (
            None,
            123,
            "",
            "short",
            "A" * 42,
            "A" * 44,
            "A" * 43 + "\n",
            "!" * 43,
            "A" * 42 + "=",
            "１２３４５６７８" * 5,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(pairing_service.InvalidPairingInput):
                    pairing_service.validate_confirmation_token(bad)
                with self.assertRaises(pairing_service.InvalidPairingInput):
                    pairing_service.derive_device_token(bad, "challenge-1")

    def test_derive_rejects_invalid_challenge_id_and_digest_input(self):
        for bad in (None, 123, "", "bad id", "x" * 129, "x\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(pairing_service.InvalidPairingInput):
                    pairing_service.derive_device_token("A" * 43, bad)
        with self.assertRaises(pairing_service.InvalidPairingInput):
            pairing_service.compute_device_token_digest(123)
        with self.assertRaises(pairing_service.InvalidPairingInput):
            pairing_service.compute_device_token_digest("x" * 1025)


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping route validation tests",
)
class PairingConfirmationRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ((*HMAC_ENV_NAMES, "DATABASE_URL"))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        for name in HMAC_ENV_NAMES:
            os.environ.pop(name, None)
        self.client = TestClient(pairing_main.app)
        self.token = "A" * 43

    def test_claim_missing_or_malformed_bearer_returns_401_without_db(self):
        bad_headers = (
            {},
            {"Authorization": ""},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer a b"},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer    "},
            {"Authorization": "Bearer short"},
            {"Authorization": "Bearer " + "!" * 43},
        )
        body = {
            "family_id": str(uuid.uuid4()),
            "device_id": str(uuid.uuid4()),
            "code": "01234567",
        }
        with mock.patch.object(
            pairing_routes.psycopg,
            "connect",
            side_effect=AssertionError("auth header must not touch db"),
        ) as connect:
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    response = self.client.post(
                        "/v1/pairings/claim",
                        headers=headers,
                        json=body,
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

    def test_claim_missing_or_weak_hmac_key_returns_503_without_db(self):
        weak_settings = (None, "", "   ", "too-short", "y" * 31)
        body = {
            "family_id": str(uuid.uuid4()),
            "device_id": str(uuid.uuid4()),
            "code": "01234567",
        }
        with mock.patch.object(
            pairing_routes.psycopg,
            "connect",
            side_effect=AssertionError("missing key must not touch db"),
        ) as connect:
            for value in weak_settings:
                with self.subTest(value=value):
                    if value is None:
                        os.environ.pop("PAIRING_CODE_HMAC_KEY", None)
                    else:
                        os.environ["PAIRING_CODE_HMAC_KEY"] = value
                    response = self.client.post(
                        "/v1/pairings/claim",
                        headers={"Authorization": f"Bearer {self.token}"},
                        json=body,
                    )
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(
                        response.headers.get("cache-control"), "no-store"
                    )
                    self.assertEqual(
                        response.json(), {"detail": "service unavailable"}
                    )
                    self.assertNotIn("PAIRING_CODE_HMAC_KEY", response.text)
                    if value and value.strip():
                        self.assertNotIn(value, response.text)
            connect.assert_not_called()

    def test_claim_malformed_or_oversized_body_returns_400_413_without_db(self):
        os.environ["PAIRING_CODE_HMAC_KEY"] = TEST_HMAC_KEY
        malformed_bodies = (
            b"",
            b" ",
            b"{",
            b"[]",
            b"null",
            b"123",
            b'{"device_id":"x"}',
            b'{"family_id":"f","device_id":"d","code":"01234567","x":1}',
            b'{"family_id":"f","device_id":"d","code":"01234567",'
            b'"family_id":"g"}',
            b'{"family_id":"f","device_id":"d","code":12345678}',
            b'{"family_id":"f","device_id":"d","code":"1234567"}',
            b'{"family_id":"f","device_id":"d","code":"1234567a"}',
            b'{"family_id":"bad id","device_id":"d","code":"01234567"}',
            b'{"family_id":"f","device_id":"d","code":"01234567","x":NaN}',
        )
        with mock.patch.object(
            pairing_routes.psycopg,
            "connect",
            side_effect=AssertionError("malformed body must not touch db"),
        ) as connect:
            for body in malformed_bodies:
                with self.subTest(body=body):
                    response = self.client.post(
                        "/v1/pairings/claim",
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
                "/v1/pairings/claim",
                content=b"{" + b"x" * 4000 + b"}",
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(oversized.status_code, 413)
            self.assertEqual(
                oversized.headers.get("cache-control"), "no-store"
            )
            connect.assert_not_called()

    def test_claim_missing_database_url_returns_503(self):
        os.environ["PAIRING_CODE_HMAC_KEY"] = TEST_HMAC_KEY
        response = self.client.post(
            "/v1/pairings/claim",
            headers={"Authorization": f"Bearer {self.token}"},
            json={
                "family_id": str(uuid.uuid4()),
                "device_id": str(uuid.uuid4()),
                "code": "01234567",
            },
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn("DATABASE_URL", response.text)

    def test_confirm_missing_or_malformed_bearer_returns_401_without_db(self):
        challenge_id = str(uuid.uuid4())
        bad_headers = (
            {},
            {"Authorization": ""},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer a b"},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer short"},
            {"Authorization": "Bearer " + "!" * 43},
        )
        with mock.patch.object(
            pairing_routes.psycopg,
            "connect",
            side_effect=AssertionError("auth header must not touch db"),
        ) as connect:
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    response = self.client.post(
                        f"/v1/pairings/{challenge_id}/confirm",
                        headers=headers,
                        json={"confirmation_token": "A" * 43},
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

    def test_confirm_malformed_or_oversized_body_returns_400_413_without_db(self):
        challenge_id = str(uuid.uuid4())
        malformed_bodies = (
            b"",
            b" ",
            b"{",
            b"[]",
            b"null",
            b"123",
            b"{}",
            b'{"token":"' + b"A" * 43 + b'"}',
            b'{"confirmation_token":"' + b"A" * 43 + b'","x":1}',
            b'{"confirmation_token":"' + b"A" * 42 + b'"}',
            b'{"confirmation_token":"' + b"A" * 44 + b'"}',
            b'{"confirmation_token":123}',
            b'{"confirmation_token":"' + b"A" * 43 + b'\\n"}',
            b'{"confirmation_token":"' + b"A" * 43 + b'","confirmation_token":"'
            + b"A" * 43 + b'"}',
        )
        with mock.patch.object(
            pairing_routes.psycopg,
            "connect",
            side_effect=AssertionError("malformed body must not touch db"),
        ) as connect:
            for body in malformed_bodies:
                with self.subTest(body=body):
                    response = self.client.post(
                        f"/v1/pairings/{challenge_id}/confirm",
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
                f"/v1/pairings/{challenge_id}/confirm",
                content=b"{" + b"x" * 4000 + b"}",
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(oversized.status_code, 413)
            self.assertEqual(
                oversized.headers.get("cache-control"), "no-store"
            )
            connect.assert_not_called()

    def test_confirm_invalid_challenge_id_returns_400_without_db(self):
        with mock.patch.object(
            pairing_routes.psycopg,
            "connect",
            side_effect=AssertionError("invalid path must not touch db"),
        ) as connect:
            response = self.client.post(
                "/v1/pairings/bad%20id/confirm",
                headers={"Authorization": f"Bearer {self.token}"},
                json={"confirmation_token": "A" * 43},
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(
                response.headers.get("cache-control"), "no-store"
            )
            self.assertEqual(
                response.json(), {"detail": "invalid request"}
            )
            connect.assert_not_called()

    def test_confirm_missing_database_url_returns_503(self):
        response = self.client.post(
            f"/v1/pairings/{uuid.uuid4()}/confirm",
            headers={"Authorization": f"Bearer {self.token}"},
            json={"confirmation_token": "A" * 43},
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn("DATABASE_URL", response.text)


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "BESIDE_TEST_DATABASE_URL is not set; skipping PostgreSQL integration tests",
)
@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping PostgreSQL integration tests",
)
class PairingConfirmationIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = f"beside_pair01_{uuid.uuid4().hex[:16]}"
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
        self.client = TestClient(pairing_main.app)
        self.observer = self._connect(autocommit=True)
        self.addCleanup(self.observer.close)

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

    def _create_device(self, *, state="ready", bootstrap_ref=None):
        device_id = str(uuid.uuid4())
        if bootstrap_ref is None:
            bootstrap_ref = f"boot-{uuid.uuid4().hex}"
        self.conn.execute(
            """
            INSERT INTO devices (id, bootstrap_ref, state)
            VALUES (%s, %s, %s)
            """,
            (device_id, bootstrap_ref, state),
        )
        return device_id

    def _issue_factory_credential(self, device_id, **kwargs):
        return pairing_service.issue_factory_credential(
            self.conn, device_id, **kwargs
        )

    def _create_session(
        self,
        account_id,
        application="parent",
        *,
        token=None,
        expires_delta=timedelta(hours=1),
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
            (
                credential_id,
                account_id,
                bytes(16),
                bytes(32),
            ),
        )
        now = datetime.now(timezone.utc)
        self.conn.execute(
            """
            INSERT INTO app_sessions
                (id, account_id, password_credential_id, application,
                 token_digest, issued_at, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                str(uuid.uuid4()),
                account_id,
                credential_id,
                application,
                _token_digest(token),
                now,
                now + expires_delta,
            ),
        )
        return token

    def _create_parent_admin(
        self,
        *,
        disabled=False,
        ended=False,
        is_admin=True,
    ):
        account_id = str(uuid.uuid4())
        family_id = str(uuid.uuid4())
        member_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO accounts (id, auth_subject, disabled_at) "
            "VALUES (%s, %s, %s)",
            (
                account_id,
                f"user-{uuid.uuid4().hex}",
                datetime.now(timezone.utc) if disabled else None,
            ),
        )
        self.conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, "Pairing Family"),
        )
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
        token = self._create_session(account_id, "parent")
        return family_id, member_id, account_id, token

    def _create_teacher_token(self):
        account_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO accounts (id, auth_subject) VALUES (%s, %s)",
            (account_id, f"teacher-{uuid.uuid4().hex}"),
        )
        return self._create_session(account_id, "teacher")

    def _post_pairing(self, device_token, body=None):
        headers = {"Authorization": f"Bearer {device_token}"}
        if body is None:
            return self.client.post("/v1/pairings", headers=headers)
        if isinstance(body, bytes):
            headers["Content-Type"] = "application/json"
            return self.client.post(
                "/v1/pairings", content=body, headers=headers
            )
        return self.client.post(
            "/v1/pairings", json=body, headers=headers
        )

    def _issue_challenge(self, device_id):
        factory_token = self._issue_factory_credential(device_id)
        challenge = pairing_service.issue_pairing_challenge(
            self.conn, device_id
        )
        return factory_token, {
            "challenge_id": challenge.challenge_id,
            "code": challenge.code,
            "confirmation_token": challenge.confirmation_token,
            "expires_at": challenge.expires_at,
        }

    def _claim(self, parent_token, family_id, device_id, code, client=None):
        client = client or self.client
        return client.post(
            "/v1/pairings/claim",
            headers={"Authorization": f"Bearer {parent_token}"},
            json={
                "family_id": family_id,
                "device_id": device_id,
                "code": code,
            },
        )

    def _confirm(
        self,
        factory_token,
        challenge_id,
        confirmation_token,
        client=None,
    ):
        client = client or self.client
        return client.post(
            f"/v1/pairings/{challenge_id}/confirm",
            headers={"Authorization": f"Bearer {factory_token}"},
            json={"confirmation_token": confirmation_token},
        )

    def _count(self, table, where="TRUE", params=()):
        return self.observer.execute(
            f"SELECT count(*) FROM {table} WHERE {where}", params
        ).fetchone()[0]

    def _challenge_row(self, challenge_id):
        return self.observer.execute(
            """
            SELECT claimed_by, consumed_at, failures, invalidated_at
            FROM pairing_challenges
            WHERE id = %s
            """,
            (challenge_id,),
        ).fetchone()

    def _wait_for_row_lock_wait(self, pid, thread, timeout=10):
        """Wait until the given backend is blocked waiting on a lock."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            row = self.observer.execute(
                """
                SELECT wait_event_type
                FROM pg_stat_activity
                WHERE pid = %s
                """,
                (pid,),
            ).fetchone()
            if row is not None and row[0] == "Lock":
                return
            if thread is not None and not thread.is_alive():
                self.fail("worker completed instead of waiting on row lock")
            time.sleep(0.01)
        self.fail("worker did not block on row lock in time")

    def _confirm_e2e(self):
        device_id = self._create_device()
        factory_token, challenge = self._issue_challenge(device_id)
        family_id, member_id, account_id, parent_token = (
            self._create_parent_admin()
        )
        claim = self._claim(
            parent_token,
            family_id,
            device_id,
            challenge["code"],
        )
        self.assertEqual(claim.status_code, 200)
        response = self._confirm(
            factory_token,
            challenge["challenge_id"],
            challenge["confirmation_token"],
        )
        self.assertEqual(response.status_code, 200)
        return {
            "device_id": device_id,
            "factory_token": factory_token,
            "challenge": challenge,
            "family_id": family_id,
            "member_id": member_id,
            "account_id": account_id,
            "parent_token": parent_token,
            "claim": claim,
            "confirm": response,
        }

    def test_full_claim_and_confirm_flow_creates_single_binding_and_digest(self):
        device_id = self._create_device()
        factory_token = self._issue_factory_credential(device_id)
        issued = self._post_pairing(factory_token)
        self.assertEqual(issued.status_code, 201)
        challenge = issued.json()
        self.assertRegex(challenge["code"], r"^[0-9]{8}$")
        self.assertRegex(
            challenge["confirmation_token"], r"^[A-Za-z0-9_-]{43}$"
        )

        family_id, member_id, _, parent_token = (
            self._create_parent_admin()
        )
        claim = self._claim(
            parent_token,
            family_id,
            device_id,
            challenge["code"],
        )
        self.assertEqual(claim.status_code, 200)
        self.assertEqual(
            claim.headers.get("cache-control"), "no-store"
        )
        claim_payload = claim.json()
        self.assertEqual(claim_payload["challenge_id"], challenge["challenge_id"])
        self.assertEqual(claim_payload["device_id"], device_id)
        self.assertEqual(claim_payload["family_id"], family_id)
        self.assertEqual(claim_payload["admin_member_id"], member_id)
        self.assertNotIn(challenge["code"], claim.text)
        self.assertNotIn(challenge["confirmation_token"], claim.text)
        self.assertNotIn(factory_token, claim.text)

        # A successful claim marks claimed_by only; it never binds.
        row = self.observer.execute(
            """
            SELECT claimed_by, consumed_at, failures, invalidated_at
            FROM pairing_challenges
            WHERE id = %s
            """,
            (challenge["challenge_id"],),
        ).fetchone()
        self.assertEqual(row, (member_id, None, 0, None))
        for table in (
            "device_bindings",
            "device_credentials",
            "pairing_confirmations",
        ):
            self.assertEqual(self._count(table), 0)

        confirmed = self._confirm(
            factory_token,
            challenge["challenge_id"],
            challenge["confirmation_token"],
        )
        self.assertEqual(confirmed.status_code, 200)
        self.assertEqual(
            confirmed.headers.get("cache-control"), "no-store"
        )
        payload = confirmed.json()
        self.assertEqual(
            set(payload),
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
        token = payload["device_token"]
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(payload["challenge_id"], challenge["challenge_id"])
        self.assertEqual(payload["device_id"], device_id)
        self.assertEqual(payload["family_id"], family_id)
        self.assertEqual(
            token,
            pairing_service.derive_device_token(
                challenge["confirmation_token"],
                challenge["challenge_id"],
            ),
        )
        expires_at = datetime.fromisoformat(payload["expires_at"])
        self.assertGreater(expires_at, datetime.now(timezone.utc))
        for secret in (
            challenge["code"],
            challenge["confirmation_token"],
            factory_token,
        ):
            self.assertNotIn(secret, confirmed.text)

        binding_row = self.observer.execute(
            """
            SELECT id, device_id, family_id, ended_at
            FROM device_bindings
            WHERE device_id = %s
            """,
            (device_id,),
        ).fetchone()
        self.assertIsNotNone(binding_row)
        self.assertEqual(binding_row[0], payload["binding_id"])
        self.assertEqual(binding_row[1], device_id)
        self.assertEqual(binding_row[2], family_id)
        self.assertIsNone(binding_row[3])

        credential_row = self.observer.execute(
            """
            SELECT id, device_id, binding_id, token_digest,
                   revoked_at, expires_at
            FROM device_credentials
            WHERE device_id = %s
            """,
            (device_id,),
        ).fetchone()
        self.assertIsNotNone(credential_row)
        self.assertEqual(credential_row[0], payload["credential_id"])
        self.assertEqual(credential_row[1], device_id)
        self.assertEqual(credential_row[2], payload["binding_id"])
        self.assertEqual(
            credential_row[3], _token_digest(token)
        )
        self.assertIsNone(credential_row[4])
        self.assertEqual(credential_row[5], expires_at)

        mapping = self.observer.execute(
            """
            SELECT binding_id, credential_id
            FROM pairing_confirmations
            WHERE challenge_id = %s
            """,
            (challenge["challenge_id"],),
        ).fetchone()
        self.assertEqual(
            mapping, (payload["binding_id"], payload["credential_id"])
        )
        self.assertEqual(
            self.observer.execute(
                "SELECT consumed_at FROM pairing_challenges WHERE id = %s",
                (challenge["challenge_id"],),
            ).fetchone()[0] is not None,
            True,
        )

        for table, key in (
            ("pairing_challenges", "id"),
            ("pairing_confirmations", "challenge_id"),
            ("device_credentials", "id"),
        ):
            value = challenge["challenge_id"]
            if table == "device_credentials":
                value = payload["credential_id"]
            row_text = self.observer.execute(
                f"SELECT row_to_json(t)::text FROM {table} AS t "
                f"WHERE t.{key} = %s",
                (value,),
            ).fetchone()[0]
            for secret in (
                token,
                challenge["code"],
                challenge["confirmation_token"],
                factory_token,
            ):
                self.assertNotIn(secret, row_text)

        principal = device_credentials.authenticate_device(
            self.conn, token
        )
        self.assertIsNotNone(principal)
        self.assertEqual(principal.device_id, device_id)
        self.assertEqual(principal.binding_id, payload["binding_id"])
        self.assertEqual(principal.credential_id, payload["credential_id"])

    def test_wrong_short_codes_commit_counts_and_invalidate_on_fifth(self):
        device_id = self._create_device()
        _, challenge = self._issue_challenge(device_id)
        family_id, member_id, _, parent_token = (
            self._create_parent_admin()
        )
        wrong_code = (
            f"{(int(challenge['code']) + 1) % 100000000:08d}"
        )

        for expected in range(1, pairing_service.MAX_PAIRING_FAILURES + 1):
            with self.subTest(failure=expected):
                response = self._claim(
                    parent_token,
                    family_id,
                    device_id,
                    wrong_code,
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertEqual(
                    response.json(), {"detail": "invalid pairing code"}
                )
                self.assertNotIn(wrong_code, response.text)
                self.assertNotIn(challenge["code"], response.text)
                row = self._challenge_row(challenge["challenge_id"])
                self.assertEqual(int(row[2]), expected)
                self.assertIsNone(row[0])
                self.assertIsNone(row[1])
                if expected == pairing_service.MAX_PAIRING_FAILURES:
                    self.assertIsNotNone(row[3])
                else:
                    self.assertIsNone(row[3])
                self.assertEqual(self._count("device_bindings"), 0)
                self.assertEqual(self._count("device_credentials"), 0)
                self.assertEqual(self._count("pairing_confirmations"), 0)

        after_exhaustion = self._claim(
            parent_token,
            family_id,
            device_id,
            challenge["code"],
        )
        self.assertEqual(after_exhaustion.status_code, 404)
        row = self._challenge_row(challenge["challenge_id"])
        self.assertEqual(int(row[2]), pairing_service.MAX_PAIRING_FAILURES)
        self.assertIsNone(row[0])
        self.assertIsNone(row[1])
        self.assertEqual(self._count("device_bindings"), 0)

    def test_cross_family_teacher_and_wrong_device_are_rejected(self):
        device_id = self._create_device()
        factory_token, challenge = self._issue_challenge(device_id)
        family_a, member_a, _, parent_a = self._create_parent_admin()
        family_b, _, _, parent_b = self._create_parent_admin()
        teacher_token = self._create_teacher_token()

        teacher_claim = self._claim(
            teacher_token,
            family_a,
            device_id,
            challenge["code"],
        )
        self.assertEqual(teacher_claim.status_code, 401)
        self.assertEqual(
            self._challenge_row(challenge["challenge_id"]),
            (None, None, 0, None),
        )

        # A parent session from family B cannot claim for family A or use
        # family B to claim another family's device challenge.
        for family_id, token in (
            (family_a, parent_b),
            (family_b, parent_a),
        ):
            with self.subTest(family_id=family_id):
                response = self._claim(
                    token,
                    family_id,
                    device_id,
                    challenge["code"],
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertEqual(
                    response.json(), {"detail": "forbidden"}
                )
                self.assertEqual(
                    self._challenge_row(challenge["challenge_id"]),
                    (None, None, 0, None),
                )

        valid_claim = self._claim(
            parent_a,
            family_a,
            device_id,
            challenge["code"],
        )
        self.assertEqual(valid_claim.status_code, 200)
        self.assertEqual(
            self._challenge_row(challenge["challenge_id"]),
            (member_a, None, 0, None),
        )

        other_device = self._create_device()
        other_factory = self._issue_factory_credential(other_device)
        wrong_device = self._confirm(
            other_factory,
            challenge["challenge_id"],
            challenge["confirmation_token"],
        )
        self.assertEqual(wrong_device.status_code, 404)
        self.assertEqual(
            self._challenge_row(challenge["challenge_id"]),
            (member_a, None, 0, None),
        )
        self.assertEqual(self._count("device_bindings"), 0)
        self.assertEqual(self._count("device_credentials"), 0)
        self.assertEqual(self._count("pairing_confirmations"), 0)

        wrong_token = self._confirm(
            factory_token,
            challenge["challenge_id"],
            "B" * 43,
        )
        self.assertEqual(wrong_token.status_code, 401)
        self.assertEqual(
            self._challenge_row(challenge["challenge_id"]),
            (member_a, None, 0, None),
        )
        self.assertEqual(self._count("device_bindings"), 0)
        self.assertEqual(self._count("device_credentials"), 0)
        self.assertEqual(self._count("pairing_confirmations"), 0)

        success = self._confirm(
            factory_token,
            challenge["challenge_id"],
            challenge["confirmation_token"],
        )
        self.assertEqual(success.status_code, 200)
        self.assertEqual(self._count("device_bindings"), 1)
        self.assertEqual(self._count("device_credentials"), 1)
        self.assertEqual(self._count("pairing_confirmations"), 1)

    def test_claim_and_confirm_expiry_checks(self):
        # Expired unclaimed challenge cannot be claimed and consumes no
        # failure count.
        expired_device = self._create_device()
        _, expired_challenge = self._issue_challenge(expired_device)
        family_id, _, _, parent_token = self._create_parent_admin()
        self.observer.execute(
            """
            UPDATE pairing_challenges
            SET expires_at = clock_timestamp() - interval '1 second'
            WHERE id = %s
            """,
            (expired_challenge["challenge_id"],),
        )
        claim_expired = self._claim(
            parent_token,
            family_id,
            expired_device,
            expired_challenge["code"],
        )
        self.assertEqual(claim_expired.status_code, 409)
        self.assertEqual(
            claim_expired.json(), {"detail": "pairing expired"}
        )
        row = self._challenge_row(expired_challenge["challenge_id"])
        self.assertEqual((row[0], row[1], int(row[2])), (None, None, 0))
        self.assertEqual(self._count("device_bindings"), 0)

        # Expired claimed challenge cannot be consumed on confirmation.
        device_id = self._create_device()
        factory_token, challenge = self._issue_challenge(device_id)
        claim = self._claim(
            parent_token,
            family_id,
            device_id,
            challenge["code"],
        )
        self.assertEqual(claim.status_code, 200)
        self.observer.execute(
            """
            UPDATE pairing_challenges
            SET expires_at = clock_timestamp() - interval '1 second'
            WHERE id = %s
            """,
            (challenge["challenge_id"],),
        )
        confirm_expired = self._confirm(
            factory_token,
            challenge["challenge_id"],
            challenge["confirmation_token"],
        )
        self.assertEqual(confirm_expired.status_code, 409)
        self.assertEqual(
            confirm_expired.json(), {"detail": "pairing expired"}
        )
        row = self._challenge_row(challenge["challenge_id"])
        self.assertIsNone(row[1])
        self.assertEqual(self._count("device_bindings"), 0)
        self.assertEqual(self._count("device_credentials"), 0)
        self.assertEqual(self._count("pairing_confirmations"), 0)

    def test_confirm_expiry_uses_wall_clock_in_long_transaction(self):
        device_id = self._create_device()
        factory_token, challenge = self._issue_challenge(device_id)
        family_id, _, _, parent_token = self._create_parent_admin()
        self.assertEqual(
            self._claim(
                parent_token,
                family_id,
                device_id,
                challenge["code"],
            ).status_code,
            200,
        )

        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)
        conn.execute("SELECT now()")
        conn.execute(
            """
            UPDATE pairing_challenges
            SET expires_at = clock_timestamp() + interval '1 second'
            WHERE id = %s
            """,
            (challenge["challenge_id"],),
        )
        time.sleep(1.5)
        with self.assertRaises(pairing_service.PairingChallengeExpired):
            pairing_service.confirm_pairing_challenge(
                conn,
                device_id,
                challenge["challenge_id"],
                challenge["confirmation_token"],
            )
        conn.rollback()
        row = self._challenge_row(challenge["challenge_id"])
        self.assertIsNone(row[1])
        self.assertEqual(self._count("device_bindings"), 0)
        self.assertEqual(self._count("device_credentials"), 0)

    def test_invalid_private_token_returns_no_credential_or_binding(self):
        device_id = self._create_device()
        factory_token, challenge = self._issue_challenge(device_id)
        family_id, _, _, parent_token = self._create_parent_admin()
        self.assertEqual(
            self._claim(
                parent_token,
                family_id,
                device_id,
                challenge["code"],
            ).status_code,
            200,
        )
        wrong_token = "B" * 43
        if wrong_token == challenge["confirmation_token"]:
            wrong_token = "C" * 43
        response = self._confirm(
            factory_token,
            challenge["challenge_id"],
            wrong_token,
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(response.json(), {"detail": "unauthorized"})
        for secret in (
            wrong_token,
            challenge["confirmation_token"],
            challenge["code"],
            factory_token,
        ):
            self.assertNotIn(secret, response.text)
        row = self._challenge_row(challenge["challenge_id"])
        self.assertIsNone(row[1])
        self.assertEqual(self._count("device_bindings"), 0)
        self.assertEqual(self._count("device_credentials"), 0)
        self.assertEqual(self._count("pairing_confirmations"), 0)

    def test_retry_after_lost_response_returns_same_binding_and_credential(self):
        state = self._confirm_e2e()
        challenge = state["challenge"]
        first = state["confirm"].json()

        retry = self._confirm(
            state["factory_token"],
            challenge["challenge_id"],
            challenge["confirmation_token"],
        )
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(
            retry.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(retry.json(), first)
        self.assertEqual(self._count("device_bindings"), 1)
        self.assertEqual(self._count("device_credentials"), 1)
        self.assertEqual(self._count("pairing_confirmations"), 1)
        binding_id = self.observer.execute(
            "SELECT id FROM device_bindings"
        ).fetchone()[0]
        credential_id = self.observer.execute(
            "SELECT id FROM device_credentials"
        ).fetchone()[0]
        self.assertEqual(binding_id, first["binding_id"])
        self.assertEqual(credential_id, first["credential_id"])

    def test_concurrent_confirmation_binds_once_and_returns_same_result(self):
        device_id = self._create_device()
        factory_token, challenge = self._issue_challenge(device_id)
        family_id, _, _, parent_token = self._create_parent_admin()
        self.assertEqual(
            self._claim(
                parent_token,
                family_id,
                device_id,
                challenge["code"],
            ).status_code,
            200,
        )

        barrier = threading.Barrier(2)
        outcomes = []
        unexpected = []
        lock = threading.Lock()

        def worker():
            conn = self._connect(autocommit=True)
            try:
                barrier.wait(timeout=5)
                result = pairing_service.confirm_pairing_challenge(
                    conn,
                    device_id,
                    challenge["challenge_id"],
                    challenge["confirmation_token"],
                )
                with lock:
                    outcomes.append(
                        (
                            result.binding_id,
                            result.credential_id,
                            result.device_token,
                        )
                    )
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    unexpected.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(
                thread.is_alive(), "confirmation worker deadlocked"
            )

        self.assertEqual(unexpected, [])
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(self._count("device_bindings"), 1)
        self.assertEqual(self._count("device_credentials"), 1)
        self.assertEqual(self._count("pairing_confirmations"), 1)
        self.assertIsNotNone(
            self._challenge_row(challenge["challenge_id"])[1]
        )

    def test_fam07_concurrent_claim_and_confirm_have_single_winner(self):
        """Two real family admins race over HTTP for one device challenge.

        The loser must not claim or later acquire the device credential.  After
        the winning claim, concurrent device confirmations with the private
        token must yield exactly one active binding, credential and completion
        owned by the winning family.
        """
        device_id = self._create_device()
        factory_token, challenge = self._issue_challenge(device_id)
        family_a, member_a, _, parent_token_a = self._create_parent_admin()
        family_b, member_b, _, parent_token_b = self._create_parent_admin()
        self.assertNotEqual(family_a, family_b)
        self.assertNotEqual(member_a, member_b)
        admins = {
            "a": (family_a, member_a, parent_token_a),
            "b": (family_b, member_b, parent_token_b),
        }

        def run_concurrently(workers):
            barrier = threading.Barrier(len(workers))
            results = {}
            errors = []
            lock = threading.Lock()

            def runner(label, action):
                try:
                    barrier.wait(timeout=10)
                    outcome = action()
                except BaseException as exc:  # noqa: BLE001
                    try:
                        barrier.abort()
                    except BaseException:
                        pass
                    with lock:
                        errors.append((label, exc))
                else:
                    with lock:
                        results[label] = outcome

            threads = [
                threading.Thread(
                    target=runner,
                    args=(label, action),
                    name=f"fam07-{label}",
                    daemon=True,
                )
                for label, action in workers
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
            for thread in threads:
                self.assertFalse(
                    thread.is_alive(),
                    f"concurrent worker {thread.name} deadlocked",
                )
            return results, errors

        claim_clients = {
            "a": TestClient(pairing_main.app),
            "b": TestClient(pairing_main.app),
        }
        for client in claim_clients.values():
            self.addCleanup(client.close)

        def claim_action(label):
            family_id, _, parent_token = admins[label]
            client = claim_clients[label]

            def action():
                return self._claim(
                    parent_token,
                    family_id,
                    device_id,
                    challenge["code"],
                    client=client,
                )

            return action

        claim_results, claim_errors = run_concurrently(
            [(label, claim_action(label)) for label in ("a", "b")]
        )
        self.assertEqual(claim_errors, [])
        self.assertEqual(set(claim_results), {"a", "b"})
        claim_summary = {
            label: (
                response.status_code,
                response.headers.get("cache-control"),
                response.json(),
                response.text,
            )
            for label, response in claim_results.items()
        }
        winners = [
            label
            for label, (status, *_rest) in claim_summary.items()
            if status == 200
        ]
        self.assertEqual(len(winners), 1, claim_summary)
        winner_label = winners[0]
        loser_label = "b" if winner_label == "a" else "a"
        winner_family_id, winner_member_id, _ = admins[winner_label]
        loser_family_id, _, loser_parent_token = admins[loser_label]

        (
            winner_status,
            winner_cache,
            winner_body,
            winner_text,
        ) = claim_summary[winner_label]
        self.assertEqual(winner_status, 200)
        self.assertEqual(winner_cache, "no-store")
        self.assertEqual(
            winner_body,
            {
                "challenge_id": challenge["challenge_id"],
                "device_id": device_id,
                "family_id": winner_family_id,
                "admin_member_id": winner_member_id,
                "claimed_by": winner_member_id,
            },
        )

        (
            loser_status,
            loser_cache,
            loser_body,
            loser_text,
        ) = claim_summary[loser_label]
        self.assertEqual(loser_status, 409, claim_summary)
        self.assertEqual(loser_cache, "no-store")
        self.assertEqual(loser_body, {"detail": "pairing already claimed"})
        for secret in (
            challenge["code"],
            challenge["confirmation_token"],
            factory_token,
        ):
            self.assertNotIn(secret, winner_text)
            self.assertNotIn(secret, loser_text)
        self.assertEqual(
            self._challenge_row(challenge["challenge_id"]),
            (winner_member_id, None, 0, None),
        )
        self.assertEqual(self._count("device_bindings"), 0)
        self.assertEqual(self._count("device_credentials"), 0)
        self.assertEqual(self._count("pairing_confirmations"), 0)

        confirm_clients = {
            "first": TestClient(pairing_main.app),
            "second": TestClient(pairing_main.app),
        }
        for client in confirm_clients.values():
            self.addCleanup(client.close)

        def confirm_action(label):
            client = confirm_clients[label]

            def action():
                return self._confirm(
                    factory_token,
                    challenge["challenge_id"],
                    challenge["confirmation_token"],
                    client=client,
                )

            return action

        confirm_results, confirm_errors = run_concurrently(
            [
                (label, confirm_action(label))
                for label in ("first", "second")
            ]
        )
        self.assertEqual(confirm_errors, [])
        self.assertEqual(set(confirm_results), {"first", "second"})
        confirm_summary = {
            label: (
                response.status_code,
                response.headers.get("cache-control"),
                response.json(),
                response.text,
            )
            for label, response in confirm_results.items()
        }
        self.assertEqual(
            {entry[0] for entry in confirm_summary.values()},
            {200},
            confirm_summary,
        )
        self.assertEqual(
            {entry[1] for entry in confirm_summary.values()},
            {"no-store"},
        )
        payloads = [entry[2] for entry in confirm_summary.values()]
        self.assertEqual(payloads[0], payloads[1], confirm_summary)
        confirm_payload = payloads[0]
        self.assertEqual(
            set(confirm_payload),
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
            confirm_payload["challenge_id"], challenge["challenge_id"]
        )
        self.assertEqual(confirm_payload["device_id"], device_id)
        self.assertEqual(confirm_payload["family_id"], winner_family_id)
        device_token = confirm_payload["device_token"]
        self.assertRegex(device_token, r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(
            device_token,
            pairing_service.derive_device_token(
                challenge["confirmation_token"],
                challenge["challenge_id"],
            ),
        )
        for _label, (_status, _cache, _body, response_text) in (
            confirm_summary.items()
        ):
            for secret in (
                challenge["code"],
                challenge["confirmation_token"],
                factory_token,
            ):
                self.assertNotIn(secret, response_text)

        active_bindings = self.observer.execute(
            """
            SELECT id, device_id, family_id
            FROM device_bindings
            WHERE device_id = %s
              AND ended_at IS NULL
            """,
            (device_id,),
        ).fetchall()
        self.assertEqual(len(active_bindings), 1, active_bindings)
        binding_id, binding_device_id, binding_family_id = active_bindings[0]
        self.assertEqual(binding_device_id, device_id)
        self.assertEqual(binding_family_id, winner_family_id)
        self.assertNotEqual(binding_family_id, loser_family_id)
        self.assertEqual(self._count("device_bindings"), 1)
        self.assertEqual(
            self._count("device_bindings", "family_id = %s", (loser_family_id,)),
            0,
        )
        self.assertEqual(
            self._count(
                "device_bindings",
                "family_id = %s AND ended_at IS NULL",
                (loser_family_id,),
            ),
            0,
        )

        credentials = self.observer.execute(
            """
            SELECT id, device_id, binding_id, token_digest, revoked_at
            FROM device_credentials
            WHERE device_id = %s
            """,
            (device_id,),
        ).fetchall()
        self.assertEqual(len(credentials), 1, credentials)
        (
            credential_id,
            credential_device_id,
            credential_binding_id,
            token_digest,
            revoked_at,
        ) = credentials[0]
        self.assertEqual(confirm_payload["binding_id"], binding_id)
        self.assertEqual(confirm_payload["credential_id"], credential_id)
        self.assertEqual(credential_device_id, device_id)
        self.assertEqual(credential_binding_id, binding_id)
        self.assertEqual(token_digest, _token_digest(device_token))
        self.assertIsNone(revoked_at)
        self.assertEqual(self._count("device_credentials"), 1)
        self.assertEqual(
            self._count("device_credentials", "binding_id = %s", (binding_id,)),
            1,
        )

        completions = self.observer.execute(
            """
            SELECT binding_id, credential_id
            FROM pairing_confirmations
            WHERE challenge_id = %s
            """,
            (challenge["challenge_id"],),
        ).fetchall()
        self.assertEqual(
            completions, [(binding_id, credential_id)], completions
        )
        self.assertEqual(self._count("pairing_confirmations"), 1)
        self.assertIsNotNone(
            self._challenge_row(challenge["challenge_id"])[1]
        )

        principal = device_credentials.authenticate_device(
            self.conn, device_token
        )
        self.assertIsNotNone(principal)
        self.assertEqual(principal.device_id, device_id)
        self.assertEqual(principal.binding_id, binding_id)
        self.assertEqual(principal.credential_id, credential_id)

        # The losing family cannot claim the now-paired device or obtain a
        # device credential from the confirmation endpoint.
        late_loser_claim = self._claim(
            loser_parent_token,
            loser_family_id,
            device_id,
            challenge["code"],
        )
        self.assertEqual(late_loser_claim.status_code, 409)
        self.assertEqual(
            late_loser_claim.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            late_loser_claim.json(), {"detail": "device not pairable"}
        )
        self.assertNotIn("device_token", late_loser_claim.text)
        self.assertNotIn(device_token, late_loser_claim.text)
        self.assertNotIn(credential_id, late_loser_claim.text)

        loser_confirm = self.client.post(
            f"/v1/pairings/{challenge['challenge_id']}/confirm",
            headers={
                "Authorization": f"Bearer {loser_parent_token}",
            },
            json={"confirmation_token": challenge["confirmation_token"]},
        )
        self.assertEqual(loser_confirm.status_code, 401)
        self.assertEqual(
            loser_confirm.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(
            loser_confirm.json(), {"detail": "unauthorized"}
        )
        self.assertNotIn("device_token", loser_confirm.text)
        self.assertNotIn(device_token, loser_confirm.text)
        self.assertNotIn(credential_id, loser_confirm.text)

        self.assertEqual(self._count("device_bindings"), 1)
        self.assertEqual(self._count("device_credentials"), 1)
        self.assertEqual(self._count("pairing_confirmations"), 1)
        self.assertEqual(
            self._count(
                "device_bindings",
                "family_id = %s AND ended_at IS NULL",
                (loser_family_id,),
            ),
            0,
        )
        self.assertEqual(
            self.observer.execute(
                "SELECT family_id FROM device_bindings "
                "WHERE ended_at IS NULL"
            ).fetchone()[0],
            winner_family_id,
        )

    def test_retry_replay_serializes_with_concurrent_revocation(self):
        # Revocation commits first: a replay waiting on the credential row
        # lock must observe the committed revocation and return no token.
        state = self._confirm_e2e()
        first = state["confirm"].json()
        revoker = self._connect(autocommit=False)
        replay_thread = None
        try:
            revoker.execute("SELECT 1")
            self.assertTrue(
                device_credentials.revoke_device_credential(
                    revoker, first["credential_id"]
                )
            )
            started = threading.Event()
            pids = []
            outcomes = []
            unexpected = []

            def replay_worker():
                conn = self._connect(autocommit=True)
                try:
                    pids.append(
                        conn.execute(
                            "SELECT pg_backend_pid()"
                        ).fetchone()[0]
                    )
                    started.set()
                    try:
                        result = pairing_service.confirm_pairing_challenge(
                            conn,
                            state["device_id"],
                            state["challenge"]["challenge_id"],
                            state["challenge"]["confirmation_token"],
                        )
                        outcomes.append(("token", result.device_token))
                    except pairing_service.PairingConfirmationUnavailable:
                        outcomes.append(("unavailable", None))
                except BaseException as exc:  # noqa: BLE001
                    unexpected.append(exc)
                finally:
                    conn.close()

            replay_thread = threading.Thread(target=replay_worker)
            replay_thread.start()
            self.assertTrue(started.wait(timeout=5))
            self._wait_for_row_lock_wait(pids[0], replay_thread)
            self.assertTrue(replay_thread.is_alive())
            revoker.commit()
            replay_thread.join(timeout=30)
            self.assertFalse(
                replay_thread.is_alive(), "replay worker deadlocked"
            )
            self.assertEqual(unexpected, [])
            self.assertEqual(outcomes, [("unavailable", None)])
            self.assertIsNotNone(
                self.observer.execute(
                    """
                    SELECT revoked_at
                    FROM device_credentials
                    WHERE id = %s
                    """,
                    (first["credential_id"],),
                ).fetchone()[0]
            )
        finally:
            try:
                revoker.rollback()
            except Exception:
                pass
            revoker.close()
            if replay_thread is not None:
                replay_thread.join(timeout=30)

        # Replay holds the shared locks first: a concurrent revocation waits
        # until the replay transaction finishes.
        state = self._confirm_e2e()
        first = state["confirm"].json()
        retry_conn = self._connect(autocommit=False)
        revoke_thread = None
        try:
            retry_conn.execute("SELECT 1")
            replay = pairing_service.confirm_pairing_challenge(
                retry_conn,
                state["device_id"],
                state["challenge"]["challenge_id"],
                state["challenge"]["confirmation_token"],
            )
            self.assertTrue(replay.replayed)
            self.assertEqual(replay.device_token, first["device_token"])
            self.assertEqual(replay.credential_id, first["credential_id"])

            started = threading.Event()
            pids = []
            revocations = []
            unexpected = []

            def revoke_worker():
                conn = self._connect(autocommit=True)
                try:
                    pids.append(
                        conn.execute(
                            "SELECT pg_backend_pid()"
                        ).fetchone()[0]
                    )
                    started.set()
                    revocations.append(
                        device_credentials.revoke_device_credential(
                            conn, first["credential_id"]
                        )
                    )
                except BaseException as exc:  # noqa: BLE001
                    unexpected.append(exc)
                finally:
                    conn.close()

            revoke_thread = threading.Thread(target=revoke_worker)
            revoke_thread.start()
            self.assertTrue(started.wait(timeout=5))
            self._wait_for_row_lock_wait(pids[0], revoke_thread)
            self.assertTrue(revoke_thread.is_alive())
            # The uncommitted revocation is not visible while the replay
            # holds the shared row lock.
            self.assertIsNone(
                self.observer.execute(
                    """
                    SELECT revoked_at
                    FROM device_credentials
                    WHERE id = %s
                    """,
                    (first["credential_id"],),
                ).fetchone()[0]
            )
            retry_conn.commit()
            revoke_thread.join(timeout=30)
            self.assertFalse(
                revoke_thread.is_alive(), "revocation worker deadlocked"
            )
            self.assertEqual(unexpected, [])
            self.assertEqual(revocations, [True])
            self.assertIsNotNone(
                self.observer.execute(
                    """
                    SELECT revoked_at
                    FROM device_credentials
                    WHERE id = %s
                    """,
                    (first["credential_id"],),
                ).fetchone()[0]
            )
        finally:
            try:
                retry_conn.rollback()
            except Exception:
                pass
            retry_conn.close()
            if revoke_thread is not None:
                revoke_thread.join(timeout=30)

    def test_retry_replay_checks_expiry_after_lock_wait_with_wall_clock(self):
        state = self._confirm_e2e()
        first = state["confirm"].json()
        self.observer.execute(
            """
            UPDATE device_credentials
            SET expires_at = clock_timestamp() + interval '1 second'
            WHERE id = %s
            """,
            (first["credential_id"],),
        )
        expires_at = self.observer.execute(
            """
            SELECT expires_at
            FROM device_credentials
            WHERE id = %s
            """,
            (first["credential_id"],),
        ).fetchone()[0]

        blocker = self._connect(autocommit=False)
        replay_thread = None
        try:
            blocker.execute("SELECT 1")
            blocker.execute(
                """
                UPDATE device_credentials
                SET issued_at = issued_at
                WHERE id = %s
                """,
                (first["credential_id"],),
            )
            started = threading.Event()
            pids = []
            outcomes = []
            unexpected = []

            def replay_worker():
                conn = self._connect(autocommit=True)
                try:
                    pids.append(
                        conn.execute(
                            "SELECT pg_backend_pid()"
                        ).fetchone()[0]
                    )
                    started.set()
                    try:
                        result = pairing_service.confirm_pairing_challenge(
                            conn,
                            state["device_id"],
                            state["challenge"]["challenge_id"],
                            state["challenge"]["confirmation_token"],
                        )
                        outcomes.append(("token", result.device_token))
                    except pairing_service.PairingConfirmationUnavailable:
                        outcomes.append(("unavailable", None))
                except BaseException as exc:  # noqa: BLE001
                    unexpected.append(exc)
                finally:
                    conn.close()

            replay_thread = threading.Thread(target=replay_worker)
            replay_thread.start()
            self.assertTrue(started.wait(timeout=5))
            self._wait_for_row_lock_wait(pids[0], replay_thread)
            while (
                self.observer.execute(
                    "SELECT clock_timestamp()"
                ).fetchone()[0]
                < expires_at
            ):
                time.sleep(0.01)
            blocker.commit()
            replay_thread.join(timeout=30)
            self.assertFalse(
                replay_thread.is_alive(), "replay worker deadlocked"
            )
            self.assertEqual(unexpected, [])
            self.assertEqual(outcomes, [("unavailable", None)])
        finally:
            try:
                blocker.rollback()
            except Exception:
                pass
            blocker.close()
            if replay_thread is not None:
                replay_thread.join(timeout=30)

    def test_revoked_unbound_expired_or_wrong_token_replay_never_returns_credential(self):
        # Revoked device credential.
        state = self._confirm_e2e()
        first = state["confirm"].json()
        self.assertTrue(
            device_credentials.revoke_device_credential(
                self.conn, first["credential_id"]
            )
        )
        retry = self._confirm(
            state["factory_token"],
            state["challenge"]["challenge_id"],
            state["challenge"]["confirmation_token"],
        )
        self.assertEqual(retry.status_code, 409)
        self.assertEqual(
            retry.headers.get("cache-control"), "no-store"
        )
        self.assertNotIn("token", retry.json())
        self.assertEqual(
            retry.json(), {"detail": "pairing confirmation unavailable"}
        )
        self.assertEqual(self._count("device_bindings"), 1)
        self.assertEqual(self._count("device_credentials"), 1)
        self.assertEqual(self._count("pairing_confirmations"), 1)
        self.assertIsNotNone(
            self.observer.execute(
                "SELECT revoked_at FROM device_credentials WHERE id = %s",
                (first["credential_id"],),
            ).fetchone()[0]
        )

        # Ended binding (unbound).
        state = self._confirm_e2e()
        first = state["confirm"].json()
        self.observer.execute(
            """
            UPDATE device_bindings
            SET ended_at = clock_timestamp()
            WHERE id = %s
            """,
            (first["binding_id"],),
        )
        retry = self._confirm(
            state["factory_token"],
            state["challenge"]["challenge_id"],
            state["challenge"]["confirmation_token"],
        )
        self.assertEqual(retry.status_code, 409)
        self.assertEqual(
            retry.json(), {"detail": "pairing confirmation unavailable"}
        )
        self.assertEqual(self._count("device_bindings"), 2)
        self.assertEqual(self._count("device_credentials"), 2)
        self.assertEqual(self._count("pairing_confirmations"), 2)
        active_bindings = self.observer.execute(
            "SELECT count(*) FROM device_bindings WHERE device_id = %s "
            "AND ended_at IS NULL",
            (state["device_id"],),
        ).fetchone()[0]
        self.assertEqual(active_bindings, 0)

        # Expired device credential.
        state = self._confirm_e2e()
        first = state["confirm"].json()
        self.observer.execute(
            """
            UPDATE device_credentials
            SET expires_at = clock_timestamp() - interval '1 second'
            WHERE id = %s
            """,
            (first["credential_id"],),
        )
        retry = self._confirm(
            state["factory_token"],
            state["challenge"]["challenge_id"],
            state["challenge"]["confirmation_token"],
        )
        self.assertEqual(retry.status_code, 409)
        self.assertEqual(
            retry.json(), {"detail": "pairing confirmation unavailable"}
        )
        self.assertEqual(self._count("device_bindings"), 3)
        self.assertEqual(self._count("device_credentials"), 3)
        self.assertEqual(self._count("pairing_confirmations"), 3)

        # Wrong private token for an already consumed challenge.
        state = self._confirm_e2e()
        wrong = "B" * 43
        if wrong == state["challenge"]["confirmation_token"]:
            wrong = "C" * 43
        retry = self._confirm(
            state["factory_token"],
            state["challenge"]["challenge_id"],
            wrong,
        )
        self.assertEqual(retry.status_code, 401)
        self.assertEqual(retry.json(), {"detail": "unauthorized"})
        self.assertEqual(self._count("device_bindings"), 4)
        self.assertEqual(self._count("device_credentials"), 4)
        self.assertEqual(self._count("pairing_confirmations"), 4)

        # Revoked factory credential cannot replay either.
        state = self._confirm_e2e()
        revoked_count = (
            pairing_service.revoke_device_factory_credentials(
                self.conn, state["device_id"]
            )
        )
        self.assertEqual(revoked_count, 1)
        retry = self._confirm(
            state["factory_token"],
            state["challenge"]["challenge_id"],
            state["challenge"]["confirmation_token"],
        )
        self.assertEqual(retry.status_code, 401)
        self.assertEqual(retry.json(), {"detail": "unauthorized"})
        self.assertEqual(self._count("device_bindings"), 5)
        self.assertEqual(self._count("device_credentials"), 5)
        self.assertEqual(self._count("pairing_confirmations"), 5)

    def test_invalid_admin_prevents_confirmation(self):
        for mutation in ("disabled", "ended", "demoted"):
            with self.subTest(mutation=mutation):
                device_id = self._create_device()
                factory_token, challenge = self._issue_challenge(device_id)
                family_id, member_id, account_id, parent_token = (
                    self._create_parent_admin()
                )
                self.assertEqual(
                    self._claim(
                        parent_token,
                        family_id,
                        device_id,
                        challenge["code"],
                    ).status_code,
                    200,
                )
                if mutation == "disabled":
                    self.observer.execute(
                        """
                        UPDATE accounts
                        SET disabled_at = clock_timestamp()
                        WHERE id = %s
                        """,
                        (account_id,),
                    )
                elif mutation == "ended":
                    self.observer.execute(
                        """
                        UPDATE family_members
                        SET ended_at = clock_timestamp()
                        WHERE id = %s
                        """,
                        (member_id,),
                    )
                else:
                    self.observer.execute(
                        """
                        UPDATE family_members
                        SET is_admin = false
                        WHERE id = %s
                        """,
                        (member_id,),
                    )
                response = self._confirm(
                    factory_token,
                    challenge["challenge_id"],
                    challenge["confirmation_token"],
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertEqual(
                    response.json(), {"detail": "forbidden"}
                )
                for secret in (
                    challenge["confirmation_token"],
                    challenge["code"],
                    factory_token,
                ):
                    self.assertNotIn(secret, response.text)
                row = self._challenge_row(challenge["challenge_id"])
                self.assertIsNone(row[1])
                self.assertEqual(
                    self._count(
                        "device_bindings",
                        "device_id = %s",
                        (device_id,),
                    ),
                    0,
                )
                self.assertEqual(
                    self._count(
                        "device_credentials",
                        "device_id = %s",
                        (device_id,),
                    ),
                    0,
                )
                self.assertEqual(
                    self._count(
                        "pairing_confirmations",
                        "challenge_id = %s",
                        (challenge["challenge_id"],),
                    ),
                    0,
                )


if __name__ == "__main__":
    unittest.main()
