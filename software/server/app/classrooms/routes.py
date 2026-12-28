"""Classroom HTTP operations. Teacher qualification is provisioned by operations."""
import os

import psycopg
from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ..dashboard.service import DashboardUnauthorized
from . import service

router = APIRouter()


class ClassBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    name: str


def _run(authorization, operation, *args):
    parts = (authorization or "").split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return 401, {"detail": "unauthorized"}
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            return 200, operation(conn, parts[1], *args)
    except DashboardUnauthorized:
        return 401, {"detail": "unauthorized"}
    except service.ClassDenied:
        return 403, {"detail": "forbidden"}
    except service.ClassConflict:
        return 409, {"detail": "conflict"}
    except ValueError:
        return 400, {"detail": "invalid request"}
    except Exception:
        return 503, {"detail": "service unavailable"}


@router.post("/v1/teacher/classes")
async def create_class(body: ClassBody, authorization: str | None = Header(default=None),
                       idempotency_key: str | None = Header(default=None)):
    def operation(conn, token):
        return {"classId": service.create_class(conn, token, body.name, idempotency_key)}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


@router.post("/v1/teacher/classes/{class_id}/invite")
async def issue_invite(class_id: str, authorization: str | None = Header(default=None)):
    def operation(conn, token):
        return {"code": service.issue_invite(conn, token, class_id), "validHours": 24}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})
