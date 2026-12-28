"""Parent history encouragement and device playback receipts."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..plans.routes import _read_limited_body, _unique_object, _reject_constant
from ..questions.answer_routes import _token, _error, HEADERS
from .encouragement import (create_encouragement, encouragement_status,
                            pending_encouragements, acknowledge_encouragement)

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


async def _body(request, keys):
    value = json.loads((await _read_limited_body(request)).decode("utf-8"),
                       object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if type(value) is not dict or set(value) != keys:
        raise ValueError()
    return value


@router.post("/v1/children/{child_id}/history-encouragements")
async def create(child_id: str, request: Request):
    try:
        token = _token(request)
        body = await _body(request, {"kind", "sourceId", "phrase", "requestKey"})
        result = await run_in_threadpool(_run, create_encouragement, token, child_id, body["kind"],
                                         body["sourceId"], body["phrase"], body["requestKey"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child_id}/history-encouragements/{request_id}")
async def status(child_id: str, request_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, encouragement_status, _token(request),
                                                   child_id, request_id), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/device/profiles/{profile_id}/history-encouragements")
async def pending(profile_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, pending_encouragements, _token(request),
                                                   profile_id), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/device/profiles/{profile_id}/history-encouragements/{request_id}/receipt")
async def receipt(profile_id: str, request_id: str, request: Request):
    try:
        token = _token(request)
        body = await _body(request, {"outcome"})
        return JSONResponse(await run_in_threadpool(_run, acknowledge_encouragement, token, profile_id,
                                                   request_id, body["outcome"]), headers=HEADERS)
    except Exception as exc:
        return _error(exc)
