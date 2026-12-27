"""PACK-02 authenticated published StoryPack manifest HTTP endpoint.

``GET /v1/packs/{pack_id}/manifest?profile_id=...`` authenticates only a
device bearer credential with the existing device-credential authenticator,
strictly validates the path and query parameters, and delegates the in-
transaction credential revalidation, authorization and integrity verification
to :mod:`app.catalog.manifest_access`.  The optional ``assignment_id`` and
``delivery_id`` query parameters select exactly one authorization path and are
strictly mutually exclusive; duplicate, unknown or malformed query parameters
are rejected before any database access.  Every response is ``no-store`` and
failures are sanitized.
"""

from __future__ import annotations

import os
import re

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from ..devices import credentials
from . import manifest_access

DB_CONNECT_TIMEOUT_SECONDS = 2

_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)

router = APIRouter()


class _InvalidRequest(Exception):
    """Internal sentinel for malformed path or query input."""


def authenticate_device(conn, token):
    """Indirection around device credential authentication for testability."""
    return credentials.authenticate_device(conn, token)


def read_published_manifest(
    conn,
    principal,
    *,
    pack_id,
    profile_id,
    assignment_id=None,
    delivery_id=None,
):
    """Indirection around the published-manifest access operation."""
    return manifest_access.read_published_manifest(
        conn,
        principal,
        pack_id=pack_id,
        profile_id=profile_id,
        assignment_id=assignment_id,
        delivery_id=delivery_id,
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


def _valid_token_shape(token: str | None) -> bool:
    if not isinstance(token, str):
        return False
    return _TOKEN_PATTERN.fullmatch(token) is not None


def _valid_id(value) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


def _parse_query(request: Request):
    values = {}
    for key, value in request.query_params.multi_items():
        if key not in ("profile_id", "assignment_id", "delivery_id"):
            raise _InvalidRequest()
        if key in values:
            raise _InvalidRequest()
        values[key] = value

    if "profile_id" not in values:
        raise _InvalidRequest()

    profile_id = values["profile_id"]
    assignment_id = values.get("assignment_id")
    delivery_id = values.get("delivery_id")
    if assignment_id is not None and delivery_id is not None:
        raise _InvalidRequest()
    if not _valid_id(profile_id):
        raise _InvalidRequest()
    if assignment_id is not None and not _valid_id(assignment_id):
        raise _InvalidRequest()
    if delivery_id is not None and not _valid_id(delivery_id):
        raise _InvalidRequest()
    return profile_id, assignment_id, delivery_id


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


def _get_manifest_sync(
    token,
    pack_id,
    profile_id,
    assignment_id,
    delivery_id=None,
):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, _no_store()

    try:
        try:
            principal = authenticate_device(connection, token)
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
        if principal is None:
            return _unauthorized()

        device_id = getattr(principal, "device_id", None)
        credential_id = getattr(principal, "credential_id", None)
        binding_id = getattr(principal, "binding_id", None)
        if not (
            _valid_id(device_id)
            and _valid_id(credential_id)
            and _valid_id(binding_id)
        ):
            return _unauthorized()

        try:
            manifest_bytes = read_published_manifest(
                connection,
                principal,
                pack_id=pack_id,
                profile_id=profile_id,
                assignment_id=assignment_id,
                delivery_id=delivery_id,
            )
        except manifest_access.InvalidManifestInput:
            return 400, {"detail": "invalid request"}, _no_store()
        except manifest_access.ManifestCredentialInvalid:
            return _unauthorized()
        except manifest_access.ManifestNotFound:
            return 404, {"detail": "not found"}, _no_store()
        except manifest_access.ManifestIntegrityError:
            return 503, {"detail": "service unavailable"}, _no_store()
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()

        if not isinstance(manifest_bytes, (bytes, bytearray)):
            return 503, {"detail": "service unavailable"}, _no_store()
        return 200, bytes(manifest_bytes), _no_store()
    finally:
        _close_quietly(connection)


@router.get(
    "/v1/packs/{pack_id}/manifest",
    openapi_extra={
        "parameters": [
            {
                "name": "pack_id",
                "in": "path",
                "required": True,
                "schema": {"type": "string"},
            },
            {
                "name": "profile_id",
                "in": "query",
                "required": True,
                "schema": {"type": "string"},
            },
            {
                "name": "assignment_id",
                "in": "query",
                "required": False,
                "schema": {"type": "string"},
            },
            {
                "name": "delivery_id",
                "in": "query",
                "required": False,
                "schema": {"type": "string"},
            },
        ]
    },
)
async def get_pack_manifest(pack_id: str, request: Request) -> Response:
    """Return one authenticated, authorized published StoryPack manifest."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if not _valid_token_shape(token):
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_no_store(**{"WWW-Authenticate": "Bearer"}),
        )

    if not _valid_id(pack_id):
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    try:
        profile_id, assignment_id, delivery_id = _parse_query(request)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    status_code, content, headers = await run_in_threadpool(
        _get_manifest_sync,
        token,
        pack_id,
        profile_id,
        assignment_id,
        delivery_id,
    )
    if status_code == 200:
        return Response(
            content=content,
            media_type="application/json",
            headers=headers,
        )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
