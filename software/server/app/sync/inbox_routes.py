"""Authenticated, body-free notification previews and reauthorized opens."""
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .inbox import list_notifications, open_notification
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


@router.get("/v1/app/{role}/notifications")
async def notifications(role: str, request: Request):
    try:
        params = request.query_params.multi_items()
        if len(params) > 1 or (params and params[0][0] != "before"):
            raise ValueError()
        before = params[0][1] if params else None
        result = await run_in_threadpool(_run, list_notifications, role, _token(request), before)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/app/{role}/notifications/{notification_id}/open")
async def open_item(role: str, notification_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, open_notification, role, _token(request), notification_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
