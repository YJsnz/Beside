"""Family voice permissions and private audio. No public audio URLs."""
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import voice_shares as voice
from .practice_media_routes import _run, _json
from .practice_reply_routes import _audio
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


@router.get("/v1/app/parent/family-voice/children")
async def receiving_children(request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, voice.receiving_children, _token(request)), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child}/family-voice/grants")
async def grants(child: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, voice.grants, _token(request), child), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.put("/v1/children/{child}/family-voice/grants/{recipient}/{purpose}")
async def set_grant(child: str, recipient: str, purpose: str, request: Request):
    try:
        token = _token(request)
        body = await _json(request)
        if type(body) is not dict or set(body) != {"enabled"}:
            raise ValueError()
        return JSONResponse(await run_in_threadpool(_run, voice.set_grant, token, child, recipient,
                                                    purpose, body["enabled"]), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/device/profiles/{profile}/family-voice/grants")
async def device_grants(profile: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, voice.device_grants, _token(request), profile), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.put("/v1/device/profiles/{profile}/family-voice/grants/{grant}/sessions/{session}/shares/{action}")
async def share(profile: str, grant: str, session: str, action: str, request: Request):
    try:
        token = _token(request)
        data = await _audio(request)
        return JSONResponse(await run_in_threadpool(_run, voice.share, token, profile, grant, session, action, data),
                            headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child}/family-voice/shares")
async def inbox(child: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, voice.inbox, _token(request), child), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child}/family-voice/shares/{sid}/audio")
async def audio(child: str, sid: str, request: Request):
    try:
        data = await run_in_threadpool(_run, voice.audio, _token(request), child, sid)
        return Response(data, media_type="audio/wav", headers={**HEADERS, "X-Content-Type-Options": "nosniff"})
    except Exception as exc:
        return _error(exc)
