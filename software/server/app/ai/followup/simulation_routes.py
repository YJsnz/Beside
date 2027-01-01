"""Guardian-only, non-persistent simulated question endpoint."""

import asyncio
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ...plans.routes import _read_limited_body, _unique_object, _reject_constant
from ...questions.answer_routes import _token, _error, HEADERS
from ..provider.deepseek import DeepSeekTextProvider, DeepSeekError
from .simulation_access import authorized_simulation_scope
from .simulated_questions import generate_simulated_questions, SimulationUnavailable

router = APIRouter()


def _scope(token, child, pack, segment):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return authorized_simulation_scope(conn, token, child, pack, segment)


@router.post("/v1/children/{child_id}/simulated-questions")
async def simulate(child_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"packId", "segmentId"}:
            raise ValueError()
        args = (token, child_id, body["packId"], body["segmentId"])
        scope = await run_in_threadpool(_scope, *args)
        book, edition, _ = scope
        try:
            async with DeepSeekTextProvider() as provider:
                results = await generate_simulated_questions(book, edition, body["segmentId"], provider)
        except (DeepSeekError, SimulationUnavailable, OSError, TimeoutError):
            return JSONResponse({"detail": "simulation unavailable", "retryable": True}, 503, headers=HEADERS)
        if await run_in_threadpool(_scope, *args) != scope:
            raise RuntimeError("revision conflict")
        return JSONResponse({"simulated": True, "items": [{"bookId": item.book_id,
            "editionId": item.edition_id, "version": item.version, "segmentId": item.paragraph_id,
            "question": item.question, "referenceAnswer": item.reference_answer, "simulated": True}
            for item in results]}, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
