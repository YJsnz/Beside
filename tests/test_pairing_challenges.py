"""FAM-05 server-side time-limited pairing challenge tests.

Non-database validation/crypto tests run without a database.  Integration tests
run only when BESIDE_TEST_DATABASE_URL is set, using a fresh isolated
PostgreSQL schema with migrations 001 through 008 applied.
"""

from __future__ import annotations

import hashlib
import os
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
        from app.pairing import credentials as pairing_credentials  # noqa: E402
        from app.pairing import routes as pairing_routes  # noqa: E402
        from app.pairing import service as pairing_service  # noqa: E402

        SERVER_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        pairing_main = None
        pairing_credentials = None
        pairing_routes = None
        pairing_service = None
        SERVER_AVAILABLE = False
else:  # pragma: no cover - depends on test environment
    pairing_main = None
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
)
ALL_TABLES = (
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


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping non-database pairing tests",
)
class PairingCryptoValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ((*HMAC_ENV_NAMES, "DATABASE_URL"))
        self.addCleanup(_restore_environ, self._saved)
        for name in HMAC_ENV_NAMES:
            os.environ.pop(name, None)

    def test_hmac_digest_binds_challenge_id_and_key(self):
        os.environ["PAIRING_CODE_HMAC_KEY"] = TEST_HMAC_KEY
        key = pairing_service.load_code_hmac_key()
        self.assertEqual(key, TEST_HMAC_KEY.encode("utf-8"))

        challenge_a = str(uuid.uuid4())
        challenge_b = str(uuid.uuid4())
        code = "01234567"
        digest = pairing_service.compute_pairing_code_digest(
            challenge_a, code, key=key
        )
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(
            digest,
            pairing_service.compute_pairing_code_digest(
                challenge_a, code, key=key
            ),
        )
        self.assertNotEqual(
            digest,
            pairing_service.compute_pairing_code_digest(
                challenge_b, code, key=key
            ),
        )
        self.assertNotEqual(
            digest,
            pairing_service.compute_pairing_code_digest(
                challenge_a, "01234568", key=key
            ),
        )
        self.assertNotEqual(
            digest,
            pairing_service.compute_pairing_code_digest(
                challenge_a, code, key=b"fedcba9876543210" * 4
            ),
        )
        self.assertTrue(
            pairing_service.verify_pairing_code_digest(
                challenge_a, code, digest, key=key
            )
        )
        self.assertFalse(
            pairing_service.verify_pairing_code_digest(
                challenge_a, "01234568", digest, key=key
            )
        )
        self.assertFalse(
            pairing_service.verify_pairing_code_digest(
                challenge_a, code, "not-a-digest", key=key
            )
        )

    def test_confirmation_token_digest_is_sha256(self):
        token = "A" * 43
        self.assertEqual(
            pairing_service.compute_confirmation_token_digest(token),
            hashlib.sha256(token.encode("utf-8")).hexdigest(),
        )
        with self.assertRaises(pairing_service.InvalidPairingInput):
            pairing_service.compute_confirmation_token_digest(123)
        with self.assertRaises(pairing_service.InvalidPairingInput):
            pairing_service.compute_confirmation_token_digest(
                "x" * 1025
            )

    def test_missing_blank_or_weak_hmac_key_rejects_without_leaking(self):
        with self.assertRaises(pairing_service.MissingPairingKey):
            pairing_service.load_code_hmac_key()
        for value in ("", "   ", "short-secret", "x" * 31):
            with self.subTest(value=value):
                os.environ["PAIRING_CODE_HMAC_KEY"] = value
                with self.assertRaises(
                    pairing_service.PairingConfigurationError
                ) as caught:
                    pairing_service.load_code_hmac_key()
                if value.strip():
                    self.assertNotIn(value, str(caught.exception))

    def test_alias_hmac_key_is_accepted(self):
        os.environ["PAIRING_HMAC_KEY"] = TEST_HMAC_KEY
        self.assertEqual(
            pairing_service.load_code_hmac_key(),
            TEST_HMAC_KEY.encode("utf-8"),
        )

    def test_short_code_input_validation_is_bounded(self):
        for bad in (None, 12345678, "", "1234567", "123456789", "1234567a",
                    "１２３４５６７８", "00000000\n"):
            with self.subTest(bad=bad):
                with self.assertRaises(pairing_service.InvalidPairingInput):
                    pairing_service._require_short_code_input(bad)
        with self.assertRaises(pairing_service.InvalidPairingInput):
            pairing_service._require_id("x" * 129, "device_id")
        with self.assertRaises(pairing_service.InvalidPairingInput):
            pairing_service._require_id("bad id", "device_id")


@unittest.skipUnless(
    SERVER_AVAILABLE,
    "FastAPI/psycopg test dependencies are not installed; "
    "skipping route validation tests",
)
class PairingRouteValidationTests(unittest.TestCase):
    def setUp(self):
        self._saved = _save_environ((*HMAC_ENV_NAMES, "DATABASE_URL"))
        self.addCleanup(_restore_environ, self._saved)
        os.environ.pop("DATABASE_URL", None)
        for name in HMAC_ENV_NAMES:
            os.environ.pop(name, None)
        self.client = TestClient(pairing_main.app)

    def test_missing_or_malformed_bearer_returns_401_without_database(self):
        os.environ["PAIRING_CODE_HMAC_KEY"] = TEST_HMAC_KEY
        bad_headers = (
            {},
            {"Authorization": ""},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer a b"},
            {"Authorization": "Basic dXNlcjpwYXNz"},
            {"Authorization": "Bearer    "},
        )
        with mock.patch.object(
            pairing_routes.psycopg,
            "connect",
            side_effect=AssertionError("auth header must not touch db"),
        ) as connect:
            for headers in bad_headers:
                with self.subTest(headers=headers):
                    response = self.client.post(
                        "/v1/pairings", headers=headers
                    )
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(
                        response.headers.get("www-authenticate"), "Bearer"
                    )
                    self.assertEqual(
                        response.json(), {"detail": "unauthorized"}
                    )
            connect.assert_not_called()

    def test_missing_or_weak_hmac_key_returns_sanitized_503_without_database(self):
        token = "A" * 43
        weak_settings = (None, "", "   ", "too-short", "y" * 31)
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
                        "/v1/pairings",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(
                        response.json(), {"detail": "service unavailable"}
                    )
                    self.assertNotIn("PAIRING_CODE_HMAC_KEY", response.text)
                    if value and value.strip():
                        self.assertNotIn(value, response.text)
            connect.assert_not_called()

    def test_malformed_or_oversized_body_rejected_without_database(self):
        os.environ["PAIRING_CODE_HMAC_KEY"] = TEST_HMAC_KEY
        token = "A" * 43
        malformed_bodies = (
            b"{",
            b"[]",
            b"null",
            b"123",
            b'{"device_id":"x"}',
            b'{"bootstrap_ref":"public"}',
            b'{"x":1,"x":2}',
            b'{"x":NaN}',
            b'{"x":"\\u0000"}',
        )
        with mock.patch.object(
            pairing_routes.psycopg,
            "connect",
            side_effect=AssertionError("malformed body must not touch db"),
        ) as connect:
            for body in malformed_bodies:
                with self.subTest(body=body):
                    response = self.client.post(
                        "/v1/pairings",
                        content=body,
                        headers={
                            "Authorization": f"Bearer {token}",
                            "Content-Type": "application/json",
                        },
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.json(), {"detail": "invalid request"}
                    )
            oversized = self.client.post(
                "/v1/pairings",
                content=b"{" + b"x" * 4000 + b"}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )
            self.assertEqual(oversized.status_code, 413)
            connect.assert_not_called()

    def test_missing_database_url_returns_sanitized_503(self):
        os.environ["PAIRING_CODE_HMAC_KEY"] = TEST_HMAC_KEY
        response = self.client.post(
            "/v1/pairings",
            headers={"Authorization": "Bearer " + "A" * 43},
        )
        self.assertEqual(response.status_code, 503)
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
class PairingChallengeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = f"beside_fam05_{uuid.uuid4().hex[:16]}"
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
        # An independent observer connection proves committed side effects.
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

    def _create_family_admin(
        self, *, disabled=False, ended=False, is_admin=True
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
        return family_id, member_id, account_id

    def _post_pairing(self, token, body=None, client=None):
        client = client or self.client
        headers = {"Authorization": f"Bearer {token}"}
        if body is None:
            return client.post("/v1/pairings", headers=headers)
        if isinstance(body, bytes):
            headers["Content-Type"] = "application/json"
            return client.post("/v1/pairings", content=body, headers=headers)
        return client.post("/v1/pairings", json=body, headers=headers)

    def _issue_challenge(self, device_id):
        token = self._issue_factory_credential(device_id)
        response = self._post_pairing(token)
        self.assertEqual(response.status_code, 201)
        return response.json()

    def _count(self, table, where="TRUE", params=()):
        return self.observer.execute(
            f"SELECT count(*) FROM {table} WHERE {where}", params
        ).fetchone()[0]

    def test_factory_credentials_digest_auth_revocation_and_bootstrap_ref(self):
        device_id = self._create_device()
        self.assertEqual(self._count("device_factory_credentials"), 0)

        token = self._issue_factory_credential(device_id)
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        row = self.observer.execute(
            """
            SELECT id, device_id, token_digest, revoked_at
            FROM device_factory_credentials
            """
        ).fetchone()
        self.assertIsNotNone(row)
        credential_id, stored_device, digest, revoked_at = row
        self.assertEqual(stored_device, device_id)
        self.assertIsNone(revoked_at)
        self.assertEqual(
            digest, hashlib.sha256(token.encode("utf-8")).hexdigest()
        )
        row_text = self.observer.execute(
            "SELECT row_to_json(c)::text "
            "FROM device_factory_credentials AS c WHERE id = %s",
            (credential_id,),
        ).fetchone()[0]
        self.assertNotIn(token, row_text)

        principal = pairing_credentials.authenticate_factory_credential(
            self.conn, token
        )
        self.assertIsNotNone(principal)
        self.assertEqual(principal.device_id, device_id)
        self.assertEqual(principal.credential_id, credential_id)

        # bootstrap_ref is public and must never authenticate.
        bootstrap = self.observer.execute(
            "SELECT bootstrap_ref FROM devices WHERE id = %s", (device_id,)
        ).fetchone()[0]
        self.assertIsNone(
            pairing_credentials.authenticate_factory_credential(
                self.conn, bootstrap
            )
        )
        bootstrap_response = self._post_pairing(bootstrap)
        self.assertEqual(bootstrap_response.status_code, 401)

        # A token-shaped bootstrap_ref still has no credential digest row.
        public_looking = self._create_device(
            bootstrap_ref="Z" * 43
        )
        self.assertEqual(
            pairing_credentials.authenticate_factory_credential(
                self.conn, "Z" * 43
            ),
            None,
        )
        self.assertEqual(self._post_pairing("Z" * 43).status_code, 401)
        self.assertIsNotNone(public_looking)

        # Revocation is by opaque credential id, not by raw token.
        self.assertFalse(
            pairing_service.revoke_factory_credential(self.conn, token)
        )
        self.assertTrue(
            pairing_service.revoke_factory_credential(
                self.conn, credential_id
            )
        )
        self.assertFalse(
            pairing_service.revoke_factory_credential(
                self.conn, credential_id
            )
        )
        self.assertIsNone(
            pairing_credentials.authenticate_factory_credential(
                self.conn, token
            )
        )
        self.assertEqual(self._post_pairing(token).status_code, 401)

        # Missing devices cannot receive factory credentials.
        with self.assertRaises(
            pairing_credentials.FactoryCredentialError
        ):
            self._issue_factory_credential(str(uuid.uuid4()))

    def test_factory_credential_expiry_and_revoke_all_for_device(self):
        device_id = self._create_device()
        token = self._issue_factory_credential(
            device_id,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        self.assertIsNotNone(
            pairing_credentials.authenticate_factory_credential(
                self.conn, token
            )
        )
        self.observer.execute(
            """
            UPDATE device_factory_credentials
            SET expires_at = now() - interval '1 second'
            WHERE device_id = %s
            """,
            (device_id,),
        )
        self.assertIsNone(
            pairing_credentials.authenticate_factory_credential(
                self.conn, token
            )
        )
        self.assertEqual(self._post_pairing(token).status_code, 401)

        second = self._issue_factory_credential(device_id)
        third = self._issue_factory_credential(device_id)
        self.assertEqual(
            pairing_service.revoke_device_factory_credentials(
                self.conn, device_id
            ),
            3,
        )
        for expired_token in (token, second, third):
            self.assertIsNone(
                pairing_credentials.authenticate_factory_credential(
                    self.conn, expired_token
                )
            )

    def test_post_pairing_returns_secrets_once_and_stores_no_plaintext(self):
        device_id = self._create_device()
        token = self._issue_factory_credential(device_id)
        before = datetime.now(timezone.utc)
        response = self._post_pairing(token)
        after = datetime.now(timezone.utc)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        payload = response.json()
        self.assertEqual(
            set(payload),
            {"challenge_id", "code", "expires_at", "confirmation_token"},
        )
        self.assertRegex(payload["code"], r"^[0-9]{8}$")
        self.assertRegex(
            payload["confirmation_token"], r"^[A-Za-z0-9_-]{43}$"
        )
        expires_at = datetime.fromisoformat(payload["expires_at"])
        self.assertGreaterEqual(
            expires_at, before + timedelta(seconds=119)
        )
        self.assertLessEqual(
            expires_at, after + timedelta(seconds=121)
        )

        row = self.observer.execute(
            """
            SELECT id, device_id, code_digest, confirmation_token_digest,
                   failures, claimed_by, consumed_at, invalidated_at,
                   created_at, expires_at
            FROM pairing_challenges
            WHERE id = %s
            """,
            (payload["challenge_id"],),
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[1], device_id)
        self.assertEqual(int(row[4]), 0)
        self.assertIsNone(row[5])
        self.assertIsNone(row[6])
        self.assertIsNone(row[7])
        self.assertEqual(
            row[2],
            pairing_service.compute_pairing_code_digest(
                payload["challenge_id"],
                payload["code"],
                key=TEST_HMAC_KEY.encode("utf-8"),
            ),
        )
        self.assertEqual(
            row[3],
            hashlib.sha256(
                payload["confirmation_token"].encode("utf-8")
            ).hexdigest(),
        )
        row_text = self.observer.execute(
            "SELECT row_to_json(p)::text "
            "FROM pairing_challenges AS p WHERE id = %s",
            (payload["challenge_id"],),
        ).fetchone()[0]
        self.assertNotIn(payload["code"], row_text)
        self.assertNotIn(payload["confirmation_token"], row_text)
        self.assertNotIn(token, row_text)
        self.assertEqual(self._count("device_bindings"), 0)

        # Empty JSON object is accepted too, and the second issuance
        # invalidates the first challenge.
        second = self._post_pairing(token, body={})
        self.assertEqual(second.status_code, 201)
        second_payload = second.json()
        self.assertNotEqual(
            second_payload["challenge_id"], payload["challenge_id"]
        )
        first_state = self.observer.execute(
            "SELECT invalidated_at FROM pairing_challenges WHERE id = %s",
            (payload["challenge_id"],),
        ).fetchone()[0]
        self.assertIsNotNone(first_state)
        live_count = self._count(
            "pairing_challenges",
            "device_id = %s AND invalidated_at IS NULL "
            "AND consumed_at IS NULL",
            (device_id,),
        )
        self.assertEqual(live_count, 1)

    def test_unbindable_states_and_bound_device_rejected(self):
        for state in ("wipe_pending", "lost"):
            device_id = self._create_device(state=state)
            token = self._issue_factory_credential(device_id)
            response = self._post_pairing(token)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(
                response.json(), {"detail": "device not pairable"}
            )
            self.assertEqual(
                self._count(
                    "pairing_challenges",
                    "device_id = %s",
                    (device_id,),
                ),
                0,
            )

        bound_device = self._create_device()
        family_id, _, _ = self._create_family_admin()
        self.conn.execute(
            """
            INSERT INTO device_bindings (id, device_id, family_id)
            VALUES (%s, %s, %s)
            """,
            (str(uuid.uuid4()), bound_device, family_id),
        )
        token = self._issue_factory_credential(bound_device)
        response = self._post_pairing(token)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self._count("pairing_challenges"), 0)

        # State change after issuance also makes the claim fail.
        ready_device = self._create_device()
        challenge = self._issue_challenge(ready_device)
        _, admin_member_id, _ = self._create_family_admin()
        self.observer.execute(
            "UPDATE devices SET state = 'lost' WHERE id = %s",
            (ready_device,),
        )
        with self.assertRaises(pairing_service.DeviceNotPairable):
            pairing_service.claim_pairing_code(
                self.conn,
                ready_device,
                challenge["code"],
                admin_member_id,
            )
        self.assertEqual(
            self._count(
                "pairing_challenges",
                "id = %s AND claimed_by IS NULL",
                (challenge["challenge_id"],),
            ),
            1,
        )

    def test_device_dimension_rate_limit_and_superseding_challenge(self):
        device_id = self._create_device()
        token = self._issue_factory_credential(device_id)
        challenges = []
        for _ in range(pairing_service.MAX_CHALLENGES_PER_WINDOW):
            response = self._post_pairing(token)
            self.assertEqual(response.status_code, 201)
            challenges.append(response.json())

        limited = self._post_pairing(token)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(
            limited.json(), {"detail": "too many pairing requests"}
        )
        self.assertGreaterEqual(int(limited.headers["retry-after"]), 1)
        self.assertEqual(
            self._count(
                "pairing_challenges", "device_id = %s", (device_id,)
            ),
            pairing_service.MAX_CHALLENGES_PER_WINDOW,
        )
        # The rate-limited call must not invalidate the current challenge.
        _, admin_member_id, _ = self._create_family_admin()
        result = pairing_service.claim_pairing_code(
            self.conn,
            device_id,
            challenges[-1]["code"],
            admin_member_id,
        )
        self.assertEqual(result.admin_member_id, admin_member_id)

        # Another device has an independent rate bucket.
        other_device = self._create_device()
        other_token = self._issue_factory_credential(other_device)
        self.assertEqual(self._post_pairing(other_token).status_code, 201)

    def test_claim_expiry_failure_budget_and_committed_counts(self):
        device_id = self._create_device()
        challenge = self._issue_challenge(device_id)
        family_id, admin_member_id, _ = self._create_family_admin()

        # Wrong codes count and persist even when claim owns/commits its own
        # transaction and raises after commit.
        wrong_code = f"{(int(challenge['code']) + 1) % 100000000:08d}"
        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)
        with self.assertRaises(pairing_service.InvalidPairingCode):
            pairing_service.claim_pairing_code(
                conn, device_id, wrong_code, admin_member_id
            )
        self.assertEqual(
            self.observer.execute(
                "SELECT failures, claimed_by FROM pairing_challenges "
                "WHERE id = %s",
                (challenge["challenge_id"],),
            ).fetchone(),
            (1, None),
        )

        for expected in (2, 3, 4):
            with self.assertRaises(pairing_service.InvalidPairingCode):
                pairing_service.claim_pairing_code(
                    self.conn, device_id, wrong_code, admin_member_id
                )
            self.assertEqual(
                self.observer.execute(
                    "SELECT failures FROM pairing_challenges WHERE id = %s",
                    (challenge["challenge_id"],),
                ).fetchone()[0],
                expected,
            )

        with self.assertRaises(pairing_service.InvalidPairingCode):
            pairing_service.claim_pairing_code(
                self.conn, device_id, wrong_code, admin_member_id
            )
        failures, invalidated_at, claimed_by = self.observer.execute(
            "SELECT failures, invalidated_at, claimed_by "
            "FROM pairing_challenges WHERE id = %s",
            (challenge["challenge_id"],),
        ).fetchone()
        self.assertEqual(failures, pairing_service.MAX_PAIRING_FAILURES)
        self.assertIsNotNone(invalidated_at)
        self.assertIsNone(claimed_by)
        # Even the correct code can no longer claim an exhausted challenge.
        with self.assertRaises(pairing_service.PairingChallengeNotFound):
            pairing_service.claim_pairing_code(
                self.conn,
                device_id,
                challenge["code"],
                admin_member_id,
            )

        # Expiry is checked against database time and does not consume a
        # failure or claim the challenge.
        fresh_device = self._create_device()
        fresh = self._issue_challenge(fresh_device)
        self.observer.execute(
            "UPDATE pairing_challenges "
            "SET expires_at = now() - interval '1 second' "
            "WHERE id = %s",
            (fresh["challenge_id"],),
        )
        with self.assertRaises(pairing_service.PairingChallengeExpired):
            pairing_service.claim_pairing_code(
                self.conn,
                fresh_device,
                fresh["code"],
                admin_member_id,
            )
        self.assertEqual(
            self.observer.execute(
                "SELECT failures, claimed_by, consumed_at "
                "FROM pairing_challenges WHERE id = %s",
                (fresh["challenge_id"],),
            ).fetchone(),
            (0, None, None),
        )
        self.assertIsNotNone(family_id)

    def test_claim_expiry_uses_wall_clock_in_long_transaction(self):
        device_id = self._create_device()
        challenge = self._issue_challenge(device_id)
        _, admin_member_id, _ = self._create_family_admin()

        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)
        # Pin transaction_timestamp()/now() to transaction start, then make
        # the challenge expire relative to the real wall clock and wait past
        # that point inside the same transaction.
        conn.execute("SELECT now()")
        conn.execute(
            "UPDATE pairing_challenges "
            "SET expires_at = clock_timestamp() + interval '1 second' "
            "WHERE id = %s",
            (challenge["challenge_id"],),
        )
        time.sleep(1.5)

        with self.assertRaises(pairing_service.PairingChallengeExpired):
            pairing_service.claim_pairing_code(
                conn, device_id, challenge["code"], admin_member_id
            )
        conn.rollback()
        self.assertEqual(
            self.observer.execute(
                "SELECT failures, claimed_by, consumed_at "
                "FROM pairing_challenges WHERE id = %s",
                (challenge["challenge_id"],),
            ).fetchone(),
            (0, None, None),
        )

    def test_credential_expiry_uses_wall_clock_in_long_transaction(self):
        device_id = self._create_device()
        token = self._issue_factory_credential(
            device_id,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )

        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)
        conn.execute("SELECT now()")
        conn.execute(
            "UPDATE device_factory_credentials "
            "SET expires_at = clock_timestamp() + interval '1 second' "
            "WHERE device_id = %s",
            (device_id,),
        )
        time.sleep(1.5)

        self.assertIsNone(
            pairing_credentials.authenticate_factory_credential(conn, token)
        )
        conn.rollback()

    def test_issuance_window_uses_wall_clock_in_long_transaction(self):
        device_id = self._create_device()
        _ = self._issue_factory_credential(device_id)

        conn = self._connect(autocommit=False)
        self.addCleanup(conn.close)
        # Pin now() to the transaction start.  These five rows are inside the
        # stale transaction-start 300s window but outside the real wall-clock
        # window by the time the wait has elapsed.
        conn.execute("SELECT now()")
        for _ in range(pairing_service.MAX_CHALLENGES_PER_WINDOW):
            conn.execute(
                """
                INSERT INTO pairing_challenges (
                    id, device_id, code_digest,
                    confirmation_token_digest, expires_at,
                    failures, created_at, invalidated_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    clock_timestamp() - interval '299.5 seconds',
                    0,
                    clock_timestamp() - interval '299.5 seconds',
                    clock_timestamp() - interval '299.5 seconds'
                )
                """,
                (
                    str(uuid.uuid4()),
                    device_id,
                    "0" * 64,
                    "0" * 64,
                ),
            )
        time.sleep(1.5)

        before = datetime.now(timezone.utc)
        secret = pairing_service.issue_pairing_challenge(conn, device_id)
        after = datetime.now(timezone.utc)
        conn.commit()

        self.assertGreaterEqual(
            secret.expires_at, before + timedelta(seconds=119)
        )
        self.assertLessEqual(
            secret.expires_at, after + timedelta(seconds=121)
        )
        self.assertEqual(
            self._count(
                "pairing_challenges",
                "device_id = %s AND invalidated_at IS NULL "
                "AND consumed_at IS NULL",
                (device_id,),
            ),
            1,
        )

    def test_claim_once_requires_effective_admin_and_no_binding(self):
        device_id = self._create_device()
        challenge = self._issue_challenge(device_id)
        family_id, admin_member_id, _ = self._create_family_admin()

        # Invalid administrators cannot claim or burn a failure attempt.
        _, non_admin_member, _ = self._create_family_admin(is_admin=False)
        _, ended_member, _ = self._create_family_admin(ended=True)
        _, disabled_member, _ = self._create_family_admin(disabled=True)
        for bad_member in (
            non_admin_member,
            ended_member,
            disabled_member,
            str(uuid.uuid4()),
        ):
            with self.subTest(bad_member=bad_member):
                with self.assertRaises(
                    pairing_service.InvalidFamilyAdmin
                ):
                    pairing_service.claim_pairing_code(
                        self.conn,
                        device_id,
                        challenge["code"],
                        bad_member,
                    )
        self.assertEqual(
            self.observer.execute(
                "SELECT failures, claimed_by, consumed_at "
                "FROM pairing_challenges WHERE id = %s",
                (challenge["challenge_id"],),
            ).fetchone(),
            (0, None, None),
        )

        result = pairing_service.claim_pairing_code(
            self.conn,
            device_id,
            challenge["code"],
            admin_member_id,
        )
        self.assertEqual(result.challenge_id, challenge["challenge_id"])
        self.assertEqual(result.device_id, device_id)
        self.assertEqual(result.family_id, family_id)
        self.assertEqual(result.admin_member_id, admin_member_id)

        row = self.observer.execute(
            """
            SELECT claimed_by, consumed_at, failures
            FROM pairing_challenges WHERE id = %s
            """,
            (challenge["challenge_id"],),
        ).fetchone()
        self.assertEqual(row, (admin_member_id, None, 0))
        # Claiming never creates a binding or skips local confirmation.
        self.assertEqual(self._count("device_bindings"), 0)

        # Retrying with the same or another effective administrator fails.
        with self.assertRaises(
            pairing_service.PairingChallengeAlreadyClaimed
        ):
            pairing_service.claim_pairing_code(
                self.conn,
                device_id,
                challenge["code"],
                admin_member_id,
            )
        _, other_admin, _ = self._create_family_admin()
        with self.assertRaises(
            pairing_service.PairingChallengeAlreadyClaimed
        ):
            pairing_service.claim_pairing_code(
                self.conn,
                device_id,
                challenge["code"],
                other_admin,
            )
        self.assertEqual(
            self.observer.execute(
                "SELECT claimed_by FROM pairing_challenges WHERE id = %s",
                (challenge["challenge_id"],),
            ).fetchone()[0],
            admin_member_id,
        )
        self.assertEqual(self._count("device_bindings"), 0)

    def test_concurrent_claims_allow_exactly_one_winner(self):
        device_id = self._create_device()
        challenge = self._issue_challenge(device_id)
        _, admin_a, _ = self._create_family_admin()
        _, admin_b, _ = self._create_family_admin()

        barrier = threading.Barrier(2)
        outcomes = []
        unexpected = []
        lock = threading.Lock()

        def worker(member_id):
            conn = self._connect(autocommit=True)
            try:
                barrier.wait(timeout=5)
                result = pairing_service.claim_pairing_code(
                    conn, device_id, challenge["code"], member_id
                )
                with lock:
                    outcomes.append(("won", result.admin_member_id))
            except pairing_service.PairingError as exc:
                with lock:
                    outcomes.append(("lost", type(exc).__name__))
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    unexpected.append(exc)
            finally:
                conn.close()

        threads = [
            threading.Thread(target=worker, args=(admin_a,)),
            threading.Thread(target=worker, args=(admin_b,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), "claim worker deadlocked")

        self.assertEqual(unexpected, [])
        self.assertEqual(len(outcomes), 2)
        winners = [item for item in outcomes if item[0] == "won"]
        losers = [item for item in outcomes if item[0] == "lost"]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(losers), 1)
        self.assertEqual(losers[0][1], "PairingChallengeAlreadyClaimed")
        claimed_by = self.observer.execute(
            "SELECT claimed_by FROM pairing_challenges WHERE id = %s",
            (challenge["challenge_id"],),
        ).fetchone()[0]
        self.assertEqual(claimed_by, winners[0][1])
        self.assertEqual(self._count("device_bindings"), 0)

    def test_concurrent_wrong_codes_commit_failure_limit(self):
        device_id = self._create_device()
        challenge = self._issue_challenge(device_id)
        _, admin_member_id, _ = self._create_family_admin()
        wrong_code = f"{(int(challenge['code']) + 7) % 100000000:08d}"

        workers = pairing_service.MAX_PAIRING_FAILURES
        barrier = threading.Barrier(workers)
        unexpected = []
        lock = threading.Lock()

        def worker():
            conn = self._connect(autocommit=True)
            try:
                barrier.wait(timeout=5)
                pairing_service.claim_pairing_code(
                    conn, device_id, wrong_code, admin_member_id
                )
                raise AssertionError("wrong code should not succeed")
            except pairing_service.InvalidPairingCode:
                pass
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    unexpected.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), "wrong-code worker deadlocked")

        self.assertEqual(unexpected, [])
        row = self.observer.execute(
            "SELECT failures, invalidated_at, claimed_by "
            "FROM pairing_challenges WHERE id = %s",
            (challenge["challenge_id"],),
        ).fetchone()
        self.assertEqual(row[0], pairing_service.MAX_PAIRING_FAILURES)
        self.assertIsNotNone(row[1])
        self.assertIsNone(row[2])
        with self.assertRaises(pairing_service.PairingError):
            pairing_service.claim_pairing_code(
                self.conn,
                device_id,
                challenge["code"],
                admin_member_id,
            )


if __name__ == "__main__":
    unittest.main()
