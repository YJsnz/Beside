"""FAM-05 pairing challenge issuance HTTP endpoint.

``POST /v1/pairings`` accepts only a valid factory device bearer credential.
The device identity comes exclusively from that credential, never from the
request body or the public ``bootstrap_ref``.  Issuance locks the device,
requires it to be ready and unbound, and returns the short code and private
confirmation token once with no-store headers.  Secrets are never logged and
all failures use sanitized responses.

There is intentionally no public endpoint for provisioning/revoking factory
credentials or for claiming a code; those remain trusted internal functions.
"""

from __future__ import annotations

import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import service

MAX_BODY_BYTES = 1024
DB_CONNECT_TIMEOUT_SECONDS = 2

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed pairing request input."""


def authenticate_factory_device(conn, token):
    """Indirection around factory credential authentication for testability."""
    return service.authenticate_factory_credential(conn, token)


def issue_challenge(conn, device_id):
    """Indirection around challenge issuance for testability."""
    return service.issue_pairing_challenge(conn, device_id)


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


def _parse_pairing_request(body: bytes) -> None:
    """Allow an empty body or an empty JSON object; reject everything else."""
    if not body or not body.strip():
        return
    try:
        text = body.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _InvalidRequest()
    if type(payload) is not dict or payload:
        raise _InvalidRequest()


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


def _issue_sync(token: str):
    try:
        service.load_code_hmac_key()
    except service.PairingConfigurationError:
        return 503, {"detail": "service unavailable"}, _no_store()

    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, _no_store()
    try:
        try:
            with connection.transaction():
                try:
                    principal = authenticate_factory_device(connection, token)
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()
                if (
                    principal is None
                    or not isinstance(
                        getattr(principal, "device_id", None), str
                    )
                    or not principal.device_id
                ):
                    return (
                        401,
                        {"detail": "unauthorized"},
                        _no_store(**{"WWW-Authenticate": "Bearer"}),
                    )

                try:
                    challenge = issue_challenge(
                        connection, principal.device_id
                    )
                except service.PairingRateLimited as exc:
                    return (
                        429,
                        {"detail": "too many pairing requests"},
                        _no_store(**{"Retry-After": str(exc.retry_after)}),
                    )
                except service.DeviceNotPairable:
                    return (
                        409,
                        {"detail": "device not pairable"},
                        _no_store(),
                    )
                except service.InvalidPairingInput:
                    return 400, {"detail": "invalid request"}, _no_store()
                except service.PairingConfigurationError:
                    return 503, {"detail": "service unavailable"}, _no_store()
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()

                expires_at = getattr(challenge, "expires_at", None)
                expires_text = (
                    expires_at.isoformat()
                    if hasattr(expires_at, "isoformat")
                    else None
                )
                return (
                    201,
                    {
                        "challenge_id": challenge.challenge_id,
                        "code": challenge.code,
                        "expires_at": expires_text,
                        "confirmation_token": challenge.confirmation_token,
                    },
                    _no_store(),
                )
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
    finally:
        _close_quietly(connection)


@router.post("/v1/pairings")
async def post_pairing(request: Request) -> JSONResponse:
    """Issue a short-lived pairing challenge to an authenticated device."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_no_store(**{"WWW-Authenticate": "Bearer"}),
        )

    try:
        service.load_code_hmac_key()
    except service.PairingConfigurationError:
        return JSONResponse(
            status_code=503,
            content={"detail": "service unavailable"},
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
        _parse_pairing_request(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    status_code, content, headers = await run_in_threadpool(
        _issue_sync, token
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
