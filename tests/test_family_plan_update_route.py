"""Unit tests for the PLAN-05 family plan revision HTTP endpoint."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import json
import secrets
import sys
import types
import unittest
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

SERVER_ROOT = Path(__file__).resolve().parents[1] / "software" / "server"
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from starlette.requests import Request  # noqa: E402

from app.auth import sessions  # noqa: E402
from app.plans import lifecycle, routes, service  # noqa: E402


def _load_plan_create_fixtures():
    path = Path(__file__).resolve().with_name("test_family_plan_create.py")
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(
        "_plan_create_test_fixtures_update", path
    )
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    return module


_PLAN_CREATE_FIXTURES = _load_plan_create_fixtures()
_PLAN_CREATE_FIXTURES_AVAILABLE = bool(
    _PLAN_CREATE_FIXTURES is not None
    and getattr(_PLAN_CREATE_FIXTURES, "PSYCOPG_AVAILABLE", False)
    and getattr(_PLAN_CREATE_FIXTURES, "SERVER_AVAILABLE", False)
)


VALID_PAYLOAD = {
    "expected_revision": 1,
    "pack_id": "pack-1",
    "segment_ids": ["seg-1", "seg-2"],
    "start_date": "2026-02-01",
    "end_date": "2026-02-28",
}


def _valid_body() -> bytes:
    return json.dumps(VALID_PAYLOAD, separators=(",", ":")).encode("utf-8")


def _default_headers() -> dict[str, str]:
    return {"Authorization": "Bearer test-token"}


def _make_request(
    *,
    headers: dict[str, str] | None = None,
    chunks: list[bytes] | None = None,
    query: bytes = b"",
    plan_id: str = "plan-1",
) -> Request:
    if headers is None:
        headers = _default_headers()
    if chunks is None:
        chunks = [_valid_body()]
    body_chunks = list(chunks)
    index = 0

    async def receive():
        nonlocal index
        if index < len(body_chunks):
            chunk = body_chunks[index]
            index += 1
            return {
                "type": "http.request",
                "body": chunk,
                "more_body": index < len(body_chunks),
            }
        return {"type": "http.disconnect"}

    path = f"/v1/family-plans/{plan_id}"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "PATCH",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query,
        "headers": [
            (key.lower().encode("latin-1"), value.encode("latin-1"))
            for key, value in headers.items()
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    return Request(scope, receive)


async def _inline_threadpool(func, *args):
    return func(*args)


@contextlib.contextmanager
def _main_app_with_stubbed_routers():
    missing_routers = [
        "app.auth.routes",
        "app.catalog.asset_routes",
        "app.catalog.manifest_routes",
        "app.devices.profile_routes",
        "app.devices.unbinding_routes",
        "app.devices.wipe_routes",
        "app.pairing.routes",
        "app.questions.routes",
        "app.reading.routes",
    ]
    added_modules = []
    try:
        from fastapi import APIRouter

        for full_name in missing_routers:
            try:
                spec = importlib.util.find_spec(full_name)
            except (ModuleNotFoundError, ValueError):
                spec = None
            if spec is not None:
                __import__(full_name)
                continue
            parts = full_name.split(".")
            for index in range(1, len(parts)):
                parent_name = ".".join(parts[:index])
                if parent_name in sys.modules:
                    continue
                try:
                    parent_spec = importlib.util.find_spec(parent_name)
                except (ModuleNotFoundError, ValueError):
                    parent_spec = None
                if parent_spec is not None:
                    __import__(parent_name)
                else:
                    parent_module = types.ModuleType(parent_name)
                    parent_module.__path__ = []
                    sys.modules[parent_name] = parent_module
                    added_modules.append(parent_name)
            module = types.ModuleType(full_name)
            module.router = APIRouter()
            sys.modules[full_name] = module
            added_modules.append(full_name)

        import app.main as main_module

        yield main_module
    finally:
        for name in reversed(added_modules):
            sys.modules.pop(name, None)


class _FakeTransaction:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        self.connection.transactions.append("begin")
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None and self.connection.fail_commit:
            raise RuntimeError("commit failed secret-db-detail")
        self.connection.transactions.append(
            "commit" if exc_type is None else "rollback"
        )
        return False


class _ScriptedCursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.connection.executed.append((sql, params))

    def fetchone(self):
        if not self.connection.fetchone_script:
            raise AssertionError("unexpected fetchone call")
        return self.connection.fetchone_script.pop(0)


class _FakeConnection:
    def __init__(self, fetchone_script=None):
        self.closed = False
        self.close_error = None
        self.transactions: list[str] = []
        self.executed: list[tuple[str, object]] = []
        self.fetchone_script = list(fetchone_script or [])
        self.fail_commit = False

    def transaction(self):
        return _FakeTransaction(self)

    def cursor(self, *args, **kwargs):
        return _ScriptedCursor(self)

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def _principal():
    return sessions.AppSessionPrincipal(
        session_id="sess-1",
        account_id="acc-1",
        application="parent",
        expires_at=datetime.now(timezone.utc),
    )


def _result():
    return lifecycle.FamilyPlanRevisionResult(
        family_plan_id="plan-1",
        family_id="family-1",
        child_id="child-1",
        pack_id="pack-1",
        previous_revision=1,
        revision=2,
        start_date=date(2026, 2, 1),
        end_date=date(2026, 2, 28),
        rules={"segmentIds": ["seg-1", "seg-2"], "completion": "all"},
        delivery_ids=("delivery-2",),
        cancelled_delivery_ids=("delivery-1",),
    )


class FamilyPlanUpdateRouteTests(unittest.TestCase):
    def _call(self, request: Request, plan_id: str = "plan-1"):
        with mock.patch.object(routes, "run_in_threadpool", _inline_threadpool):
            return asyncio.run(routes.patch_family_plan(plan_id, request))

    def _body(self, response):
        return json.loads(response.body.decode("utf-8"))

    def test_updates_plan_returns_200_and_closes_connection(self):
        digest = hashlib.sha256(b"test-token").hexdigest()
        connection = _FakeConnection(
            fetchone_script=[
                ("acc-1",),
                ("sess-1",),
                (
                    "sess-1",
                    "acc-1",
                    "parent",
                    datetime.now(timezone.utc),
                    digest,
                ),
                ("sess-1",),
            ]
        )
        result = _result()

        with (
            mock.patch.object(
                routes, "_open_connection", return_value=connection
            ),
            mock.patch.object(
                routes,
                "authenticate_parent_session",
                return_value=_principal(),
            ),
            mock.patch.object(
                routes, "update_family_plan", return_value=result
            ) as update_mock,
        ):
            response = self._call(_make_request())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._body(response),
            {
                "family_plan_id": "plan-1",
                "revision": 2,
                "child_id": "child-1",
                "pack_id": "pack-1",
                "start_date": "2026-02-01",
                "end_date": "2026-02-28",
            },
        )
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertTrue(connection.closed)
        self.assertEqual(connection.transactions, ["begin", "commit"])
        update_mock.assert_called_once_with(
            connection,
            "acc-1",
            "plan-1",
            1,
            "pack-1",
            ("seg-1", "seg-2"),
            date(2026, 2, 1),
            date(2026, 2, 28),
        )
        executed_sql = [sql for sql, _params in connection.executed]
        self.assertEqual(len(executed_sql), 4)
        self.assertIn("FROM accounts", executed_sql[0])
        self.assertIn("FOR SHARE", executed_sql[0])
        self.assertIn("FROM app_sessions", executed_sql[1])
        self.assertIn("FOR SHARE", executed_sql[1])
        self.assertIn("clock_timestamp()", executed_sql[2])
        self.assertNotIn("now()", executed_sql[2])
        self.assertIn("FROM app_sessions", executed_sql[3])
        self.assertIn("clock_timestamp()", executed_sql[3])
        self.assertNotIn("now()", executed_sql[3])

    def test_stale_revision_and_cancelled_return_409_without_leaking(self):
        cases = (
            "expected_revision does not match current revision secret",
            "cancelled family plan cannot be revised secret",
        )
        for detail in cases:
            with self.subTest(detail=detail):
                connection = _FakeConnection()
                error = lifecycle.FamilyPlanRevisionConflict(detail)
                with (
                    mock.patch.object(
                        routes, "_open_connection", return_value=connection
                    ),
                    mock.patch.object(
                        routes,
                        "authenticate_parent_session",
                        return_value=_principal(),
                    ),
                    mock.patch.object(
                        routes,
                        "_lock_and_revalidate_parent_session",
                        return_value=_principal(),
                    ),
                    mock.patch.object(
                        routes, "update_family_plan", side_effect=error
                    ) as update_mock,
                ):
                    response = self._call(_make_request())

                self.assertEqual(response.status_code, 409)
                self.assertEqual(
                    self._body(response), {"detail": "revision conflict"}
                )
                self.assertNotIn(b"secret", response.body)
                self.assertNotIn(b"revision does not match", response.body)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertTrue(connection.closed)
                update_mock.assert_called_once()

    def test_pack_or_permission_denied_returns_404(self):
        for error in (
            service.FamilyPlanAccessDenied("guardian revoked secret"),
            service.FamilyPlanPackUnavailable("family scope secret"),
        ):
            with self.subTest(error=type(error).__name__):
                connection = _FakeConnection()
                with (
                    mock.patch.object(
                        routes, "_open_connection", return_value=connection
                    ),
                    mock.patch.object(
                        routes,
                        "authenticate_parent_session",
                        return_value=_principal(),
                    ),
                    mock.patch.object(
                        routes,
                        "_lock_and_revalidate_parent_session",
                        return_value=_principal(),
                    ),
                    mock.patch.object(
                        routes, "update_family_plan", side_effect=error
                    ) as update_mock,
                ):
                    response = self._call(_make_request())

                self.assertEqual(response.status_code, 404)
                self.assertEqual(self._body(response), {"detail": "not found"})
                self.assertNotIn(b"secret", response.body)
                self.assertNotIn(b"family scope", response.body)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertTrue(connection.closed)
                update_mock.assert_called_once()

    def test_invalid_service_input_returns_400(self):
        for error in (
            service.InvalidFamilyPlanInput("secret detail"),
            service.InvalidFamilyPlanSegments("segment secret"),
            service.InvalidFamilyPlanDates("date secret"),
        ):
            with self.subTest(error=type(error).__name__):
                connection = _FakeConnection()
                with (
                    mock.patch.object(
                        routes, "_open_connection", return_value=connection
                    ),
                    mock.patch.object(
                        routes,
                        "authenticate_parent_session",
                        return_value=_principal(),
                    ),
                    mock.patch.object(
                        routes,
                        "_lock_and_revalidate_parent_session",
                        return_value=_principal(),
                    ),
                    mock.patch.object(
                        routes, "update_family_plan", side_effect=error
                    ),
                ):
                    response = self._call(_make_request())

                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    self._body(response), {"detail": "invalid request"}
                )
                self.assertNotIn(b"secret", response.body)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertTrue(connection.closed)

    def test_authorization_revocation_returns_401_after_lock_recheck(self):
        digest = hashlib.sha256(b"test-token").hexdigest()
        cases = {
            "account_missing": [None],
            "session_lock_missing": [("acc-1",), None],
            "revalidation_row_missing": [("acc-1",), ("sess-1",), None],
            "wrong_digest": [
                ("acc-1",),
                ("sess-1",),
                (
                    "sess-1",
                    "acc-1",
                    "parent",
                    datetime.now(timezone.utc),
                    "0" * 64,
                ),
            ],
        }
        for name, script in cases.items():
            with self.subTest(case=name):
                connection = _FakeConnection(fetchone_script=script)
                with (
                    mock.patch.object(
                        routes, "_open_connection", return_value=connection
                    ),
                    mock.patch.object(
                        routes,
                        "authenticate_parent_session",
                        return_value=_principal(),
                    ),
                    mock.patch.object(
                        routes, "update_family_plan"
                    ) as update_mock,
                ):
                    response = self._call(_make_request())

                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    self._body(response), {"detail": "unauthorized"}
                )
                self.assertEqual(
                    response.headers.get("www-authenticate"), "Bearer"
                )
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertTrue(connection.closed)
                update_mock.assert_not_called()
                if name == "wrong_digest":
                    self.assertNotEqual(digest, "0" * 64)

    def test_invalid_or_teacher_session_returns_401(self):
        for authenticate_result in (
            None,
            sessions.AppSessionPrincipal(
                session_id="sess-t",
                account_id="acc-1",
                application="teacher",
                expires_at=datetime.now(timezone.utc),
            ),
        ):
            with self.subTest(result=authenticate_result):
                connection = _FakeConnection()
                with (
                    mock.patch.object(
                        routes, "_open_connection", return_value=connection
                    ),
                    mock.patch.object(
                        routes,
                        "authenticate_parent_session",
                        return_value=authenticate_result,
                    ),
                    mock.patch.object(
                        routes, "update_family_plan"
                    ) as update_mock,
                ):
                    response = self._call(_make_request())

                self.assertEqual(response.status_code, 401)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                update_mock.assert_not_called()
                self.assertTrue(connection.closed)

    def test_session_expiry_after_service_rolls_back_and_returns_401(self):
        digest = hashlib.sha256(b"test-token").hexdigest()
        connection = _FakeConnection(
            fetchone_script=[
                ("acc-1",),
                ("sess-1",),
                (
                    "sess-1",
                    "acc-1",
                    "parent",
                    datetime.now(timezone.utc),
                    digest,
                ),
                None,
            ]
        )
        with (
            mock.patch.object(
                routes, "_open_connection", return_value=connection
            ),
            mock.patch.object(
                routes,
                "authenticate_parent_session",
                return_value=_principal(),
            ),
            mock.patch.object(
                routes, "update_family_plan", return_value=_result()
            ) as update_mock,
        ):
            response = self._call(_make_request())

        self.assertEqual(response.status_code, 401)
        self.assertEqual(self._body(response), {"detail": "unauthorized"})
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        update_mock.assert_called_once()
        self.assertTrue(connection.closed)
        self.assertEqual(connection.transactions, ["begin", "rollback"])
        executed_sql = [sql for sql, _params in connection.executed]
        self.assertEqual(len(executed_sql), 4)
        self.assertIn("clock_timestamp()", executed_sql[2])
        self.assertNotIn("now()", executed_sql[2])
        self.assertIn("clock_timestamp()", executed_sql[3])
        self.assertNotIn("now()", executed_sql[3])

    def test_exceptions_are_sanitized_and_connection_is_closed(self):
        scenarios = {
            "authenticate_error": mock.patch.object(
                routes,
                "authenticate_parent_session",
                side_effect=RuntimeError("db password secret"),
            ),
            "update_error": mock.patch.object(
                routes,
                "update_family_plan",
                side_effect=RuntimeError("database exploded secret"),
            ),
            "malformed_manifest": mock.patch.object(
                routes,
                "update_family_plan",
                side_effect=service.FamilyPlanManifestIntegrityError(
                    "hash mismatch secret"
                ),
            ),
        }
        for name, error_patch in scenarios.items():
            with self.subTest(case=name):
                connection = _FakeConnection()
                with (
                    mock.patch.object(
                        routes, "_open_connection", return_value=connection
                    ),
                    mock.patch.object(
                        routes,
                        "_lock_and_revalidate_parent_session",
                        return_value=_principal(),
                    ),
                    error_patch,
                ):
                    if name != "authenticate_error":
                        with mock.patch.object(
                            routes,
                            "authenticate_parent_session",
                            return_value=_principal(),
                        ):
                            response = self._call(_make_request())
                    else:
                        response = self._call(_make_request())

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    self._body(response),
                    {"detail": "service unavailable"},
                )
                self.assertNotIn(b"secret", response.body)
                self.assertNotIn(b"exploded", response.body)
                self.assertEqual(
                    response.headers.get("cache-control"), "no-store"
                )
                self.assertTrue(connection.closed)

    def test_connection_open_failure_and_commit_failure_are_sanitized(self):
        with mock.patch.object(
            routes,
            "_open_connection",
            side_effect=RuntimeError("connect secret"),
        ):
            response = self._call(_make_request())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self._body(response), {"detail": "service unavailable"}
        )
        self.assertNotIn(b"secret", response.body)
        self.assertEqual(response.headers.get("cache-control"), "no-store")

        with mock.patch.object(routes, "_open_connection", return_value=None):
            response = self._call(_make_request())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self._body(response), {"detail": "service unavailable"}
        )
        self.assertEqual(response.headers.get("cache-control"), "no-store")

        connection = _FakeConnection(fetchone_script=[("sess-1",)])
        connection.fail_commit = True
        with (
            mock.patch.object(
                routes, "_open_connection", return_value=connection
            ),
            mock.patch.object(
                routes,
                "authenticate_parent_session",
                return_value=_principal(),
            ),
            mock.patch.object(
                routes,
                "_lock_and_revalidate_parent_session",
                return_value=_principal(),
            ),
            mock.patch.object(
                routes, "update_family_plan", return_value=_result()
            ),
        ):
            response = self._call(_make_request())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self._body(response), {"detail": "service unavailable"}
        )
        self.assertNotIn(b"commit failed", response.body)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        self.assertTrue(connection.closed)

    def test_connection_close_error_does_not_change_success(self):
        connection = _FakeConnection(fetchone_script=[("sess-1",)])
        connection.close_error = RuntimeError("close secret")
        with (
            mock.patch.object(
                routes, "_open_connection", return_value=connection
            ),
            mock.patch.object(
                routes,
                "authenticate_parent_session",
                return_value=_principal(),
            ),
            mock.patch.object(
                routes,
                "_lock_and_revalidate_parent_session",
                return_value=_principal(),
            ),
            mock.patch.object(
                routes, "update_family_plan", return_value=_result()
            ),
        ):
            response = self._call(_make_request())

        self.assertEqual(response.status_code, 200)
        self.assertTrue(connection.closed)
        self.assertNotIn(b"close secret", response.body)
        self.assertEqual(response.headers.get("cache-control"), "no-store")

    def test_request_limits_and_strict_json_reject_before_db(self):
        oversized = b"{" + b" " * 4095 + b"}"  # 4097 bytes
        duplicate_key_body = (
            b'{"expected_revision":1,"expected_revision":2,'
            b'"pack_id":"pack-1","segment_ids":["seg-1"],'
            b'"start_date":"2026-02-01","end_date":"2026-02-28"}'
        )
        missing_revision = {
            key: value
            for key, value in VALID_PAYLOAD.items()
            if key != "expected_revision"
        }
        invalid_bodies = [
            json.dumps({**VALID_PAYLOAD, "extra": "x"}).encode("utf-8"),
            duplicate_key_body,
            json.dumps(missing_revision).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "expected_revision": 0}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "expected_revision": -1}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "expected_revision": True}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "expected_revision": 1.0}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "expected_revision": "1"}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "start_date": "2026-2-1"}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "start_date": "2026-02-30"}
            ).encode("utf-8"),
            json.dumps(
                {
                    **VALID_PAYLOAD,
                    "start_date": "2026-03-01",
                    "end_date": "2026-02-28",
                }
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "pack_id": "pack 1"}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "pack_id": ""}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "segment_ids": []}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "segment_ids": ["seg-1", "seg-1"]}
            ).encode("utf-8"),
            json.dumps(
                {**VALID_PAYLOAD, "segment_ids": ["seg 1"]}
            ).encode("utf-8"),
            b"not-json",
            b"[]",
            b"null",
        ]

        with mock.patch.object(routes, "_open_connection") as open_mock:
            for index, body in enumerate(invalid_bodies):
                with self.subTest(case=f"invalid_body_{index}"):
                    response = self._call(_make_request(chunks=[body]))
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(
                        self._body(response), {"detail": "invalid request"}
                    )
                    self.assertEqual(
                        response.headers.get("cache-control"), "no-store"
                    )

            response = self._call(
                _make_request(chunks=[b"{" * 4096, b"}"])
            )
            self.assertEqual(response.status_code, 413)
            self.assertEqual(
                self._body(response), {"detail": "payload too large"}
            )
            self.assertEqual(
                response.headers.get("cache-control"), "no-store"
            )

            response = self._call(
                _make_request(
                    chunks=[oversized],
                    headers={
                        **_default_headers(),
                        "Content-Length": str(len(oversized)),
                    },
                )
            )
            self.assertEqual(response.status_code, 413)
            self.assertEqual(
                self._body(response), {"detail": "payload too large"}
            )
            self.assertEqual(
                response.headers.get("cache-control"), "no-store"
            )

            response = self._call(_make_request(query=b"debug=1"))
            self.assertEqual(response.status_code, 400)
            self.assertEqual(
                self._body(response), {"detail": "invalid request"}
            )
            self.assertEqual(
                response.headers.get("cache-control"), "no-store"
            )

            response = self._call(
                _make_request(plan_id="plan space"), plan_id="plan space"
            )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(
                self._body(response), {"detail": "invalid request"}
            )
            self.assertEqual(
                response.headers.get("cache-control"), "no-store"
            )

            headers = _default_headers()
            headers.pop("Authorization")
            response = self._call(_make_request(headers=headers))
            self.assertEqual(response.status_code, 401)
            self.assertEqual(
                self._body(response), {"detail": "unauthorized"}
            )
            self.assertEqual(
                response.headers.get("www-authenticate"), "Bearer"
            )
            self.assertEqual(
                response.headers.get("cache-control"), "no-store"
            )

            headers = {"Authorization": "Basic test-token"}
            response = self._call(_make_request(headers=headers))
            self.assertEqual(response.status_code, 401)
            self.assertEqual(
                response.headers.get("cache-control"), "no-store"
            )

            open_mock.assert_not_called()

    def test_body_at_limit_is_accepted(self):
        base = _valid_body()
        body = base + b" " * (4096 - len(base))
        self.assertEqual(len(body), 4096)
        connection = _FakeConnection(fetchone_script=[("sess-1",)])
        with (
            mock.patch.object(
                routes, "_open_connection", return_value=connection
            ),
            mock.patch.object(
                routes,
                "authenticate_parent_session",
                return_value=_principal(),
            ),
            mock.patch.object(
                routes,
                "_lock_and_revalidate_parent_session",
                return_value=_principal(),
            ),
            mock.patch.object(
                routes, "update_family_plan", return_value=_result()
            ),
        ):
            response = self._call(_make_request(chunks=[body]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(connection.closed)

    def test_main_app_registers_plans_route(self):
        with _main_app_with_stubbed_routers() as main_module:
            client = TestClient(main_module.app)
            response = client.patch("/v1/family-plans/plan-1")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.headers.get("cache-control"), "no-store")


@unittest.skipUnless(
    _PLAN_CREATE_FIXTURES_AVAILABLE,
    "psycopg test dependencies are not installed; skipping PostgreSQL "
    "family plan update route tests",
)
class FamilyPlanUpdateRoutePostgresTests(unittest.TestCase):
    """Main route integration tests reusing the PLAN-01 database fixtures."""

    def setUp(self):
        _PLAN_CREATE_FIXTURES.FamilyPlanCreateTests.setUp(self)
        self._route_connections = []
        self.addCleanup(self._close_route_connections)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        fixture = _PLAN_CREATE_FIXTURES.FamilyPlanCreateTests
        descriptor = vars(fixture).get(name)
        if descriptor is not None:
            return descriptor.__get__(self, type(self))
        raise AttributeError(name)

    def _close_route_connections(self):
        for connection in self._route_connections:
            try:
                connection.close()
            except Exception:
                pass

    def _open_route_connection(self):
        connection = _PLAN_CREATE_FIXTURES._connect(
            self.url, self.schema
        )
        self._route_connections.append(connection)
        return connection

    def _create_parent_session(self, account_id):
        credential_id = str(uuid.uuid4())
        salt = b"route-test-salt!"
        password_digest = hashlib.sha256(
            b"route-test-password"
        ).digest()
        self.conn.execute(
            """
            INSERT INTO account_password_credentials
                (id, account_id, algorithm, iterations, salt,
                 password_digest)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                credential_id,
                account_id,
                "pbkdf2_sha256",
                600000,
                salt,
                password_digest,
            ),
        )
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        session_id = str(uuid.uuid4())
        self.conn.execute(
            """
            INSERT INTO app_sessions
                (id, account_id, password_credential_id, application,
                 token_digest, issued_at, expires_at)
            VALUES
                (%s, %s, %s, 'parent', %s, now(),
                 now() + make_interval(secs => 3600::double precision))
            """,
            (
                session_id,
                account_id,
                credential_id,
                digest,
            ),
        )
        return token, session_id

    def _setup_plan_route_scenario(self):
        family_id = self._create_family()
        child_id = self._create_child(family_id)
        account_id, member_id = self._add_guardian_account(
            family_id, child_id
        )
        device_context = self._create_device_context(family_id, child_id)
        pack_id = self._publish_pack(segment_ids=("seg-1", "seg-2"))
        token, session_id = self._create_parent_session(account_id)
        return {
            "family_id": family_id,
            "child_id": child_id,
            "account_id": account_id,
            "member_id": member_id,
            "pack_id": pack_id,
            "token": token,
            "session_id": session_id,
            "device_context": device_context,
        }

    def _post_route(
        self,
        *,
        token,
        child_id,
        pack_id,
        idempotency_key,
        segment_ids=("seg-1", "seg-2"),
        start_date="2026-01-01",
        end_date="2026-01-31",
    ):
        body = json.dumps(
            {
                "pack_id": pack_id,
                "segment_ids": list(segment_ids),
                "start_date": start_date,
                "end_date": end_date,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        # Build a POST request rather than the PATCH helper's default.
        request = _make_post_request(
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": idempotency_key,
            },
            chunks=[body],
            child_id=child_id,
        )
        with (
            mock.patch.object(
                routes,
                "_open_connection",
                side_effect=self._open_route_connection,
            ),
            mock.patch.object(routes, "run_in_threadpool", _inline_threadpool),
        ):
            return asyncio.run(routes.post_family_plan(child_id, request))

    def _patch_route(
        self,
        *,
        token,
        plan_id,
        expected_revision,
        pack_id,
        segment_ids=("seg-1",),
        start_date="2026-02-01",
        end_date="2026-02-28",
    ):
        body = json.dumps(
            {
                "expected_revision": expected_revision,
                "pack_id": pack_id,
                "segment_ids": list(segment_ids),
                "start_date": start_date,
                "end_date": end_date,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        request = _make_request(
            headers={"Authorization": f"Bearer {token}"},
            chunks=[body],
            plan_id=plan_id,
        )
        with (
            mock.patch.object(
                routes,
                "_open_connection",
                side_effect=self._open_route_connection,
            ),
            mock.patch.object(routes, "run_in_threadpool", _inline_threadpool),
        ):
            return asyncio.run(routes.patch_family_plan(plan_id, request))

    def test_main_route_postgres_revises_plan_and_rejects_conflicts(self):
        scenario = self._setup_plan_route_scenario()
        created = self._post_route(
            token=scenario["token"],
            child_id=scenario["child_id"],
            pack_id=scenario["pack_id"],
            idempotency_key="route-update-key",
        )
        self.assertEqual(created.status_code, 201)
        plan_id = json.loads(created.body.decode("utf-8"))["family_plan_id"]

        response = self._patch_route(
            token=scenario["token"],
            plan_id=plan_id,
            expected_revision=1,
            pack_id=scenario["pack_id"],
            segment_ids=("seg-1",),
            start_date="2026-02-01",
            end_date="2026-02-28",
        )
        self.assertEqual(response.status_code, 200)
        body = json.loads(response.body.decode("utf-8"))
        self.assertEqual(
            set(body),
            {
                "family_plan_id",
                "revision",
                "child_id",
                "pack_id",
                "start_date",
                "end_date",
            },
        )
        self.assertEqual(body["family_plan_id"], plan_id)
        self.assertEqual(body["revision"], 2)
        self.assertEqual(body["child_id"], scenario["child_id"])
        self.assertEqual(body["pack_id"], scenario["pack_id"])
        self.assertEqual(body["start_date"], "2026-02-01")
        self.assertEqual(body["end_date"], "2026-02-28")
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )

        revision = self._query_one(
            """
            SELECT pack_id, start_date, end_date, rules
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 2
            """,
            (plan_id,),
        )
        self.assertEqual(revision["pack_id"], scenario["pack_id"])
        self.assertEqual(revision["start_date"].isoformat(), "2026-02-01")
        self.assertEqual(revision["end_date"].isoformat(), "2026-02-28")
        self.assertEqual(
            revision["rules"],
            {"segmentIds": ["seg-1"], "completion": "all"},
        )

        old_delivery = self._query_one(
            """
            SELECT status
              FROM family_plan_deliveries
             WHERE family_plan_id = %s AND revision = 1
            """,
            (plan_id,),
        )
        self.assertEqual(old_delivery["status"], "cancelled")
        new_delivery = self._query_one(
            """
            SELECT status
              FROM family_plan_deliveries
             WHERE family_plan_id = %s AND revision = 2
            """,
            (plan_id,),
        )
        self.assertEqual(new_delivery["status"], "queued")
        self.assertEqual(
            (
                self._count("family_plans"),
                self._count("family_plan_revisions"),
                self._count("family_plan_deliveries"),
                self._count("family_plan_requests"),
            ),
            (1, 2, 2, 1),
        )

        stale = self._patch_route(
            token=scenario["token"],
            plan_id=plan_id,
            expected_revision=1,
            pack_id=scenario["pack_id"],
            segment_ids=("seg-1",),
            start_date="2026-02-01",
            end_date="2026-02-28",
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(
            json.loads(stale.body.decode("utf-8")),
            {"detail": "revision conflict"},
        )
        self.assertEqual(
            stale.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            (
                self._count("family_plan_revisions"),
                self._count("family_plan_deliveries"),
            ),
            (2, 2),
        )

        self.conn.execute(
            """
            UPDATE family_plans
               SET status = 'cancelled',
                   cancelled_at = now()
             WHERE id = %s
            """,
            (plan_id,),
        )
        cancelled = self._patch_route(
            token=scenario["token"],
            plan_id=plan_id,
            expected_revision=2,
            pack_id=scenario["pack_id"],
            segment_ids=("seg-1",),
            start_date="2026-02-01",
            end_date="2026-02-28",
        )
        self.assertEqual(cancelled.status_code, 409)
        self.assertEqual(
            json.loads(cancelled.body.decode("utf-8")),
            {"detail": "revision conflict"},
        )
        self.assertEqual(
            cancelled.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            (
                self._count("family_plan_revisions"),
                self._count("family_plan_deliveries"),
            ),
            (2, 2),
        )

    def test_main_route_postgres_revoked_session_is_unauthorized(self):
        scenario = self._setup_plan_route_scenario()
        created = self._post_route(
            token=scenario["token"],
            child_id=scenario["child_id"],
            pack_id=scenario["pack_id"],
            idempotency_key="route-update-revoke-key",
        )
        self.assertEqual(created.status_code, 201)
        plan_id = json.loads(created.body.decode("utf-8"))["family_plan_id"]
        self.assertTrue(
            sessions.revoke_session(
                self.conn, "parent", scenario["token"]
            )
        )

        response = self._patch_route(
            token=scenario["token"],
            plan_id=plan_id,
            expected_revision=1,
            pack_id=scenario["pack_id"],
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            json.loads(response.body.decode("utf-8")),
            {"detail": "unauthorized"},
        )
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(self._count("family_plan_revisions"), 1)

    def test_main_route_postgres_revoked_guardian_is_not_found(self):
        scenario = self._setup_plan_route_scenario()
        created = self._post_route(
            token=scenario["token"],
            child_id=scenario["child_id"],
            pack_id=scenario["pack_id"],
            idempotency_key="route-update-guardian-key",
        )
        self.assertEqual(created.status_code, 201)
        plan_id = json.loads(created.body.decode("utf-8"))["family_plan_id"]
        # Keep a second active guardian so ending the original member does not
        # violate the database's last-guardian constraint.
        self._add_guardian_account(
            scenario["family_id"], scenario["child_id"]
        )
        self.conn.execute(
            """
            UPDATE family_members
               SET ended_at = now()
             WHERE id = %s
            """,
            (scenario["member_id"],),
        )

        response = self._patch_route(
            token=scenario["token"],
            plan_id=plan_id,
            expected_revision=1,
            pack_id=scenario["pack_id"],
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            json.loads(response.body.decode("utf-8")),
            {"detail": "not found"},
        )
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(self._count("family_plan_revisions"), 1)

    def test_main_route_postgres_session_expiry_after_service_rolls_back(self):
        scenario = self._setup_plan_route_scenario()
        created = self._post_route(
            token=scenario["token"],
            child_id=scenario["child_id"],
            pack_id=scenario["pack_id"],
            idempotency_key="route-update-expiry-key",
        )
        self.assertEqual(created.status_code, 201)
        plan_id = json.loads(created.body.decode("utf-8"))["family_plan_id"]
        original_update = routes.update_family_plan
        session_id = scenario["session_id"]

        def expire_after_service(conn, *args, **kwargs):
            result = original_update(conn, *args, **kwargs)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE app_sessions
                       SET expires_at = clock_timestamp()
                                        - interval '1 second'
                     WHERE id = %s
                    """,
                    (session_id,),
                )
            return result

        with mock.patch.object(
            routes,
            "update_family_plan",
            side_effect=expire_after_service,
        ):
            response = self._patch_route(
                token=scenario["token"],
                plan_id=plan_id,
                expected_revision=1,
                pack_id=scenario["pack_id"],
            )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            json.loads(response.body.decode("utf-8")),
            {"detail": "unauthorized"},
        )
        self.assertEqual(
            response.headers.get("www-authenticate"), "Bearer"
        )
        self.assertEqual(
            response.headers.get("cache-control"), "no-store"
        )
        self.assertEqual(
            (
                self._count("family_plan_revisions"),
                self._count("family_plan_deliveries"),
            ),
            (1, 1),
        )
        revision = self._query_one(
            """
            SELECT start_date, end_date
              FROM family_plan_revisions
             WHERE family_plan_id = %s AND revision = 1
            """,
            (plan_id,),
        )
        self.assertEqual(revision["start_date"].isoformat(), "2026-01-01")
        self.assertEqual(revision["end_date"].isoformat(), "2026-01-31")
        delivery = self._query_one(
            """
            SELECT revision, status
              FROM family_plan_deliveries
             WHERE family_plan_id = %s
            """,
            (plan_id,),
        )
        self.assertEqual(delivery["revision"], 1)
        self.assertEqual(delivery["status"], "queued")
        expires_at = self._query_one(
            "SELECT expires_at FROM app_sessions WHERE id = %s",
            (session_id,),
        )["expires_at"]
        self.assertGreater(expires_at, datetime.now(timezone.utc))


def _make_post_request(
    *,
    headers: dict[str, str],
    chunks: list[bytes],
    child_id: str,
) -> Request:
    body_chunks = list(chunks)
    index = 0

    async def receive():
        nonlocal index
        if index < len(body_chunks):
            chunk = body_chunks[index]
            index += 1
            return {
                "type": "http.request",
                "body": chunk,
                "more_body": index < len(body_chunks),
            }
        return {"type": "http.disconnect"}

    path = f"/v1/children/{child_id}/family-plans"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [
            (key.lower().encode("latin-1"), value.encode("latin-1"))
            for key, value in headers.items()
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    return Request(scope, receive)


if __name__ == "__main__":
    unittest.main()
