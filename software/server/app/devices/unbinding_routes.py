"""PAIR-03 device unbinding HTTP endpoint.

``DELETE /v1/bindings/{binding_id}`` accepts only a parent application bearer
session.  The session is authenticated with the existing FAM-01 code, then
account and session rows are share-locked and revalidated inside the same
transaction reusing the pairing parent-session lock helper.  The path binding
id is validated with the existing PAIR-02 ``profiles.validate_id`` helper, the
request must carry no body (at most 1024 bytes may be read), and every response
uses sanitized bodies with ``Cache-Control: no-store``.
"""

from __future__ import annotations

import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..auth import sessions
from ..pairing import routes as pairing_routes
from . import profiles, unbinding

MAX_BODY_BYTES = 1024
DB_CONNECT_TIMEOUT_SECONDS = 2

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for a non-empty unbind request body."""


def authenticate_parent_session(conn, token):
    """Indirection around sessions.authenticate_session for testability."""
    return sessions.authenticate_session(conn, "parent", token)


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
    return (
        isinstance(token, str)
        and len(token) == sessions.SESSION_TOKEN_LENGTH
        and sessions._TOKEN_PATTERN.fullmatch(token) is not None
    )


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


def _unbind_sync(token: str, binding_id: str):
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

                # Any service exception escapes this transaction block so the
                # whole business transaction (including partial writes) rolls
                # back before it is mapped to a sanitized response below.
                result = unbinding.unbind_device(
                    connection,
                    locked_principal.account_id,
                    binding_id,
                )

                return (
                    200,
                    {
                        "binding_id": result.binding_id,
                        "state": result.state,
                    },
                    _no_store(),
                )
        except unbinding.InvalidUnbindingInput:
            return 400, {"detail": "invalid request"}, _no_store()
        except unbinding.UnbindingUnauthorized:
            return _unauthorized()
        except unbinding.UnbindingForbidden:
            return 403, {"detail": "forbidden"}, _no_store()
        except unbinding.UnbindingNotFound:
            return 404, {"detail": "not found"}, _no_store()
        except unbinding.BindingEnded:
            return 409, {"detail": "binding ended"}, _no_store()
        except unbinding.DeviceNotReady:
            return 409, {"detail": "device not ready"}, _no_store()
        except unbinding.UnbindingConflict:
            return 409, {"detail": "conflict"}, _no_store()
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
    finally:
        _close_quietly(connection)


@router.delete("/v1/bindings/{binding_id}")
async def delete_binding(
    binding_id: str,
    request: Request,
) -> JSONResponse:
    """Atomically unbind one active device binding and request device wipe."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None or not _valid_bearer_token_shape(token):
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_no_store(**{"WWW-Authenticate": "Bearer"}),
        )

    try:
        binding_id = profiles.validate_id(binding_id, field="binding_id")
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

    if body:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    status_code, content, headers = await run_in_threadpool(
        _unbind_sync, token, binding_id
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
