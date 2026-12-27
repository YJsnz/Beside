"""FAM-01 local account login and application session HTTP endpoints.

``POST /v1/auth/{application}/login`` authenticates an existing account with a
local password and returns a bearer session token for exactly that application
audience.  ``GET /v1/auth/{application}/session`` authenticates the bearer
token, and ``POST /v1/auth/{application}/logout`` revokes it.  The database URL
is read from the environment on every request; no registration endpoint exists.
"""

from __future__ import annotations

import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import passwords, sessions

MAX_BODY_BYTES = 16 * 1024
DB_CONNECT_TIMEOUT_SECONDS = 2

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed login request JSON."""


def login_account(conn, application, auth_subject, password):
    """Indirection around sessions.login for testability."""
    return sessions.login(conn, application, auth_subject, password)


def authenticate_session(conn, application, token):
    """Indirection around sessions.authenticate_session for testability."""
    return sessions.authenticate_session(conn, application, token)


def logout_session(conn, application, token):
    """Indirection around sessions.revoke_session for testability."""
    return sessions.revoke_session(conn, application, token)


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


def _parse_login(body: bytes):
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
    allowed = {"auth_subject", "username", "password"}
    if not set(payload.keys()).issubset(allowed):
        raise _InvalidRequest()
    if "password" not in payload:
        raise _InvalidRequest()
    if ("auth_subject" in payload) == ("username" in payload):
        raise _InvalidRequest()

    auth_subject = payload.get("auth_subject", payload.get("username"))
    password = payload["password"]
    if type(auth_subject) is not str or type(password) is not str:
        raise _InvalidRequest()
    if "\x00" in auth_subject:
        raise _InvalidRequest()
    if len(auth_subject) > passwords.MAX_AUTH_SUBJECT_LENGTH:
        raise _InvalidRequest()
    try:
        auth_subject.encode("utf-8")
        password_bytes = password.encode("utf-8")
    except UnicodeEncodeError:
        raise _InvalidRequest()
    if len(password_bytes) > passwords.MAX_PASSWORD_BYTES:
        raise _InvalidRequest()
    return auth_subject, password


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


def _login_sync(application: str, auth_subject: str, password: str):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, None
    try:
        try:
            result = login_account(
                connection, application, auth_subject, password
            )
        except sessions.LoginRateLimited as exc:
            return (
                429,
                {"detail": "too many login attempts"},
                {"Retry-After": str(exc.retry_after)},
            )
        except sessions.InvalidCredentials:
            return 401, {"detail": "invalid credentials"}, None
        except Exception:
            return 503, {"detail": "service unavailable"}, None
        return (
            200,
            {
                "token": result.token,
                "application": result.application,
                "expires_at": result.expires_at.isoformat(),
            },
            {"Cache-Control": "no-store"},
        )
    finally:
        _close_quietly(connection)


def _session_sync(application: str, token: str):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, None
    try:
        try:
            principal = authenticate_session(connection, application, token)
        except Exception:
            return 503, {"detail": "service unavailable"}, None
        if principal is None:
            return (
                401,
                {"detail": "unauthorized"},
                {"WWW-Authenticate": "Bearer"},
            )
        return (
            200,
            {
                "session_id": principal.session_id,
                "account_id": principal.account_id,
                "application": principal.application,
                "expires_at": principal.expires_at.isoformat(),
            },
            {"Cache-Control": "no-store"},
        )
    finally:
        _close_quietly(connection)


def _logout_sync(application: str, token: str):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, None
    try:
        try:
            revoked = logout_session(connection, application, token)
        except Exception:
            return 503, {"detail": "service unavailable"}, None
        if not revoked:
            return (
                401,
                {"detail": "unauthorized"},
                {"WWW-Authenticate": "Bearer"},
            )
        return 200, {"status": "logged_out"}, {"Cache-Control": "no-store"}
    finally:
        _close_quietly(connection)


@router.post("/v1/auth/{application}/login")
async def post_login(application: str, request: Request) -> JSONResponse:
    """Authenticate an existing local account and issue a session token."""
    if application not in sessions.APPLICATIONS:
        return JSONResponse(
            status_code=404,
            content={"detail": "not found"},
        )

    try:
        body = await _read_limited_body(request)
    except _BodyTooLarge:
        return JSONResponse(
            status_code=413,
            content={"detail": "payload too large"},
        )

    try:
        auth_subject, password = _parse_login(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
        )

    status_code, content, headers = await run_in_threadpool(
        _login_sync, application, auth_subject, password
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


@router.get("/v1/auth/{application}/session")
async def get_session(application: str, request: Request) -> JSONResponse:
    """Return the authenticated session principal for this application."""
    if application not in sessions.APPLICATIONS:
        return JSONResponse(
            status_code=404,
            content={"detail": "not found"},
        )

    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    status_code, content, headers = await run_in_threadpool(
        _session_sync, application, token
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


@router.post("/v1/auth/{application}/logout")
async def post_logout(application: str, request: Request) -> JSONResponse:
    """Revoke the authenticated session for this application."""
    if application not in sessions.APPLICATIONS:
        return JSONResponse(
            status_code=404,
            content={"detail": "not found"},
        )

    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers={"WWW-Authenticate": "Bearer"},
        )

    status_code, content, headers = await run_in_threadpool(
        _logout_sync, application, token
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
