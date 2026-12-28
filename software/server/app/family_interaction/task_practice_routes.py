"""Guardian-only selection of pages from a current class assignment."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .task_practice import list_practice, select_practice
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


@router.get("/v1/children/{child_id}/task-practice")
async def list_tasks(child_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, list_practice, _token(request), child_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.put("/v1/children/{child_id}/task-practice/{assignment_id}")
async def select_task(child_id: str, assignment_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"expectedRevision", "segmentIds"}:
            raise ValueError()
        result = await run_in_threadpool(_run, select_practice, token, child_id, assignment_id,
                                         body["expectedRevision"], body["segmentIds"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
