"""FAM-01 local account login and application session tests.

Integration tests run only when BESIDE_TEST_DATABASE_URL is set. Each run uses
a fresh isolated PostgreSQL schema with migrations 001 through 006 applied.
Non-database hashing and route-validation tests run without a database.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import threading
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
DB_DIR = SERVER_DIR / "db"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.auth import passwords  # noqa: E402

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
        from app import main as auth_main  # noqa: E402
        from app.auth import routes as auth_routes  # noqa: E402
        from app.auth import sessions  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        auth_main = None
        auth_routes = None
        sessions = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    auth_main = None
    auth_routes = None
    sessions = None
    SERVER_AVAILABLE = False

TEST_DATABASE_URL = os.environ.get("BESIDE_TEST_DATABASE_URL")
MIGRATIONS = (
    "001_core.sql",
    "002_reading_summary.sql",
    "003_device_credentials.sql",
    "004_device_pack_grants.sql",
    "005_reviewed_reader_knowledge.sql",
    "006_app_sessions.sql",
)
ALL_TABLES = (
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

TOKEN_PATTERN = re.compile(r"\A[A-Za-z0-9_-]{43}\Z")


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class PasswordCredentialTests(unittest.TestCase):
    def test_hash_uses_pbkdf2_hmac_sha256_random_salt_and_high_iterations(self):
        password = "correct horse battery staple"
        one = passwords.hash_password(password)
        two = passwords.hash_password(password)

        self.assertEqual(one.algorithm, "pbkdf2_sha256")
        self.assertGreaterEqual(one.iterations, 600_000)
        self.assertEqual(len(one.salt), 16)
        self.assertEqual(len(one.password_digest), 32)
        self.assertNotEqual(one.salt, two.salt)
        self.assertNotEqual(one.password_digest, two.password_digest)
        self.assertEqual(
            one.password_digest,
            hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                one.salt,
                one.iterations,
                dklen=32,
            ),
        )
        self.assertNotIn(password, repr(one))

    def test_verify_uses_constant_time_comparison(self):
        password = "correct horse battery staple"
        credential = passwords.hash_password(password)
        self.assertTrue(passwords.verify_password(password, credential))
        self.assertFalse(passwords.verify_password("wrong password", credential))

        tampered = credential._replace(
            password_digest=bytes([credential.password_digest[0] ^ 1])
            + credential.password_digest[1:]
        )
        self.assertFalse(passwords.verify_password(password, tampered))

        with mock.patch(
            "app.auth.passwords.hmac.compare_digest",
            wraps=passwords.hmac.compare_digest,
        ) as compare:
            self.assertTrue(passwords.verify_password(password, credential))
        compare.assert_called_once()

    def test_hash_rejects_empty_overlong_and_weak_iteration_inputs(self):
        for invalid in (None, 123, "", b"bytes", "x" * 1025, "bad\ud800"):
            with self.subTest(password=repr(invalid)):
                with self.assertRaises(passwords.PasswordCredentialError):
                    passwords.hash_password(invalid)
        with self.assertRaises(passwords.PasswordCredentialError):
            passwords.hash_password("valid-password", iterations=1000)

    def test_verify_dummy_spends_pbkdf2_work_and_never_succeeds(self):
        with mock.patch(
            "app.auth.passwords.hashlib.pbkdf2_hmac",
            wraps=hashlib.pbkdf2_hmac,
        ) as pbkdf2:
            self.assertFalse(passwords.verify_dummy_password("anything"))
        pbkdf2.assert_called_once()
        args, kwargs = pbkdf2.call_args
        self.assertEqual(args[0], "sha256")
        self.assertGreaterEqual(args[3], 600_000)
        self.assertEqual(kwargs["dklen"], 32)


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; skipping route tests",
)
class AuthRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._database_url_was_set = "DATABASE_URL" in os.environ
        self._original_database_url = os.environ.get("DATABASE_URL")
        os.environ.pop("DATABASE_URL", None)
        self.addCleanup(self._restore_database_url)
        self.client = TestClient(auth_main.app)

    def _restore_database_url(self):
        if self._database_url_was_set:
            os.environ["DATABASE_URL"] = self._original_database_url  # type: ignore[assignment]
        else:
            os.environ.pop("DATABASE_URL", None)

    def test_unknown_application_returns_404_without_database(self):
        with mock.patch.object(
            auth_routes.psycopg,
            "connect",
            side_effect=AssertionError("unknown application must not touch db"),
        ):
            login = self.client.post(
                "/v1/auth/admin/login",
                json={"auth_subject": "user", "password": "secret"},
            )
            session = self.client.get(
                "/v1/auth/admin/session",
                headers={"Authorization": "Bearer " + "A" * 43},
            )
            logout = self.client.post(
                "/v1/auth/admin/logout",
                headers={"Authorization": "Bearer " + "A" * 43},
            )
        for response in (login, session, logout):
            self.assertEqual(response.status_code, 404)

    def test_missing_database_url_returns_sanitized_503(self):
        with mock.patch.object(
            auth_routes.psycopg,
            "connect",
            side_effect=AssertionError("missing database URL must not connect"),
        ):
            login = self.client.post(
                "/v1/auth/parent/login",
                json={"auth_subject": "user", "password": "secret"},
            )
            session = self.client.get(
                "/v1/auth/parent/session",
                headers={"Authorization": "Bearer " + "A" * 43},
            )
            logout = self.client.post(
                "/v1/auth/parent/logout",
                headers={"Authorization": "Bearer " + "A" * 43},
            )
        for response in (login, session, logout):
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"detail": "service unavailable"})
            self.assertNotIn("DATABASE_URL", response.text)

    def test_login_rejects_malformed_payloads_without_touching_database(self):
        malformed_bodies = (
            b"",
            b"{",
            b"[]",
            b"null",
            b'{"auth_subject": "user"}',
            b'{"password": "secret"}',
            b'{"auth_subject": "user", "username": "user", "password": "secret"}',
            b'{"auth_subject": "user", "password": "secret", "extra": 1}',
            b'{"auth_subject": "user", "auth_subject": "user", "password": "s"}',
            b'{"auth_subject": 1, "password": "secret"}',
            b'{"auth_subject": "user", "password": 1}',
            b'{"auth_subject": "us\\u0000er", "password": "secret"}',
            b'{"auth_subject": "user", "password": NaN}',
        )
        with mock.patch.object(
            auth_routes.psycopg,
            "connect",
            side_effect=AssertionError("malformed body must not touch db"),
        ):
            for body in malformed_bodies:
                with self.subTest(body=body):
                    response = self.client.post(
                        "/v1/auth/parent/login",
                        content=body,
                        headers={"Content-Type": "application/json"},
                    )
                    self.assertEqual(response.status_code, 400)

        oversized = b'{"auth_subject":"u","password":"' + b"x" * 20000 + b'"}'
        with mock.patch.object(
            auth_routes.psycopg,
            "connect",
            side_effect=AssertionError("oversized body must not touch db"),
        ):
            response = self.client.post(
                "/v1/auth/parent/login",
                content=oversized,
                headers={"Content-Type": "application/json"},
            )
        self.assertEqual(response.status_code, 413)

    def test_missing_or_malformed_bearer_returns_401_without_database(self):
        bad_headers = (
            {},
            {"Authorization": ""},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer a b"},
            {"Authorization": "Basic dXNlcjpwYXNz"},
        )
        with mock.patch.object(
            auth_routes.psycopg,
            "connect",
            side_effect=AssertionError("missing bearer must not touch db"),
        ):
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    for method, path in (
                        ("get", "/v1/auth/parent/session"),
                        ("post", "/v1/auth/parent/logout"),
                    ):
                        response = getattr(self.client, method)(path, headers=headers)
                        self.assertEqual(response.status_code, 401)
                        self.assertEqual(response.headers.get("www-authenticate"), "Bearer")

    def test_login_maps_generic_failures_and_rate_limit(self):
        os.environ["DATABASE_URL"] = (
            "postgresql://placeholder:placeholder@127.0.0.1:1/placeholder"
        )
        connection = FakeConnection()
        with mock.patch.object(
            auth_routes.psycopg, "connect", return_value=connection
        ), mock.patch.object(
            auth_routes,
            "login_account",
            side_effect=sessions.InvalidCredentials(),
        ):
            invalid = self.client.post(
                "/v1/auth/parent/login",
                json={"auth_subject": "missing", "password": "wrong"},
            )
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(invalid.json(), {"detail": "invalid credentials"})
        self.assertTrue(connection.closed)

        connection = FakeConnection()
        with mock.patch.object(
            auth_routes.psycopg, "connect", return_value=connection
        ), mock.patch.object(
            auth_routes,
            "login_account",
            side_effect=sessions.LoginRateLimited(42),
        ):
            limited = self.client.post(
                "/v1/auth/parent/login",
                json={"auth_subject": "missing", "password": "wrong"},
            )
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.headers.get("retry-after"), "42")
        self.assertNotIn("missing", limited.text)

        connection = FakeConnection()
        with mock.patch.object(
            auth_routes.psycopg, "connect", return_value=connection
        ), mock.patch.object(
            auth_routes,
            "login_account",
            side_effect=RuntimeError("postgresql://secret@db/database"),
        ):
            failed = self.client.post(
                "/v1/auth/parent/login",
                json={"auth_subject": "missing", "password": "wrong"},
            )
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(failed.json(), {"detail": "service unavailable"})
        self.assertNotIn("secret", failed.text)
        self.assertTrue(connection.closed)

    def test_database_url_is_read_from_environment_each_request(self):
        database_url = "postgresql://auth_user:secret@db.internal/auth"
        os.environ["DATABASE_URL"] = "  " + database_url + "  "
        connection = FakeConnection()
        with mock.patch.object(
            auth_routes.psycopg, "connect", return_value=connection
        ) as connect, mock.patch.object(
            auth_routes,
            "login_account",
            side_effect=sessions.InvalidCredentials(),
        ):
            response = self.client.post(
                "/v1/auth/parent/login",
                json={"auth_subject": "user", "password": "wrong"},
            )
        self.assertEqual(response.status_code, 401)
        connect.assert_called_once_with(
            database_url, autocommit=True, connect_timeout=2
        )
        self.assertTrue(connection.closed)


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "BESIDE_TEST_DATABASE_URL is not set; skipping PostgreSQL integration tests",
)
@unittest.skipUnless(
    PSYCOPG_AVAILABLE and SERVER_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; "
    "skipping PostgreSQL integration tests",
)
class AppSessionIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = f"beside_fam01_{uuid.uuid4().hex[:16]}"
        cls.admin = psycopg.connect(TEST_DATABASE_URL, autocommit=True)
        cls.admin.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(cls.schema))
        )
        cls.admin.execute(
            sql.SQL("SET search_path TO {}").format(sql.Identifier(cls.schema))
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
            sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema))
        )
        self.admin.execute(
            "TRUNCATE TABLE "
            + ", ".join(ALL_TABLES)
            + " RESTART IDENTITY CASCADE"
        )
        self._database_url_was_set = "DATABASE_URL" in os.environ
        self._original_database_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = self.api_database_url
        self.addCleanup(self._restore_database_url)
        self.conn = self._connect(autocommit=True)
        self.addCleanup(self.conn.close)
        self.client = TestClient(auth_main.app)

    def _restore_database_url(self):
        if self._database_url_was_set:
            os.environ["DATABASE_URL"] = self._original_database_url  # type: ignore[assignment]
        else:
            os.environ.pop("DATABASE_URL", None)

    def _connect(self, *, autocommit: bool = True):
        conn = psycopg.connect(TEST_DATABASE_URL, autocommit=autocommit)
        conn.execute(
            sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema))
        )
        if not autocommit:
            conn.commit()
        return conn

    def _create_account(self, auth_subject=None, *, disabled=False):
        account_id = str(uuid.uuid4())
        if auth_subject is None:
            auth_subject = f"user-{uuid.uuid4().hex}"
        self.conn.execute(
            "INSERT INTO accounts (id, auth_subject, disabled_at) VALUES (%s, %s, %s)",
            (
                account_id,
                auth_subject,
                datetime.now(timezone.utc) if disabled else None,
            ),
        )
        return account_id, auth_subject

    def _provision(self, auth_subject, password="correct-horse-battery-staple"):
        return passwords.set_account_password(self.conn, auth_subject, password)

    def _login(self, application, auth_subject, password):
        return self.client.post(
            f"/v1/auth/{application}/login",
            json={"auth_subject": auth_subject, "password": password},
        )

    def _bearer(self, token):
        return {"Authorization": f"Bearer {token}"}

    def _get_session(self, application, token):
        return self.client.get(
            f"/v1/auth/{application}/session",
            headers=self._bearer(token),
        )

    def _logout(self, application, token):
        return self.client.post(
            f"/v1/auth/{application}/logout",
            headers=self._bearer(token),
        )

    def _digest(self, token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def test_normal_login_session_and_digest_only_storage(self):
        account_id, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        credential_id = self._provision(auth_subject, password)

        response = self._login("parent", auth_subject, password)
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        token = payload["token"]
        self.assertIsInstance(token, str)
        self.assertEqual(len(token), 43)
        self.assertRegex(token, TOKEN_PATTERN)
        self.assertEqual(payload["application"], "parent")
        self.assertTrue(payload["expires_at"])
        self.assertNotIn(password, response.text)

        credential_row = self.conn.execute(
            """
            SELECT id, account_id, algorithm, iterations, salt,
                   password_digest, retired_at
            FROM account_password_credentials
            WHERE account_id = %s
            """,
            (account_id,),
        ).fetchone()
        self.assertIsNotNone(credential_row)
        (
            stored_credential_id,
            stored_account_id,
            algorithm,
            iterations,
            salt,
            digest_bytes,
            retired_at,
        ) = credential_row
        self.assertEqual(stored_credential_id, credential_id)
        self.assertEqual(stored_account_id, account_id)
        self.assertEqual(algorithm, "pbkdf2_sha256")
        self.assertGreaterEqual(iterations, 600_000)
        self.assertEqual(len(bytes(salt)), 16)
        self.assertEqual(len(bytes(digest_bytes)), 32)
        self.assertNotEqual(bytes(digest_bytes), password.encode("utf-8"))
        self.assertIsNone(retired_at)
        self.assertNotIn(password, str(credential_row))

        session_row = self.conn.execute(
            """
            SELECT id, account_id, password_credential_id, application,
                   token_digest, issued_at, expires_at, revoked_at
            FROM app_sessions
            WHERE token_digest = %s
            """,
            (self._digest(token),),
        ).fetchone()
        self.assertIsNotNone(session_row)
        (
            session_id,
            stored_account_id,
            stored_credential_id,
            application,
            stored_digest,
            issued_at,
            expires_at,
            revoked_at,
        ) = session_row
        self.assertEqual(stored_account_id, account_id)
        self.assertEqual(stored_credential_id, credential_id)
        self.assertEqual(application, "parent")
        self.assertEqual(stored_digest, self._digest(token))
        self.assertNotIn(token, str(session_row))
        self.assertGreater(expires_at, issued_at)
        self.assertIsNone(revoked_at)

        columns = {
            row[0]
            for row in self.conn.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = %s AND table_name = 'app_sessions'
                """,
                (self.schema,),
            ).fetchall()
        }
        self.assertIn("token_digest", columns)
        self.assertNotIn("token", columns)
        self.assertNotIn("raw_token", columns)
        self.assertNotIn("session_token", columns)

        session_response = self._get_session("parent", token)
        self.assertEqual(session_response.status_code, 200)
        session_payload = session_response.json()
        self.assertEqual(session_payload["account_id"], account_id)
        self.assertEqual(session_payload["application"], "parent")
        self.assertEqual(session_payload["session_id"], session_id)
        self.assertNotIn("role", session_payload)

        # The login-name alias is accepted alongside auth_subject.
        alias_response = self.client.post(
            "/v1/auth/teacher/login",
            json={"username": auth_subject, "password": password},
        )
        self.assertEqual(alias_response.status_code, 200)
        self.assertEqual(alias_response.json()["application"], "teacher")

    def test_wrong_password_and_unknown_account_fail_identically(self):
        _, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        self._provision(auth_subject, password)

        wrong = self._login("parent", auth_subject, "definitely-wrong")
        unknown = self._login("parent", f"missing-{uuid.uuid4().hex}", password)
        no_password_subject = f"no-password-{uuid.uuid4().hex}"
        self._create_account(no_password_subject)
        no_password = self._login("parent", no_password_subject, password)
        disabled_subject = f"disabled-{uuid.uuid4().hex}"
        self._create_account(disabled_subject, disabled=True)
        self._provision(disabled_subject, password)
        disabled = self._login("parent", disabled_subject, password)

        for response in (wrong, unknown, no_password, disabled):
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json(), {"detail": "invalid credentials"})
        self.assertEqual(wrong.text, unknown.text)
        self.assertEqual(wrong.text, disabled.text)
        self.assertNotIn(auth_subject, wrong.text)
        self.assertNotIn(password, wrong.text)
        self.assertNotIn(disabled_subject, disabled.text)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM app_sessions"
            ).fetchone()[0],
            0,
        )

    def test_logout_revokes_only_the_presented_session(self):
        _, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        self._provision(auth_subject, password)
        first = self._login("parent", auth_subject, password).json()["token"]
        second = self._login("parent", auth_subject, password).json()["token"]
        self.assertNotEqual(first, second)

        response = self._logout("parent", first)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._logout("parent", first).status_code, 401)
        self.assertEqual(self._get_session("parent", first).status_code, 401)
        self.assertEqual(self._get_session("parent", second).status_code, 200)

        revoked_at = self.conn.execute(
            "SELECT revoked_at FROM app_sessions WHERE token_digest = %s",
            (self._digest(first),),
        ).fetchone()[0]
        self.assertIsNotNone(revoked_at)

    def test_parent_and_teacher_audiences_are_separated(self):
        account_id, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        self._provision(auth_subject, password)

        parent_token = self._login("parent", auth_subject, password).json()["token"]
        teacher_login = self._login("teacher", auth_subject, password)
        self.assertEqual(teacher_login.status_code, 200)
        teacher_token = teacher_login.json()["token"]
        self.assertNotEqual(parent_token, teacher_token)

        self.assertEqual(self._get_session("parent", parent_token).status_code, 200)
        self.assertEqual(self._get_session("teacher", parent_token).status_code, 401)
        self.assertEqual(self._logout("teacher", parent_token).status_code, 401)
        self.assertEqual(self._get_session("parent", parent_token).status_code, 200)

        self.assertEqual(self._get_session("teacher", teacher_token).status_code, 200)
        self.assertEqual(self._get_session("parent", teacher_token).status_code, 401)
        self.assertEqual(self._logout("parent", teacher_token).status_code, 401)
        self.assertEqual(self._get_session("teacher", teacher_token).status_code, 200)

        rows = self.conn.execute(
            "SELECT application FROM app_sessions WHERE account_id = %s",
            (account_id,),
        ).fetchall()
        self.assertEqual(sorted(row[0] for row in rows), ["parent", "teacher"])

    def test_expired_session_is_rejected(self):
        _, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        self._provision(auth_subject, password)
        token = self._login("parent", auth_subject, password).json()["token"]
        self.assertEqual(self._get_session("parent", token).status_code, 200)

        self.conn.execute(
            """
            UPDATE app_sessions
            SET expires_at = now() - interval '1 second'
            WHERE token_digest = %s
            """,
            (self._digest(token),),
        )
        expired = self._get_session("parent", token)
        self.assertEqual(expired.status_code, 401)
        self.assertEqual(expired.headers.get("www-authenticate"), "Bearer")
        self.assertEqual(self._logout("parent", token).status_code, 401)

        fresh_token = self._login("parent", auth_subject, password).json()["token"]
        self.assertEqual(self._get_session("parent", fresh_token).status_code, 200)

    def test_disabled_account_rejects_login_and_existing_sessions(self):
        account_id, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        self._provision(auth_subject, password)
        token = self._login("parent", auth_subject, password).json()["token"]
        self.assertEqual(self._get_session("parent", token).status_code, 200)

        self.conn.execute(
            "UPDATE accounts SET disabled_at = now() WHERE id = %s",
            (account_id,),
        )
        self.assertEqual(self._get_session("parent", token).status_code, 401)
        self.assertEqual(self._logout("parent", token).status_code, 401)
        denied = self._login("parent", auth_subject, password)
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json(), {"detail": "invalid credentials"})
        self.assertIsNotNone(
            self.conn.execute(
                "SELECT revoked_at FROM app_sessions WHERE token_digest = %s",
                (self._digest(token),),
            ).fetchone()[0]
        )

    def test_concurrent_disable_serializes_with_login_and_keeps_old_token_revoked(
        self,
    ):
        account_id, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        self._provision(auth_subject, password)

        login_in_verify = threading.Event()
        release_login = threading.Event()
        disable_started = threading.Event()
        disable_finished = threading.Event()
        result = {}
        errors = []
        result_lock = threading.Lock()

        original_verify = passwords.verify_password

        def blocking_verify(candidate, credential):
            verified = original_verify(candidate, credential)
            login_in_verify.set()
            if not release_login.wait(timeout=10):
                raise RuntimeError("timed out waiting to release login")
            return verified

        def login_worker():
            conn = self._connect(autocommit=True)
            try:
                token = sessions.login(
                    conn, "parent", auth_subject, password
                ).token
                with result_lock:
                    result["token"] = token
            except BaseException as exc:  # noqa: BLE001
                with result_lock:
                    errors.append(exc)
            finally:
                conn.close()

        def disable_worker():
            conn = self._connect(autocommit=False)
            try:
                disable_pid = conn.execute(
                    "SELECT pg_backend_pid()"
                ).fetchone()[0]
                with result_lock:
                    result["disable_pid"] = disable_pid
                disable_started.set()
                cur = conn.execute(
                    """
                    UPDATE accounts
                    SET disabled_at = now()
                    WHERE id = %s
                    """,
                    (account_id,),
                )
                conn.commit()
                with result_lock:
                    result["disable_rows"] = cur.rowcount
            except BaseException as exc:  # noqa: BLE001
                with result_lock:
                    errors.append(exc)
            finally:
                conn.close()
                disable_finished.set()

        login_thread = None
        disable_thread = None
        try:
            with mock.patch.object(
                passwords, "verify_password", side_effect=blocking_verify
            ):
                login_thread = threading.Thread(target=login_worker)
                login_thread.start()
                self.assertTrue(
                    login_in_verify.wait(timeout=10),
                    "login did not reach password verification",
                )
                disable_thread = threading.Thread(target=disable_worker)
                disable_thread.start()
                self.assertTrue(
                    disable_started.wait(timeout=10),
                    "disable did not start",
                )
                with result_lock:
                    disable_pid = result["disable_pid"]
                deadline = time.monotonic() + 10
                blocked_on_account_lock = False
                while time.monotonic() < deadline:
                    if disable_finished.is_set():
                        break
                    row = self.conn.execute(
                        """
                        SELECT wait_event_type
                        FROM pg_stat_activity
                        WHERE pid = %s
                        """,
                        (disable_pid,),
                    ).fetchone()
                    if row is not None and row[0] == "Lock":
                        blocked_on_account_lock = True
                        break
                    time.sleep(0.01)
                self.assertFalse(
                    disable_finished.is_set(),
                    "account disable committed while login was still verifying",
                )
                self.assertTrue(
                    blocked_on_account_lock,
                    "account disable did not wait for the login account lock",
                )
                release_login.set()
                login_thread.join(timeout=30)
                self.assertFalse(login_thread.is_alive(), "login thread deadlocked")
                disable_thread.join(timeout=30)
                self.assertFalse(
                    disable_thread.is_alive(), "disable thread deadlocked"
                )
        finally:
            release_login.set()
            if login_thread is not None:
                login_thread.join(timeout=30)
            if disable_thread is not None:
                disable_thread.join(timeout=30)

        self.assertEqual(errors, [])
        self.assertEqual(result.get("disable_rows"), 1)
        token = result.get("token")
        self.assertIsNotNone(token)

        # Re-enabling the account must not revive the token issued by the
        # login that was serialized after the disable trigger.
        self.conn.execute(
            "UPDATE accounts SET disabled_at = NULL WHERE id = %s",
            (account_id,),
        )
        self.assertEqual(self._get_session("parent", token).status_code, 401)
        revoked_at = self.conn.execute(
            "SELECT revoked_at FROM app_sessions WHERE token_digest = %s",
            (self._digest(token),),
        ).fetchone()[0]
        self.assertIsNotNone(revoked_at)

    def test_password_rotation_invalidates_old_password_and_sessions(self):
        account_id, auth_subject = self._create_account()
        old_password = "Old-Correct-Horse-Battery-1!"
        new_password = "New-Correct-Horse-Battery-2!"
        old_credential_id = self._provision(auth_subject, old_password)
        parent_token = self._login("parent", auth_subject, old_password).json()["token"]
        teacher_token = self._login("teacher", auth_subject, old_password).json()["token"]

        new_credential_id = self._provision(auth_subject, new_password)
        self.assertNotEqual(new_credential_id, old_credential_id)

        credentials = self.conn.execute(
            """
            SELECT id, retired_at
            FROM account_password_credentials
            WHERE account_id = %s
            """,
            (account_id,),
        ).fetchall()
        status_by_id = {row[0]: row[1] for row in credentials}
        self.assertEqual(len(status_by_id), 2)
        self.assertIsNotNone(status_by_id[old_credential_id])
        self.assertIsNone(status_by_id[new_credential_id])

        self.assertIsNotNone(
            self.conn.execute(
                "SELECT revoked_at FROM app_sessions WHERE token_digest = %s",
                (self._digest(parent_token),),
            ).fetchone()[0]
        )

        self.assertEqual(self._get_session("parent", parent_token).status_code, 401)
        self.assertEqual(self._get_session("teacher", teacher_token).status_code, 401)

        # Even if the explicit session revocation were cleared, the retired
        # credential still prevents the old session from authenticating.
        self.conn.execute(
            """
            UPDATE app_sessions
            SET revoked_at = NULL
            WHERE token_digest = %s
            """,
            (self._digest(parent_token),),
        )
        self.assertEqual(self._get_session("parent", parent_token).status_code, 401)

        self.assertEqual(
            self._login("parent", auth_subject, old_password).status_code, 401
        )
        new_login = self._login("parent", auth_subject, new_password)
        self.assertEqual(new_login.status_code, 200)
        new_token = new_login.json()["token"]
        self.assertEqual(self._get_session("parent", new_token).status_code, 200)

    def test_provisioning_requires_existing_account_and_never_registers(self):
        missing = f"missing-{uuid.uuid4().hex}"
        with self.assertRaises(passwords.PasswordCredentialError):
            self._provision(missing, "Correct-Horse-Battery-Staple-1!")
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM accounts WHERE auth_subject = %s",
                (missing,),
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM account_password_credentials"
            ).fetchone()[0],
            0,
        )

    def test_provisioning_and_login_work_on_autocommit_false_connection(self):
        _, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        conn = self._connect(autocommit=False)
        try:
            passwords.set_account_password(conn, auth_subject, password)
            self.assertEqual(
                self.conn.execute(
                    "SELECT count(*) FROM account_password_credentials"
                ).fetchone()[0],
                1,
            )
            token = sessions.login(
                conn, "parent", auth_subject, password
            ).token
            self.assertEqual(self._get_session("parent", token).status_code, 200)
        finally:
            conn.close()

    def test_login_failure_rate_limit_applies_to_known_and_unknown_accounts(self):
        _, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        self._provision(auth_subject, password)
        unknown_subject = f"missing-{uuid.uuid4().hex}"

        for subject in (auth_subject, unknown_subject):
            with self.subTest(subject=subject):
                for _ in range(sessions.MAX_LOGIN_FAILURES):
                    response = self._login("parent", subject, "wrong-password")
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(
                        response.json(), {"detail": "invalid credentials"}
                    )
                limited = self._login("parent", subject, password)
                self.assertEqual(limited.status_code, 429)
                self.assertGreater(int(limited.headers["retry-after"]), 0)
                self.assertEqual(
                    limited.json(), {"detail": "too many login attempts"}
                )
                self.assertNotIn(subject, limited.text)
                self.assertNotIn(password, limited.text)

        # A different application has an independent login key.
        self.assertEqual(
            self._login("teacher", auth_subject, password).status_code, 200
        )

    def test_concurrent_failed_logins_are_serialized_and_rate_limited(self):
        _, auth_subject = self._create_account()
        password = "Correct-Horse-Battery-Staple-1!"
        self._provision(auth_subject, password)
        barrier = threading.Barrier(6)
        outcomes = []
        errors = []
        lock = threading.Lock()

        def worker():
            conn = self._connect(autocommit=True)
            try:
                barrier.wait(timeout=5)
                try:
                    sessions.login(conn, "parent", auth_subject, "wrong-password")
                    outcome = "unexpected_success"
                except sessions.InvalidCredentials:
                    outcome = "invalid"
                except sessions.LoginRateLimited:
                    outcome = "rate_limited"
                with lock:
                    outcomes.append(outcome)
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive())

        self.assertEqual(errors, [])
        self.assertEqual(outcomes.count("invalid"), sessions.MAX_LOGIN_FAILURES)
        self.assertEqual(outcomes.count("rate_limited"), 1)
        self.assertEqual(outcomes.count("unexpected_success"), 0)

        failure_count, locked_until = self.conn.execute(
            """
            SELECT failure_count, locked_until
            FROM auth_login_attempts
            WHERE failure_count > 0
            """
        ).fetchone()
        self.assertEqual(failure_count, sessions.MAX_LOGIN_FAILURES)
        self.assertIsNotNone(locked_until)

        locked_login = self._login("parent", auth_subject, password)
        self.assertEqual(locked_login.status_code, 429)


if __name__ == "__main__":
    unittest.main()
