"""FD-03 family plan delivery readiness acknowledgement HTTP endpoint.

The endpoint authenticates a device bearer credential, reads a bounded strict
JSON body containing only ``profile_id`` and ``pack_id``, and delegates the
authorization and idempotent transition to :mod:`app.plans.delivery` inside a
single PostgreSQL transaction.  Authentication, authorization revalidation,
credential expiry and the delivery update are therefore never split across
transactions.  Every response is marked ``Cache-Control: no-store`` and every
failure is sanitized.
"""

from __future__ import annotations

import json
import os
import re

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..catalog import manifest_access
from ..devices.credentials import authenticate_device
from . import delivery

MAX_BODY_BYTES = 4096
DB_CONNECT_TIMEOUT_SECONDS = 2

_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)
_REQUIRED_FIELDS = {"profile_id", "pack_id"}

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed acknowledgement request input."""


def ack_family_plan_delivery(
    conn,
    principal,
    delivery_id,
    profile_id,
    pack_id,
):
    """Indirection around delivery.ack_family_plan_delivery for testability."""
    return delivery.ack_family_plan_delivery(
        conn,
        principal,
        delivery_id,
        profile_id,
        pack_id,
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


def _parse_ack_body(body: bytes):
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

    profile_id = _validate_safe_id(payload["profile_id"])
    pack_id = _validate_safe_id(payload["pack_id"])
    return profile_id, pack_id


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
    headers = {"Cache-Control": "no-store", "Pragma": "no-cache"}
    if extra:
        headers.update(extra)
    return headers


def _invalid_request():
    return 400, {"detail": "invalid request"}, _response_headers()


def _unauthorized():
    return (
        401,
        {"detail": "unauthorized"},
        _response_headers({"WWW-Authenticate": "Bearer"}),
    )


def _not_found():
    return 404, {"detail": "not found"}, _response_headers()


def _service_unavailable():
    return 503, {"detail": "service unavailable"}, _response_headers()


def _ack_sync(
    token: str,
    delivery_id: str,
    profile_id: str,
    pack_id: str,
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
            with connection.transaction():
                try:
                    principal = authenticate_device(connection, token)
                except Exception:
                    return _service_unavailable()
                if principal is None:
                    return _unauthorized()

                try:
                    result = ack_family_plan_delivery(
                        connection,
                        principal,
                        delivery_id,
                        profile_id,
                        pack_id,
                    )
                except manifest_access.InvalidManifestInput:
                    return _invalid_request()
                except manifest_access.ManifestCredentialInvalid:
                    return _unauthorized()
                except manifest_access.ManifestNotFound:
                    return _not_found()
                except manifest_access.ManifestIntegrityError:
                    return _service_unavailable()
                except Exception:
                    return _service_unavailable()

                return (
                    200,
                    {
                        "delivery_id": result.delivery_id,
                        "status": result.status,
                    },
                    _response_headers(),
                )
        except Exception:
            return _service_unavailable()
    finally:
        _close_quietly(connection)


@router.post("/v1/family-plan-deliveries/{delivery_id}/ack")
async def post_family_plan_delivery_ack(
    delivery_id: str, request: Request
) -> JSONResponse:
    """Confirm delivery readiness for an authenticated device."""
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
        delivery_id = _validate_safe_id(delivery_id)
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
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    try:
        profile_id, pack_id = _parse_ack_body(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    status_code, content, headers = await run_in_threadpool(
        _ack_sync,
        token,
        delivery_id,
        profile_id,
        pack_id,
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


# Convenient aliases for callers/tests using alternative handler names.
ack_delivery = post_family_plan_delivery_ack
acknowledge_family_delivery = post_family_plan_delivery_ack
