"""Device endpoint for explicitly confirmed memory additions."""

import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..catalog import manifest_access
from ..devices.credentials import authenticate_device
from ..questions.routes import _extract_bearer_token, _read_limited_body, _BodyTooLarge, _unique_object, _reject_constant
from .memory_additions import record_memory_addition
from .share_intake import ShareConflict, ShareDenied
from .share_routes import HEADERS

router = APIRouter()


def _submit(token, fields):
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            principal = authenticate_device(conn, token)
            if principal is None:
                return 401, {"detail": "unauthorized"}
            intent, created = record_memory_addition(conn, principal, **fields)
        return 200, {"intentId": intent, "created": created}
    except manifest_access.ManifestCredentialInvalid:
        return 401, {"detail": "unauthorized"}
    except (ShareDenied, PermissionError, manifest_access.ManifestNotFound):
        return 403, {"detail": "forbidden"}
    except ShareConflict:
        return 409, {"detail": "conflict"}
    except ValueError:
        return 400, {"detail": "invalid request"}
    except Exception:
        return 503, {"detail": "service unavailable"}


@router.post("/v1/reader/community/memory-additions")
async def memory_addition(request: Request):
    token = _extract_bearer_token(request.headers.get("authorization"))
    if not token:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=HEADERS)
    try:
        if request.query_params:
            raise ValueError()
        fields = json.loads((await _read_limited_body(request)).decode("utf-8"),
                            object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        required = {"source_event_id", "profile_id", "pack_id", "segment_id", "assignment_id", "grant_id",
                    "parent_publication_id", "kind", "child_confirmed", "simulated", "idea_text"}
        if type(fields) is not dict or fields.keys() != required:
            raise ValueError()
    except _BodyTooLarge:
        return JSONResponse({"detail": "payload too large"}, 413, headers=HEADERS)
    except (ValueError, UnicodeError, RecursionError):
        return JSONResponse({"detail": "invalid request"}, 400, headers=HEADERS)
    status, body = await run_in_threadpool(_submit, token, fields)
    return JSONResponse(body, status, headers=HEADERS)
