"""Guardian-only assistant session endpoints."""
import asyncio
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ...questions.answer_routes import _token, _error, HEADERS
from .sessions import create_session, list_sessions, session_context
from .dialogue import prepare_turn, finish_turn, cancel_turn, generate_answer
from .report import report_evidence, sufficient, interpret
from ..provider.deepseek import DeepSeekTextProvider, DeepSeekError
from ...plans.routes import _read_limited_body, _unique_object, _reject_constant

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


@router.post("/v1/children/{child_id}/assistant/sessions/{session_id}/turns")
async def send_turn(child_id: str, session_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"requestId", "body", "packId"}:
            raise ValueError()
        prepared = await run_in_threadpool(_run, prepare_turn, token, child_id, session_id,
                                           body["requestId"], body["body"], body["packId"])
        if "answer" in prepared:
            return JSONResponse(prepared, headers=HEADERS)
        try:
            async with DeepSeekTextProvider() as provider:
                answer = await asyncio.wait_for(generate_answer(prepared["context"], provider), 20)
        except (DeepSeekError, TimeoutError, OSError):
            return JSONResponse({"detail": "assistant unavailable"}, 503, headers=HEADERS)
        result = await run_in_threadpool(_run, finish_turn, token, child_id, session_id, body["requestId"], answer)
        return JSONResponse({"answer": result}, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child_id}/assistant/sessions/{session_id}/cancel")
async def cancel(child_id: str, session_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"requestId"}:
            raise ValueError()
        result = await run_in_threadpool(_run, cancel_turn, token, child_id, session_id, body["requestId"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child_id}/assistant/report-interpretation")
async def interpret_report(child_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"week"}:
            raise ValueError()
        evidence = await run_in_threadpool(_run, report_evidence, token, child_id, body["week"])
        if sufficient(evidence):
            try:
                async with DeepSeekTextProvider() as provider:
                    result = await asyncio.wait_for(interpret(evidence, provider), 20)
            except (DeepSeekError, TimeoutError, OSError):
                return JSONResponse({"detail": "assistant unavailable"}, 503, headers=HEADERS)
        else:
            result = await interpret(evidence, None)
        current = await run_in_threadpool(_run, report_evidence, token, child_id, body["week"])
        if current != evidence:
            raise RuntimeError("revision conflict")
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
