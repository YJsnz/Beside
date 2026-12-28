"""Parent-only chapter script endpoint."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .scripts import reading_script
from . import sessions
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


async def _body(request):
    return json.loads((await _read_limited_body(request)).decode("utf-8"),
                      object_pairs_hook=_unique_object, parse_constant=_reject_constant)


@router.post("/v1/children/{child_id}/family-reading/script")
async def script(child_id: str, request: Request):
    try:
        token = _token(request)
        body = await _body(request)
        if type(body) is not dict or set(body) != {"packId", "segmentIds"}:
            raise ValueError()
        def operation():
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
                return reading_script(conn, token, child_id, body["packId"], body["segmentIds"])
        return JSONResponse(await run_in_threadpool(operation), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child_id}/family-reading/sessions")
async def create(child_id: str, request: Request):
    try:
        token = _token(request)
        body = await _body(request)
        if type(body) is not dict or set(body) != {"clientId", "packId", "segmentIds"}:
            raise ValueError()
        result = await run_in_threadpool(_run, sessions.create_session, token, child_id,
                                         body["clientId"], body["packId"], body["segmentIds"])
        return JSONResponse(result, 201, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child_id}/family-reading/sessions")
async def listing(child_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, sessions.list_sessions, _token(request), child_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child_id}/family-reading/sessions/{session_id}")
async def get(child_id: str, session_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, sessions.get_session, _token(request), child_id, session_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child_id}/family-reading/sessions/{session_id}/answers")
async def answer(child_id: str, session_id: str, request: Request):
    try:
        token = _token(request)
        body = await _body(request)
        result = await run_in_threadpool(_run, sessions.answer_session, token, child_id, session_id, body)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child_id}/family-reading/sessions/{session_id}/exit")
async def exit_reading(child_id: str, session_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, sessions.exit_session, _token(request), child_id, session_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
