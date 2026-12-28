"""Application inbox and draft submission. Neither endpoint publishes audio."""
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .answers import question_inbox, submit_answer, review_inbox, review_answer, publish_answer
from ..dashboard.service import DashboardUnauthorized
from ..plans.routes import _read_limited_body, _BodyTooLarge, _unique_object, _reject_constant

router = APIRouter()
HEADERS = {"Cache-Control": "no-store"}


def _run(role, token, question_id=None, body=None):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        if question_id is None:
            return question_inbox(conn, role, token)
        return submit_answer(conn, role, token, question_id, body["expectedRevision"], body["answer"], body["quote"])


def _token(request):
    parts = request.headers.get("authorization", "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise DashboardUnauthorized()
    return parts[1]


def _error(exc):
    if isinstance(exc, DashboardUnauthorized):
        return JSONResponse({"detail": "unauthorized"}, 401, headers=HEADERS)
    if isinstance(exc, PermissionError):
        return JSONResponse({"detail": "forbidden"}, 403, headers=HEADERS)
    if isinstance(exc, _BodyTooLarge):
        return JSONResponse({"detail": "payload too large"}, 413, headers=HEADERS)
    if isinstance(exc, (ValueError, UnicodeError, RecursionError)):
        return JSONResponse({"detail": "invalid request"}, 400, headers=HEADERS)
    if isinstance(exc, RuntimeError) and str(exc) == "revision conflict":
        return JSONResponse({"detail": "conflict"}, 409, headers=HEADERS)
    return JSONResponse({"detail": "service unavailable"}, 503, headers=HEADERS)


@router.get("/v1/app/{role}/questions")
async def inbox(role: str, request: Request):
    try:
        result = await run_in_threadpool(_run, role, _token(request))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/app/{role}/questions/{question_id}/drafts")
async def draft(role: str, question_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"expectedRevision", "answer", "quote"}:
            raise ValueError()
        result = await run_in_threadpool(_run, role, token, question_id, body)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/app/{role}/question-reviews")
async def reviews(role: str, request: Request):
    try:
        token = _token(request)
        def operation():
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
                return review_inbox(conn, role, token)
        return JSONResponse(await run_in_threadpool(operation), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/app/{role}/question-reviews/{draft_id}")
async def decide_review(role: str, draft_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"decision", "reason"}:
            raise ValueError()
        def operation():
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
                return review_answer(conn, role, token, draft_id, body["decision"], body["reason"])
        return JSONResponse(await run_in_threadpool(operation), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/app/{role}/question-reviews/{draft_id}/publish")
async def publish_review(role: str, draft_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"questions", "privacyConfirmed"}:
            raise ValueError()
        def operation():
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
                return publish_answer(conn, role, token, draft_id, body["questions"], body["privacyConfirmed"])
        return JSONResponse(await run_in_threadpool(operation), headers=HEADERS)
    except Exception as exc:
        return _error(exc)
