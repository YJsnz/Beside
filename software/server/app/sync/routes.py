"""Authenticated device change snapshots. Responses never contain credentials."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..catalog import manifest_access, manifest_routes
from .reader_snapshot import reader_snapshot

router = APIRouter()


def _response(status, body):
    return JSONResponse(status_code=status, content=body, headers={"Cache-Control": "no-store"})


def load_snapshot(token, cursor):
    connection = manifest_routes._open_connection()
    if connection is None:
        raise RuntimeError("unavailable")
    try:
        return reader_snapshot(connection, token, cursor)
    finally:
        manifest_routes._close_quietly(connection)


@router.get("/v1/changes")
async def get_changes(request: Request):
    token = manifest_routes._extract_bearer_token(request.headers.get("authorization"))
    if not manifest_routes._valid_token_shape(token):
        return _response(401, {"detail": "unauthorized"})
    query = {}
    for key, value in request.query_params.multi_items():
        if key not in ("cursor", "snapshot") or key in query:
            return _response(400, {"detail": "invalid request"})
        query[key] = value
    cursor = query.get("cursor")
    if (cursor is not None and not manifest_routes._valid_id(cursor)) or query.get("snapshot", "1") != "1":
        return _response(400, {"detail": "invalid request"})
    try:
        page = await run_in_threadpool(load_snapshot, token, cursor)
        return _response(200, page)
    except manifest_access.ManifestCredentialInvalid:
        return _response(401, {"detail": "unauthorized"})
    except Exception:
        return _response(503, {"detail": "service unavailable"})
