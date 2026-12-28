"""Parent-only chapter script endpoint."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .scripts import reading_script
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


@router.post("/v1/children/{child_id}/family-reading/script")
async def script(child_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"packId", "segmentIds"}:
            raise ValueError()
        def operation():
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
                return reading_script(conn, token, child_id, body["packId"], body["segmentIds"])
        return JSONResponse(await run_in_threadpool(operation), headers=HEADERS)
    except Exception as exc:
        return _error(exc)
