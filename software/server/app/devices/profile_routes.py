"""PAIR-02 device profile enable/disable HTTP endpoint.

``PUT /v1/bindings/{binding_id}/profiles/{child_id}`` accepts a parent bearer
session and a bounded JSON body containing exactly one boolean ``enabled`` key.
The parent session is authenticated, re-locked and revalidated inside the same
transaction using the existing pairing parent-session lock helper, then the
device profile operation runs in that transaction.  Every response is
``Cache-Control: no-store`` and all failures use sanitized bodies.
"""

from __future__ import annotations

import json
import os
import re

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..auth import sessions
from ..pairing import routes as pairing_routes
from . import profiles

MAX_BODY_BYTES = 1024
DB_CONNECT_TIMEOUT_SECONDS = 2

_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed profile request input."""


def authenticate_parent_session(conn, token):
    """Indirection around parent session authentication for testability."""
    return sessions.authenticate_session(conn, "parent", token)


def set_profile_enabled(conn, account_id, binding_id, child_id, enabled):
    """Indirection around profiles.set_profile_enabled for testability."""
    return profiles.set_profile_enabled(
        conn, account_id, binding_id, child_id, enabled
    )


def _locked_parent_session(connection, token, principal):
    """Reuse the existing pairing parent-session lock/revalidation helper."""
    return pairing_routes._locked_parent_session(
        connection, token, principal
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


def _valid_bearer_token_shape(token: str | None) -> bool:
    if not isinstance(token, str) or len(token) != 43:
        return False
    return _TOKEN_PATTERN.fullmatch(token) is not None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("non-standard JSON constant")


def _parse_profile_request(body: bytes) -> bool:
    """Require a JSON object with exactly one boolean ``enabled`` key."""
    if not body or not body.strip():
        raise _InvalidRequest()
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
    if set(payload.keys()) != {"enabled"}:
        raise _InvalidRequest()
    enabled = payload["enabled"]
    if type(enabled) is not bool:
        raise _InvalidRequest()
    return enabled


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


def _no_store(**extra: str) -> dict[str, str]:
    headers = {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
    }
    headers.update(extra)
    return headers


def _unauthorized():
    return (
        401,
        {"detail": "unauthorized"},
        _no_store(**{"WWW-Authenticate": "Bearer"}),
    )


def _set_profile_sync(
    token: str,
    binding_id: str,
    child_id: str,
    enabled: bool,
):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, _no_store()
    try:
        try:
            with connection.transaction():
                try:
                    principal = authenticate_parent_session(connection, token)
                except Exception:
                    return (
                        503,
                        {"detail": "service unavailable"},
                        _no_store(),
                    )
                if (
                    principal is None
                    or getattr(principal, "application", None) != "parent"
                    or not isinstance(
                        getattr(principal, "account_id", None), str
                    )
                    or not principal.account_id
                ):
                    return _unauthorized()

                try:
                    locked_principal = _locked_parent_session(
                        connection, token, principal
                    )
                except Exception:
                    return (
                        503,
                        {"detail": "service unavailable"},
                        _no_store(),
                    )
                if locked_principal is None:
                    return _unauthorized()

                try:
                    result = set_profile_enabled(
                        connection,
                        locked_principal.account_id,
                        binding_id,
                        child_id,
                        enabled,
                    )
                except profiles.InvalidProfileInput:
                    return 400, {"detail": "invalid request"}, _no_store()
                except profiles.ProfileForbidden:
                    return 403, {"detail": "forbidden"}, _no_store()
                except profiles.ProfileNotFound:
                    return 404, {"detail": "not found"}, _no_store()
                except Exception:
                    return (
                        503,
                        {"detail": "service unavailable"},
                        _no_store(),
                    )

                return (
                    200,
                    {
                        "enabled": result.enabled,
                        "profile_id": result.profile_id,
                    },
                    _no_store(),
                )
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
    finally:
        _close_quietly(connection)


@router.put("/v1/bindings/{binding_id}/profiles/{child_id}")
async def put_binding_profile(
    binding_id: str,
    child_id: str,
    request: Request,
) -> JSONResponse:
    """Enable or disable one profile for a binding and child."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None or not _valid_bearer_token_shape(token):
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_no_store(**{"WWW-Authenticate": "Bearer"}),
        )

    try:
        binding_id = profiles.validate_id(binding_id, field="binding_id")
        child_id = profiles.validate_id(child_id, field="child_id")
    except profiles.InvalidProfileInput:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    try:
        body = await _read_limited_body(request)
    except _BodyTooLarge:
        return JSONResponse(
            status_code=413,
            content={"detail": "payload too large"},
            headers=_no_store(),
        )

    try:
        enabled = _parse_profile_request(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    status_code, content, headers = await run_in_threadpool(
        _set_profile_sync,
        token,
        binding_id,
        child_id,
        enabled,
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
