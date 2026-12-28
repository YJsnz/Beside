"""SYNC-09/SYNC-10 authenticated reading-event batch HTTP endpoint.

The endpoint authenticates a bearer device credential, bounds and strictly
parses the JSON request body, and delegates event ingestion to
:func:`app.reading.events.receive_batch` in a worker thread using a synchronous
autocommit PostgreSQL connection.  Device identity and credential identity come
only from the authenticated principal, never from the request body.

Free-reading starts carry no assignment id and therefore require the SYNC-10
per-profile per-pack grant callback, which is checked inside the ingestion
transaction.  There is no public endpoint for issuing or revoking grants.
"""

from __future__ import annotations

import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..catalog import device_grants
from ..devices import credentials
from . import events

MAX_BODY_BYTES = 256 * 1024
DB_CONNECT_TIMEOUT_SECONDS = 2

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed batch request JSON."""


def authenticate_device(conn, token):
    """Indirection around credentials.authenticate_device for testability."""
    return credentials.authenticate_device(conn, token)


def allow_free_pack(conn, device_id, profile_id, pack_id):
    """SYNC-10 free-pack authorization callback checked inside ingestion.

    Preserves the active device/binding/profile check and locks the grant row
    ``FOR SHARE`` in the caller's per-event transaction so concurrent
    revocation is serialized.
    """
    if device_grants.check_device_pack_grant(
        conn, device_id, profile_id, pack_id
    ):
        return True
    from ..assignments.narration_rules import permits_pack
    # The ingestion transaction has already checked the device/profile binding.
    return permits_pack(conn, profile_id, pack_id)


def receive_batch(
    conn,
    device_id,
    batch,
    *,
    credential_id=None,
    allow_free_pack=None,
):
    """Indirection around events.receive_batch for testability."""
    if allow_free_pack is None:
        return events.receive_batch(
            conn,
            device_id,
            batch,
            credential_id=credential_id,
        )
    return events.receive_batch(
        conn,
        device_id,
        batch,
        allow_free_pack=allow_free_pack,
        credential_id=credential_id,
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


def _parse_batch(body: bytes):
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
    if set(payload.keys()) != {"events"}:
        raise _InvalidRequest()
    batch = payload["events"]
    if type(batch) is not list:
        raise _InvalidRequest()
    if len(batch) > events.MAX_BATCH_SIZE:
        raise _InvalidRequest()
    return batch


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


def _ingest_sync(token: str, body: bytes):
    database_url = os.environ.get("DATABASE_URL")
    if not database_url or not database_url.strip():
        return 503, {"detail": "service unavailable"}

    connection = None
    try:
        try:
            connection = psycopg.connect(
                database_url.strip(),
                autocommit=True,
                connect_timeout=DB_CONNECT_TIMEOUT_SECONDS,
            )
        except Exception:
            return 503, {"detail": "service unavailable"}

        try:
            principal = authenticate_device(connection, token)
        except Exception:
            return 503, {"detail": "service unavailable"}
        if principal is None:
            return 401, {"detail": "unauthorized"}

        device_id = getattr(principal, "device_id", None)
        credential_id = getattr(principal, "credential_id", None)
        if (
            not isinstance(device_id, str)
            or not device_id
            or not isinstance(credential_id, str)
            or not credential_id
        ):
            return 401, {"detail": "unauthorized"}

        try:
            batch = _parse_batch(body)
        except _InvalidRequest:
            return 400, {"detail": "invalid request"}

        try:
            results = receive_batch(
                connection,
                device_id,
                batch,
                credential_id=credential_id,
                allow_free_pack=allow_free_pack,
            )
        except Exception:
            return 503, {"detail": "service unavailable"}

        return 200, {"results": results}
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


@router.post("/v1/events/batches")
async def post_events_batch(request: Request) -> JSONResponse:
    """Accept an authenticated, bounded batch of reading events."""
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

    status_code, content = await run_in_threadpool(_ingest_sync, token, body)
    headers = (
        {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
