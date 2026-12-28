"""Guardian settings and device reading-time view."""
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from . import daily_limits as limits
from .practice_media_routes import _run, _json
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


@router.get("/v1/children/{child}/daily-reading-limit")
async def get_limit(child: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, limits.parent_limit, _token(request), child), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.put("/v1/children/{child}/daily-reading-limit")
async def put_limit(child: str, request: Request):
    try:
        token = _token(request)
        body = await _json(request)
        if type(body) is not dict or set(body) != {"limitMinutes", "timeZone", "expectedRevision"}:
            raise ValueError()
        return JSONResponse(await run_in_threadpool(_run, limits.save_limit, token, child, body["limitMinutes"],
            body["timeZone"], body["expectedRevision"]), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/device/profiles/{profile}/daily-reading-limit")
async def device_limit(profile: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, limits.device_limit, _token(request), profile), headers=HEADERS)
    except Exception as exc:
        return _error(exc)
