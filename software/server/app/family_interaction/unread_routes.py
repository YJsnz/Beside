"""Guardian unread policy and authenticated device observations."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import unread_days as days
from .practice_media_routes import _run, _json
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


@router.get("/v1/children/{child}/unread-reading")
async def status(child: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, days.parent_status, _token(request), child), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.put("/v1/children/{child}/unread-reading")
async def threshold(child: str, request: Request):
    try:
        token = _token(request)
        body = await _json(request)
        if type(body) is not dict or set(body) != {"thresholdDays", "expectedRevision"}:
            raise ValueError()
        return JSONResponse(await run_in_threadpool(_run, days.save_threshold, token, child,
            body["thresholdDays"], body["expectedRevision"]), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/device/profiles/{profile}/unread-observation")
async def observation(profile: str, request: Request):
    try:
        token = _token(request)
        body = await _json(request)
        if type(body) is not dict or set(body) != {"journalComplete"}:
            raise ValueError()
        return JSONResponse(await run_in_threadpool(_run, days.observe, token, profile,
            body["journalComplete"]), headers=HEADERS)
    except Exception as exc:
        return _error(exc)
