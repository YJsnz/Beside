"""Recipient-bound companion invitations."""
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .invitations import invite_companion, accept_companion, revoke_companion
from ..questions.answer_routes import _token, _error, HEADERS
from ..discussions.routes import _body

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


@router.post("/v1/families/{family_id}/companion-invitations")
async def invite(family_id: str, request: Request):
    try:
        token = _token(request)
        body = await _body(request, {"recipientId", "childIds"})
        result = await run_in_threadpool(_run, invite_companion, token, family_id, body["recipientId"], body["childIds"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/families/companion-invitations/accept")
async def accept(request: Request):
    try:
        token = _token(request)
        body = await _body(request, {"code"})
        result = await run_in_threadpool(_run, accept_companion, token, body["code"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.delete("/v1/families/{family_id}/children/{child_id}/companions/{member_id}")
async def revoke(family_id: str, child_id: str, member_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, revoke_companion, _token(request), family_id, child_id, member_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
