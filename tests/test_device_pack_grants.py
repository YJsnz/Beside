"""SYNC-10 device pack grant tests.

Database tests are gated on ``BESIDE_TEST_DATABASE_URL`` (falling back to
``TEST_DATABASE_URL`` and then ``DATABASE_URL``) because they require a live
PostgreSQL server.  Each test class creates an isolated PostgreSQL schema,
applies migrations 001-004 into it, and drops the schema when finished.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "software" / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

try:
    import psycopg
except Exception:  # pragma: no cover - environment gated
    psycopg = None

from app.catalog import device_grants

DB_URL = (
    os.environ.get("BESIDE_TEST_DATABASE_URL")
    or os.environ.get("TEST_DATABASE_URL")
    or os.environ.get("DATABASE_URL")
)
DB_READY = psycopg is not None and bool(DB_URL)
requires_db = unittest.skipUnless(
    DB_READY,
    "PostgreSQL test database (BESIDE_TEST_DATABASE_URL, TEST_DATABASE_URL "
    "or DATABASE_URL) not configured",
)


class _DatabaseCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.schema = "sync10_test_" + uuid.uuid4().hex
        cls.admin = None
        cls.conn = None

        def cleanup():
            try:
                if cls.conn is not None:
                    try:
                        cls.conn.close()
                    except Exception:
                        pass
                if cls.admin is not None:
                    try:
                        with cls.admin.cursor() as cur:
                            cur.execute(
                                f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE'
                            )
                    except Exception:
                        pass
                    finally:
                        cls.admin.close()
            finally:
                cls.conn = None
                cls.admin = None

        # Register cleanup before any setup step so a failure while creating
        # the schema, connecting, or applying migrations still cleans up.
        cls.addClassCleanup(cleanup)

        cls.admin = psycopg.connect(DB_URL, autocommit=True)
        with cls.admin.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{cls.schema}"')
        cls.conn = cls._connect(autocommit=True)
        cls._apply_migrations(cls.conn)

    @classmethod
    def _connect(cls, *, autocommit=True):
        return psycopg.connect(
            DB_URL,
            autocommit=autocommit,
            options=f"-c search_path={cls.schema}",
        )

    @classmethod
    def _apply_migrations(cls, conn):
        db_dir = SERVER / "db"
        names = (
            "001_core.sql",
            "002_reading_summary.sql",
            "003_device_credentials.sql",
            "004_device_pack_grants.sql",
        )
        for name in names:
            script = (db_dir / name).read_text(encoding="utf-8")
            # psycopg3 executes multi-statement scripts via Connection.execute
            # (simple query protocol); cursor_factory is not a psycopg3 API.
            conn.execute(script)

    def _seed(self, *, state="ready"):
        tag = uuid.uuid4().hex
        ids = SimpleNamespace(
            family_id=f"family-{tag}",
            child_id=f"child-{tag}",
            device_id=f"device-{tag}",
            binding_id=f"binding-{tag}",
            profile_id=f"profile-{tag}",
            pack_id=f"pack-{tag}",
        )
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO families(id, label) VALUES (%s, %s)",
                (ids.family_id, "family"),
            )
            cur.execute(
                "INSERT INTO children(id, family_id, nickname) VALUES (%s, %s, %s)",
                (ids.child_id, ids.family_id, "kid"),
            )
            cur.execute(
                "INSERT INTO devices(id, bootstrap_ref, state) VALUES (%s, %s, %s)",
                (ids.device_id, f"boot-{tag}", state),
            )
            cur.execute(
                """
                INSERT INTO device_bindings(id, device_id, family_id)
                VALUES (%s, %s, %s)
                """,
                (ids.binding_id, ids.device_id, ids.family_id),
            )
            cur.execute(
                """
                INSERT INTO device_profiles(id, binding_id, child_id, family_id)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    ids.profile_id,
                    ids.binding_id,
                    ids.child_id,
                    ids.family_id,
                ),
            )
            cur.execute(
                """
                INSERT INTO story_packs
                    (id, book_id, edition_id, revision, manifest_key)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (ids.pack_id, f"book-{tag}", f"edition-{tag}", 1, f"key-{tag}"),
            )
        return ids

    def _add_profile(self, seeded):
        tag = uuid.uuid4().hex
        child_id = f"child-{tag}"
        profile_id = f"profile-{tag}"
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO children(id, family_id, nickname) VALUES (%s, %s, %s)",
                (child_id, seeded.family_id, "other-kid"),
            )
            cur.execute(
                """
                INSERT INTO device_profiles(id, binding_id, child_id, family_id)
                VALUES (%s, %s, %s, %s)
                """,
                (profile_id, seeded.binding_id, child_id, seeded.family_id),
            )
        return child_id, profile_id

    def _add_pack(self):
        tag = uuid.uuid4().hex
        pack_id = f"pack-{tag}"
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO story_packs
                    (id, book_id, edition_id, revision, manifest_key)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (pack_id, f"book-{tag}", f"edition-{tag}", 1, f"key-{tag}"),
            )
        return pack_id

    def _grant(self, profile_id, pack_id, granted_at=None):
        grant_id = f"grant-{uuid.uuid4().hex}"
        device_grants.grant_device_pack(
            self.conn, grant_id, profile_id, pack_id, granted_at
        )
        return grant_id

    @staticmethod
    def _started_event(profile_id, pack_id):
        tag = uuid.uuid4().hex
        return {
            "event_id": f"event-{tag}",
            "session_id": f"session-{tag}",
            "profile_id": profile_id,
            "seq": 1,
            "kind": "started",
            "occurred_at": "2025-01-01T00:00:00Z",
            "payload": {"pack_id": pack_id},
        }


@requires_db
class DevicePackGrantSchemaTests(_DatabaseCase):
    def test_no_implicit_grant_and_default_deny(self):
        seeded = self._seed()
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn,
                seeded.device_id,
                seeded.profile_id,
                seeded.pack_id,
            )
        )
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn, "", seeded.profile_id, seeded.pack_id
            )
        )
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn, seeded.device_id, None, seeded.pack_id
            )
        )
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT device_pack_grant_allows(%s, %s, %s)",
                (seeded.device_id, seeded.profile_id, seeded.pack_id),
            )
            self.assertIs(cur.fetchone()[0], False)

    def test_exact_profile_device_and_pack_required(self):
        first = self._seed()
        second = self._seed()
        other_child, other_profile = self._add_profile(first)
        other_pack = self._add_pack()
        grant_id = self._grant(first.profile_id, first.pack_id)
        self.assertTrue(grant_id)

        self.assertTrue(
            device_grants.check_device_pack_grant(
                self.conn, first.device_id, first.profile_id, first.pack_id
            )
        )
        # Wrong profile on the same device and pack.
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn, first.device_id, other_profile, first.pack_id
            )
        )
        # Wrong device.
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn, second.device_id, first.profile_id, first.pack_id
            )
        )
        # Exact pack mismatch in either direction.
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn, first.device_id, first.profile_id, other_pack
            )
        )
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn, second.device_id, second.profile_id, first.pack_id
            )
        )
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM children WHERE id = %s", (other_child,)
            )
            self.assertIsNotNone(cur.fetchone())

    def test_revoked_grant_denied_and_never_reactivated(self):
        seeded = self._seed()
        old_grant = self._grant(seeded.profile_id, seeded.pack_id)
        self.assertTrue(
            device_grants.revoke_device_pack(self.conn, old_grant)
        )
        self.assertFalse(
            device_grants.revoke_device_pack(self.conn, old_grant)
        )
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn,
                seeded.device_id,
                seeded.profile_id,
                seeded.pack_id,
            )
        )

        # Revoked rows cannot be reopened or moved, even by direct SQL.
        with self.assertRaises(psycopg.Error):
            with self.conn.cursor() as cur:
                cur.execute(
                    "UPDATE device_pack_grants SET revoked_at = NULL WHERE id = %s",
                    (old_grant,),
                )
        with self.assertRaises(psycopg.Error):
            with self.conn.cursor() as cur:
                cur.execute(
                    "UPDATE device_pack_grants SET pack_id = %s WHERE id = %s",
                    (self._add_pack(), old_grant),
                )
        with self.assertRaises(psycopg.Error):
            device_grants.grant_device_pack(
                self.conn, old_grant, seeded.profile_id, seeded.pack_id
            )

        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT revoked_at FROM device_pack_grants WHERE id = %s
                """,
                (old_grant,),
            )
            self.assertIsNotNone(cur.fetchone()[0])

        # A fresh grant needs a new id.
        new_grant = f"grant-{uuid.uuid4().hex}"
        device_grants.grant_device_pack(
            self.conn, new_grant, seeded.profile_id, seeded.pack_id
        )
        self.assertNotEqual(new_grant, old_grant)
        self.assertTrue(
            device_grants.check_device_pack_grant(
                self.conn,
                seeded.device_id,
                seeded.profile_id,
                seeded.pack_id,
            )
        )

    def test_duplicate_live_grant_rejected(self):
        seeded = self._seed()
        grant_id = self._grant(seeded.profile_id, seeded.pack_id)
        with self.assertRaises(psycopg.Error):
            device_grants.grant_device_pack(
                self.conn,
                f"grant-{uuid.uuid4().hex}",
                seeded.profile_id,
                seeded.pack_id,
            )
        self.assertTrue(grant_id)

    def test_unlink_and_inactive_device_or_profile_denied(self):
        # Unlink ends the binding while the profile row still looks enabled.
        seeded = self._seed()
        self._grant(seeded.profile_id, seeded.pack_id)
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE device_bindings SET ended_at = now() WHERE id = %s",
                (seeded.binding_id,),
            )
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn,
                seeded.device_id,
                seeded.profile_id,
                seeded.pack_id,
            )
        )

        # Ended profile.
        ended_profile = self._seed()
        self._grant(ended_profile.profile_id, ended_profile.pack_id)
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE device_profiles SET ended_at = now() WHERE id = %s",
                (ended_profile.profile_id,),
            )
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn,
                ended_profile.device_id,
                ended_profile.profile_id,
                ended_profile.pack_id,
            )
        )

        # Device not ready (lost or wipe_pending).
        for state in ("lost", "wipe_pending"):
            inactive_device = self._seed()
            self._grant(inactive_device.profile_id, inactive_device.pack_id)
            with self.conn.cursor() as cur:
                cur.execute(
                    "UPDATE devices SET state = %s WHERE id = %s",
                    (state, inactive_device.device_id),
                )
            self.assertFalse(
                device_grants.check_device_pack_grant(
                    self.conn,
                    inactive_device.device_id,
                    inactive_device.profile_id,
                    inactive_device.pack_id,
                )
            )

        # Inactive context cannot issue new grants either.
        with self.assertRaises(psycopg.Error):
            device_grants.grant_device_pack(
                self.conn,
                f"grant-{uuid.uuid4().hex}",
                seeded.profile_id,
                seeded.pack_id,
            )

    def test_reading_free_start_requires_authorization(self):
        try:
            from app.reading import events
        except Exception as exc:  # pragma: no cover - support modules gated
            self.skipTest(f"reading ingestion unavailable: {exc}")

        seeded = self._seed()
        _, other_profile = self._add_profile(seeded)
        other_pack = self._add_pack()

        # No grant: default deny, including when no callback is supplied.
        event = self._started_event(seeded.profile_id, seeded.pack_id)
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [event],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "forbidden")
        result = events.receive_batch(
            self.conn, seeded.device_id, [event]
        )
        self.assertEqual(result[0]["status"], "forbidden")

        # Grant for this exact profile/pack accepts a free start.
        self._grant(seeded.profile_id, seeded.pack_id)
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [self._started_event(seeded.profile_id, seeded.pack_id)],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "accepted")

        # Grant is not inherited by another profile or pack.
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [self._started_event(other_profile, seeded.pack_id)],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "forbidden")
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [self._started_event(seeded.profile_id, other_pack)],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "forbidden")

        # Revocation denies subsequent free starts.
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM device_pack_grants WHERE profile_id = %s"
                " AND pack_id = %s AND revoked_at IS NULL",
                (seeded.profile_id, seeded.pack_id),
            )
            grant_id = cur.fetchone()[0]
        self.assertTrue(device_grants.revoke_device_pack(self.conn, grant_id))
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [self._started_event(seeded.profile_id, seeded.pack_id)],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "forbidden")

        # Unlink also denies even while the grant remains unrevoked.
        seeded2 = self._seed()
        self._grant(seeded2.profile_id, seeded2.pack_id)
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE device_bindings SET ended_at = now() WHERE id = %s",
                (seeded2.binding_id,),
            )
        result = events.receive_batch(
            self.conn,
            seeded2.device_id,
            [self._started_event(seeded2.profile_id, seeded2.pack_id)],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "forbidden")

    def test_revoked_grant_blocks_existing_free_session_events(self):
        try:
            from app.reading import events
        except Exception as exc:  # pragma: no cover - support modules gated
            self.skipTest(f"reading ingestion unavailable: {exc}")

        seeded = self._seed()
        grant_id = self._grant(seeded.profile_id, seeded.pack_id)
        started = self._started_event(seeded.profile_id, seeded.pack_id)
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [started],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "accepted")

        session_id = started["session_id"]

        def followup(seq, kind):
            tag = uuid.uuid4().hex
            if kind == "question":
                payload = {}
            else:
                payload = {
                    "segment_id": "segment-1",
                    "offset_ms": seq * 1000,
                    "effective_ms": seq * 500,
                }
            return {
                "event_id": f"event-{tag}",
                "session_id": session_id,
                "profile_id": seeded.profile_id,
                "seq": seq,
                "kind": kind,
                "occurred_at": f"2025-01-01T00:00:{seq:02d}Z",
                "payload": payload,
            }

        progress = followup(2, "progress")
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [progress],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "accepted")

        self.assertTrue(
            device_grants.revoke_device_pack(self.conn, grant_id)
        )

        # Existing free session cannot continue after revocation.
        for seq, kind in (
            (3, "progress"),
            (4, "question"),
            (5, "ended"),
        ):
            result = events.receive_batch(
                self.conn,
                seeded.device_id,
                [followup(seq, kind)],
                allow_free_pack=device_grants.check_device_pack_grant,
            )
            self.assertEqual(result[0]["status"], "forbidden")

        # Default deny when no callback is supplied.
        result = events.receive_batch(
            self.conn, seeded.device_id, [followup(6, "question")]
        )
        self.assertEqual(result[0]["status"], "forbidden")

        # Even a duplicate of an earlier accepted event is rejected after
        # revocation rather than bypassing the authorization check.
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [progress],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "forbidden")

        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT seq
                  FROM reading_events
                 WHERE session_id = %s
                 ORDER BY seq
                """,
                (session_id,),
            )
            self.assertEqual(
                [row[0] for row in cur.fetchall()], [1, 2]
            )

    def test_future_granted_at_is_denied(self):
        seeded = self._seed()
        future = datetime.now(timezone.utc) + timedelta(hours=1)
        grant_id = self._grant(
            seeded.profile_id, seeded.pack_id, granted_at=future
        )
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT granted_at > now()
                  FROM device_pack_grants
                 WHERE id = %s
                """,
                (grant_id,),
            )
            self.assertIs(cur.fetchone()[0], True)
            cur.execute(
                "SELECT device_pack_grant_allows(%s, %s, %s)",
                (seeded.device_id, seeded.profile_id, seeded.pack_id),
            )
            self.assertIs(cur.fetchone()[0], False)
        self.assertFalse(
            device_grants.check_device_pack_grant(
                self.conn,
                seeded.device_id,
                seeded.profile_id,
                seeded.pack_id,
            )
        )
        try:
            from app.reading import events
        except Exception:
            return
        result = events.receive_batch(
            self.conn,
            seeded.device_id,
            [self._started_event(seeded.profile_id, seeded.pack_id)],
            allow_free_pack=device_grants.check_device_pack_grant,
        )
        self.assertEqual(result[0]["status"], "forbidden")

    def test_concurrent_revocation_serialized_with_share_lock(self):
        seeded = self._seed()
        grant_id = self._grant(seeded.profile_id, seeded.pack_id)
        holder = self._connect(autocommit=False)
        revoker = self._connect(autocommit=False)
        checker = None
        try:
            # Check holds FOR SHARE on the grant in an open transaction.
            with holder.cursor() as cur:
                cur.execute(
                    "SELECT device_pack_grant_allows(%s, %s, %s)",
                    (seeded.device_id, seeded.profile_id, seeded.pack_id),
                )
                self.assertIs(cur.fetchone()[0], True)

            started = threading.Event()
            done = threading.Event()
            outcome = {}

            def revoke_worker():
                started.set()
                try:
                    with revoker.cursor() as cur:
                        cur.execute(
                            "SELECT revoke_device_pack_grant(%s)", (grant_id,)
                        )
                        outcome["revoked"] = cur.fetchone()[0]
                    revoker.commit()
                except Exception as exc:  # pragma: no cover - failure path
                    outcome["error"] = repr(exc)
                finally:
                    done.set()

            worker = threading.Thread(target=revoke_worker, daemon=True)
            worker.start()
            self.assertTrue(started.wait(2))
            time.sleep(0.25)
            # Revocation is blocked by the holder's FOR SHARE lock.
            self.assertFalse(done.is_set())
            holder.commit()
            self.assertTrue(done.wait(5))
            worker.join(5)
            self.assertNotIn("error", outcome)
            self.assertIs(outcome.get("revoked"), True)

            self.assertFalse(
                device_grants.check_device_pack_grant(
                    self.conn,
                    seeded.device_id,
                    seeded.profile_id,
                    seeded.pack_id,
                )
            )

            # Conversely, an uncommitted revocation blocks a new check and
            # the check re-evaluates as denied after revocation commits.
            grant_id2 = self._grant(seeded.profile_id, seeded.pack_id)
            with revoker.cursor() as cur:
                cur.execute(
                    "SELECT revoke_device_pack_grant(%s)", (grant_id2,)
                )
                self.assertIs(cur.fetchone()[0], True)

            checker = self._connect(autocommit=False)
            check_started = threading.Event()
            check_done = threading.Event()
            check_outcome = {}

            def check_worker():
                check_started.set()
                try:
                    with checker.cursor() as cur:
                        cur.execute(
                            "SELECT device_pack_grant_allows(%s, %s, %s)",
                            (
                                seeded.device_id,
                                seeded.profile_id,
                                seeded.pack_id,
                            ),
                        )
                        check_outcome["allowed"] = cur.fetchone()[0]
                    checker.commit()
                except Exception as exc:  # pragma: no cover - failure path
                    check_outcome["error"] = repr(exc)
                finally:
                    check_done.set()

            check_thread = threading.Thread(target=check_worker, daemon=True)
            check_thread.start()
            self.assertTrue(check_started.wait(2))
            time.sleep(0.25)
            self.assertFalse(check_done.is_set())
            revoker.commit()
            self.assertTrue(check_done.wait(5))
            check_thread.join(5)
            self.assertNotIn("error", check_outcome)
            self.assertIs(check_outcome.get("allowed"), False)
        finally:
            try:
                holder.rollback()
            except Exception:
                pass
            try:
                revoker.rollback()
            except Exception:
                pass
            holder.close()
            revoker.close()
            if checker is not None:
                try:
                    checker.rollback()
                except Exception:
                    pass
                checker.close()


@requires_db
class ReadingRouteGrantTests(_DatabaseCase):
    def test_http_free_start_grant_revoke_and_no_issuance_endpoint(self):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from app.reading import routes as reading_routes
        except Exception as exc:  # pragma: no cover - optional HTTP stack
            self.skipTest(f"HTTP integration unavailable: {exc}")

        seeded = self._seed()
        credential_id = f"cred-{uuid.uuid4().hex}"
        with self.conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO device_credentials
                    (id, device_id, binding_id, token_digest, expires_at)
                VALUES (%s, %s, %s, %s, now() + interval '1 hour')
                """,
                (
                    credential_id,
                    seeded.device_id,
                    seeded.binding_id,
                    f"digest-{uuid.uuid4().hex}",
                ),
            )

        app = FastAPI()
        app.include_router(reading_routes.router)
        paths = set(app.openapi().get("paths", {}))
        self.assertIn("/v1/events/batches", paths)
        self.assertFalse(any("grant" in path.lower() for path in paths))
        client = TestClient(app)

        original_connect = psycopg.connect
        original_auth = reading_routes.authenticate_device
        original_database_url = os.environ.get("DATABASE_URL")
        schema = self.schema

        def schema_connect(url, *args, **kwargs):
            kwargs["options"] = f"-c search_path={schema}"
            return original_connect(DB_URL, *args, **kwargs)

        def fake_auth(conn, token):
            if token != "sync10-token":
                return None
            return SimpleNamespace(
                device_id=seeded.device_id, credential_id=credential_id
            )

        psycopg.connect = schema_connect
        reading_routes.authenticate_device = fake_auth
        os.environ["DATABASE_URL"] = DB_URL
        try:
            headers = {"Authorization": "Bearer sync10-token"}

            def post_start(pack_id):
                response = client.post(
                    "/v1/events/batches",
                    headers=headers,
                    json={
                        "events": [
                            self._started_event(seeded.profile_id, pack_id)
                        ]
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()["results"][0]["status"]

            self.assertEqual(post_start(seeded.pack_id), "forbidden")

            grant_id = self._grant(seeded.profile_id, seeded.pack_id)
            self.assertEqual(post_start(seeded.pack_id), "accepted")

            other_pack = self._add_pack()
            self.assertEqual(post_start(other_pack), "forbidden")

            self.assertTrue(
                device_grants.revoke_device_pack(self.conn, grant_id)
            )
            self.assertEqual(post_start(seeded.pack_id), "forbidden")

            # No public issuance/revocation endpoint was added.
            self.assertEqual(
                client.post(
                    "/v1/device-pack-grants",
                    headers=headers,
                    json={
                        "profile_id": seeded.profile_id,
                        "pack_id": seeded.pack_id,
                    },
                ).status_code,
                404,
            )
        finally:
            psycopg.connect = original_connect
            reading_routes.authenticate_device = original_auth
            if original_database_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = original_database_url
            client.close()


if __name__ == "__main__":
    unittest.main()
