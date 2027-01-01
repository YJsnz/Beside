"""Teacher-only anonymous material view. Responses must never be cached."""

import os

import psycopg
from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..dashboard.service import DashboardUnauthorized
from ..questions.routes import _extract_bearer_token
from .share_routes import HEADERS
from .teacher_materials import aggregate_teacher_materials, teacher_materials

router = APIRouter()


def _list(authorization, class_id, aggregate=False):
    token = _extract_bearer_token(authorization)
    if not token:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=HEADERS)
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            result = aggregate_teacher_materials(conn, token, class_id) if aggregate else teacher_materials(conn, token, class_id)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=HEADERS)
    except PermissionError:
        return JSONResponse({"detail": "forbidden"}, 403, headers=HEADERS)
    except ValueError:
        return JSONResponse({"detail": "invalid request"}, 400, headers=HEADERS)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=HEADERS)
    return JSONResponse(result if aggregate else {"materials": result}, headers=HEADERS)


@router.get("/v1/teacher/classes/{class_id}/community-materials")
async def list_teacher_materials(class_id: str, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_list, authorization, class_id)


@router.get("/v1/teacher/classes/{class_id}/community-topics")
async def list_teacher_topics(class_id: str, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_list, authorization, class_id, True)
