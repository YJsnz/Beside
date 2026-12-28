"""Voice reply transport. Audio bodies are bounded and never included in JSON."""
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import practice_replies as replies
from .practice_media import MAX_WAV_BYTES
from .practice_media_routes import _run, _json
from ..plans.routes import _BodyTooLarge
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


async def _audio(request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "audio/wav":
        raise ValueError()
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_WAV_BYTES:
            raise _BodyTooLarge()
        data.extend(chunk)
    return bytes(data)


@router.put("/v1/children/{child}/reading-practice/reports/{session}/{segment}/replies/{key}")
async def create(child: str, session: str, segment: str, key: str, request: Request):
    try:
        token = _token(request)
        data = await _audio(request)
        result = await run_in_threadpool(_run, replies.create_reply, token, child, session, segment, key, data)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child}/reading-practice/replies/{rid}")
async def status(child: str, rid: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, replies.reply_status, _token(request), child, rid), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.delete("/v1/children/{child}/reading-practice/replies/{rid}")
async def revoke(child: str, rid: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, replies.reply_status, _token(request), child, rid, True),
                            headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/device/profiles/{profile}/reading-practice/replies")
async def pending(profile: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, replies.pending_replies, _token(request), profile), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/device/profiles/{profile}/reading-practice/replies/{rid}/audio")
async def audio(profile: str, rid: str, request: Request):
    try:
        data = await run_in_threadpool(_run, replies.reply_audio, _token(request), profile, rid)
        return Response(data, media_type="audio/wav", headers={**HEADERS, "X-Content-Type-Options": "nosniff"})
    except Exception as exc:
        return _error(exc)


@router.post("/v1/device/profiles/{profile}/reading-practice/replies/{rid}/receipt")
async def receipt(profile: str, rid: str, request: Request):
    try:
        token = _token(request)
        body = await _json(request)
        if type(body) is not dict or set(body) != {"outcome"}:
            raise ValueError()
        return JSONResponse(await run_in_threadpool(_run, replies.receipt, token, profile, rid, body["outcome"]),
                            headers=HEADERS)
    except Exception as exc:
        return _error(exc)
