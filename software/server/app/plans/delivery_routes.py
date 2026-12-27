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
from urllib.parse import parse_qsl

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
_LIST_QUERY_FIELDS = {"profile_id", "cursor", "limit"}
_LIMIT_PATTERN = re.compile(r"[1-9][0-9]{0,2}\Z", re.ASCII)
_MAX_QUERY_BYTES = 4096
_LIST_QUERY_OPENAPI = [
    {
        "name": "profile_id",
        "in": "query",
        "required": True,
        "schema": {"type": "string"},
    },
    {
        "name": "cursor",
        "in": "query",
        "required": False,
        "schema": {"type": "string"},
    },
    {
        "name": "limit",
        "in": "query",
        "required": False,
        "schema": {
            "type": "integer",
            "default": delivery.DEFAULT_LIST_LIMIT,
            "minimum": 1,
            "maximum": delivery.MAX_LIST_LIMIT,
        },
    },
]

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


def list_family_plan_deliveries(
    conn,
    principal,
    profile_id,
    cursor=None,
    limit=delivery.DEFAULT_LIST_LIMIT,
):
    """Indirection around delivery.list_family_plan_deliveries for tests."""
    return delivery.list_family_plan_deliveries(
        conn,
        principal,
        profile_id,
        cursor,
        limit,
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


def _parse_list_query(request: Request):
    """Strictly parse the family delivery list query string.

    Duplicate keys, unknown keys, non-canonical/out-of-range limits, invalid
    identifiers and malformed cursors are all rejected before any database
    access.
    """
    try:
        scope = request.scope
        raw = scope.get("query_string", b"") if isinstance(scope, dict) else b""
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw)
        elif isinstance(raw, str):
            raw = raw.encode("utf-8")
        else:
            raise _InvalidRequest()
    except _InvalidRequest:
        raise
    except Exception:
        try:
            raw = request.url.query.encode("utf-8")
        except Exception:
            raise _InvalidRequest()

    if not raw or len(raw) > _MAX_QUERY_BYTES:
        raise _InvalidRequest()

    try:
        text = raw.decode("utf-8")
        pairs = parse_qsl(
            text,
            keep_blank_values=True,
            strict_parsing=True,
            encoding="utf-8",
            errors="strict",
        )
    except (UnicodeError, ValueError, TypeError):
        raise _InvalidRequest()

    params: dict[str, str] = {}
    for key, value in pairs:
        if key in params:
            raise _InvalidRequest()
        if key not in _LIST_QUERY_FIELDS:
            raise _InvalidRequest()
        params[key] = value

    if "profile_id" not in params:
        raise _InvalidRequest()
    try:
        profile_id = _validate_safe_id(params["profile_id"])
    except _InvalidRequest:
        raise _InvalidRequest()

    cursor = None
    if "cursor" in params:
        cursor = params["cursor"]
        try:
            delivery.decode_delivery_cursor(cursor)
        except manifest_access.InvalidManifestInput:
            raise _InvalidRequest()

    limit = delivery.DEFAULT_LIST_LIMIT
    if "limit" in params:
        raw_limit = params["limit"]
        if _LIMIT_PATTERN.fullmatch(raw_limit) is None:
            raise _InvalidRequest()
        limit = int(raw_limit)
        if limit < 1 or limit > delivery.MAX_LIST_LIMIT:
            raise _InvalidRequest()

    return profile_id, cursor, limit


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


def _public_list_item(item) -> dict:
    if isinstance(item, dict):
        delivery_id = item["delivery_id"]
        pack_id = item["pack_id"]
    else:
        delivery_id = getattr(item, "delivery_id", None)
        pack_id = getattr(item, "pack_id", None)
        if delivery_id is None:
            delivery_id = item["delivery_id"]
        if pack_id is None:
            pack_id = item["pack_id"]
    if type(delivery_id) is not str or type(pack_id) is not str:
        raise ValueError("invalid list item")
    return {"delivery_id": delivery_id, "pack_id": pack_id}


def _list_sync(
    token: str,
    profile_id: str,
    cursor: str | None,
    limit: int,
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
                    result = list_family_plan_deliveries(
                        connection,
                        principal,
                        profile_id,
                        cursor,
                        limit,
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

                try:
                    items = [
                        _public_list_item(item)
                        for item in result.items
                    ]
                    next_cursor = getattr(result, "next_cursor", None)
                    if next_cursor is not None and type(next_cursor) is not str:
                        raise ValueError("invalid next cursor")
                except Exception:
                    return _service_unavailable()

                return (
                    200,
                    {"items": items, "next_cursor": next_cursor},
                    _response_headers(),
                )
        except Exception:
            return _service_unavailable()
    finally:
        _close_quietly(connection)


@router.get(
    "/v1/family-plan-deliveries",
    openapi_extra={"parameters": _LIST_QUERY_OPENAPI},
)
async def get_family_plan_deliveries(request: Request) -> JSONResponse:
    """Discover currently authorized family deliveries for a device profile."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_response_headers({"WWW-Authenticate": "Bearer"}),
        )

    try:
        profile_id, cursor, limit = _parse_list_query(request)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_response_headers(),
        )

    status_code, content, headers = await run_in_threadpool(
        _list_sync,
        token,
        profile_id,
        cursor,
        limit,
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


# Convenient aliases for callers/tests using alternative handler names.
ack_delivery = post_family_plan_delivery_ack
acknowledge_family_delivery = post_family_plan_delivery_ack
get_family_deliveries = get_family_plan_deliveries
list_deliveries_route = get_family_plan_deliveries
