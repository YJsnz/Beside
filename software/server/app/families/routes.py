"""FAM-02 family creation and guardian removal HTTP endpoints.

Both endpoints require a parent application bearer session authenticated by
:func:`app.auth.sessions.authenticate_session`.  Authentication revalidation
and the family write run in one transaction: the account row and then the
session row are locked FOR SHARE before revalidating the parent session, and
those locks are held until the business operation finishes.  Session validity
and every family/guardian relationship are re-queried from PostgreSQL on each
request; teacher credentials are never accepted.  Request bodies are bounded
and strictly parsed, and every failure is mapped to a sanitized response body.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..auth import sessions
from . import service

MAX_BODY_BYTES = 16 * 1024
DB_CONNECT_TIMEOUT_SECONDS = 2

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed family request input."""


def authenticate_parent_session(conn, token):
    """Validate a parent application session via the existing FAM-01 code."""
    return sessions.authenticate_session(conn, "parent", token)


def create_family(conn, account_id, idempotency_key, family_label, child_nickname):
    """Indirection around service.create_family for testability."""
    return service.create_family(
        conn, account_id, idempotency_key, family_label, child_nickname
    )


def remove_guardian(conn, account_id, family_id, child_id, member_id):
    """Indirection around service.remove_guardian for testability."""
    return service.remove_guardian(
        conn, account_id, family_id, child_id, member_id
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


def _parse_create_family(body: bytes):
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
    if set(payload.keys()) != {"family_label", "child_nickname"}:
        raise _InvalidRequest()
    try:
        family_label = service.validate_family_label(payload["family_label"])
        child_nickname = service.validate_child_nickname(
            payload["child_nickname"]
        )
    except service.InvalidFamilyInput:
        raise _InvalidRequest()
    return family_label, child_nickname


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


def _unauthorized():
    return (
        401,
        {"detail": "unauthorized"},
        {"WWW-Authenticate": "Bearer"},
    )


def _lock_and_revalidate_parent_session(connection, token, principal):
    """Lock account then session FOR SHARE and revalidate inside the transaction.

    The account row is locked before the session row to match the existing
    authentication write order (account disable and password rotation lock the
    account first, then update sessions).  Both shared locks are held until the
    surrounding business transaction commits, so logout, account disable or
    password rotation either commits before the revalidation below (making this
    request unauthorized) or waits until the family operation has finished.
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
              AND s.expires_at > now()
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
    if (
        account_id != principal.account_id
        or application != "parent"
    ):
        return None
    return sessions.AppSessionPrincipal(
        session_id=session_id,
        account_id=account_id,
        application=application,
        expires_at=expires_at,
    )


def _authenticated_principal(connection, token):
    try:
        principal = authenticate_parent_session(connection, token)
    except Exception:
        return None, (503, {"detail": "service unavailable"}, None)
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
        return None, (503, {"detail": "service unavailable"}, None)
    if principal is None:
        return None, _unauthorized()
    return principal, None


def _create_sync(token: str, idempotency_key: str, family_label: str, child_nickname: str):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, None
    try:
        try:
            with connection.transaction():
                principal, failure = _authenticated_principal(
                    connection, token
                )
                if failure is not None:
                    return failure
                try:
                    result = create_family(
                        connection,
                        principal.account_id,
                        idempotency_key,
                        family_label,
                        child_nickname,
                    )
                except service.UnauthorizedPrincipal:
                    return _unauthorized()
                except service.InvalidFamilyInput:
                    return 400, {"detail": "invalid request"}, None
                except service.IdempotencyConflict:
                    return 409, {"detail": "idempotency conflict"}, None
                except Exception:
                    return 503, {"detail": "service unavailable"}, None
                return (
                    201,
                    {
                        "family_id": result.family_id,
                        "member_id": result.member_id,
                        "child_id": result.child_id,
                    },
                    {"Cache-Control": "no-store"},
                )
        except Exception:
            return 503, {"detail": "service unavailable"}, None
    finally:
        _close_quietly(connection)


def _remove_sync(
    token: str,
    family_id: str,
    child_id: str,
    member_id: str,
):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, None
    try:
        try:
            with connection.transaction():
                principal, failure = _authenticated_principal(
                    connection, token
                )
                if failure is not None:
                    return failure
                try:
                    remove_guardian(
                        connection,
                        principal.account_id,
                        family_id,
                        child_id,
                        member_id,
                    )
                except service.UnauthorizedPrincipal:
                    return _unauthorized()
                except service.InvalidFamilyInput:
                    return 400, {"detail": "invalid request"}, None
                except service.Forbidden:
                    return 403, {"detail": "forbidden"}, None
                except service.NotFound:
                    return 404, {"detail": "not found"}, None
                except service.LastGuardianRemoval:
                    return 409, {"detail": "last guardian"}, None
                except Exception:
                    return 503, {"detail": "service unavailable"}, None
                return (
                    200,
                    {"status": "removed"},
                    {"Cache-Control": "no-store"},
                )
        except Exception:
            return 503, {"detail": "service unavailable"}, None
    finally:
        _close_quietly(connection)


@router.post("/v1/families")
async def post_family(request: Request) -> JSONResponse:
    """Create a family, its admin member, first child and guardian access."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        body = await _read_limited_body(request)
    except _BodyTooLarge:
        return JSONResponse(
            status_code=413,
            content={"detail": "payload too large"},
        )

    try:
        family_label, child_nickname = _parse_create_family(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
        )

    try:
        idempotency_key = service.validate_idempotency_key(
            request.headers.get("idempotency-key")
        )
    except service.InvalidFamilyInput:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
        )

    status_code, content, headers = await run_in_threadpool(
        _create_sync,
        token,
        idempotency_key,
        family_label,
        child_nickname,
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


def _add_child_sync(token, family_id, key, nickname):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, None
    try:
        with connection.transaction():
            principal, failure = _authenticated_principal(connection, token)
            if failure is not None:
                return failure
            try:
                child_id = service.add_child(connection, principal.account_id, family_id, key, nickname)
            except service.UnauthorizedPrincipal:
                return _unauthorized()
            except (service.Forbidden, service.NotFound):
                return 403, {"detail": "forbidden"}, None
            except service.IdempotencyConflict:
                return 409, {"detail": "idempotency conflict"}, None
            except service.InvalidFamilyInput:
                return 400, {"detail": "invalid request"}, None
            return 201, {"child_id": child_id}, {"Cache-Control": "no-store"}
    except Exception:
        return 503, {"detail": "service unavailable"}, None
    finally:
        _close_quietly(connection)


@router.post("/v1/families/{family_id}/children")
async def post_child(family_id: str, request: Request) -> JSONResponse:
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse({"detail": "unauthorized"}, 401)
    try:
        family_id = service.validate_id(family_id, field="family_id")
        key = service.validate_idempotency_key(request.headers.get("idempotency-key"))
        raw = await _read_limited_body(request)
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(payload) is not dict or set(payload) != {"child_nickname"}:
            raise ValueError()
        nickname = service.validate_child_nickname(payload["child_nickname"])
    except _BodyTooLarge:
        return JSONResponse({"detail": "payload too large"}, 413)
    except (ValueError, UnicodeError, RecursionError):
        return JSONResponse({"detail": "invalid request"}, 400)
    status, content, headers = await run_in_threadpool(_add_child_sync, token, family_id, key, nickname)
    return JSONResponse(content, status, headers=headers)


@router.delete(
    "/v1/families/{family_id}/children/{child_id}/guardians/{member_id}"
)
async def delete_guardian(
    family_id: str,
    child_id: str,
    member_id: str,
    request: Request,
) -> JSONResponse:
    """Remove one member's guardian relation for one child."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        family_id = service.validate_id(family_id, field="family_id")
        child_id = service.validate_id(child_id, field="child_id")
        member_id = service.validate_id(member_id, field="member_id")
    except service.InvalidFamilyInput:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
        )

    status_code, content, headers = await run_in_threadpool(
        _remove_sync,
        token,
        family_id,
        child_id,
        member_id,
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
