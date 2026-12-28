"""Classroom HTTP operations. Teacher qualification is provisioned by operations."""
import os

import psycopg
from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from starlette.concurrency import run_in_threadpool

from ..dashboard.service import DashboardUnauthorized
from . import service
from ..consents import class_sharing

router = APIRouter()


class ClassBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    name: str


class EnrollmentBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    childId: str
    code: str
    purposes: list[str]


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    approved: StrictBool


class SharingBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    enabled: StrictBool
    expectedGrantId: str | None


@router.get("/v1/parent/enrollments/{enrollment_id}/sharing-permissions")
async def sharing_permissions(enrollment_id: str, authorization: str | None = Header(default=None)):
    status, content = await run_in_threadpool(_run, authorization, class_sharing.list_permissions, enrollment_id)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


@router.put("/v1/parent/enrollments/{enrollment_id}/sharing-permissions/{purpose}")
async def update_sharing_permission(enrollment_id: str, purpose: str, body: SharingBody,
                                    authorization: str | None = Header(default=None)):
    status, content = await run_in_threadpool(_run, authorization, class_sharing.set_permission,
        enrollment_id, purpose, body.enabled, body.expectedGrantId)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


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


@router.post("/v1/parent/enrollments")
async def request_enrollment(body: EnrollmentBody, authorization: str | None = Header(default=None)):
    def operation(conn, token):
        enrollment, status = service.request_enrollment(conn, token, body.childId, body.code, body.purposes)
        return {"enrollmentId": enrollment, "status": status}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


@router.post("/v1/teacher/enrollments/{enrollment_id}/decision")
async def decide_enrollment(enrollment_id: str, body: DecisionBody, authorization: str | None = Header(default=None)):
    def operation(conn, token):
        return {"status": service.decide_enrollment(conn, token, enrollment_id, body.approved)}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


@router.post("/v1/parent/enrollments/{enrollment_id}/leave")
async def leave_class(enrollment_id: str, authorization: str | None = Header(default=None)):
    def operation(conn, token):
        return {"status": service.leave_class(conn, token, enrollment_id)}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


@router.post("/v1/parent/enrollments/{enrollment_id}/revoke-question")
async def revoke_question(enrollment_id: str, authorization: str | None = Header(default=None)):
    def operation(conn, token):
        return {"status": service.revoke_question_grant(conn, token, enrollment_id)}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


class TeacherInviteBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    accountId: str


@router.post("/v1/teacher/classes/{class_id}/teachers/invite")
async def invite_teacher(class_id: str, body: TeacherInviteBody, authorization: str | None = Header(default=None)):
    def operation(conn, token):
        return {"invitationId": service.invite_teacher(conn, token, class_id, body.accountId)}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


@router.post("/v1/teacher/invitations/{invitation_id}/accept")
async def accept_teacher(invitation_id: str, authorization: str | None = Header(default=None)):
    def operation(conn, token):
        return {"classId": service.accept_teacher(conn, token, invitation_id)}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})


@router.post("/v1/teacher/classes/{class_id}/teachers/{teaching_id}/end")
async def end_teacher(class_id: str, teaching_id: str, authorization: str | None = Header(default=None)):
    def operation(conn, token):
        return {"status": service.end_teaching(conn, token, class_id, teaching_id)}
    status, content = await run_in_threadpool(_run, authorization, operation)
    return JSONResponse(content, status, headers={"Cache-Control": "no-store"})
