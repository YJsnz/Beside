"""Guardian-scoped recommendation endpoints."""
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ...questions.answer_routes import _token, _error, HEADERS
from .catalog import recommendation_catalog

router = APIRouter()


def _catalog(token, child):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return recommendation_catalog(conn, token, child)


@router.get("/v1/children/{child_id}/recommendations/catalog")
async def catalog(child_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_catalog, _token(request), child_id), headers=HEADERS)
    except Exception as exc:
        return _error(exc)
