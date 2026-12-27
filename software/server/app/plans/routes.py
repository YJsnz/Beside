"""PLAN-02/PLAN-05/PLAN-06 parent family plan HTTP endpoints.

The creation endpoint authenticates a parent application bearer session, reads
a bounded strict JSON request body, and delegates plan creation to
:mod:`app.plans.service`.  The revision and cancellation endpoints follow the
same request contract and delegate to :mod:`app.plans.lifecycle`.  Authentication
revalidation and the plan write run inside one PostgreSQL transaction: the
account row and then the session row are locked FOR SHARE before the parent
session is revalidated, and those locks remain held until the plan write
finishes.  Session validity and family/pack permissions are therefore
re-queried from PostgreSQL on every request, including idempotent replays.
Every failure is mapped to a sanitized response and every response is marked
``Cache-Control: no-store``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from datetime import date

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..auth import sessions
from . import lifecycle, service

MAX_BODY_BYTES = 4096
DB_CONNECT_TIMEOUT_SECONDS = 2

_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)
_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z", re.ASCII)
_REQUIRED_FIELDS = {"pack_id", "segment_ids", "start_date", "end_date"}
_UPDATE_REQUIRED_FIELDS = _REQUIRED_FIELDS | {"expected_revision"}
_CANCEL_REQUIRED_FIELDS = {"expected_revision"}

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed family plan request input."""


class _SessionExpired(Exception):
    """Internal sentinel that rolls back the transaction on session expiry."""


def authenticate_parent_session(conn, token):
    """Validate a parent application session via the existing FAM-01 code."""
    return sessions.authenticate_session(conn, "parent", token)


def create_family_plan(
    conn,
    account_id,
    idempotency_key,
    child_id,
    pack_id,
    segment_ids,
    start_date,
    end_date,
):
    """Indirection around service.create_family_plan for testability."""
    return service.create_family_plan(
        conn,
        account_id,
        idempotency_key,
        child_id,
        pack_id,
        segment_ids,
        start_date,
        end_date,
    )


def update_family_plan(
    conn,
    account_id,
    plan_id,
    expected_revision,
    pack_id,
    segment_ids,
    start_date,
    end_date,
):
    """Indirection around lifecycle.update_family_plan for testability."""
    return lifecycle.update_family_plan(
        conn,
        account_id,
        plan_id,
        expected_revision,
        pack_id,
        segment_ids,
        start_date,
        end_date,
    )


def cancel_family_plan(conn, account_id, plan_id, expected_revision):
    """Indirection around lifecycle.cancel_family_plan for testability."""
    return lifecycle.cancel_family_plan(
        conn,
        account_id,
        plan_id,
        expected_revision,
    )


def _extract_bearer_token(header: str | None) -> str | None:
    if not isinstance(header, str):
        return None
    parts = header.split()
    if len(parts) != 2:
        return None
    scheme, token = parts
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("non-standard JSON constant")


def _validate_safe_id(value) -> str:
    if type(value) is not str or _SAFE_ID.fullmatch(value) is None:
        raise _InvalidRequest()
    return value


def _parse_date(value) -> date:
    if type(value) is not str or _DATE_PATTERN.fullmatch(value) is None:
        raise _InvalidRequest()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise _InvalidRequest()


def _parse_segment_ids(value) -> tuple[str, ...]:
    if type(value) is not list or not value:
        raise _InvalidRequest()
    validated: list[str] = []
    seen: set[str] = set()
    for item in value:
        if type(item) is not str or _SAFE_ID.fullmatch(item) is None:
            raise _InvalidRequest()
        if item in seen:
            raise _InvalidRequest()
        seen.add(item)
        validated.append(item)
    return tuple(validated)


def _parse_create_family_plan(body: bytes):
    try:
        text = body.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _InvalidRequest()

    if type(payload) is not dict:
        raise _InvalidRequest()
    if set(payload.keys()) != _REQUIRED_FIELDS:
        raise _InvalidRequest()

    pack_id = _validate_safe_id(payload["pack_id"])
    segment_ids = _parse_segment_ids(payload["segment_ids"])
    start_date = _parse_date(payload["start_date"])
    end_date = _parse_date(payload["end_date"])
    if end_date < start_date:
        raise _InvalidRequest()
    return pack_id, segment_ids, start_date, end_date


def _parse_update_family_plan(body: bytes):
    try:
        text = body.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _InvalidRequest()

    if type(payload) is not dict:
        raise _InvalidRequest()
    if set(payload.keys()) != _UPDATE_REQUIRED_FIELDS:
        raise _InvalidRequest()

    expected_revision = payload["expected_revision"]
    if type(expected_revision) is not int or expected_revision <= 0:
        raise _InvalidRequest()
    pack_id = _validate_safe_id(payload["pack_id"])
    segment_ids = _parse_segment_ids(payload["segment_ids"])
    start_date = _parse_date(payload["start_date"])
    end_date = _parse_date(payload["end_date"])
    if end_date < start_date:
        raise _InvalidRequest()
    return (
        expected_revision,
        pack_id,
        segment_ids,
        start_date,
        end_date,
    )


def _parse_cancel_family_plan(body: bytes) -> int:
    try:
        text = body.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _InvalidRequest()

    if type(payload) is not dict:
        raise _InvalidRequest()
    if set(payload.keys()) != _CANCEL_REQUIRED_FIELDS:
        raise _InvalidRequest()

    expected_revision = payload["expected_revision"]
    if type(expected_revision) is not int or expected_revision <= 0:
        raise _InvalidRequest()
    return expected_revision


async def _read_limited_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except (TypeError, ValueError):
            declared_length = None
        if declared_length is not None and declared_length > MAX_BODY_BYTES:
            raise _BodyTooLarge()

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise _BodyTooLarge()
        chunks.append(chunk)
    return b"".join(chunks)


def _has_query_parameters(request: Request) -> bool:
    try:
        scope = request.scope
        if isinstance(scope, dict) and scope.get("query_string"):
            return True
    except Exception:
        pass
    try:
        return bool(request.url.query)
    except Exception:
        return False


def _open_connection():
    database_url = os.environ.get("DATABASE_URL")
    if not database_url or not database_url.strip():
        return None
    try:
        return psycopg.connect(
            database_url.strip(),
            autocommit=True,
            connect_timeout=DB_CONNECT_TIMEOUT_SECONDS,
        )
    except Exception:
        return None


def _close_quietly(connection) -> None:
    if connection is None:
        return
    try:
        connection.close()
    except Exception:
        pass


def _response_headers(extra: dict | None = None) -> dict:
    headers = {"Cache-Control": "no-store"}
    if extra:
        headers.update(extra)
    return headers


def _unauthorized():
    return (
        401,
        {"detail": "unauthorized"},
        _response_headers({"WWW-Authenticate": "Bearer"}),
    )


def _service_unavailable():
    return 503, {"detail": "service unavailable"}, _response_headers()


def _lock_and_revalidate_parent_session(connection, token, principal):
    """Lock account then session FOR SHARE and revalidate inside the transaction.

    The account row is locked before the session row to match the existing
    authentication write order (account disable and password rotation lock the
    account first, then update sessions).  Both shared locks are held until the
    surrounding business transaction commits, so logout, account disable or
    password rotation either commits before the revalidation below (making this
    request unauthorized) or waits until the family plan operation has
    finished.
    """
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT id
            FROM accounts
            WHERE id = %s
            FOR SHARE
            """,
            (principal.account_id,),
        )
        if cur.fetchone() is None:
            return None

        cur.execute(
            """
            SELECT id
            FROM app_sessions
            WHERE token_digest = %s
              AND account_id = %s
              AND application = 'parent'
            FOR SHARE
            """,
            (digest, principal.account_id),
        )
        session_lock = cur.fetchone()
        if session_lock is None:
            return None
        locked_session_id = session_lock[0]

        cur.execute(
            """
            SELECT s.id AS session_id,
                   s.account_id,
                   s.application,
                   s.expires_at,
                   s.token_digest
            FROM app_sessions AS s
            JOIN accounts AS a
              ON a.id = s.account_id
            JOIN account_password_credentials AS c
              ON c.id = s.password_credential_id
             AND c.account_id = s.account_id
            WHERE s.id = %s
              AND s.account_id = %s
              AND s.application = 'parent'
              AND s.token_digest = %s
              AND s.revoked_at IS NULL
              AND s.expires_at > clock_timestamp()
              AND a.disabled_at IS NULL
              AND c.retired_at IS NULL
            """,
            (locked_session_id, principal.account_id, digest),
        )
        row = cur.fetchone()

    if row is None:
        return None
    session_id, account_id, application, expires_at, stored_digest = row
    if not isinstance(stored_digest, str):
        return None
    if not hmac.compare_digest(stored_digest, digest):
        return None
    expected_session_id = getattr(principal, "session_id", None)
    if expected_session_id is not None and session_id != expected_session_id:
        return None
    if account_id != principal.account_id or application != "parent":
        return None
    return sessions.AppSessionPrincipal(
        session_id=session_id,
        account_id=account_id,
        application=application,
        expires_at=expires_at,
    )


def _revalidate_parent_session(connection, token, principal) -> bool:
    """Recheck the parent session against the wall clock before commit.

    The session row is already locked FOR SHARE, so time passing is the only
    way the session can become invalid while the plan write is in progress.
    ``clock_timestamp()`` is used instead of the transaction start time so an
    expiry that happens after the first revalidation is detected here.
    """
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT s.id
            FROM app_sessions AS s
            JOIN accounts AS a
              ON a.id = s.account_id
            JOIN account_password_credentials AS c
              ON c.id = s.password_credential_id
             AND c.account_id = s.account_id
            WHERE s.id = %s
              AND s.account_id = %s
              AND s.application = 'parent'
              AND s.token_digest = %s
              AND s.revoked_at IS NULL
              AND s.expires_at > clock_timestamp()
              AND a.disabled_at IS NULL
              AND c.retired_at IS NULL
            """,
            (principal.session_id, principal.account_id, digest),
        )
        return cur.fetchone() is not None


def _authenticated_principal(connection, token):
    try:
        principal = authenticate_parent_session(connection, token)
    except Exception:
        return None, _service_unavailable()
    if (
        principal is None
        or getattr(principal, "application", None) != "parent"
        or not isinstance(getattr(principal, "account_id", None), str)
        or not principal.account_id
    ):
        return None, _unauthorized()
    try:
        principal = _lock_and_revalidate_parent_session(
            connection, token, principal
        )
    except Exception:
        return None, _service_unavailable()
    if principal is None:
        return None, _unauthorized()
    return principal, None


def _result_response(result):
    duplicate = getattr(result, "duplicate", None)
    if duplicate is None:
        duplicate = not getattr(result, "created", True)
    status_code = 200 if duplicate else 201
    content = {
        "family_plan_id": result.family_plan_id,
        "revision": result.revision,
        "child_id": result.child_id,
        "pack_id": result.pack_id,
        "start_date": result.start_date.isoformat(),
        "end_date": result.end_date.isoformat(),
    }
    return status_code, content, _response_headers()


def _create_sync(
    token: str,
    idempotency_key: str,
    child_id: str,
    pack_id: str,
    segment_ids: tuple[str, ...],
    start_date: date,
    end_date: date,
):
    connection = None
    try:
        try:
            connection = _open_connection()
        except Exception:
            return _service_unavailable()
        if connection is None:
            return _service_unavailable()
        try:
            try:
                with connection.transaction():
                    principal, failure = _authenticated_principal(
                        connection, token
                    )
                    if failure is not None:
                        return failure
                    try:
                        result = create_family_plan(
                            connection,
                            principal.account_id,
                            idempotency_key,
                            child_id,
                            pack_id,
                            segment_ids,
                            start_date,
                            end_date,
                        )
                    except service.InvalidFamilyPlanInput:
                        return (
                            400,
                            {"detail": "invalid request"},
                            _response_headers(),
                        )
                    except service.FamilyPlanAccessDenied:
                        return 404, {"detail": "not found"}, _response_headers()
                    except service.FamilyPlanIdempotencyConflict:
                        return (
                            409,
                            {"detail": "idempotency conflict"},
                            _response_headers(),
                        )
                    except Exception:
                        return _service_unavailable()
                    if not _revalidate_parent_session(
                        connection, token, principal
                    ):
                        raise _SessionExpired()
                    return _result_response(result)
            except _SessionExpired:
                return _unauthorized()
        except Exception:
            return _service_unavailable()
    finally:
        _close_quietly(connection)


@router.post("/v1/children/{child_id}/family-plans")
async def post_family_plan(child_id: str, request: Request) -> JSONResponse:
    """Create a family plan for one child as an authenticated parent."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_response_headers({"WWW-Authenticate": "Bearer"}),
        )

    if _has_query_parameters(request):
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    try:
        child_id = _validate_safe_id(child_id)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    try:
        body = await _read_limited_body(request)
    except _BodyTooLarge:
        return JSONResponse(
            status_code=413,
            content={"detail": "payload too large"},
            headers=_response_headers(),
        )

    try:
        pack_id, segment_ids, start_date, end_date = _parse_create_family_plan(
            body
        )
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    try:
        idempotency_key = _validate_safe_id(
            request.headers.get("idempotency-key")
        )
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    status_code, content, headers = await run_in_threadpool(
        _create_sync,
        token,
        idempotency_key,
        child_id,
        pack_id,
        segment_ids,
        start_date,
        end_date,
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


def _update_result_response(result):
    content = {
        "family_plan_id": result.family_plan_id,
        "revision": result.revision,
        "child_id": result.child_id,
        "pack_id": result.pack_id,
        "start_date": result.start_date.isoformat(),
        "end_date": result.end_date.isoformat(),
    }
    return 200, content, _response_headers()


def _update_sync(
    token: str,
    plan_id: str,
    expected_revision: int,
    pack_id: str,
    segment_ids: tuple[str, ...],
    start_date: date,
    end_date: date,
):
    connection = None
    try:
        try:
            connection = _open_connection()
        except Exception:
            return _service_unavailable()
        if connection is None:
            return _service_unavailable()
        try:
            try:
                with connection.transaction():
                    principal, failure = _authenticated_principal(
                        connection, token
                    )
                    if failure is not None:
                        return failure
                    try:
                        result = update_family_plan(
                            connection,
                            principal.account_id,
                            plan_id,
                            expected_revision,
                            pack_id,
                            segment_ids,
                            start_date,
                            end_date,
                        )
                    except service.InvalidFamilyPlanInput:
                        return (
                            400,
                            {"detail": "invalid request"},
                            _response_headers(),
                        )
                    except lifecycle.FamilyPlanRevisionConflict:
                        return (
                            409,
                            {"detail": "revision conflict"},
                            _response_headers(),
                        )
                    except service.FamilyPlanAccessDenied:
                        return (
                            404,
                            {"detail": "not found"},
                            _response_headers(),
                        )
                    except Exception:
                        return _service_unavailable()
                    if not _revalidate_parent_session(
                        connection, token, principal
                    ):
                        raise _SessionExpired()
                    return _update_result_response(result)
            except _SessionExpired:
                return _unauthorized()
        except Exception:
            return _service_unavailable()
    finally:
        _close_quietly(connection)


@router.patch("/v1/family-plans/{plan_id}")
async def patch_family_plan(plan_id: str, request: Request) -> JSONResponse:
    """Revise an active family plan as an authenticated parent."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_response_headers({"WWW-Authenticate": "Bearer"}),
        )

    if _has_query_parameters(request):
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    try:
        plan_id = _validate_safe_id(plan_id)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    try:
        body = await _read_limited_body(request)
    except _BodyTooLarge:
        return JSONResponse(
            status_code=413,
            content={"detail": "payload too large"},
            headers=_response_headers(),
        )

    try:
        (
            expected_revision,
            pack_id,
            segment_ids,
            start_date,
            end_date,
        ) = _parse_update_family_plan(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    status_code, content, headers = await run_in_threadpool(
        _update_sync,
        token,
        plan_id,
        expected_revision,
        pack_id,
        segment_ids,
        start_date,
        end_date,
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


def _cancel_result_response(result):
    content = {
        "family_plan_id": result.family_plan_id,
        "revision": result.revision,
        "status": result.status,
    }
    return 200, content, _response_headers()


def _cancel_sync(token: str, plan_id: str, expected_revision: int):
    connection = None
    try:
        try:
            connection = _open_connection()
        except Exception:
            return _service_unavailable()
        if connection is None:
            return _service_unavailable()
        try:
            try:
                with connection.transaction():
                    principal, failure = _authenticated_principal(
                        connection, token
                    )
                    if failure is not None:
                        return failure
                    try:
                        result = cancel_family_plan(
                            connection,
                            principal.account_id,
                            plan_id,
                            expected_revision,
                        )
                    except service.InvalidFamilyPlanInput:
                        return (
                            400,
                            {"detail": "invalid request"},
                            _response_headers(),
                        )
                    except lifecycle.FamilyPlanRevisionConflict:
                        return (
                            409,
                            {"detail": "revision conflict"},
                            _response_headers(),
                        )
                    except service.FamilyPlanAccessDenied:
                        return (
                            404,
                            {"detail": "not found"},
                            _response_headers(),
                        )
                    except Exception:
                        return _service_unavailable()
                    if not _revalidate_parent_session(
                        connection, token, principal
                    ):
                        raise _SessionExpired()
                    return _cancel_result_response(result)
            except _SessionExpired:
                return _unauthorized()
        except Exception:
            return _service_unavailable()
    finally:
        _close_quietly(connection)


@router.delete("/v1/family-plans/{plan_id}")
async def delete_family_plan(plan_id: str, request: Request) -> JSONResponse:
    """Cancel an active family plan as an authenticated parent."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_response_headers({"WWW-Authenticate": "Bearer"}),
        )

    if _has_query_parameters(request):
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    try:
        plan_id = _validate_safe_id(plan_id)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    try:
        body = await _read_limited_body(request)
    except _BodyTooLarge:
        return JSONResponse(
            status_code=413,
            content={"detail": "payload too large"},
            headers=_response_headers(),
        )

    try:
        expected_revision = _parse_cancel_family_plan(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    status_code, content, headers = await run_in_threadpool(
        _cancel_sync,
        token,
        plan_id,
        expected_revision,
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
