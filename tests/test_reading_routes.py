"""HTTP tests for SYNC-09 POST /v1/events/batches.

Standalone tests use a fake connection and authentication hooks.  Integration
tests exercise real PostgreSQL and are skipped unless BESIDE_TEST_DATABASE_URL
is configured; each integration test creates and drops its own temporary
schema.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import types
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SERVER_ROOT = ROOT / "software" / "server"
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

# Standalone tests patch the driver hooks, so a minimal module stub is enough
# to import the application when the optional PostgreSQL driver is absent.
try:
    import psycopg  # noqa: F401
except ImportError:
    _REAL_PSYCOPG_AVAILABLE = False
    _psycopg_stub = types.ModuleType("psycopg")
    _psycopg_rows = types.ModuleType("psycopg.rows")
    _psycopg_rows.dict_row = object()

    def _psycopg_missing_connect(*args, **kwargs):
        raise RuntimeError("psycopg is not installed")

    _psycopg_stub.rows = _psycopg_rows
    _psycopg_stub.connect = _psycopg_missing_connect
    sys.modules["psycopg"] = _psycopg_stub
    sys.modules["psycopg.rows"] = _psycopg_rows
else:
    _REAL_PSYCOPG_AVAILABLE = True

try:
    from fastapi.testclient import TestClient
    from app.devices import credentials
    from app.devices.credentials import DevicePrincipal
    from app.main import app
    from app.reading import events as reading_events
    from app.reading import routes
except Exception as exc:  # pragma: no cover - depends on installed test deps
    _IMPORT_ERROR = exc
    _IMPORT_SKIP_REASON = f"FastAPI test client dependencies unavailable: {exc}"
else:
    _IMPORT_ERROR = None
    _IMPORT_SKIP_REASON = ""

BATCH_URL = "/v1/events/batches"
FAKE_DB_URL = "postgresql://tester@localhost/testdb"
PRINCIPAL = None
if _IMPORT_ERROR is None:
    PRINCIPAL = DevicePrincipal(
        device_id="dev-auth",
        binding_id="bind-auth",
        credential_id="cred-auth",
    )


class FakeConnection:
    def __init__(self):
        self.autocommit = True
        self.closed = False

    def close(self):
        self.closed = True


def _auth(token="valid-device-token"):
    return {"Authorization": f"Bearer {token}"}


def _valid_event(**overrides):
    event = {
        "event_id": "evt-1",
        "session_id": "sess-1",
        "profile_id": "prof-1",
        "seq": 1,
        "kind": "started",
        "occurred_at": "2026-01-01T00:00:00Z",
        "payload": {"pack_id": "pack-1", "assignment_id": "assignment-1"},
    }
    event.update(overrides)
    return event


def _migration_dir():
    return ROOT / "software" / "server" / "db"


def _event_rows(url):
    import psycopg

    with psycopg.connect(url, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT device_id, session_id, event_id FROM reading_events"
        ).fetchall()
    return rows


@unittest.skipIf(_IMPORT_ERROR is not None, _IMPORT_SKIP_REASON)
class ReadingRoutesStandaloneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        close = getattr(cls.client, "close", None)
        if callable(close):
            close()

    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"DATABASE_URL": FAKE_DB_URL})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _patch(self, target, attribute, new):
        patcher = mock.patch.object(target, attribute, new=new)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _install_fake_db(self):
        connections = []
        calls = []

        def fake_connect(url, **kwargs):
            calls.append((url, kwargs))
            connection = FakeConnection()
            connections.append(connection)
            return connection

        self._patch(routes.psycopg, "connect", fake_connect)
        return connections, calls

    def _install_fake_auth(self, principal=None):
        if principal is None:
            principal = PRINCIPAL

        def fake_authenticate(conn, token):
            if token == "valid-device-token":
                return principal
            return None

        self._patch(routes, "authenticate_device", fake_authenticate)

    def test_missing_or_malformed_authorization_returns_401_without_db(self):
        calls = []

        def fail_connect(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("database must not be contacted")

        self._patch(routes.psycopg, "connect", fail_connect)

        for headers in (
            {},
            {"Authorization": "Basic abc"},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer one two"},
        ):
            with self.subTest(headers=headers):
                response = self.client.post(
                    BATCH_URL, json={"events": []}, headers=headers
                )
                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    response.headers.get("www-authenticate"), "Bearer"
                )
        self.assertEqual(calls, [])

    def test_valid_request_uses_authenticated_principal_and_closes_connection(
        self,
    ):
        connections, calls = self._install_fake_db()
        self._install_fake_auth()
        captured = {}

        def fake_receive(
            conn,
            device_id,
            batch,
            *,
            credential_id=None,
            allow_free_pack=None,
        ):
            captured.update(
                conn=conn,
                device_id=device_id,
                batch=batch,
                credential_id=credential_id,
                allow_free_pack=allow_free_pack,
            )
            return [{"event_id": "evt-1", "status": "accepted"}]

        self._patch(routes, "receive_batch", fake_receive)

        response = self.client.post(
            BATCH_URL,
            json={"events": [{"event_id": "evt-1"}]},
            headers=_auth(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"results": [{"event_id": "evt-1", "status": "accepted"}]},
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], FAKE_DB_URL)
        self.assertIs(calls[0][1]["autocommit"], True)
        self.assertEqual(captured["device_id"], PRINCIPAL.device_id)
        self.assertEqual(captured["credential_id"], PRINCIPAL.credential_id)
        self.assertIs(captured["allow_free_pack"], routes.allow_free_pack)
        self.assertEqual(captured["batch"], [{"event_id": "evt-1"}])
        self.assertIs(connections[0].closed, True)

    def test_invalid_token_returns_401_and_closes_connection(self):
        connections, _ = self._install_fake_db()
        self._install_fake_auth()
        receive_called = []

        def fake_receive(*args, **kwargs):
            receive_called.append((args, kwargs))
            return []

        self._patch(routes, "receive_batch", fake_receive)

        response = self.client.post(
            BATCH_URL,
            json={"events": []},
            headers=_auth("not-the-valid-token"),
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers.get("www-authenticate"), "Bearer")
        self.assertNotIn("not-the-valid-token", response.text)
        self.assertEqual(receive_called, [])
        self.assertIs(connections[0].closed, True)

    def test_body_device_id_is_not_accepted(self):
        connections, _ = self._install_fake_db()
        self._install_fake_auth()
        receive_called = []

        def fake_receive(*args, **kwargs):
            receive_called.append((args, kwargs))
            return []

        self._patch(routes, "receive_batch", fake_receive)

        response = self.client.post(
            BATCH_URL,
            json={"device_id": "dev-evil", "events": []},
            headers=_auth(),
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(receive_called, [])
        self.assertIs(connections[0].closed, True)

        event_with_device = _valid_event()
        event_with_device["device_id"] = "dev-evil"
        self.assertIsNone(
            reading_events._validate_event(event_with_device)
        )

    def test_malformed_json_returns_400(self):
        connections, _ = self._install_fake_db()
        self._install_fake_auth()
        receive_called = []

        def fake_receive(*args, **kwargs):
            receive_called.append((args, kwargs))
            return []

        self._patch(routes, "receive_batch", fake_receive)

        bodies = [
            b"",
            b"{",
            b"null",
            b"[]",
            b"{}",
            b'{"events": {}}',
            b'{"events": [], "device_id": "dev-evil"}',
            b'{"events": [], "events": []}',
            b'{"events": [], "extra": 1}',
            b'{"events": [{"event_id": "x", "seq": NaN}]}',
            b'{"events": []} trailing',
        ]
        for body in bodies:
            with self.subTest(body=body):
                response = self.client.post(
                    BATCH_URL, content=body, headers=_auth()
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(receive_called, [])
                self.assertIs(connections[-1].closed, True)

    def test_more_than_max_events_returns_400(self):
        connections, _ = self._install_fake_db()
        self._install_fake_auth()
        receive_called = []

        def fake_receive(*args, **kwargs):
            receive_called.append((args, kwargs))
            return []

        self._patch(routes, "receive_batch", fake_receive)

        body = json.dumps({"events": [{} for _ in range(101)]}).encode(
            "utf-8"
        )
        response = self.client.post(
            BATCH_URL, content=body, headers=_auth()
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(receive_called, [])
        self.assertIs(connections[0].closed, True)

    def test_exactly_max_events_is_passed_to_receive_batch(self):
        self._install_fake_db()
        self._install_fake_auth()
        captured = []

        def fake_receive(conn, device_id, batch, **kwargs):
            captured.append(batch)
            return []

        self._patch(routes, "receive_batch", fake_receive)

        events = [{"event_id": f"e-{i}"} for i in range(100)]
        response = self.client.post(
            BATCH_URL, json={"events": events}, headers=_auth()
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"results": []})
        self.assertEqual(len(captured), 1)
        self.assertEqual(len(captured[0]), 100)

    def test_oversize_body_returns_413_without_db(self):
        calls = []

        def fail_connect(*args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError("database must not be contacted")

        self._patch(routes.psycopg, "connect", fail_connect)
        body = b"x" * (routes.MAX_BODY_BYTES + 1)

        response = self.client.post(
            BATCH_URL, content=body, headers=_auth()
        )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(calls, [])

    def test_streaming_body_limit_without_content_length(self):
        consumed = []

        class FakeRequest:
            headers = {}

            async def stream(self):
                chunks = [
                    b"a" * 100,
                    b"b" * (routes.MAX_BODY_BYTES),
                    b"c" * 10,
                ]
                for chunk in chunks:
                    consumed.append(len(chunk))
                    yield chunk

        with self.assertRaises(routes._BodyTooLarge):
            asyncio.run(routes._read_limited_body(FakeRequest()))

        self.assertEqual(len(consumed), 2)

    def test_database_errors_return_503_without_secrets(self):
        token = "valid-device-token"
        secret = "topsecret-password"

        def failing_connect(*args, **kwargs):
            raise RuntimeError(
                f"{secret} postgresql://user:{secret}@db/x"
            )

        with mock.patch.object(
            routes.psycopg, "connect", new=failing_connect
        ):
            response = self.client.post(
                BATCH_URL, json={"events": []}, headers=_auth(token)
            )
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(secret, response.text)
        self.assertNotIn(token, response.text)
        self.assertNotIn("postgresql://", response.text)

        # Missing DATABASE_URL is also a clean 503.
        with mock.patch.dict(os.environ, {"DATABASE_URL": ""}):
            def fail_connect(*args, **kwargs):
                raise AssertionError("database must not be contacted")

            with mock.patch.object(
                routes.psycopg, "connect", new=fail_connect
            ):
                response = self.client.post(
                    BATCH_URL, json={"events": []}, headers=_auth(token)
                )
            self.assertEqual(response.status_code, 503)

        # Authentication query failure.
        opened = []

        def tracking_connect(*args, **kwargs):
            connection = FakeConnection()
            opened.append(connection)
            return connection

        def failing_auth(conn, raw_token):
            raise RuntimeError(
                f"{secret} while authenticating {raw_token}"
            )

        with mock.patch.dict(os.environ, {"DATABASE_URL": FAKE_DB_URL}):
            with mock.patch.object(
                routes.psycopg, "connect", new=tracking_connect
            ):
                with mock.patch.object(
                    routes, "authenticate_device", new=failing_auth
                ):
                    response = self.client.post(
                        BATCH_URL,
                        json={"events": []},
                        headers=_auth(token),
                    )
                self.assertEqual(response.status_code, 503)
                self.assertNotIn(secret, response.text)
                self.assertNotIn(token, response.text)
                self.assertIs(opened[0].closed, True)

                # Event processing failure.
                self._install_fake_auth()

                def failing_receive(*args, **kwargs):
                    raise RuntimeError(f"{secret} while receiving")

                with mock.patch.object(
                    routes, "receive_batch", new=failing_receive
                ):
                    response = self.client.post(
                        BATCH_URL,
                        json={"events": []},
                        headers=_auth(token),
                    )
                self.assertEqual(response.status_code, 503)
                self.assertNotIn(secret, response.text)
                self.assertIs(opened[-1].closed, True)


@unittest.skipUnless(
    _IMPORT_ERROR is None
    and _REAL_PSYCOPG_AVAILABLE
    and bool(os.environ.get("BESIDE_TEST_DATABASE_URL")),
    "BESIDE_TEST_DATABASE_URL is not configured or dependencies unavailable",
)
class ReadingRoutesPostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base_url = os.environ.get("BESIDE_TEST_DATABASE_URL")
        if not base_url:
            raise unittest.SkipTest(
                "BESIDE_TEST_DATABASE_URL is not configured"
            )
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        close = getattr(cls.client, "close", None)
        if callable(close):
            close()

    def setUp(self):
        base_url = os.environ.get("BESIDE_TEST_DATABASE_URL")
        if not base_url:
            self.skipTest("BESIDE_TEST_DATABASE_URL is not configured")

        import psycopg
        from psycopg.conninfo import make_conninfo

        schema = f"sync09_{uuid.uuid4().hex}"
        isolated_url = make_conninfo(
            base_url,
            options=f"-csearch_path={schema}",
        )
        admin = psycopg.connect(base_url, autocommit=True)

        def drop_schema():
            try:
                admin.execute(
                    f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'
                )
            finally:
                admin.close()

        self.addCleanup(drop_schema)
        admin.execute(f'CREATE SCHEMA "{schema}"')

        setup = psycopg.connect(isolated_url, autocommit=True)
        try:
            for name in (
                "001_core.sql",
                "002_reading_summary.sql",
                "003_device_credentials.sql",
            ):
                sql = (_migration_dir() / name).read_text(encoding="utf-8")
                result = setup.pgconn.exec_(sql.encode("utf-8"))
                status = getattr(result, "status", None)
                status_name = getattr(status, "name", "")
                if status_name in (
                    "BAD_RESPONSE",
                    "NONFATAL_ERROR",
                    "FATAL_ERROR",
                    "UNKNOWN",
                ):
                    detail = getattr(result, "error_message", "")
                    raise RuntimeError(
                        f"failed to apply {name}: {detail}"
                    )
        finally:
            setup.close()

        expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        seed = psycopg.connect(isolated_url, autocommit=True)
        try:
            with seed.transaction():
                with seed.cursor() as cur:
                    cur.execute(
                        "INSERT INTO accounts (id, auth_subject) "
                        "VALUES ('acct-1', 'sub-1')"
                    )
                    cur.execute(
                        "INSERT INTO families (id, label) "
                        "VALUES ('fam-1', 'Family')"
                    )
                    cur.execute(
                        "INSERT INTO children (id, family_id, nickname) "
                        "VALUES ('child-1', 'fam-1', 'Kid')"
                    )
                    cur.execute(
                        "INSERT INTO classrooms (id, name) "
                        "VALUES ('class-1', 'Class')"
                    )
                    cur.execute(
                        "INSERT INTO teaching (id, account_id, class_id, role) "
                        "VALUES ('teach-1', 'acct-1', 'class-1', 'lead')"
                    )
                    cur.execute(
                        "INSERT INTO story_packs "
                        "(id, book_id, edition_id, revision, manifest_key) "
                        "VALUES ('pack-1', 'book-1', 'ed-1', 1, 'mf/1')"
                    )
                    cur.execute(
                        "INSERT INTO tasks (id, class_id) "
                        "VALUES ('task-1', 'class-1')"
                    )
                    cur.execute(
                        "INSERT INTO task_revisions "
                        "(task_id, revision, class_id, author_teaching_id, "
                        " pack_id, rules) "
                        "VALUES ('task-1', 1, 'class-1', 'teach-1', "
                        "'pack-1', '{}'::jsonb)"
                    )
                    cur.execute(
                        "INSERT INTO enrollments "
                        "(id, child_id, class_id, status) "
                        "VALUES ('enroll-1', 'child-1', 'class-1', 'active')"
                    )
                    cur.execute(
                        "INSERT INTO class_grants "
                        "(id, enrollment_id, child_id, class_id, purpose, "
                        " given_by) "
                        "VALUES ('grant-1', 'enroll-1', 'child-1', "
                        "'class-1', 'task_feedback', 'acct-1')"
                    )
                    cur.execute(
                        "INSERT INTO assignments "
                        "(id, task_id, revision, pack_id, class_id, "
                        " child_id, enrollment_id, feedback_grant_id, status) "
                        "VALUES ('assignment-1', 'task-1', 1, 'pack-1', "
                        "'class-1', 'child-1', 'enroll-1', 'grant-1', "
                        "'pending')"
                    )
                    cur.execute(
                        "INSERT INTO devices (id, bootstrap_ref, state) "
                        "VALUES ('dev-1', 'boot-1', 'ready'), "
                        "('dev-2', 'boot-2', 'ready')"
                    )
                    cur.execute(
                        "INSERT INTO device_bindings "
                        "(id, device_id, family_id) "
                        "VALUES ('bind-1', 'dev-1', 'fam-1'), "
                        "('bind-2', 'dev-2', 'fam-1')"
                    )
                    cur.execute(
                        "INSERT INTO device_profiles "
                        "(id, binding_id, child_id, family_id) "
                        "VALUES ('prof-1', 'bind-1', 'child-1', 'fam-1'), "
                        "('prof-2', 'bind-2', 'child-1', 'fam-1')"
                    )
            token1 = credentials.issue_device_credential(
                seed, "dev-1", "bind-1", expires_at=expires_at
            )
            token2 = credentials.issue_device_credential(
                seed, "dev-2", "bind-2", expires_at=expires_at
            )
        finally:
            seed.close()

        env_patch = mock.patch.dict(
            os.environ, {"DATABASE_URL": isolated_url}
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

        self.pg = {
            "url": isolated_url,
            "base_url": base_url,
            "schema": schema,
            "token1": token1,
            "token2": token2,
        }

    def test_integration_valid_token_ingests_batch_and_closes_connection(
        self,
    ):
        real_connect = routes.psycopg.connect
        opened = []

        def tracking_connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            opened.append(conn)
            return conn

        with mock.patch.object(
            routes.psycopg, "connect", new=tracking_connect
        ):
            response = self.client.post(
                BATCH_URL,
                headers=_auth(self.pg["token1"]),
                json={"events": [_valid_event()]},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json(),
                {
                    "results": [
                        {"event_id": "evt-1", "status": "accepted"}
                    ]
                },
            )
            self.assertEqual(
                _event_rows(self.pg["url"]),
                [("dev-1", "sess-1", "evt-1")],
            )
            self.assertTrue(opened and all(conn.closed for conn in opened))

            progress = _valid_event(
                event_id="evt-2",
                seq=2,
                kind="progress",
                occurred_at="2026-01-01T00:00:05Z",
                payload={
                    "segment_id": "seg-1",
                    "offset_ms": 1000,
                    "effective_ms": 1000,
                },
            )
            response = self.client.post(
                BATCH_URL,
                headers=_auth(self.pg["token1"]),
                json={"events": [progress]},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json()["results"],
                [{"event_id": "evt-2", "status": "accepted"}],
            )

    def test_integration_invalid_and_revoked_tokens_return_401(self):
        import psycopg

        bogus_token = "A" * 43
        response = self.client.post(
            BATCH_URL,
            headers=_auth(bogus_token),
            json={"events": [_valid_event()]},
        )
        self.assertEqual(response.status_code, 401)
        self.assertNotIn(bogus_token, response.text)
        self.assertEqual(_event_rows(self.pg["url"]), [])

        with psycopg.connect(self.pg["url"], autocommit=True) as conn:
            principal = credentials.authenticate_device(
                conn, self.pg["token1"]
            )
            self.assertIsNotNone(principal)
            self.assertTrue(
                credentials.revoke_device_credential(
                    conn, principal.credential_id
                )
            )

        response = self.client.post(
            BATCH_URL,
            headers=_auth(self.pg["token1"]),
            json={"events": [_valid_event()]},
        )
        self.assertEqual(response.status_code, 401)
        self.assertNotIn(self.pg["token1"], response.text)
        self.assertEqual(_event_rows(self.pg["url"]), [])

    def test_integration_malformed_and_oversize_requests_return_400_and_413(
        self,
    ):
        headers = _auth(self.pg["token1"])

        malformed_cases = [
            b"{",
            b"[]",
            b'{"events": "nope"}',
            b'{"events": [], "extra": 1}',
            b'{"device_id": "dev-2", "events": []}',
            json.dumps(
                {"events": [{} for _ in range(101)]}
            ).encode("utf-8"),
        ]
        for body in malformed_cases:
            with self.subTest(body=body):
                response = self.client.post(
                    BATCH_URL, content=body, headers=headers
                )
                self.assertEqual(response.status_code, 400)

        response = self.client.post(
            BATCH_URL,
            content=b"x" * (routes.MAX_BODY_BYTES + 1),
            headers=headers,
        )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(_event_rows(self.pg["url"]), [])

    def test_integration_cross_device_and_body_device_id_rejected(self):
        # Device 2 cannot write an event for device 1's profile.
        response = self.client.post(
            BATCH_URL,
            headers=_auth(self.pg["token2"]),
            json={"events": [_valid_event(event_id="evt-cross")]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "results": [
                    {"event_id": "evt-cross", "status": "forbidden"}
                ]
            },
        )
        self.assertEqual(_event_rows(self.pg["url"]), [])

        # An event body cannot carry a device_id, even with a valid token.
        body_event = _valid_event(event_id="evt-body-device")
        body_event["device_id"] = "dev-2"
        response = self.client.post(
            BATCH_URL,
            headers=_auth(self.pg["token1"]),
            json={"events": [body_event]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "results": [
                    {"event_id": "evt-body-device", "status": "invalid"}
                ]
            },
        )
        self.assertEqual(_event_rows(self.pg["url"]), [])

        # Device 1 valid write still works and is attributed to device 1.
        response = self.client.post(
            BATCH_URL,
            headers=_auth(self.pg["token1"]),
            json={"events": [_valid_event(event_id="evt-ok")]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["results"],
            [{"event_id": "evt-ok", "status": "accepted"}],
        )
        self.assertEqual(
            _event_rows(self.pg["url"]),
            [("dev-1", "sess-1", "evt-ok")],
        )

    def test_integration_revocation_between_authentication_and_insert(self):
        import psycopg

        real_authenticate = credentials.authenticate_device

        def authenticate_then_revoke(conn, token):
            principal = real_authenticate(conn, token)
            if principal is None:
                return None
            with psycopg.connect(
                self.pg["url"], autocommit=True
            ) as revoke_conn:
                if not credentials.revoke_device_credential(
                    revoke_conn, principal.credential_id
                ):
                    raise RuntimeError("failed to revoke credential")
            return principal

        with mock.patch.object(
            routes, "authenticate_device", new=authenticate_then_revoke
        ):
            response = self.client.post(
                BATCH_URL,
                headers=_auth(self.pg["token1"]),
                json={"events": [_valid_event(event_id="evt-race")]},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.json(),
                {
                    "results": [
                        {"event_id": "evt-race", "status": "forbidden"}
                    ]
                },
            )
            self.assertEqual(_event_rows(self.pg["url"]), [])

            # The revoked credential also no longer authenticates a later
            # request.
            response = self.client.post(
                BATCH_URL,
                headers=_auth(self.pg["token1"]),
                json={"events": [_valid_event(event_id="evt-after")]},
            )
            self.assertEqual(response.status_code, 401)
            self.assertEqual(_event_rows(self.pg["url"]), [])

    def test_integration_free_pack_start_defaults_to_deny(self):
        event = _valid_event(
            event_id="evt-free",
            payload={"pack_id": "pack-1"},
        )
        response = self.client.post(
            BATCH_URL,
            headers=_auth(self.pg["token1"]),
            json={"events": [event]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "results": [
                    {"event_id": "evt-free", "status": "forbidden"}
                ]
            },
        )
        self.assertEqual(_event_rows(self.pg["url"]), [])

    def test_integration_database_error_returns_503_without_secrets(self):
        from psycopg.conninfo import make_conninfo

        missing_schema_url = make_conninfo(
            self.pg["url"],
            options=f"-csearch_path={self.pg['schema']}_missing",
        )
        with mock.patch.dict(
            os.environ, {"DATABASE_URL": missing_schema_url}
        ):
            response = self.client.post(
                BATCH_URL,
                headers=_auth(self.pg["token1"]),
                json={"events": [_valid_event()]},
            )

        self.assertEqual(response.status_code, 503)
        self.assertNotIn(self.pg["token1"], response.text)
        self.assertNotIn("postgresql://", response.text)
        self.assertNotIn("missing", response.text)


if __name__ == "__main__":
    unittest.main()
