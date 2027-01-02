"""Teacher submission and class-scoped review endpoints."""
import json
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import class_reviews, private_packs
from .public_review_routes import _run, _failure
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant
from ..questions.answer_routes import HEADERS, _token

router = APIRouter()


@router.post("/v1/classes/{class_id}/story-applications")
async def submit(class_id: str, request: Request):
    try:
        token = _token(request)
        if (request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/zip"
                or request.headers.get("x-class-submission-confirmed") != "true"):
            raise ValueError()
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > private_packs.MAX_UPLOAD:
                return JSONResponse({"detail": "payload too large"}, 413, headers=HEADERS)
            body.extend(chunk)
        result = await run_in_threadpool(_run, class_reviews.submit, token, class_id, bytes(body),
            confirmed=True, store_root=os.environ.get("BESIDE_ASSET_STORE"))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.get("/v1/classes/{class_id}/story-applications/{application_id}")
async def status(class_id: str, application_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, class_reviews.status, _token(request), class_id, application_id), headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.get("/v1/classes/{class_id}/story-reviews")
async def inbox(class_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, class_reviews.inbox, _token(request), class_id), headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.get("/v1/classes/{class_id}/story-reviews/{application_id}")
async def inspect(class_id: str, application_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, class_reviews.inspect, _token(request), class_id, application_id), headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.get("/v1/classes/{class_id}/story-reviews/{application_id}/assets/{digest}")
async def asset(class_id: str, application_id: str, digest: str, request: Request):
    try:
        data = await run_in_threadpool(_run, class_reviews.read_asset, _token(request), class_id, application_id, digest,
                                       os.environ.get("BESIDE_ASSET_STORE"))
        return Response(data, media_type="application/octet-stream", headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.post("/v1/classes/{class_id}/story-reviews/{application_id}/decision")
async def decide(class_id: str, application_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf8"), object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"decision", "reference", "reason", "rightsVerified", "privacyVerified"}:
            raise ValueError()
        result = await run_in_threadpool(_run, class_reviews.decide, token, class_id, application_id,
            decision=body["decision"], reference=body["reference"], reason=body["reason"],
            rights_verified=body["rightsVerified"], privacy_verified=body["privacyVerified"],
            store_root=os.environ.get("BESIDE_ASSET_STORE"))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _failure(exc)
