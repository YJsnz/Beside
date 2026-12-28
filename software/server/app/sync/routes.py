"""Authenticated device change snapshots. Responses never contain credentials."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ..catalog import manifest_access, manifest_routes
from .reader_snapshot import reader_snapshot
from . import receipts

router = APIRouter()


def _response(status, body):
    return JSONResponse(status_code=status, content=body, headers={"Cache-Control": "no-store"})


def load_snapshot(token, cursor, book_tags=False):
    connection = manifest_routes._open_connection()
    if connection is None:
        raise RuntimeError("unavailable")
    try:
        return reader_snapshot(connection, token, cursor, include_book_tags=book_tags)
    finally:
        manifest_routes._close_quietly(connection)


@router.get("/v1/changes")
async def get_changes(request: Request):
    token = manifest_routes._extract_bearer_token(request.headers.get("authorization"))
    if not manifest_routes._valid_token_shape(token):
        return _response(401, {"detail": "unauthorized"})
    query = {}
    for key, value in request.query_params.multi_items():
        if key not in ("cursor", "snapshot", "bookTags") or key in query:
            return _response(400, {"detail": "invalid request"})
        query[key] = value
    cursor = query.get("cursor")
    if ((cursor is not None and not manifest_routes._valid_id(cursor)) or query.get("snapshot", "1") != "1"
            or query.get("bookTags", "1") != "1"):
        return _response(400, {"detail": "invalid request"})
    try:
        if "bookTags" in query:
            page = await run_in_threadpool(load_snapshot, token, cursor, True)
        else:
            page = await run_in_threadpool(load_snapshot, token, cursor)
        return _response(200, page)
    except manifest_access.ManifestCredentialInvalid:
        return _response(401, {"detail": "unauthorized"})
    except Exception:
        return _response(503, {"detail": "service unavailable"})


class SnapshotAck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cursor: str


class AssignmentAck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: str
    pack_id: str


class ReminderAck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: str


def _receipt(token, operation, *args):
    connection = manifest_routes._open_connection()
    if connection is None:
        raise RuntimeError("unavailable")
    try:
        return operation(connection, token, *args)
    finally:
        manifest_routes._close_quietly(connection)


async def _receipt_response(request, operation, *args):
    token = manifest_routes._extract_bearer_token(request.headers.get("authorization"))
    if not manifest_routes._valid_token_shape(token):
        return _response(401, {"detail": "unauthorized"})
    try:
        result = await run_in_threadpool(_receipt, token, operation, *args)
        return _response(200, result)
    except manifest_access.ManifestCredentialInvalid:
        return _response(401, {"detail": "unauthorized"})
    except manifest_access.ManifestNotFound:
        return _response(404, {"detail": "not found"})
    except ValueError:
        return _response(400, {"detail": "invalid request"})
    except Exception:
        return _response(503, {"detail": "service unavailable"})


@router.post("/v1/changes/ack")
async def ack_changes(body: SnapshotAck, request: Request):
    return await _receipt_response(request, receipts.acknowledge_snapshot, body.cursor)


@router.post("/v1/assignment-deliveries/{assignment_id}/ack")
async def ack_assignment(assignment_id: str, body: AssignmentAck, request: Request):
    return await _receipt_response(request, receipts.acknowledge_assignment, assignment_id, body.profile_id, body.pack_id)


@router.post("/v1/reminders/{reminder_id}/ack")
async def ack_reminder(reminder_id: str, body: ReminderAck, request: Request):
    return await _receipt_response(request, receipts.acknowledge_reminder, reminder_id, body.outcome)
