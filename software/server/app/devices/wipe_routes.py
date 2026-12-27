"""PAIR-04 device wipe confirmation HTTP endpoint.

``POST /v1/bindings/{binding_id}/wipe-confirmation`` accepts only a valid
factory device bearer credential.  The credential is authenticated with
``pairing.credentials.authenticate_factory_credential``; the device identity is
taken solely from that credential.  The request body must be empty (bounded at
1024 bytes), the binding id is validated as an opaque service identifier, and
every response is sanitized with ``Cache-Control: no-store``.
"""

from __future__ import annotations

import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..pairing import credentials as pairing_credentials
from . import profiles, wipe_confirmation

MAX_BODY_BYTES = 1024
DB_CONNECT_TIMEOUT_SECONDS = 2

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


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
        and len(token) == pairing_credentials._TOKEN_LENGTH
        and pairing_credentials._TOKEN_PATTERN.fullmatch(token) is not None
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


def _confirm_sync(token: str, binding_id: str):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, _no_store()
    try:
        # Initial authentication is its own short transaction so no credential
        # lock is held while waiting for the device row lock.  The service
        # rechecks the credential with a fresh shared lock and wall clock after
        # locking the device.
        try:
            principal = pairing_credentials.authenticate_factory_credential(
                connection, token
            )
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
        if (
            principal is None
            or not isinstance(getattr(principal, "device_id", None), str)
            or not principal.device_id
            or not isinstance(
                getattr(principal, "credential_id", None), str
            )
            or not principal.credential_id
        ):
            return _unauthorized()

        try:
            with connection.transaction():
                result = wipe_confirmation.confirm_device_wipe(
                    connection,
                    principal.device_id,
                    principal.credential_id,
                    binding_id,
                )

                return (
                    200,
                    {
                        "binding_id": result.binding_id,
                        "confirmed": True,
                    },
                    _no_store(),
                )
        except wipe_confirmation.InvalidWipeInput:
            return 400, {"detail": "invalid request"}, _no_store()
        except wipe_confirmation.WipeUnauthorized:
            return _unauthorized()
        except wipe_confirmation.WipeNotFound:
            return 404, {"detail": "not found"}, _no_store()
        except wipe_confirmation.WipeConflict:
            return 409, {"detail": "conflict"}, _no_store()
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
    finally:
        _close_quietly(connection)


@router.post("/v1/bindings/{binding_id}/wipe-confirmation")
async def post_wipe_confirmation(
    binding_id: str,
    request: Request,
) -> JSONResponse:
    """Confirm local device cleanup for one ended binding."""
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
        _confirm_sync, token, binding_id
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
