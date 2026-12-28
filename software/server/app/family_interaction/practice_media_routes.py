"""Bounded summary, consent and private WAV endpoints."""
import json
import os

import psycopg
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import practice_media as media
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant, _BodyTooLarge
from ..questions.answer_routes import _token, _error, HEADERS

router = APIRouter()


def _run(operation, *args):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args)


async def _json(request):
    return json.loads((await _read_limited_body(request)).decode("utf8"),
                      object_pairs_hook=_unique_object, parse_constant=_reject_constant)


@router.get("/v1/children/{child}/reading-practice/reports")
async def reports(child: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, media.list_reports, _token(request), child), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.post("/v1/children/{child}/reading-practice/{session}/consents")
async def consent(child: str, session: str, request: Request):
    try:
        token = _token(request)
        body = await _json(request)
        if type(body) is not dict or "segmentId" not in body or set(body) - {"segmentId", "maxSeconds"}:
            raise ValueError()
        result = await run_in_threadpool(_run, media.grant_clip, token, child, session,
                                         body["segmentId"], body.get("maxSeconds", 10))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.delete("/v1/children/{child}/reading-practice/consents/{cid}")
async def revoke(child: str, cid: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, media.revoke_clip, _token(request), child, cid),
                            headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/children/{child}/reading-practice/consents/{cid}/audio")
async def audio(child: str, cid: str, request: Request):
    try:
        data = await run_in_threadpool(_run, media.read_clip, _token(request), child, cid)
        return Response(data, media_type="audio/wav", headers={**HEADERS, "X-Content-Type-Options": "nosniff"})
    except Exception as exc:
        return _error(exc)


@router.put("/v1/device/profiles/{profile}/reading-practice/{session}/{segment}/summary")
async def summary(profile: str, session: str, segment: str, request: Request):
    try:
        token = _token(request)
        body = await _json(request)
        result = await run_in_threadpool(_run, media.save_summary, token, profile, session, segment, body)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.get("/v1/device/profiles/{profile}/reading-practice/consents")
async def pending(profile: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, media.device_consents, _token(request), profile), headers=HEADERS)
    except Exception as exc:
        return _error(exc)


@router.put("/v1/device/profiles/{profile}/reading-practice/consents/{cid}/audio")
async def upload(profile: str, cid: str, request: Request):
    try:
        token = _token(request)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "audio/wav":
            raise ValueError()
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > media.MAX_WAV_BYTES:
                raise _BodyTooLarge()
            data.extend(chunk)
        result = await run_in_threadpool(_run, media.upload_clip, token, profile, cid, bytes(data))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
