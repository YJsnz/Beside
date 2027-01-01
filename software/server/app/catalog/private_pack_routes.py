"""Authenticated family-private StoryPack import. The body is a bounded ZIP."""

import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import private_packs, publications
from ..questions.answer_routes import HEADERS, _error, _token

router = APIRouter()


@router.post("/v1/families/{family_id}/private-packs")
async def import_private_pack(family_id: str, request: Request):
    try:
        token = _token(request)
        if (request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/zip"
                or request.headers.get("x-private-use-confirmed") != "true"):
            raise ValueError()
        length = request.headers.get("content-length")
        if length is not None and (not length.isdecimal() or int(length) > private_packs.MAX_UPLOAD):
            return JSONResponse({"detail": "payload too large"}, 413, headers=HEADERS)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > private_packs.MAX_UPLOAD:
                return JSONResponse({"detail": "payload too large"}, 413, headers=HEADERS)
            body.extend(chunk)

        def operation():
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
                return private_packs.create_private_pack(conn, token, family_id, bytes(body), confirmed=True,
                                                         store_root=os.environ.get("BESIDE_ASSET_STORE"))
        result = await run_in_threadpool(operation)
        return JSONResponse(result, headers=HEADERS)
    except publications.PublicationConflict:
        return JSONResponse({"detail": "conflict"}, 409, headers=HEADERS)
    except Exception as exc:
        return _error(exc)
