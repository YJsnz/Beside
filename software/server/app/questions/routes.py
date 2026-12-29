"""Q-02 authenticated device question-report HTTP endpoint.

``POST /v1/questions`` authenticates a bearer device credential with the
existing device-credential authenticator, strictly parses a bounded JSON object
and delegates persistence to :func:`app.questions.intake.record_question` in a
worker thread using a synchronous autocommit PostgreSQL connection.  Device and
credential identity come only from the authenticated principal, never from the
request body.  Every response is ``no-store`` and failures are sanitized.
"""

from __future__ import annotations

import json
import os
import re

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..catalog import manifest_access
from ..devices import credentials
from . import intake

MAX_BODY_BYTES = 4096
DB_CONNECT_TIMEOUT_SECONDS = 2

_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)
_REQUIRED_FIELDS = frozenset(
    {
        "source_event_id",
        "profile_id",
        "pack_id",
        "segment_id",
        "question_text",
    }
)
_ALLOWED_FIELDS = _REQUIRED_FIELDS | frozenset({"assignment_id", "delivery_id", "teacher_grant_id"})

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed question request JSON."""


def authenticate_device(conn, token):
    """Indirection around device credential authentication for testability."""
    return credentials.authenticate_device(conn, token)


def record_question(
    conn,
    principal,
    source_event_id,
    profile_id,
    pack_id,
    segment_id,
    question_text,
    assignment_id=None,
    delivery_id=None,
    teacher_grant_id=None,
):
    """Indirection around the trusted question-intake operation."""
    return intake.record_question(
        conn,
        principal,
        source_event_id=source_event_id,
        profile_id=profile_id,
        pack_id=pack_id,
        segment_id=segment_id,
        question_text=question_text,
        assignment_id=assignment_id,
        delivery_id=delivery_id,
        teacher_grant_id=teacher_grant_id,
    )


def _extract_bearer_token(header: str | None) -> str | None:
    if not isinstance(header, str):
        return None
    parts = header.split()
    if len(parts) != 2:
        return None
    scheme, token = parts
    if scheme.lower() != "bearer" or not token:
        return None
    return token


def _valid_id(value) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("non-standard JSON constant")


def _validate_question_text(value) -> str:
    if type(value) is not str:
        raise _InvalidRequest()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _InvalidRequest() from None
    if "\x00" in value:
        raise _InvalidRequest()
    if not value or not value.strip():
        raise _InvalidRequest()
    if len(value) > intake.MAX_QUESTION_TEXT_LENGTH:
        raise _InvalidRequest()
    return value


def _parse_question(body: bytes):
    try:
        text = body.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _InvalidRequest()

    if type(payload) is not dict:
        raise _InvalidRequest()
    keys = set(payload.keys())
    if not _REQUIRED_FIELDS.issubset(keys) or not keys.issubset(
        _ALLOWED_FIELDS
    ):
        raise _InvalidRequest()

    for field in (
        "source_event_id",
        "profile_id",
        "pack_id",
        "segment_id",
    ):
        if not _valid_id(payload[field]):
            raise _InvalidRequest()

    if "assignment_id" in payload:
        if not _valid_id(payload["assignment_id"]):
            raise _InvalidRequest()
        assignment_id = payload["assignment_id"]
    else:
        assignment_id = None

    if "delivery_id" in payload and not _valid_id(payload["delivery_id"]):
        raise _InvalidRequest()
    delivery_id = payload.get("delivery_id")
    if assignment_id is not None and delivery_id is not None:
        raise _InvalidRequest()
    teacher_grant_id = payload.get("teacher_grant_id")
    if "teacher_grant_id" in payload and (assignment_id is None or not _valid_id(teacher_grant_id)):
        raise _InvalidRequest()
    question_text = _validate_question_text(payload["question_text"])
    return {
        "source_event_id": payload["source_event_id"],
        "profile_id": payload["profile_id"],
        "pack_id": payload["pack_id"],
        "segment_id": payload["segment_id"],
        "question_text": question_text,
        "assignment_id": assignment_id,
        "delivery_id": delivery_id,
        "teacher_grant_id": teacher_grant_id,
    }


async def _read_limited_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except (TypeError, ValueError):
            declared_length = None
        if declared_length is not None and declared_length > MAX_BODY_BYTES:
            raise _BodyTooLarge()

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > MAX_BODY_BYTES:
            raise _BodyTooLarge()
        chunks.append(chunk)
    return b"".join(chunks)


def _no_store(**extra: str) -> dict[str, str]:
    headers = {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
    }
    headers.update(extra)
    return headers


def _open_connection():
    database_url = os.environ.get("DATABASE_URL")
    if not database_url or not database_url.strip():
        return None
    try:
        return psycopg.connect(
            database_url.strip(),
            autocommit=True,
            connect_timeout=DB_CONNECT_TIMEOUT_SECONDS,
        )
    except Exception:
        return None


def _close_quietly(connection) -> None:
    if connection is None:
        return
    try:
        connection.close()
    except Exception:
        pass


def _submit_question_sync(token: str, body: bytes):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}

    try:
        try:
            principal = authenticate_device(connection, token)
        except Exception:
            return 503, {"detail": "service unavailable"}
        if principal is None:
            return 401, {"detail": "unauthorized"}

        device_id = getattr(principal, "device_id", None)
        credential_id = getattr(principal, "credential_id", None)
        binding_id = getattr(principal, "binding_id", None)
        if not (
            _valid_id(device_id)
            and _valid_id(credential_id)
            and _valid_id(binding_id)
        ):
            return 401, {"detail": "unauthorized"}

        try:
            fields = _parse_question(body)
        except _InvalidRequest:
            return 400, {"detail": "invalid request"}

        try:
            result = record_question(
                connection,
                principal,
                source_event_id=fields["source_event_id"],
                profile_id=fields["profile_id"],
                pack_id=fields["pack_id"],
                segment_id=fields["segment_id"],
                question_text=fields["question_text"],
                assignment_id=fields["assignment_id"],
                **({"teacher_grant_id": fields["teacher_grant_id"]} if fields["teacher_grant_id"] is not None else {}),
                **({"delivery_id": fields["delivery_id"]} if fields["delivery_id"] is not None else {}),
            )
        except intake.InvalidQuestionInput:
            return 400, {"detail": "invalid request"}
        except manifest_access.InvalidManifestInput:
            return 400, {"detail": "invalid request"}
        except manifest_access.ManifestCredentialInvalid:
            return 401, {"detail": "unauthorized"}
        except (manifest_access.ManifestNotFound, intake.QuestionNotFound):
            return 404, {"detail": "not found"}
        except intake.QuestionConflict:
            return 409, {"detail": "conflict"}
        except (
            intake.QuestionIntegrityError,
            manifest_access.ManifestIntegrityError,
        ):
            return 503, {"detail": "service unavailable"}
        except Exception:
            return 503, {"detail": "service unavailable"}

        try:
            question_id = getattr(result, "question_id", None)
            created = getattr(result, "created", None)
        except Exception:
            return 503, {"detail": "service unavailable"}
        if (
            type(question_id) is not str
            or not question_id
            or type(created) is not bool
        ):
            return 503, {"detail": "service unavailable"}
        return 200, {"question_id": question_id, "created": created}
    finally:
        _close_quietly(connection)


@router.post("/v1/questions")
async def post_question(request: Request) -> JSONResponse:
    """Accept one authenticated, bounded child question report."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_no_store(**{"WWW-Authenticate": "Bearer"}),
        )

    if any(True for _ in request.query_params.multi_items()):
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    try:
        body = await _read_limited_body(request)
    except _BodyTooLarge:
        return JSONResponse(
            status_code=413,
            content={"detail": "payload too large"},
            headers=_no_store(),
        )

    status_code, content = await run_in_threadpool(
        _submit_question_sync, token, body
    )
    headers = _no_store()
    if status_code == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
