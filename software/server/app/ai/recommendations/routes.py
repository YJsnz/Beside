"""Guardian-scoped recommendation endpoints."""
import asyncio
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ...questions.answer_routes import _token, _error, HEADERS
from .catalog import recommendation_catalog
from .suggestions import _dates, eligible, choose, existing_batch, save_batch
from .confirmation import latest_batch, confirm, discard
from ..provider.deepseek import DeepSeekTextProvider, DeepSeekError
from ...plans.routes import _read_limited_body, _unique_object, _reject_constant

router = APIRouter()


def _catalog(token, child):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return recommendation_catalog(conn, token, child)


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


@router.get("/v1/children/{child_id}/recommendations/catalog")
async def catalog(child_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_catalog, _token(request), child_id), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child_id}/recommendations/drafts")
async def drafts(child_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"requestId", "startDate", "endDate", "dailyMinutes"}:
            raise ValueError()
        start, end, daily = body["startDate"], body["endDate"], body["dailyMinutes"]
        _, _, capacity = _dates(start, end, daily)
        args = (token, child_id, body["requestId"], start, end, daily)
        result = await run_in_threadpool(_run, existing_batch, *args)
        if result is None:
            catalog = await run_in_threadpool(_run, recommendation_catalog, token, child_id)
            candidates = eligible(catalog["items"], capacity, daily * 60000)
            ids = []
            if candidates:
                try:
                    async with DeepSeekTextProvider() as provider:
                        ids = await asyncio.wait_for(choose(candidates, provider), 20)
                except (DeepSeekError, TimeoutError, OSError):
                    return JSONResponse({"detail": "recommendations unavailable"}, 503, headers=HEADERS)
            result = await run_in_threadpool(_run, save_batch, *args, ids)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child_id}/recommendations/drafts")
async def latest(child_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, latest_batch, _token(request), child_id), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child_id}/recommendations/{suggestion_id}/confirm")
async def confirm_draft(child_id: str, suggestion_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"segmentIds", "startDate", "endDate", "dailyMinutes"}:
            raise ValueError()
        result = await run_in_threadpool(_run, confirm, token, child_id, suggestion_id, body["segmentIds"],
                                         body["startDate"], body["endDate"], body["dailyMinutes"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child_id}/recommendations/{suggestion_id}/discard")
async def discard_draft(child_id: str, suggestion_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, discard, _token(request), child_id, suggestion_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
