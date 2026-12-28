"""Authenticated family book-sticker preview and confirmation."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import book_tags
from ..plans.lifecycle import FamilyPlanAccessDenied
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant, _BodyTooLarge
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


async def _handle(family, request, confirm):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        keys = {"uid", "packId", "expectedRevision"} if confirm else {"uid", "packId"}
        if type(body) is not dict or set(body) != keys:
            raise ValueError()
        args = (token, family, body["uid"], body["packId"])
        if confirm:
            result = await run_in_threadpool(_run, book_tags.bind, *args, body["expectedRevision"])
        else:
            result = await run_in_threadpool(_run, book_tags.preview, *args)
        return JSONResponse(result, headers=HEADERS)
    except FamilyPlanAccessDenied:
        return _error(PermissionError())
    except Exception as exc:
        return _error(exc)


@router.post("/v1/families/{family}/book-tags/preview")
async def preview(family: str, request: Request):
    return await _handle(family, request, False)


@router.post("/v1/families/{family}/book-tags/bind")
async def bind(family: str, request: Request):
    return await _handle(family, request, True)
