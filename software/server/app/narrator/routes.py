"""Authenticated, purpose-specific narrator consent requests. No audio export."""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..family_interaction.practice_media_routes import _run, _json
from ..family_interaction.practice_reply_routes import _audio
from ..questions.answer_routes import _token, _error, HEADERS
from . import consents, samples

router = APIRouter()


@router.get("/v1/children/{child}/narrator-consents")
async def listing(child: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, consents.list_consents, _token(request), child), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child}/narrator-consents")
async def create(child: str, request: Request):
    try:
        token = _token(request)
        data = await _json(request)
        if type(data) is not dict or set(data) != {"ownerMemberId", "packIds", "purpose"}:
            raise ValueError()
        result = await run_in_threadpool(_run, consents.request_consent, token, child,
                                         data["ownerMemberId"], data["packIds"], data["purpose"])
        return JSONResponse(result, status_code=201, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child}/narrator-consents/{cid}/confirm")
async def confirm(child: str, cid: str, request: Request):
    try:
        token = _token(request)
        data = await _json(request)
        if type(data) is not dict or set(data) != {"scopeSha256"}:
            raise ValueError()
        result = await run_in_threadpool(_run, consents.confirm_consent, token, child, cid, data["scopeSha256"])
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.delete("/v1/children/{child}/narrator-consents/{cid}")
async def revoke(child: str, cid: str, request: Request):
    try:
        result = await run_in_threadpool(_run, consents.revoke_consent, _token(request), child, cid)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.put("/v1/children/{child}/narrator-consents/{cid}/sample")
async def upload_sample(child: str, cid: str, request: Request):
    try:
        token = _token(request)
        data = await _audio(request)
        result = await run_in_threadpool(_run, samples.save_sample, token, child, cid, data)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
