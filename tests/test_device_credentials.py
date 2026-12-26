"""SYNC-08 device credential tests.

Integration tests run only when BESIDE_TEST_DATABASE_URL is set. Each run uses
a fresh isolated PostgreSQL schema with migrations 001, 002 and 003 applied.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
import unittest
from unittest import mock
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
DB_DIR = SERVER_DIR / "db"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.devices.credentials import (  # noqa: E402
    DeviceCredentialError,
    DevicePrincipal,
    authenticate_device,
    issue_device_credential,
    revoke_device_credential,
)

TEST_DATABASE_URL = os.environ.get("BESIDE_TEST_DATABASE_URL")
MIGRATIONS = (
    "001_core.sql",
    "002_reading_summary.sql",
    "003_device_credentials.sql",
)
ALL_TABLES = (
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


def _future(seconds: int = 3600) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "BESIDE_TEST_DATABASE_URL is not set; skipping PostgreSQL integration tests",
)
class DeviceCredentialsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = f"beside_sync08_{uuid.uuid4().hex[:16]}"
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
        self.conn = self._connect(autocommit=True)

    def tearDown(self):
        self.conn.close()

    def _connect(self, *, autocommit: bool = True):
        conn = psycopg.connect(TEST_DATABASE_URL, autocommit=autocommit)
        conn.execute(
            sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema))
        )
        if not autocommit:
            conn.commit()
        return conn

    def _ready_binding(self):
        device_id = str(uuid.uuid4())
        family_id = str(uuid.uuid4())
        binding_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO devices (id, bootstrap_ref, state) VALUES (%s, %s, 'ready')",
            (device_id, f"boot-{uuid.uuid4()}"),
        )
        self.conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (family_id, "Test family"),
        )
        self.conn.execute(
            "INSERT INTO device_bindings (id, device_id, family_id) VALUES (%s, %s, %s)",
            (binding_id, device_id, family_id),
        )
        return device_id, binding_id, family_id

    def _credential_row(self, device_id):
        return self.conn.execute(
            """
            SELECT id, device_id, binding_id, token_digest, expires_at, revoked_at
            FROM device_credentials
            WHERE device_id = %s
            """,
            (device_id,),
        ).fetchone()

    def test_issue_stores_only_uuid_id_digest_and_expiry(self):
        device_id, binding_id, _ = self._ready_binding()
        expires_at = _future()
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=expires_at
        )

        self.assertIsInstance(token, str)
        # secrets.token_urlsafe(32) produces exactly 43 URL-safe characters.
        self.assertEqual(len(token), 43)
        self.assertRegex(token, r"\A[A-Za-z0-9_-]{43}\Z")

        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        row = self._credential_row(device_id)
        self.assertIsNotNone(row)
        credential_id, stored_device, stored_binding, stored_digest, stored_exp, revoked = row
        self.assertEqual(stored_device, device_id)
        self.assertEqual(stored_binding, binding_id)
        self.assertEqual(stored_digest, digest)
        self.assertEqual(len(stored_digest), 64)
        self.assertNotEqual(stored_digest, token)
        self.assertNotIn(token, str(row))
        self.assertIsNotNone(stored_exp)
        self.assertIsNone(revoked)
        self.assertEqual(str(uuid.UUID(credential_id)), credential_id)
        self.assertEqual(uuid.UUID(credential_id).version, 4)

        columns = {
            r[0]
            for r in self.conn.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = %s AND table_name = 'device_credentials'
                """,
                (self.schema,),
            ).fetchall()
        }
        self.assertIn("token_digest", columns)
        self.assertNotIn("token", columns)
        self.assertNotIn("raw_token", columns)
        self.assertNotIn("plaintext", columns)

    def test_issue_generates_fresh_token_and_id_each_time(self):
        device_id, binding_id, _ = self._ready_binding()
        token_one = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        token_two = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        self.assertNotEqual(token_one, token_two)
        rows = self.conn.execute(
            "SELECT id FROM device_credentials WHERE device_id = %s",
            (device_id,),
        ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0][0], rows[1][0])
        self.assertIsNotNone(authenticate_device(self.conn, token_one))
        self.assertIsNotNone(authenticate_device(self.conn, token_two))

    def test_authenticate_returns_immutable_principal(self):
        device_id, binding_id, _ = self._ready_binding()
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        row = self._credential_row(device_id)
        credential_id = row[0]

        principal = authenticate_device(self.conn, token)
        self.assertIsInstance(principal, DevicePrincipal)
        self.assertEqual(principal.device_id, device_id)
        self.assertEqual(principal.binding_id, binding_id)
        self.assertEqual(principal.credential_id, credential_id)
        with self.assertRaises(AttributeError):
            principal.device_id = "other-device"

        tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
        self.assertIsNone(authenticate_device(self.conn, tampered))
        self.assertIsNone(authenticate_device(self.conn, "not-a-real-token"))

    def test_authenticate_handles_invalid_token_input_safely(self):
        for token in (
            None,
            "",
            " ",
            123,
            b"raw-token-bytes",
            "has\x00nul",
            "x" * 5000,
        ):
            self.assertIsNone(authenticate_device(self.conn, token))

    def test_authenticate_rejects_malformed_tokens_before_hashing(self):
        device_id, binding_id, _ = self._ready_binding()
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        self.assertEqual(len(token), 43)
        self.assertRegex(token, r"\A[A-Za-z0-9_-]{43}\Z")
        self.assertIsNotNone(authenticate_device(self.conn, token))

        malformed = (
            token[:42],
            token + "A",
            token[:42] + "=",
            token[:42] + "+",
            token[:42] + "/",
            token[:42] + " ",
            token[:42] + "\n",
            token[:42] + "\x00",
            token[:42] + "é",
            token[:42] + "\u00e9",
            token[:42] + "\uff21",
            token[:42] + "\u0661",
            token[:42] + "\ud800",
            token[:21] + "\udfff" + token[22:],
            "\ud800" * 43,
            "é" * 43,
            "A" * 42 + "\u0661",
        )
        with mock.patch(
            "app.devices.credentials._token_digest",
            side_effect=AssertionError("malformed token must not be hashed"),
        ) as digest_spy:
            for candidate in malformed:
                with self.subTest(token=repr(candidate)):
                    self.assertIsNone(authenticate_device(self.conn, candidate))
            digest_spy.assert_not_called()

    def test_expired_credential_is_rejected(self):
        device_id, binding_id, _ = self._ready_binding()
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        credential_id = self._credential_row(device_id)[0]
        self.assertIsNotNone(authenticate_device(self.conn, token))

        self.conn.execute(
            """
            UPDATE device_credentials
            SET expires_at = now() - interval '1 second'
            WHERE id = %s
            """,
            (credential_id,),
        )
        self.assertIsNone(authenticate_device(self.conn, token))

    def test_revoked_credential_is_rejected_and_revoke_is_idempotent(self):
        device_id, binding_id, _ = self._ready_binding()
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        credential_id = self._credential_row(device_id)[0]

        # Revocation is ID-based: a raw token is not treated as a credential id.
        self.assertFalse(revoke_device_credential(self.conn, token))
        self.assertIsNotNone(authenticate_device(self.conn, token))

        self.assertTrue(revoke_device_credential(self.conn, credential_id))
        self.assertIsNotNone(self._credential_row(device_id)[5])
        self.assertIsNone(authenticate_device(self.conn, token))
        self.assertFalse(revoke_device_credential(self.conn, credential_id))
        self.assertFalse(revoke_device_credential(self.conn, str(uuid.uuid4())))

    def test_revoke_validates_credential_id(self):
        for credential_id in (None, "", " ", 123, "has\x00nul"):
            with self.assertRaises(ValueError):
                revoke_device_credential(self.conn, credential_id)

    def test_wrong_binding_rejected_on_issue_and_auth(self):
        device_a, binding_a, _ = self._ready_binding()
        device_b, binding_b, _ = self._ready_binding()

        with self.assertRaises(ValueError):
            issue_device_credential(
                self.conn, device_a, binding_b, expires_at=_future()
            )
        self.assertIsNone(self._credential_row(device_a))

        token = issue_device_credential(
            self.conn, device_a, binding_a, expires_at=_future()
        )
        credential_id = self._credential_row(device_a)[0]
        self.assertIsNotNone(authenticate_device(self.conn, token))

        # Even if stored data is tampered with so the binding belongs to
        # another device, authentication verifies the device/binding match.
        self.conn.execute(
            "UPDATE device_credentials SET binding_id = %s WHERE id = %s",
            (binding_b, credential_id),
        )
        self.assertIsNone(authenticate_device(self.conn, token))

        # And a credential whose device does not match its binding is rejected.
        self.conn.execute(
            """
            UPDATE device_credentials
            SET device_id = %s, binding_id = %s
            WHERE id = %s
            """,
            (device_b, binding_a, credential_id),
        )
        self.assertIsNone(authenticate_device(self.conn, token))

    def test_device_state_must_be_ready_for_issue_and_auth(self):
        device_id, binding_id, _ = self._ready_binding()
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        credential_id = self._credential_row(device_id)[0]

        for state in ("lost", "wipe_pending"):
            self.conn.execute(
                "UPDATE devices SET state = %s WHERE id = %s",
                (state, device_id),
            )
            self.assertIsNone(authenticate_device(self.conn, token))
            with self.assertRaises(ValueError):
                issue_device_credential(
                    self.conn, device_id, binding_id, expires_at=_future()
                )

        self.conn.execute(
            "UPDATE devices SET state = 'ready' WHERE id = %s", (device_id,)
        )
        self.assertIsNotNone(authenticate_device(self.conn, token))

        # Only one credential was ever created; failed issues wrote nothing.
        count = self.conn.execute(
            "SELECT count(*) FROM device_credentials WHERE device_id = %s",
            (device_id,),
        ).fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_credentials WHERE id = %s",
                (credential_id,),
            ).fetchone()[0],
            1,
        )

    def test_unlinked_binding_rejects_existing_and_new_credentials(self):
        device_id, binding_id, family_id = self._ready_binding()
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        self.assertIsNotNone(authenticate_device(self.conn, token))

        self.conn.execute(
            "UPDATE device_bindings SET ended_at = now() WHERE id = %s",
            (binding_id,),
        )
        self.assertIsNone(authenticate_device(self.conn, token))

        with self.assertRaises(ValueError):
            issue_device_credential(
                self.conn, device_id, binding_id, expires_at=_future()
            )

        # Re-binding the device does not revive credentials for the old link.
        new_binding_id = str(uuid.uuid4())
        new_family_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO families (id, label) VALUES (%s, %s)",
            (new_family_id, "New family"),
        )
        self.conn.execute(
            "INSERT INTO device_bindings (id, device_id, family_id) VALUES (%s, %s, %s)",
            (new_binding_id, device_id, new_family_id),
        )
        self.assertIsNone(authenticate_device(self.conn, token))
        self.assertIsNotNone(
            issue_device_credential(
                self.conn, device_id, new_binding_id, expires_at=_future()
            )
        )
        # The old, ended binding is still not issuable.
        with self.assertRaises(ValueError):
            issue_device_credential(
                self.conn, device_id, binding_id, expires_at=_future()
            )

    def test_issue_rejects_missing_device_or_binding(self):
        device_id, binding_id, _ = self._ready_binding()
        with self.assertRaises(ValueError):
            issue_device_credential(
                self.conn, device_id, str(uuid.uuid4()), expires_at=_future()
            )
        with self.assertRaises(ValueError):
            issue_device_credential(
                self.conn, str(uuid.uuid4()), binding_id, expires_at=_future()
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_credentials"
            ).fetchone()[0],
            0,
        )

    def test_issue_validates_arguments_without_partial_writes(self):
        device_id, binding_id, _ = self._ready_binding()
        valid_expiry = _future()
        invalid_calls = (
            lambda: issue_device_credential(
                self.conn, "", binding_id, expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, " ", binding_id, expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, None, binding_id, expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, 123, binding_id, expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, "dev\x00ice", binding_id, expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, device_id, "", expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, device_id, " ", expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, device_id, None, expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, device_id, 123, expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, device_id, "bin\x00ding", expires_at=valid_expiry
            ),
            lambda: issue_device_credential(
                self.conn, device_id, binding_id, expires_at=None
            ),
            lambda: issue_device_credential(
                self.conn, device_id, binding_id, expires_at="tomorrow"
            ),
            lambda: issue_device_credential(
                self.conn,
                device_id,
                binding_id,
                expires_at=datetime.now(),
            ),
            lambda: issue_device_credential(
                self.conn,
                device_id,
                binding_id,
                expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            ),
        )
        for call in invalid_calls:
            with self.assertRaises((ValueError, DeviceCredentialError)):
                call()
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_credentials"
            ).fetchone()[0],
            0,
        )

        # Valid input still works after all rejected attempts.
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=valid_expiry
        )
        self.assertIsNotNone(authenticate_device(self.conn, token))

    def test_issue_and_revoke_commit_with_autocommit_false_connection(self):
        device_id, binding_id, _ = self._ready_binding()
        conn = self._connect(autocommit=False)
        try:
            token = issue_device_credential(
                conn, device_id, binding_id, expires_at=_future()
            )
            row = self.conn.execute(
                "SELECT id, token_digest FROM device_credentials WHERE device_id = %s",
                (device_id,),
            ).fetchone()
            self.assertIsNotNone(row)
            credential_id, digest = row
            self.assertEqual(digest, hashlib.sha256(token.encode("utf-8")).hexdigest())
            self.assertIsNotNone(authenticate_device(self.conn, token))

            self.assertTrue(revoke_device_credential(conn, credential_id))
            self.assertIsNone(authenticate_device(self.conn, token))
        finally:
            conn.close()

    def test_concurrent_issue_on_same_binding_locks_and_succeeds(self):
        device_id, binding_id, _ = self._ready_binding()
        expires_at = _future()
        barrier = threading.Barrier(2)
        tokens = []
        errors = []
        lock = threading.Lock()

        def worker():
            conn = self._connect(autocommit=True)
            try:
                barrier.wait(timeout=5)
                token = issue_device_credential(
                    conn, device_id, binding_id, expires_at=expires_at
                )
                with lock:
                    tokens.append(token)
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(tokens), 2)
        self.assertNotEqual(tokens[0], tokens[1])
        for token in tokens:
            self.assertIsNotNone(authenticate_device(self.conn, token))

    def test_concurrent_revoke_is_atomic(self):
        device_id, binding_id, _ = self._ready_binding()
        token = issue_device_credential(
            self.conn, device_id, binding_id, expires_at=_future()
        )
        credential_id = self._credential_row(device_id)[0]
        barrier = threading.Barrier(2)
        results = []
        errors = []
        lock = threading.Lock()

        def worker():
            conn = self._connect(autocommit=True)
            try:
                barrier.wait(timeout=5)
                revoked = revoke_device_credential(conn, credential_id)
                with lock:
                    results.append(revoked)
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), [False, True])
        self.assertIsNone(authenticate_device(self.conn, token))

    def test_issue_waits_for_binding_lock_and_sees_unlink(self):
        device_id, binding_id, _ = self._ready_binding()
        expires_at = _future()
        lock_conn = self._connect(autocommit=False)
        worker = None
        try:
            lock_conn.execute(
                "SELECT 1 FROM device_bindings WHERE id = %s FOR UPDATE",
                (binding_id,),
            )
            started = threading.Event()
            outcome = {}

            def run_issue():
                conn = self._connect(autocommit=True)
                try:
                    started.set()
                    try:
                        outcome["token"] = issue_device_credential(
                            conn, device_id, binding_id, expires_at=expires_at
                        )
                    except BaseException as exc:  # noqa: BLE001
                        outcome["error"] = exc
                finally:
                    conn.close()

            worker = threading.Thread(target=run_issue)
            worker.start()
            self.assertTrue(started.wait(timeout=5))
            time.sleep(0.2)
            blocked = worker.is_alive()

            lock_conn.execute(
                "UPDATE device_bindings SET ended_at = now() WHERE id = %s",
                (binding_id,),
            )
            lock_conn.commit()
            worker.join(timeout=10)
            self.assertFalse(worker.is_alive())
        finally:
            if worker is not None and worker.is_alive():
                worker.join(timeout=5)
            try:
                lock_conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            finally:
                lock_conn.close()

        self.assertTrue(blocked, "issue should wait on the locked binding row")
        self.assertNotIn("token", outcome)
        self.assertIn("error", outcome)
        self.assertIsInstance(outcome["error"], ValueError)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_credentials WHERE device_id = %s",
                (device_id,),
            ).fetchone()[0],
            0,
        )

    def test_issue_waits_for_device_lock_and_sees_state_change(self):
        device_id, binding_id, _ = self._ready_binding()
        expires_at = _future()
        lock_conn = self._connect(autocommit=False)
        worker = None
        try:
            lock_conn.execute(
                "SELECT 1 FROM devices WHERE id = %s FOR UPDATE",
                (device_id,),
            )
            started = threading.Event()
            outcome = {}

            def run_issue():
                conn = self._connect(autocommit=True)
                try:
                    started.set()
                    try:
                        outcome["token"] = issue_device_credential(
                            conn, device_id, binding_id, expires_at=expires_at
                        )
                    except BaseException as exc:  # noqa: BLE001
                        outcome["error"] = exc
                finally:
                    conn.close()

            worker = threading.Thread(target=run_issue)
            worker.start()
            self.assertTrue(started.wait(timeout=5))
            time.sleep(0.2)
            blocked = worker.is_alive()

            lock_conn.execute(
                "UPDATE devices SET state = 'lost' WHERE id = %s",
                (device_id,),
            )
            lock_conn.commit()
            worker.join(timeout=10)
            self.assertFalse(worker.is_alive())
        finally:
            if worker is not None and worker.is_alive():
                worker.join(timeout=5)
            try:
                lock_conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            finally:
                lock_conn.close()

        self.assertTrue(blocked, "issue should wait on the locked device row")
        self.assertNotIn("token", outcome)
        self.assertIn("error", outcome)
        self.assertIsInstance(outcome["error"], ValueError)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM device_credentials WHERE device_id = %s",
                (device_id,),
            ).fetchone()[0],
            0,
        )


if __name__ == "__main__":
    unittest.main()
