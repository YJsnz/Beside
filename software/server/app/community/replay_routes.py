"""Authenticated, non-cacheable community material lookup for reader devices."""

import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..catalog import manifest_access
from ..devices.credentials import authenticate_device
from ..questions.routes import _extract_bearer_token, _read_limited_body, _BodyTooLarge, _unique_object, _reject_constant
from .replay_materials import select_replay_materials
from .share_routes import HEADERS

router = APIRouter()


def _lookup(token, fields):
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            principal = authenticate_device(conn, token)
            if principal is None:
                return 401, {"detail": "unauthorized"}
            return 200, {"materials": select_replay_materials(conn, principal, **fields)}
    except manifest_access.ManifestCredentialInvalid:
        return 401, {"detail": "unauthorized"}
    except (PermissionError, manifest_access.ManifestNotFound):
        return 403, {"detail": "forbidden"}
    except (ValueError, manifest_access.InvalidManifestInput):
        return 400, {"detail": "invalid request"}
    except Exception:
        return 503, {"detail": "service unavailable"}


@router.post("/v1/reader/community/replay-materials")
async def replay_materials(request: Request):
    token = _extract_bearer_token(request.headers.get("authorization"))
    if not token:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=HEADERS)
    try:
        if request.query_params:
            raise ValueError()
        fields = json.loads((await _read_limited_body(request)).decode("utf-8"),
                            object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(fields) is not dict or fields.keys() != {"profile_id", "pack_id", "segment_id", "assignment_id", "grant_id"}:
            raise ValueError()
    except _BodyTooLarge:
        return JSONResponse({"detail": "payload too large"}, 413, headers=HEADERS)
    except (ValueError, UnicodeError, RecursionError):
        return JSONResponse({"detail": "invalid request"}, 400, headers=HEADERS)
    status, body = await run_in_threadpool(_lookup, token, fields)
    return JSONResponse(body, status, headers=HEADERS)
