"""Guardian-only assistant session endpoints."""
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ...questions.answer_routes import _token, _error, HEADERS
from .sessions import create_session, list_sessions, session_context

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


@router.post("/v1/children/{child_id}/assistant/sessions")
async def create(child_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, create_session, _token(request), child_id)
        return JSONResponse(result, 201, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child_id}/assistant/sessions")
async def listing(child_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, list_sessions, _token(request), child_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child_id}/assistant/sessions/{session_id}")
async def context(child_id: str, session_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, session_context, _token(request), child_id, session_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
