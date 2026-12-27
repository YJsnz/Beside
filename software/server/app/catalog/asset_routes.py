"""PACK-03 authenticated published StoryPack asset download HTTP endpoint.

``GET /v1/packs/{pack_id}/assets/{sha256}?profile_id=...`` (with optional
``assignment_id`` or ``delivery_id``, which are mutually exclusive) reuses the
existing published-manifest authorization and serves only digests explicitly
listed in that authorized canonical manifest.  Duplicate, unknown or malformed
query parameters are rejected before any database access.  The asset comes
from the trusted content-addressed store directory named by
``BESIDE_ASSET_STORE``.  Every response is ``no-store`` and all failures are
sanitized.
"""

from __future__ import annotations

import re

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

from . import asset_downloads, manifest_routes

_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)
_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)
_MAX_AUTH_HEADER_LENGTH = 4096
_STREAM_CHUNK_SIZE = 1024 * 1024

router = APIRouter()


class _InvalidRequest(Exception):
    """Internal sentinel for malformed query input."""


def _extract_bearer_token(header) -> str | None:
    if not isinstance(header, str):
        return None
    if len(header) > _MAX_AUTH_HEADER_LENGTH:
        return None
    parts = header.split()
    if len(parts) != 2:
        return None
    scheme, token = parts
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def _valid_token_shape(token) -> bool:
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


def _json_response(status_code: int, content: dict, extra=None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=_no_store(**(extra or {})),
    )


def _unauthorized() -> JSONResponse:
    return _json_response(
        401,
        {"detail": "unauthorized"},
        {"WWW-Authenticate": "Bearer"},
    )


def _range_not_satisfiable(digest: str, size: int) -> JSONResponse:
    return _json_response(
        416,
        {"detail": "range not satisfiable"},
        {
            "Content-Range": f"bytes */{size}",
            "Accept-Ranges": "bytes",
            "ETag": f'"{digest}"',
        },
    )


def _close_handle_quietly(handle) -> None:
    try:
        handle.close()
    except Exception:
        pass


class _AssetStreamingResponse(StreamingResponse):
    """Stream from one verified handle and close it on all paths."""

    def __init__(self, handle, *, start, length, status_code, headers):
        self._handle = handle
        self._start = start
        self._length = length
        self._closed = False
        super().__init__(
            self._stream_body(),
            status_code=status_code,
            headers=headers,
            media_type="application/octet-stream",
        )

    async def _stream_body(self):
        try:
            if self._start:
                await run_in_threadpool(self._handle.seek, self._start)
            remaining = self._length
            while remaining > 0:
                chunk = await run_in_threadpool(
                    self._handle.read,
                    min(_STREAM_CHUNK_SIZE, remaining),
                )
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            self._close()

    def _close(self) -> None:
        if not self._closed:
            self._closed = True
            _close_handle_quietly(self._handle)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._close()


def _get_asset_sync(
    token,
    pack_id,
    sha256,
    profile_id,
    assignment_id,
    range_headers,
    opened_handles=None,
    delivery_id=None,
):
    try:
        status, content, headers = manifest_routes._get_manifest_sync(
            token,
            pack_id,
            profile_id,
            assignment_id,
            delivery_id,
        )
    except Exception:
        return _json_response(503, {"detail": "service unavailable"})

    if status != 200:
        extra = {}
        if isinstance(headers, dict):
            for name, value in headers.items():
                if isinstance(name, str) and name.lower() == "www-authenticate":
                    extra["WWW-Authenticate"] = value
        if not isinstance(content, dict):
            content = {
                "detail": (
                    "unauthorized"
                    if status == 401
                    else "invalid request"
                    if status == 400
                    else "not found"
                    if status == 404
                    else "service unavailable"
                )
            }
        return _json_response(status, content, extra)

    try:
        size = asset_downloads.authorized_asset_size(content, sha256)
    except asset_downloads.InvalidAssetInput:
        return _json_response(400, {"detail": "invalid request"})
    except asset_downloads.AssetNotFound:
        return _json_response(404, {"detail": "not found"})
    except Exception:
        return _json_response(503, {"detail": "service unavailable"})

    try:
        if len(range_headers) > 1:
            raise asset_downloads.RangeNotSatisfiable(size)
        range_header = range_headers[0] if range_headers else None
        byte_range = asset_downloads.parse_range_header(range_header, size)
    except asset_downloads.InvalidAssetInput:
        return _json_response(400, {"detail": "invalid request"})
    except asset_downloads.RangeNotSatisfiable as exc:
        return _range_not_satisfiable(sha256, exc.size)
    except Exception:
        return _json_response(503, {"detail": "service unavailable"})

    try:
        handle = asset_downloads.open_verified_asset(sha256, size)
    except asset_downloads.InvalidAssetInput:
        return _json_response(400, {"detail": "invalid request"})
    except asset_downloads.AssetNotFound:
        return _json_response(404, {"detail": "not found"})
    except Exception:
        return _json_response(503, {"detail": "service unavailable"})
    if opened_handles is not None:
        opened_handles.append(handle)

    try:
        if byte_range is None:
            status_code = 200
            start = 0
            length = size
            response_headers = _no_store(
                **{
                    "ETag": f'"{sha256}"',
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(size),
                }
            )
        else:
            start, end = byte_range
            status_code = 206
            length = end - start + 1
            response_headers = _no_store(
                **{
                    "ETag": f'"{sha256}"',
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(length),
                    "Content-Range": f"bytes {start}-{end}/{size}",
                }
            )
        return _AssetStreamingResponse(
            handle,
            start=start,
            length=length,
            status_code=status_code,
            headers=response_headers,
        )
    except Exception:
        _close_handle_quietly(handle)
        return _json_response(503, {"detail": "service unavailable"})


@router.get(
    "/v1/packs/{pack_id}/assets/{sha256}",
    openapi_extra={
        "parameters": [
            {
                "name": "pack_id",
                "in": "path",
                "required": True,
                "schema": {"type": "string"},
            },
            {
                "name": "sha256",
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
async def get_pack_asset(pack_id: str, sha256: str, request: Request) -> Response:
    """Return one authenticated, authorized StoryPack asset."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if not _valid_token_shape(token):
        return _unauthorized()

    if not _valid_id(pack_id) or not asset_downloads.valid_sha256(sha256):
        return _json_response(400, {"detail": "invalid request"})

    try:
        profile_id, assignment_id, delivery_id = _parse_query(request)
    except _InvalidRequest:
        return _json_response(400, {"detail": "invalid request"})

    range_headers = []
    for value in request.headers.getlist("range"):
        if (
            not isinstance(value, str)
            or len(value) > asset_downloads.MAX_RANGE_HEADER_LENGTH
        ):
            return _json_response(400, {"detail": "invalid request"})
        range_headers.append(value)

    opened_handles = []
    try:
        return await run_in_threadpool(
            _get_asset_sync,
            token,
            pack_id,
            sha256,
            profile_id,
            assignment_id,
            range_headers,
            opened_handles,
            delivery_id,
        )
    except BaseException:
        for handle in opened_handles:
            _close_handle_quietly(handle)
        raise
