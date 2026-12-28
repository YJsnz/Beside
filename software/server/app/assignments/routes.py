"""Authenticated classroom task publication."""
import os

import psycopg
from fastapi import APIRouter, Request, Header
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .service import publish_task, cancel_task, revise_task, TaskDenied, TaskConflict, DashboardUnauthorized
from ..plans.routes import _read_limited_body, _BodyTooLarge, _unique_object, _reject_constant
import json
from pydantic import BaseModel, ConfigDict, StrictInt, StrictBool, Field
from .tiers import list_tiers, save_tier, task_evidence, tier_advice
from .groups import regroup, group_history
from .capacity import task_capacity
from .cycles import cycle
from .reminders import reminder_candidates, send_reminders
from .narration_rules import list_rules, save_rule

router = APIRouter()


@router.get("/v1/teacher/tasks/{task_id}/revisions/{revision}/reminder-candidates")
async def get_reminder_candidates(task_id: str, revision: int, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, reminder_candidates, task_id, revision)


class ReminderBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    requestKey: str = Field(min_length=1, max_length=100)
    assignmentIds: list[str] = Field(min_length=1, max_length=100)


@router.post("/v1/teacher/tasks/{task_id}/revisions/{revision}/reminders")
async def post_reminders(task_id: str, revision: int, body: ReminderBody, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, send_reminders,
                                   task_id, revision, body.requestKey, body.assignmentIds)


class TierBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    expectedRevision: StrictInt
    difficulty: StrictInt
    targetMinutes: StrictInt
    questionCount: StrictInt


class NarrationBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    detailPackId: str
    thinkingPackId: str
    detailRequires: str | None
    thinkingRequires: str | None
    enabled: StrictBool
    expectedRevision: StrictInt


class GroupBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    requestKey: str
    sourceRevision: StrictInt
    assignmentIds: list[str]
    tier: str
    tierRevision: StrictInt
    segmentIds: list[str]
    reason: str


class CapacityBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    assignmentId: str = Field(max_length=100)
    days: list[str] = Field(min_length=1, max_length=31)
    dailyMinutes: StrictInt


class CycleBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    expectedRevision: StrictInt
    startDate: str
    endDate: str
    dailyMinutes: StrictInt


def _tier_operation(authorization, operation, *args):
    parts = (authorization or "").split()
    headers = {"Cache-Control": "no-store"}
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    try:
        with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
            result = operation(conn, parts[1], *args)
    except DashboardUnauthorized:
        return JSONResponse({"detail": "unauthorized"}, 401, headers=headers)
    except TaskDenied:
        return JSONResponse({"detail": "forbidden"}, 403, headers=headers)
    except TaskConflict:
        return JSONResponse({"detail": "conflict"}, 409, headers=headers)
    except ValueError:
        return JSONResponse({"detail": "invalid request"}, 400, headers=headers)
    except Exception:
        return JSONResponse({"detail": "service unavailable"}, 503, headers=headers)
    return JSONResponse(result, headers=headers)


@router.get("/v1/teacher/classes/{class_id}/narration-rules")
async def get_narration_rules(class_id: str, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, list_rules, class_id)


@router.put("/v1/teacher/classes/{class_id}/narration-rules/{basic}")
async def put_narration_rule(class_id: str, basic: str, body: NarrationBody,
                             authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, save_rule, class_id, basic,
        body.detailPackId, body.thinkingPackId, body.detailRequires, body.thinkingRequires,
        body.enabled, body.expectedRevision)


@router.get("/v1/teacher/classes/{class_id}/tiers")
async def get_tiers(class_id: str, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, list_tiers, class_id)


@router.put("/v1/teacher/classes/{class_id}/tiers/{tier}")
async def put_tier(class_id: str, tier: str, body: TierBody, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, save_tier, class_id, tier,
                                   body.expectedRevision, body.difficulty, body.targetMinutes, body.questionCount)


@router.get("/v1/teacher/tasks/{task_id}/revisions/{revision}/evidence")
async def get_task_evidence(task_id: str, revision: int, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, task_evidence, task_id, revision)


@router.get("/v1/teacher/tasks/{task_id}/revisions/{revision}/tier-advice")
async def get_tier_advice(task_id: str, revision: int, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, tier_advice, task_id, revision)


@router.post("/v1/teacher/tasks/{task_id}/groups")
async def post_group(task_id: str, body: GroupBody, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, regroup, task_id, body.sourceRevision,
        body.requestKey, body.assignmentIds, body.tier, body.tierRevision, body.segmentIds, body.reason)


@router.get("/v1/teacher/tasks/{task_id}/groups")
async def get_groups(task_id: str, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, group_history, task_id)


@router.post("/v1/teacher/tasks/{task_id}/revisions/{revision}/capacity")
async def post_capacity(task_id: str, revision: int, body: CapacityBody, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, task_capacity, task_id, revision,
                                   body.assignmentId, body.days, body.dailyMinutes)


@router.get("/v1/teacher/tasks/{task_id}/revisions/{revision}/cycle")
async def get_cycle(task_id: str, revision: int, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, cycle, task_id, revision)


@router.put("/v1/teacher/tasks/{task_id}/revisions/{revision}/cycle")
async def put_cycle(task_id: str, revision: int, body: CycleBody, authorization: str | None = Header(default=None)):
    return await run_in_threadpool(_tier_operation, authorization, cycle, task_id, revision,
                                   (body.expectedRevision, body.startDate, body.endDate, body.dailyMinutes))


def _publish(token, data):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
        return publish_task(conn, token, data["classId"], data["packId"], data["requestKey"],
                            data.get("segmentIds"), data.get("childIds"), data.get("dueDate"),
                            data.get("tier"), data.get("tierRevision"), data.get("activityMode"))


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
                or set(data) - {"classId", "packId", "requestKey", "segmentIds", "childIds", "dueDate", "tier", "tierRevision", "activityMode"}):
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
        required = {"expectedRevision", "packId", "segmentIds", "childIds", "dueDate"}
        if type(data) is not dict or not required <= set(data) or set(data) - required - {"activityMode"}:
            raise ValueError()
        def operation():
            with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=2) as conn:
                return revise_task(conn, parts[1], task_id, data["expectedRevision"], data["packId"],
                                   data["segmentIds"], data["childIds"], data["dueDate"], data.get("activityMode"))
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
