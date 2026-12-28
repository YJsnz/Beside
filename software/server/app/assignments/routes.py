"""Authenticated classroom task publication."""
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .service import publish_task, cancel_task, revise_task, TaskDenied, TaskConflict, DashboardUnauthorized
from ..plans.routes import _read_limited_body, _BodyTooLarge, _unique_object, _reject_constant
import json

router = APIRouter()


def _publish(token, data):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return publish_task(conn, token, data["classId"], data["packId"], data["requestKey"],
                            data.get("segmentIds"), data.get("childIds"), data.get("dueDate"))


@router.post("/v1/teacher/tasks")
async def post_task(request: Request):
    parts = request.headers.get("authorization", "").split()
    headers = {"Cache-Control": "no-store"}
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    try:
        data = json.loads((await _read_limited_body(request)).decode("utf8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if (type(data) is not dict or not {"classId", "packId", "requestKey"} <= set(data)
                or set(data) - {"classId", "packId", "requestKey", "segmentIds", "childIds", "dueDate"}):
            raise ValueError()
        result = await run_in_threadpool(_publish, parts[1], data)
    except _BodyTooLarge:
        return JSONResponse({"detail": "payload too large"}, 413, headers=headers)
    except (ValueError, UnicodeError, RecursionError):
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except TaskDenied:
        return JSONResponse({"detail": "forbidden"}, 403, headers=headers)
    except TaskConflict:
        return JSONResponse({"detail": "conflict"}, 409, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)


@router.post("/v1/teacher/tasks/{task_id}/cancel")
async def post_cancel_task(task_id: str, request: Request):
    parts = request.headers.get("authorization", "").split()
    headers = {"Cache-Control": "no-store"}
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    def operation():
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            return cancel_task(conn, parts[1], task_id)
    try:
        result = await run_in_threadpool(operation)
    except ValueError:
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except TaskDenied:
        return JSONResponse({"detail": "forbidden"}, 403, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)


@router.patch("/v1/teacher/tasks/{task_id}")
async def patch_task(task_id: str, request: Request):
    parts = request.headers.get("authorization", "").split()
    headers = {"Cache-Control": "no-store"}
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    try:
        data = json.loads((await _read_limited_body(request)).decode("utf8"),
                          object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if type(data) is not dict or set(data) != {"expectedRevision", "packId", "segmentIds", "childIds", "dueDate"}:
            raise ValueError()
        def operation():
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
                return revise_task(conn, parts[1], task_id, data["expectedRevision"], data["packId"],
                                   data["segmentIds"], data["childIds"], data["dueDate"])
        result = await run_in_threadpool(operation)
    except _BodyTooLarge:
        return JSONResponse({"detail": "payload too large"}, 413, headers=headers)
    except (ValueError, UnicodeError, RecursionError):
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except TaskDenied:
        return JSONResponse({"detail": "forbidden"}, 403, headers=headers)
    except TaskConflict:
        return JSONResponse({"detail": "revision conflict"}, 409, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)
