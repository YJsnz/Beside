"""Authenticated discussion endpoints."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .service import (discussion_candidates, open_discussion, list_discussions,
                      send_message, discussion_messages, mark_read)
from .history import discussion_history
from ..questions.answer_routes import _token, _error, HEADERS
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


@router.get("/v1/children/{child_id}/discussion-history")
async def history(child_id: str, request: Request):
    try:
        token = _token(request)
        query = request.query_params.multi_items()
        params = dict(query)
        if len(params) != len(query) or not {"from", "to"} <= set(params) or set(params) - {"from", "to", "before"}:
            raise ValueError()
        result = await run_in_threadpool(_run, discussion_history, token, child_id,
                                         params["from"], params["to"], params.get("before"))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/app/parent/discussion-candidates")
async def candidates(request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, discussion_candidates, _token(request)), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/app/parent/discussions")
async def open_thread(request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"kind", "sourceId", "teacherId"}:
            raise ValueError()
        result = await run_in_threadpool(_run, open_discussion, token, body["kind"], body["sourceId"], body["teacherId"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/app/{role}/discussions")
async def threads(role: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, list_discussions, role, _token(request)), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/app/{role}/discussions/{thread_id}/messages")
async def messages(role: str, thread_id: str, request: Request):
    try:
        token = _token(request)
        params = request.query_params.multi_items()
        if len(params) > 1 or (params and (params[0][0] != "after" or not params[0][1].isdigit()
                                          or len(params[0][1]) > 18)):
            raise ValueError()
        after = int(params[0][1]) if params else 0
        return JSONResponse(await run_in_threadpool(_run, discussion_messages, role, token, thread_id, after), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


async def _body(request, keys):
    data = json.loads((await _read_limited_body(request)).decode("utf-8"),
                      object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if type(data) is not dict or set(data) != keys:
        raise ValueError()
    return data


@router.post("/v1/app/{role}/discussions/{thread_id}/messages")
async def post_message(role: str, thread_id: str, request: Request):
    try:
        token = _token(request)
        data = await _body(request, {"clientId", "body"})
        result = await run_in_threadpool(_run, send_message, role, token, thread_id, data["clientId"], data["body"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/app/{role}/discussions/{thread_id}/read")
async def read_position(role: str, thread_id: str, request: Request):
    try:
        token = _token(request)
        data = await _body(request, {"sequence"})
        result = await run_in_threadpool(_run, mark_read, role, token, thread_id, data["sequence"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
