"""Authenticated public-application intake and independent review endpoints."""

import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from . import private_packs, public_reviews, publications
from ..plans.routes import _read_limited_body, _unique_object, _reject_constant
from ..questions.answer_routes import HEADERS, _error, _token

router = APIRouter()


def _run(operation, *args, **kwargs):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return operation(conn, *args, **kwargs)


def _failure(exc):
    if isinstance(exc, (public_reviews.ReviewConflict, publications.PublicationConflict)):
        return JSONResponse({"detail": "conflict"}, 409, headers=HEADERS)
    return _error(exc)


@router.post("/v1/app/{role}/public-story-applications")
async def submit(role: str, request: Request):
    try:
        token = _token(request)
        if (request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/zip"
                or request.headers.get("x-public-submission-confirmed") != "true"):
            raise ValueError()
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > private_packs.MAX_UPLOAD:
                return JSONResponse({"detail": "payload too large"}, 413, headers=HEADERS)
            body.extend(chunk)
        result = await run_in_threadpool(_run, public_reviews.submit, role, token, bytes(body), confirmed=True,
                                         store_root=os.environ.get("BESIDE_ASSET_STORE"))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.get("/v1/app/{role}/public-story-applications/{application_id}")
async def status(role: str, application_id: str, request: Request):
    try:
        result = await run_in_threadpool(_run, public_reviews.own_status, role, _token(request), application_id)
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.get("/v1/content-review/public-applications")
async def inbox(request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, public_reviews.inbox, _token(request)), headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.get("/v1/content-review/public-applications/{application_id}")
async def inspect(application_id: str, request: Request):
    try:
        return JSONResponse(await run_in_threadpool(_run, public_reviews.inspect, _token(request), application_id), headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.get("/v1/content-review/public-applications/{application_id}/assets/{digest}")
async def asset(application_id: str, digest: str, request: Request):
    try:
        data = await run_in_threadpool(_run, public_reviews.read_asset, _token(request), application_id, digest,
                                       os.environ.get("BESIDE_ASSET_STORE"))
        return Response(data, media_type="application/octet-stream", headers=HEADERS)
    except Exception as exc:
        return _failure(exc)


@router.post("/v1/content-review/public-applications/{application_id}/decision")
async def decide(application_id: str, request: Request):
    try:
        token = _token(request)
        body = json.loads((await _read_limited_body(request)).decode("utf8"), object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
        if type(body) is not dict or set(body) != {"decision", "reference", "reason", "rightsVerified", "privacyVerified"}:
            raise ValueError()
        result = await run_in_threadpool(_run, public_reviews.decide, token, application_id,
            decision=body["decision"], reference=body["reference"], reason=body["reason"],
            rights_verified=body["rightsVerified"], privacy_verified=body["privacyVerified"],
            store_root=os.environ.get("BESIDE_ASSET_STORE"))
        return JSONResponse(result, headers=HEADERS)
    except Exception as exc:
        return _failure(exc)
