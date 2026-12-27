"""Q-02 tests for the authenticated device question-report endpoint."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

_SERVER_DIR = Path(__file__).resolve().parents[1] / "software" / "server"
if str(_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVER_DIR))

from app.catalog import manifest_access
from app.devices.credentials import DevicePrincipal
from app.questions import intake
from app.questions import routes as question_routes

VALID_TOKEN = "A" * 43
BASE_PAYLOAD = {
    "source_event_id": "event-0001",
    "profile_id": "profile-1",
    "pack_id": "pack-1",
    "segment_id": "segment-1",
    "question_text": "Why does the moon change shape?",
}


def _auth(token: str = VALID_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class FakeConnection:
    def __init__(self):
        self.close_calls = 0
        self.close_error = None

    def close(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error


@contextlib.contextmanager
def _api_state():
    connection = FakeConnection()
    state = types.SimpleNamespace(
        client=None,
        connection=connection,
        connect_calls=[],
        authenticate_calls=[],
        record_calls=[],
        principal=DevicePrincipal(
            device_id="device-1",
            binding_id="binding-1",
            credential_id="credential-1",
        ),
        result=intake.QuestionIntakeResult(
            "question-123", "delivery-secret", True
        ),
        authenticate_error=None,
        record_error=None,
        connect_error=None,
    )

    def fake_connect(database_url, **kwargs):
        state.connect_calls.append((database_url, kwargs))
        if state.connect_error is not None:
            raise state.connect_error
        return connection

    def fake_authenticate(conn, token):
        state.authenticate_calls.append((conn, token))
        if state.authenticate_error is not None:
            raise state.authenticate_error
        return state.principal

    def fake_record_question(
        conn,
        principal,
        source_event_id,
        profile_id,
        pack_id,
        segment_id,
        question_text,
        assignment_id=None,
    ):
        state.record_calls.append(
            {
                "conn": conn,
                "principal": principal,
                "source_event_id": source_event_id,
                "profile_id": profile_id,
                "pack_id": pack_id,
                "segment_id": segment_id,
                "question_text": question_text,
                "assignment_id": assignment_id,
            }
        )
        if state.record_error is not None:
            raise state.record_error
        return state.result

    with contextlib.ExitStack() as stack:
        stack.enter_context(
            mock.patch.dict(
                os.environ,
                {"DATABASE_URL": "postgresql://test/db"},
            )
        )
        stack.enter_context(
            mock.patch.object(
                question_routes.psycopg, "connect", new=fake_connect
            )
        )
        stack.enter_context(
            mock.patch.object(
                question_routes, "authenticate_device", new=fake_authenticate
            )
        )
        stack.enter_context(
            mock.patch.object(
                question_routes, "record_question", new=fake_record_question
            )
        )

        app = FastAPI()
        app.include_router(question_routes.router)
        state.client = TestClient(app)
        yield state


class QuestionRoutesTests(unittest.TestCase):
    def setUp(self):
        self._api_stack = contextlib.ExitStack()
        self.addCleanup(self._api_stack.close)
        self.api = self._api_stack.enter_context(_api_state())

    def _assert_no_store(self, response):
        self.assertIn("no-store", response.headers.get("cache-control", ""))

    def test_post_question_creates_and_returns_only_safe_fields(self):
        api = self.api
        response = api.client.post(
            "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "question_id": "question-123",
                "created": True,
            },
        )
        self.assertEqual(
            set(response.json().keys()), {"question_id", "created"}
        )
        self.assertNotIn("question_text", response.text)
        self.assertNotIn("teacher_delivery_id", response.text)
        self.assertNotIn("delivery-secret", response.text)
        self.assertNotIn(VALID_TOKEN, response.text)
        self._assert_no_store(response)

        self.assertEqual(api.connection.close_calls, 1)
        self.assertEqual(len(api.connect_calls), 1)
        database_url, connect_kwargs = api.connect_calls[0]
        self.assertEqual(database_url, "postgresql://test/db")
        self.assertIs(connect_kwargs["autocommit"], True)
        self.assertEqual(connect_kwargs["connect_timeout"], 2)

        self.assertEqual(len(api.authenticate_calls), 1)
        self.assertIs(api.authenticate_calls[0][0], api.connection)
        self.assertEqual(api.authenticate_calls[0][1], VALID_TOKEN)

        self.assertEqual(len(api.record_calls), 1)
        recorded = api.record_calls[0]
        self.assertIs(recorded["conn"], api.connection)
        self.assertEqual(recorded["principal"], api.principal)
        self.assertEqual(
            recorded["source_event_id"], BASE_PAYLOAD["source_event_id"]
        )
        self.assertEqual(recorded["profile_id"], BASE_PAYLOAD["profile_id"])
        self.assertEqual(recorded["pack_id"], BASE_PAYLOAD["pack_id"])
        self.assertEqual(recorded["segment_id"], BASE_PAYLOAD["segment_id"])
        self.assertEqual(
            recorded["question_text"], BASE_PAYLOAD["question_text"]
        )
        self.assertIsNone(recorded["assignment_id"])

    def test_post_question_duplicate_returns_created_false(self):
        api = self.api
        payload = {**BASE_PAYLOAD, "assignment_id": "assignment-1"}
        api.result = intake.QuestionIntakeResult(
            "question-123", None, False
        )

        response = api.client.post(
            "/v1/questions", headers=_auth(), json=payload
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "question_id": "question-123",
                "created": False,
            },
        )
        self.assertEqual(
            set(response.json().keys()), {"question_id", "created"}
        )
        self.assertNotIn("assignment-1", response.text)
        self._assert_no_store(response)
        self.assertEqual(api.record_calls[0]["assignment_id"], "assignment-1")
        self.assertEqual(api.connection.close_calls, 1)

    def test_authentication_and_intake_run_in_worker_thread(self):
        api = self.api
        thread_ids = []

        def thread_authenticate(conn, token):
            thread_ids.append(threading.get_ident())
            return api.principal

        def thread_record_question(
            conn,
            principal,
            source_event_id,
            profile_id,
            pack_id,
            segment_id,
            question_text,
            assignment_id=None,
        ):
            thread_ids.append(threading.get_ident())
            return intake.QuestionIntakeResult("question-123", None, True)

        with mock.patch.object(
            question_routes,
            "authenticate_device",
            new=thread_authenticate,
        ), mock.patch.object(
            question_routes,
            "record_question",
            new=thread_record_question,
        ):
            response = api.client.post(
                "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(thread_ids), 2)
        self.assertEqual(thread_ids[0], thread_ids[1])
        self.assertNotEqual(thread_ids[0], threading.get_ident())

    def test_malformed_body_returns_400_and_closes_connection(self):
        raw_bodies = [
            b"",
            b"{",
            b"[]",
            b"null",
            b'"text"',
            b"123",
            b'{"question_text": "missing required fields"}',
            json.dumps({**BASE_PAYLOAD, "extra": "value"}).encode(),
            json.dumps({**BASE_PAYLOAD, "source_event_id": 123}).encode(),
            json.dumps({**BASE_PAYLOAD, "profile_id": None}).encode(),
            json.dumps({**BASE_PAYLOAD, "pack_id": ["pack-1"]}).encode(),
            json.dumps({**BASE_PAYLOAD, "segment_id": True}).encode(),
            json.dumps({**BASE_PAYLOAD, "question_text": 42}).encode(),
            json.dumps({**BASE_PAYLOAD, "assignment_id": None}).encode(),
            json.dumps({**BASE_PAYLOAD, "assignment_id": 7}).encode(),
            json.dumps({**BASE_PAYLOAD, "profile_id": "bad id"}).encode(),
            json.dumps({**BASE_PAYLOAD, "source_event_id": ""}).encode(),
            json.dumps({**BASE_PAYLOAD, "question_text": "   "}).encode(),
            json.dumps({**BASE_PAYLOAD, "question_text": "x" * 501}).encode(),
            json.dumps({**BASE_PAYLOAD, "question_text": "bad\x00text"}).encode(),
            (
                b'{"source_event_id":"a","source_event_id":"b",'
                b'"profile_id":"p","pack_id":"k","segment_id":"s",'
                b'"question_text":"q"}'
            ),
            (
                b'{"source_event_id":"a","profile_id":"p","pack_id":"k",'
                b'"segment_id":"s","question_text":"q","assignment_id":NaN}'
            ),
            b"\xff\xfe{}",
            (
                b'{"source_event_id":"a","profile_id":"p","pack_id":"k",'
                b'"segment_id":"s","question_text":"\\ud800"}'
            ),
            json.dumps(BASE_PAYLOAD).encode() + b" trailing",
        ]
        for raw_body in raw_bodies:
            with self.subTest(raw_body=raw_body):
                with _api_state() as api:
                    response = api.client.post(
                        "/v1/questions",
                        headers={
                            **_auth(),
                            "Content-Type": "application/json",
                        },
                        content=raw_body,
                    )

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        response.json(), {"detail": "invalid request"}
                    )
                    self._assert_no_store(response)
                    self.assertEqual(api.record_calls, [])
                    self.assertEqual(api.connection.close_calls, 1)

    def test_query_parameters_are_rejected(self):
        api = self.api
        response = api.client.post(
            "/v1/questions?profile_id=profile-1",
            headers=_auth(),
            json=BASE_PAYLOAD,
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "invalid request"})
        self._assert_no_store(response)
        self.assertEqual(api.connect_calls, [])
        self.assertEqual(api.connection.close_calls, 0)
        self.assertEqual(api.record_calls, [])

    def test_oversized_body_returns_413(self):
        api = self.api
        response = api.client.post(
            "/v1/questions",
            headers=_auth(),
            content=b"x" * (question_routes.MAX_BODY_BYTES + 1),
        )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(
            response.json(), {"detail": "payload too large"}
        )
        self._assert_no_store(response)
        self.assertEqual(api.connect_calls, [])
        self.assertEqual(api.connection.close_calls, 0)
        self.assertEqual(api.record_calls, [])

    def test_body_at_limit_is_accepted(self):
        api = self.api
        base = json.dumps(BASE_PAYLOAD).encode("utf-8")
        body = base + b" " * (question_routes.MAX_BODY_BYTES - len(base))
        self.assertEqual(len(body), question_routes.MAX_BODY_BYTES)

        response = api.client.post(
            "/v1/questions", headers=_auth(), content=body
        )

        self.assertEqual(response.status_code, 200)
        self._assert_no_store(response)
        self.assertEqual(api.connection.close_calls, 1)

    def test_missing_or_malformed_authorization_returns_401(self):
        header_cases = [
            {},
            {"Authorization": "Basic abc"},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer one two"},
            {"Authorization": "bearer   "},
        ]
        for headers in header_cases:
            with self.subTest(headers=headers):
                with _api_state() as api:
                    response = api.client.post(
                        "/v1/questions",
                        headers=headers,
                        json=BASE_PAYLOAD,
                    )

                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(
                        response.json(), {"detail": "unauthorized"}
                    )
                    self.assertEqual(
                        response.headers.get("www-authenticate"), "Bearer"
                    )
                    self._assert_no_store(response)
                    self.assertEqual(api.connect_calls, [])
                    self.assertEqual(api.connection.close_calls, 0)
                    self.assertEqual(api.record_calls, [])

    def test_revoked_or_unknown_credential_returns_401_and_closes(self):
        api = self.api
        api.principal = None

        response = api.client.post(
            "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "unauthorized"})
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self._assert_no_store(response)
        self.assertEqual(len(api.authenticate_calls), 1)
        self.assertEqual(api.connection.close_calls, 1)
        self.assertEqual(api.record_calls, [])

    def test_invalid_principal_returns_401(self):
        principals = [
            None,
            types.SimpleNamespace(
                device_id="", binding_id="binding-1", credential_id="cred-1"
            ),
            types.SimpleNamespace(
                device_id="device-1", binding_id="bad id", credential_id="c"
            ),
            types.SimpleNamespace(device_id="device-1", credential_id="cred-1"),
        ]
        for principal in principals:
            with self.subTest(principal=principal):
                with _api_state() as api:
                    api.principal = principal

                    response = api.client.post(
                        "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
                    )

                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(
                        response.json(), {"detail": "unauthorized"}
                    )
                    self.assertEqual(
                        response.headers.get("www-authenticate"), "Bearer"
                    )
                    self._assert_no_store(response)
                    self.assertEqual(api.record_calls, [])
                    self.assertEqual(api.connection.close_calls, 1)

    def test_record_question_failures_are_mapped_and_sanitized(self):
        cases = [
            (
                manifest_access.ManifestNotFound(
                    "Sensitive authorization detail"
                ),
                404,
                "not found",
                False,
            ),
            (
                intake.QuestionSegmentNotFound("Sensitive segment detail"),
                404,
                "not found",
                False,
            ),
            (
                intake.QuestionNotFound("Sensitive missing detail"),
                404,
                "not found",
                False,
            ),
            (
                intake.QuestionConflict("Sensitive conflict detail"),
                409,
                "conflict",
                False,
            ),
            (
                intake.InvalidQuestionInput("Sensitive input detail"),
                400,
                "invalid request",
                False,
            ),
            (
                manifest_access.InvalidManifestInput(
                    "Sensitive manifest detail"
                ),
                400,
                "invalid request",
                False,
            ),
            (
                manifest_access.ManifestCredentialInvalid(
                    "Sensitive revoke detail"
                ),
                401,
                "unauthorized",
                True,
            ),
            (
                intake.QuestionIntegrityError("Sensitive integrity detail"),
                503,
                "service unavailable",
                False,
            ),
            (
                manifest_access.ManifestIntegrityError(
                    "Sensitive manifest hash detail"
                ),
                503,
                "service unavailable",
                False,
            ),
            (
                intake.QuestionIntakeError("Sensitive base detail"),
                503,
                "service unavailable",
                False,
            ),
            (
                RuntimeError("Sensitive database detail"),
                503,
                "service unavailable",
                False,
            ),
        ]
        for error, expected_status, expected_detail, expect_www_auth in cases:
            with self.subTest(
                error=type(error).__name__,
                expected_status=expected_status,
                expected_detail=expected_detail,
                expect_www_auth=expect_www_auth,
            ):
                with _api_state() as api:
                    api.record_error = error

                    response = api.client.post(
                        "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
                    )

                    self.assertEqual(response.status_code, expected_status)
                    self.assertEqual(
                        response.json(), {"detail": expected_detail}
                    )
                    self.assertNotIn("Sensitive", response.text)
                    self.assertIn("detail", response.json())
                    self.assertEqual(len(response.json()), 1)
                    if expect_www_auth:
                        self.assertEqual(
                            response.headers.get("www-authenticate"),
                            "Bearer",
                        )
                    else:
                        self.assertNotIn(
                            "www-authenticate", response.headers
                        )
                    self._assert_no_store(response)
                    self.assertEqual(len(api.record_calls), 1)
                    self.assertEqual(api.connection.close_calls, 1)

    def test_authentication_exception_returns_sanitized_503(self):
        api = self.api
        api.authenticate_error = RuntimeError(
            "Sensitive authentication database error"
        )

        response = api.client.post(
            "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn("Sensitive", response.text)
        self._assert_no_store(response)
        self.assertEqual(api.record_calls, [])
        self.assertEqual(api.connection.close_calls, 1)

    def test_connection_failure_returns_sanitized_503(self):
        api = self.api
        api.connect_error = RuntimeError("Sensitive connection failure")

        response = api.client.post(
            "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self.assertNotIn("Sensitive", response.text)
        self._assert_no_store(response)
        self.assertEqual(len(api.connect_calls), 1)
        self.assertEqual(api.connection.close_calls, 0)
        self.assertEqual(api.record_calls, [])

    def test_missing_database_url_returns_sanitized_503(self):
        api = self.api
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATABASE_URL", None)
            response = api.client.post(
                "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(), {"detail": "service unavailable"}
        )
        self._assert_no_store(response)
        self.assertEqual(api.connect_calls, [])
        self.assertEqual(api.record_calls, [])

    def test_close_failure_is_ignored_after_success(self):
        api = self.api
        api.connection.close_error = RuntimeError("Sensitive close failure")

        response = api.client.post(
            "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "question_id": "question-123",
                "created": True,
            },
        )
        self.assertEqual(api.connection.close_calls, 1)
        self._assert_no_store(response)

    def test_invalid_intake_result_returns_sanitized_503(self):
        results = [
            None,
            types.SimpleNamespace(question_id="", created=True),
            types.SimpleNamespace(question_id="question-1", created="yes"),
            types.SimpleNamespace(question_id=123, created=True),
        ]
        for result in results:
            with self.subTest(result=result):
                with _api_state() as api:
                    api.result = result

                    response = api.client.post(
                        "/v1/questions", headers=_auth(), json=BASE_PAYLOAD
                    )

                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(
                        response.json(), {"detail": "service unavailable"}
                    )
                    self._assert_no_store(response)
                    self.assertEqual(api.connection.close_calls, 1)


def _load_main_app():
    try:
        main_module = importlib.import_module("app.main")
        return main_module.app
    except ModuleNotFoundError:
        # Support a partial checkout where unrelated sibling routers are absent.
        route_modules = [
            "app.auth.routes",
            "app.catalog.asset_routes",
            "app.catalog.manifest_routes",
            "app.devices.profile_routes",
            "app.devices.unbinding_routes",
            "app.devices.wipe_routes",
            "app.families.routes",
            "app.pairing.routes",
            "app.reading.routes",
        ]
        parent_names = [
            "app.auth",
            "app.families",
            "app.pairing",
            "app.reading",
        ]
        saved = {}
        sentinel = object()

        def put(name, module):
            if name not in saved:
                saved[name] = sys.modules.get(name, sentinel)
            sys.modules[name] = module

        for parent_name in parent_names:
            if parent_name not in sys.modules:
                package = types.ModuleType(parent_name)
                package.__path__ = []
                put(parent_name, package)
        for module_name in route_modules:
            module = types.ModuleType(module_name)
            module.router = APIRouter()
            put(module_name, module)
        if "app.main" not in saved:
            saved["app.main"] = sys.modules.get("app.main", sentinel)
        sys.modules.pop("app.main", None)
        try:
            main_module = importlib.import_module("app.main")
            return main_module.app
        finally:
            for name, old in saved.items():
                if old is sentinel:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = old


class QuestionRoutesIntegrationTests(unittest.TestCase):
    def test_streaming_reader_enforces_limit_without_content_length(self):
        class StreamingRequest:
            headers = {}

            async def stream(self):
                yield b"a" * question_routes.MAX_BODY_BYTES
                yield b"b"

        with self.assertRaises(question_routes._BodyTooLarge):
            asyncio.run(
                question_routes._read_limited_body(StreamingRequest())
            )

    def test_main_app_registers_question_router(self):
        app = _load_main_app()

        response = TestClient(app).post("/v1/questions")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "unauthorized"})
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self.assertIn("no-store", response.headers.get("cache-control", ""))
