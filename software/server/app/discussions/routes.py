"""Authenticated discussion endpoints."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .service import discussion_candidates, open_discussion, list_discussions
from ..questions.answer_routes import _token, _error, HEADERS
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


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
