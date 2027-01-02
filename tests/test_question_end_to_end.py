"""End-to-end regression tests for the pending-question closed loop.

These tests compose the PostgreSQL schema/device/published-pack/authorization
fixtures from ``QuestionIntakeIntegrationTests`` without inheriting its test
methods.  The real FastAPI question router is mounted in a minimal app and a
``TestClient`` is injected as the ``QuestionSyncClient`` transport, so no
network access is performed.  The device side uses the real synchronous
``QuestionSyncClient`` and a SQLite ``PendingQuestionStore``.
"""

from __future__ import annotations

import inspect
import json
import re
import sys
import unittest
import urllib.parse
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
SERVER_DIR = ROOT / "software" / "server"
for _path in (ROOT, TESTS_DIR, SERVER_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

try:
    from tests import test_question_intake as intake_tests
except ImportError:  # pragma: no cover - depends on unittest import mode
    import test_question_intake as intake_tests


E2E_AVAILABLE = False
FastAPI = None
TestClient = None
question_routes = None
PendingQuestionStore = None
AuthenticationError = None
HttpStatusError = None
NetworkError = None
QuestionContext = None
QuestionSyncClient = None

if intake_tests.PSYCOPG_AVAILABLE and intake_tests.SERVER_AVAILABLE:
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.questions import routes as question_routes

        from device.reader.dialogue.pending_questions import (
            PendingQuestionStore,
        )
        from device.reader.dialogue.question_sync import (
            AuthenticationError,
            HttpStatusError,
            NetworkError,
            QuestionContext,
            QuestionSyncClient,
        )

        E2E_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        E2E_AVAILABLE = False


BOOK_ID = "book-synthetic-e2e"
EDITION_ID = "edition-synthetic-e2e"
SEGMENT_ID = "seg-1"


def _is_db_like(name):
    lower = str(name or "").lower()
    if not lower:
        return False
    if (
        "conn" in lower
        or "connect" in lower
        or "database" in lower
        or "psycopg" in lower
    ):
        return True
    if (
        lower == "db"
        or lower.startswith("db_")
        or lower.endswith("_db")
        or "_db_" in lower
    ):
        return True
    return lower in ("session", "db_session")


def _collect_dependencies(dependant):
    if dependant is None:
        return
    for dependency in getattr(dependant, "dependencies", ()) or ():
        yield dependency
        yield from _collect_dependencies(dependency)


class _TestClientResponse:
    """Adapt an in-process TestClient response to the sync transport API."""

    def __init__(self, response):
        self.status = response.status_code
        # Preserve the client library's case-insensitive header view.
        self.headers = response.headers
        self._body = bytes(response.content)
        self._position = 0
        self.closed = False

    def read(self, amount=-1):
        if amount is None or amount < 0:
            amount = len(self._body) - self._position
        end = min(self._position + amount, len(self._body))
        chunk = self._body[self._position : end]
        self._position = end
        return chunk

    def close(self):
        self.closed = True

    def getcode(self):
        return self.status


class _SyntheticPooledConnection:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self._conn

    def __exit__(self, exc_type, exc, tb):
        try:
            if not self._conn.closed:
                self._conn.close()
        except Exception:
            pass
        return False


class _SyntheticConnectionPool:
    def __init__(self, opener):
        self._opener = opener

    def connection(self, *args, **kwargs):
        return _SyntheticPooledConnection(self._opener())

    def getconn(self):
        return self._opener()


@unittest.skipUnless(
    E2E_AVAILABLE,
    "psycopg/FastAPI test dependencies are not installed; skipping question "
    "end-to-end tests",
)
class QuestionEndToEndTests(unittest.TestCase):
    """Closed-loop pending-question regression using the real router."""

    def setUp(self):
        self.teacher_grant_id = None
        # Composition (not inheritance) keeps the intake test methods from
        # being collected/executed a second time.
        self.fixture = intake_tests.QuestionIntakeIntegrationTests("runTest")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

        self._route_connections = []
        self.addCleanup(self._close_route_connections)

        pending_path = Path(self.fixture.tempdir.name) / "pending.sqlite3"
        self.store = PendingQuestionStore(str(pending_path))
        self.addCleanup(self.store.close)

        self.test_client = self._build_test_client()
        self.addCleanup(self._exit_test_client, self.test_client)
        try:
            request_parameters = inspect.signature(
                self.test_client.request
            ).parameters
        except (TypeError, ValueError):
            request_parameters = {}
        self._test_client_body_keyword = (
            "content" if "content" in request_parameters else "data"
        )

    @staticmethod
    def _exit_test_client(client):
        try:
            client.__exit__(None, None, None)
        except Exception:
            pass

    def _open_route_connection(self):
        conn = intake_tests._connect(
            self.fixture.url, self.fixture.schema
        )
        self._route_connections.append(conn)
        return conn

    def _close_route_connections(self):
        for conn in reversed(self._route_connections):
            try:
                if not conn.closed:
                    conn.close()
            except Exception:
                pass

    def _build_test_client(self):
        app = FastAPI()
        app.include_router(question_routes.router)

        def override_conn():
            return self._open_route_connection()

        def opener_any(*args, **kwargs):
            return self._open_route_connection()

        overridden = set()
        state_attributes = {
            "conn",
            "connection",
            "db",
            "database",
            "connection_factory",
            "get_connection",
            "get_db",
        }
        routes = list(getattr(app, "routes", ()) or ()) + list(
            getattr(question_routes.router, "routes", ()) or ()
        )
        for route in routes:
            dependant = getattr(route, "dependant", None)
            for dependency in _collect_dependencies(dependant):
                call = getattr(dependency, "call", None)
                if not callable(call) or isinstance(call, type):
                    continue
                names = (
                    getattr(dependency, "name", "") or "",
                    getattr(call, "__name__", "") or "",
                    getattr(call, "__qualname__", "") or "",
                )
                if any(_is_db_like(name) for name in names):
                    if call not in overridden:
                        overridden.add(call)
                        app.dependency_overrides[call] = override_conn

            endpoint = getattr(route, "endpoint", None)
            if endpoint is None:
                continue
            try:
                signature = inspect.signature(endpoint)
            except (TypeError, ValueError):
                signature = None
            if signature is not None:
                for parameter_name, parameter in signature.parameters.items():
                    dependency = getattr(
                        parameter.default, "dependency", None
                    )
                    if (
                        dependency is not None
                        and callable(dependency)
                        and not isinstance(dependency, type)
                        and _is_db_like(parameter_name)
                    ):
                        app.dependency_overrides.setdefault(
                            dependency, override_conn
                        )
            try:
                source = inspect.getsource(endpoint)
            except Exception:
                source = ""
            for attribute in re.findall(
                r"(?:app|request|req)\.state\.([A-Za-z_][A-Za-z0-9_]*)",
                source,
            ):
                if _is_db_like(attribute):
                    state_attributes.add(attribute)

        # Patch any module-level connection helpers used directly rather than
        # through FastAPI's dependency injection.
        patched = []
        for module_name, module in list(sys.modules.items()):
            if module is None:
                continue
            if not (
                module_name == "app" or module_name.startswith("app.")
            ):
                continue
            for attribute, obj in list(vars(module).items()):
                if attribute.startswith("__") or not _is_db_like(attribute):
                    continue
                if not callable(obj) or isinstance(obj, type):
                    continue
                owner = getattr(obj, "__module__", "") or ""
                if not (owner == "app" or owner.startswith("app.")):
                    continue
                setattr(module, attribute, opener_any)
                patched.append((module, attribute, obj))
        for module, attribute, obj in patched:
            self.addCleanup(setattr, module, attribute, obj)

        def state_value(attribute):
            lower = attribute.lower()
            if "pool" in lower:
                return _SyntheticConnectionPool(opener_any)
            if any(
                token in lower
                for token in ("factory", "get", "connect", "open")
            ):
                return opener_any
            return self._open_route_connection()

        for attribute in sorted(state_attributes):
            setattr(app.state, attribute, state_value(attribute))

        @app.middleware("http")
        async def _inject_request_state(request, call_next):
            shared = None
            for attribute in state_attributes:
                lower = attribute.lower()
                if "pool" in lower:
                    setattr(
                        request.state,
                        attribute,
                        _SyntheticConnectionPool(opener_any),
                    )
                elif any(
                    token in lower
                    for token in ("factory", "get", "connect", "open")
                ):
                    setattr(request.state, attribute, opener_any)
                else:
                    if shared is None:
                        shared = self._open_route_connection()
                    setattr(request.state, attribute, shared)
            return await call_next(request)

        client = TestClient(
            app,
            base_url="https://sync.example.test",
            follow_redirects=False,
        )
        client.__enter__()
        return client

    def _transport(self, method, url, headers, body, timeout):
        parsed = urllib.parse.urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "sync.example.test"
        ):
            raise AssertionError(
                "synthetic transport refused non-test endpoint"
            )
        path = parsed.path
        if parsed.query:
            path = path + "?" + parsed.query
        request_kwargs = {"headers": dict(headers)}
        request_kwargs[self._test_client_body_keyword] = body
        response = self.test_client.request(method, path, **request_kwargs)
        return _TestClientResponse(response)

    def _make_client(self, transport, token):
        token_calls = {"count": 0}

        def token_provider():
            token_calls["count"] += 1
            return token

        client = QuestionSyncClient(
            "https://sync.example.test",
            token_provider,
            timeout=5.0,
            transport=transport,
            store=self.store,
        )
        return client

    def _question_context(self, context, pack_id, assignment_id):
        return QuestionContext(
            child_id=context["child_id"],
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            segment_id=SEGMENT_ID,
            profile_id=context["profile_id"],
            pack_id=pack_id,
            assignment_id=assignment_id,
            teacher_grant_id=self.teacher_grant_id,
        )

    def _enqueue(self, event_id, context, question_text):
        return self.store.enqueue(
            event_id,
            context["child_id"],
            BOOK_ID,
            EDITION_ID,
            SEGMENT_ID,
            question_text,
        )

    def _sync(self, client, event_id, context, pack_id, assignment_id):
        self._enqueue(
            event_id,
            context,
            "Synthetic question for " + event_id,
        )
        record = self.store.get(event_id)
        self.assertIsNotNone(record)
        self.assertTrue(record.is_pending)
        return client.sync_once(
            child_id=context["child_id"],
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            segment_id=SEGMENT_ID,
            contexts={
                event_id: self._question_context(
                    context, pack_id, assignment_id
                )
            },
        )

    def _insert_teacher_consent(self, context, assignment):
        self.teacher_grant_id = self.fixture._insert_class_grant(
            assignment["enrollment_id"],
            context["child_id"],
            assignment["class_id"],
            "question_text",
            given_by=context["guardian_account_id"],
            expires_delta=None,
        )
        return self.teacher_grant_id

    def _assert_confirmed_and_dequeued(self, event_id, context):
        stored = self.store.get(event_id)
        self.assertIsNotNone(stored)
        self.assertTrue(stored.is_confirmed)
        self.assertFalse(stored.is_pending)
        self.assertEqual(
            self.store.list_pending(
                context["child_id"],
                BOOK_ID,
                EDITION_ID,
                SEGMENT_ID,
            ),
            [],
        )

    def _assert_pending_retained(self, event_id, context):
        stored = self.store.get(event_id)
        self.assertIsNotNone(stored)
        self.assertTrue(stored.is_pending)
        self.assertFalse(stored.is_confirmed)
        pending = self.store.list_pending(
            context["child_id"],
            BOOK_ID,
            EDITION_ID,
            SEGMENT_ID,
        )
        self.assertIn(event_id, [record.event_id for record in pending])

    def test_family_only_question_closed_loop_confirms_and_dequeues(self):
        context, pack_id, assignment = (
            self.fixture._setup_assignment_pack(
                segment_ids=("seg-1", "seg-2")
            )
        )
        event_id = "evt-e2e-family-only-1"
        client = self._make_client(self._transport, context["token"])

        result = self._sync(
            client,
            event_id,
            context,
            pack_id,
            assignment["assignment_id"],
        )

        self.assertEqual(result.confirmed, [event_id])
        self.assertEqual(result.preserved, [])
        self.assertTrue(result.created[event_id])
        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], event_id
            ),
            1,
        )
        row = self.fixture._query_one(
            """
            SELECT *
              FROM question_requests
             WHERE id = %s
            """,
            (result.question_ids[event_id],),
        )
        self.assertIsNotNone(row)
        self.assertEqual(row["source_event_id"], event_id)
        self.assertEqual(row["device_id"], context["device_id"])
        self.assertEqual(row["profile_id"], context["profile_id"])
        self.assertEqual(row["child_id"], context["child_id"])
        self.assertEqual(row["family_id"], context["family_id"])
        self.assertEqual(row["pack_id"], pack_id)
        self.assertEqual(row["segment_id"], SEGMENT_ID)
        self.assertEqual(
            row["assignment_id"], assignment["assignment_id"]
        )
        self.assertEqual(
            self.fixture._delivery_count(), 0
        )
        self._assert_confirmed_and_dequeued(event_id, context)

    def test_teacher_consent_question_creates_one_delivery(self):
        context, pack_id, assignment = (
            self.fixture._setup_assignment_pack()
        )
        grant_id = self._insert_teacher_consent(context, assignment)
        event_id = "evt-e2e-consent-1"
        client = self._make_client(self._transport, context["token"])

        result = self._sync(
            client,
            event_id,
            context,
            pack_id,
            assignment["assignment_id"],
        )

        self.assertEqual(result.confirmed, [event_id])
        self.assertTrue(result.created[event_id])
        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], event_id
            ),
            1,
        )
        question_id = result.question_ids[event_id]
        delivery = self.fixture._query_one(
            """
            SELECT *
              FROM question_teacher_deliveries
             WHERE question_id = %s
            """,
            (question_id,),
        )
        self.assertIsNotNone(delivery)
        self.assertEqual(delivery["child_id"], context["child_id"])
        self.assertEqual(delivery["family_id"], context["family_id"])
        self.assertEqual(delivery["pack_id"], pack_id)
        self.assertEqual(delivery["grant_id"], grant_id)
        self.assertEqual(
            delivery["enrollment_id"], assignment["enrollment_id"]
        )
        self.assertEqual(delivery["class_id"], assignment["class_id"])
        self.assertEqual(delivery["purpose"], "question_text")
        self.assertEqual(self.fixture._delivery_count(), 1)
        self._assert_confirmed_and_dequeued(event_id, context)

    def test_lost_response_retry_reuses_event_id_without_duplicates(self):
        context, pack_id, assignment = (
            self.fixture._setup_assignment_pack()
        )
        self._insert_teacher_consent(context, assignment)
        event_id = "evt-e2e-lost-response-1"
        payloads = []
        first_response = {}

        def losing_transport(method, url, headers, body, timeout):
            payload = json.loads(body.decode("utf-8"))
            payloads.append(payload)
            response = self._transport(
                method, url, headers, body, timeout
            )
            if len(payloads) == 1:
                first_response["status"] = response.status
                first_response["body"] = response._body
                # The server has already committed the question, but the
                # device never receives the acknowledgement.
                raise RuntimeError("synthetic lost response")
            return response

        client = self._make_client(
            losing_transport, context["token"]
        )
        question_context = self._question_context(
            context, pack_id, assignment["assignment_id"]
        )
        self._enqueue(
            event_id,
            context,
            "Synthetic question for " + event_id,
        )

        with self.assertRaises(NetworkError):
            client.sync_once(
                child_id=context["child_id"],
                book_id=BOOK_ID,
                edition_id=EDITION_ID,
                segment_id=SEGMENT_ID,
                contexts={event_id: question_context},
            )

        self.assertEqual(first_response["status"], 200)
        first_server_body = json.loads(
            first_response["body"].decode("utf-8")
        )
        self.assertTrue(first_server_body["created"])
        self.assertEqual(
            first_server_body["question_id"],
            self.fixture._query_one(
                """
                SELECT id
                  FROM question_requests
                 WHERE device_id = %s
                   AND source_event_id = %s
                """,
                (context["device_id"], event_id),
            )["id"],
        )
        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], event_id
            ),
            1,
        )
        self.assertEqual(self.fixture._delivery_count(), 1)
        self._assert_pending_retained(event_id, context)

        result = client.sync_once(
            child_id=context["child_id"],
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            segment_id=SEGMENT_ID,
            contexts={event_id: question_context},
        )

        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[0]["source_event_id"], event_id)
        self.assertEqual(payloads[0], payloads[1])
        self.assertEqual(result.confirmed, [event_id])
        self.assertFalse(result.created[event_id])
        self.assertEqual(
            result.question_ids[event_id],
            first_server_body["question_id"],
        )
        self.assertEqual(result.duplicate_ids, [event_id])
        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], event_id
            ),
            1,
        )
        self.assertEqual(self.fixture._delivery_count(), 1)
        self._assert_confirmed_and_dequeued(event_id, context)

    def test_revoked_credential_cannot_create_new_question_and_keeps_queue(
        self,
    ):
        context, pack_id, assignment = (
            self.fixture._setup_assignment_pack()
        )
        self._insert_teacher_consent(context, assignment)
        client = self._make_client(self._transport, context["token"])
        first_event = "evt-e2e-revoked-cred-first"
        first = self._sync(
            client,
            first_event,
            context,
            pack_id,
            assignment["assignment_id"],
        )
        self.assertEqual(first.confirmed, [first_event])
        self.assertEqual(self.fixture._delivery_count(), 1)

        self.fixture.conn.execute(
            """
            UPDATE device_credentials
               SET revoked_at = now()
             WHERE id = %s
            """,
            (context["credential_id"],),
        )

        new_event = "evt-e2e-revoked-cred-new"
        self._enqueue(
            new_event,
            context,
            "Synthetic question for " + new_event,
        )
        with self.assertRaises((AuthenticationError, HttpStatusError)):
            client.sync_once(
                child_id=context["child_id"],
                book_id=BOOK_ID,
                edition_id=EDITION_ID,
                segment_id=SEGMENT_ID,
                contexts={
                    new_event: self._question_context(
                        context, pack_id, assignment["assignment_id"]
                    )
                },
            )

        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], new_event
            ),
            0,
        )
        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], first_event
            ),
            1,
        )
        self.assertEqual(self.fixture._delivery_count(), 1)
        self._assert_pending_retained(new_event, context)

    def test_revoked_assignment_authorization_cannot_create_new_question(
        self,
    ):
        context, pack_id, assignment = (
            self.fixture._setup_assignment_pack()
        )
        self._insert_teacher_consent(context, assignment)
        client = self._make_client(self._transport, context["token"])
        first_event = "evt-e2e-revoked-auth-first"
        first = self._sync(
            client,
            first_event,
            context,
            pack_id,
            assignment["assignment_id"],
        )
        self.assertEqual(first.confirmed, [first_event])
        self.assertEqual(self.fixture._delivery_count(), 1)

        self.fixture.conn.execute(
            """
            UPDATE class_grants
               SET revoked_at = now()
             WHERE id = %s
            """,
            (assignment["feedback_grant_id"],),
        )

        new_event = "evt-e2e-revoked-auth-new"
        self._enqueue(
            new_event,
            context,
            "Synthetic question for " + new_event,
        )
        with self.assertRaises((AuthenticationError, HttpStatusError)):
            client.sync_once(
                child_id=context["child_id"],
                book_id=BOOK_ID,
                edition_id=EDITION_ID,
                segment_id=SEGMENT_ID,
                contexts={
                    new_event: self._question_context(
                        context, pack_id, assignment["assignment_id"]
                    )
                },
            )

        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], new_event
            ),
            0,
        )
        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], first_event
            ),
            1,
        )
        self.assertEqual(self.fixture._delivery_count(), 1)
        self._assert_pending_retained(new_event, context)

    def test_revoked_teacher_consent_prevents_new_teacher_delivery(self):
        context, pack_id, assignment = (
            self.fixture._setup_assignment_pack()
        )
        grant_id = self._insert_teacher_consent(context, assignment)
        client = self._make_client(self._transport, context["token"])
        first_event = "evt-e2e-revoked-consent-first"
        first = self._sync(
            client,
            first_event,
            context,
            pack_id,
            assignment["assignment_id"],
        )
        self.assertEqual(first.confirmed, [first_event])
        self.assertEqual(self.fixture._delivery_count(), 1)

        self.fixture.conn.execute(
            """
            UPDATE class_grants
               SET revoked_at = now()
             WHERE id = %s
            """,
            (grant_id,),
        )

        new_event = "evt-e2e-revoked-consent-new"
        result = self._sync(
            client,
            new_event,
            context,
            pack_id,
            assignment["assignment_id"],
        )
        self.assertEqual(result.confirmed, [new_event])
        self.assertTrue(result.created[new_event])
        self.assertEqual(
            self.fixture._question_count(
                context["device_id"], new_event
            ),
            1,
        )
        self.assertNotIn(
            new_event,
            [
                record.event_id
                for record in self.store.list_pending(
                    context["child_id"],
                    BOOK_ID,
                    EDITION_ID,
                    SEGMENT_ID,
                )
            ],
        )
        self._assert_confirmed_and_dequeued(new_event, context)
        self.assertEqual(self.fixture._delivery_count(), 1)
        delivery = self.fixture._query_one(
            """
            SELECT *
              FROM question_teacher_deliveries
             WHERE question_id = %s
            """,
            (result.question_ids[new_event],),
        )
        self.assertIsNone(delivery)


if __name__ == "__main__":
    unittest.main()
