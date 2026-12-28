"""Safety learning endpoints for paired devices and authorized parents."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..plans.routes import _read_limited_body, _unique_object, _reject_constant
from ..questions.answer_routes import _token, _error, HEADERS
from .service import complete_topic, device_topics, parent_history

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


@router.get("/v1/device/safety-topics")
async def topics(request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, device_topics, _token(request)), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/device/safety-completions")
async def complete(request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"profileId", "topicId", "revision", "clientId"}:
            raise ValueError()
        result = await run_in_threadpool(_run, complete_topic, token, body["profileId"],
                                         body["topicId"], body["revision"], body["clientId"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child_id}/safety-history")
async def history(child_id: str, request: Request):
    try:
        token = _token(request)
        query = request.query_params.multi_items()
        params = dict(query)
        if len(params) != len(query) or not {"from", "to"} <= set(params) or set(params) - {"from", "to", "before"}:
            raise ValueError()
        result = await run_in_threadpool(_run, parent_history, token, child_id,
                                         params["from"], params["to"], params.get("before"))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
