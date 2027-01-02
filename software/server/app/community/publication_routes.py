"""Teacher publication and classroom display endpoints."""

import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..dashboard.service import DashboardUnauthorized
from ..questions.routes import _extract_bearer_token, _read_limited_body, _BodyTooLarge, _unique_object, _reject_constant
from .class_publications import publish_class_draft, read_class_display
from .drafts import DraftConflict
from .share_routes import HEADERS

router = APIRouter()


def _operation(token, class_id, revision):
    if not token:
        return 401, {"detail": "unauthorized"}
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            result = read_class_display(conn, token, class_id) if revision is None else publish_class_draft(conn, token, class_id, revision)
        return 200, result
    except DashboardUnauthorized:
        return 401, {"detail": "unauthorized"}
    except PermissionError:
        return 403, {"detail": "forbidden or material unavailable"}
    except DraftConflict:
        return 409, {"detail": "draft revision conflict"}
    except ValueError:
        return 400, {"detail": "invalid request"}
    except Exception:
        return 503, {"detail": "service unavailable"}


@router.get("/v1/teacher/classes/{class_id}/community-publication", operation_id="readCommunityPublication")
@router.post("/v1/teacher/classes/{class_id}/community-publication", operation_id="publishCommunityDraft")
async def community_publication(class_id: str, request: Request):
    token = _extract_bearer_token(request.headers.get("authorization"))
    if not token:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=HEADERS)
    try:
        if request.query_params:
            raise ValueError()
        revision = None
        if request.method == "POST":
            body = json.loads((await _read_limited_body(request)).decode("utf-8"),
                              object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            if type(body) is not dict or body.keys() != {"expected_revision"} or type(body["expected_revision"]) is not int:
                raise ValueError()
            revision = body["expected_revision"]
    except _BodyTooLarge:
        return JSONResponse({"detail": "payload too large"}, 413, headers=HEADERS)
    except (ValueError, UnicodeError, RecursionError):
        return JSONResponse({"detail": "invalid request"}, 400, headers=HEADERS)
    status, result = await run_in_threadpool(_operation, token, class_id, revision)
    return JSONResponse(result, status, headers=HEADERS)
