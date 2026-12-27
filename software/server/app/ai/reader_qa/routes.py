"""Authenticated, bounded dynamic reader questions. No raw audio is accepted."""

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from contracts.reader_context import build_reader_context
from ...catalog import manifest_access
from ...catalog import manifest_routes
from ...devices import credentials
from ..provider.deepseek import DeepSeekError, DeepSeekTextProvider
from .dynamic_answer import answer_with_context
from .knowledge_export import export_knowledge

router = APIRouter()
MAX_BODY = 8192
MAX_READ_SEGMENTS = 64
_REQUIRED = {"profile_id", "pack_id", "segment_id", "read_segment_ids", "question_text"}
_OPTIONAL = {"assignment_id", "delivery_id"}


class Unauthorized(Exception):
    pass


class NotFound(Exception):
    pass


class Unavailable(Exception):
    pass


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError("invalid JSON constant")


def parse_request(raw):
    if len(raw) > MAX_BODY:
        raise ValueError("body too large")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("invalid JSON") from None
    if not isinstance(data, dict) or not _REQUIRED <= data.keys() or not data.keys() <= _REQUIRED | _OPTIONAL:
        raise ValueError("invalid fields")
    for key in ("profile_id", "pack_id", "segment_id", *_OPTIONAL):
        if key in data and not manifest_routes._valid_id(data[key]):
            raise ValueError("invalid identifier")
    if "assignment_id" in data and "delivery_id" in data:
        raise ValueError("conflicting sources")
    read = data["read_segment_ids"]
    if (not isinstance(read, list) or len(read) > MAX_READ_SEGMENTS
            or any(not manifest_routes._valid_id(sid) for sid in read) or len(set(read)) != len(read)):
        raise ValueError("invalid read segments")
    question = data["question_text"]
    if not isinstance(question, str) or not question.strip() or len(question) > 500 or "\x00" in question:
        raise ValueError("invalid question")
    try:
        question.encode("utf-8")
    except UnicodeError:
        raise ValueError("invalid question") from None
    return data


def load_authorized_context(token, data):
    """Revalidate device and pack rights and reconstruct text from the published pack."""
    connection = manifest_routes._open_connection()
    if connection is None:
        raise Unavailable()
    try:
        principal = credentials.authenticate_device(connection, token)
        if principal is None:
            raise Unauthorized()
        raw = manifest_access.read_published_manifest(connection, principal, pack_id=data["pack_id"],
            profile_id=data["profile_id"], assignment_id=data.get("assignment_id"),
            delivery_id=data.get("delivery_id"))
        manifest = json.loads(raw)
        return build_reader_context(manifest, current_segment_id=data["segment_id"],
            read_segment_ids=data["read_segment_ids"], question=data["question_text"])
    except manifest_access.ManifestCredentialInvalid:
        raise Unauthorized() from None
    except manifest_access.ManifestNotFound:
        raise NotFound() from None
    except (Unauthorized, NotFound):
        raise
    except (ValueError, TypeError, KeyError):
        raise ValueError("invalid context") from None
    except Exception:
        raise Unavailable() from None
    finally:
        manifest_routes._close_quietly(connection)


def make_provider():
    return DeepSeekTextProvider()


def _response(code, payload):
    return JSONResponse(status_code=code, content=payload, headers={"Cache-Control": "no-store"})


def load_authorized_knowledge(token, data):
    connection = manifest_routes._open_connection()
    if connection is None:
        raise Unavailable()
    try:
        with connection.transaction():
            principal = credentials.authenticate_device(connection, token)
            if principal is None:
                raise Unauthorized()
            raw = manifest_access.read_published_manifest(connection, principal, pack_id=data["pack_id"],
                profile_id=data["profile_id"], assignment_id=data.get("assignment_id"),
                delivery_id=data.get("delivery_id"))
            return export_knowledge(connection, data["pack_id"], json.loads(raw))
    except manifest_access.ManifestCredentialInvalid:
        raise Unauthorized() from None
    except manifest_access.ManifestNotFound:
        raise NotFound() from None
    except (Unauthorized, NotFound):
        raise
    except Exception:
        raise Unavailable() from None
    finally:
        manifest_routes._close_quietly(connection)


@router.post("/v1/reader/knowledge")
async def post_reader_knowledge(request: Request):
    token = manifest_routes._extract_bearer_token(request.headers.get("authorization"))
    if not manifest_routes._valid_token_shape(token):
        return _response(401, {"detail": "unauthorized"})
    if request.query_params:
        return _response(400, {"detail": "invalid request"})
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY:
            return _response(413, {"detail": "request too large"})
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_constant)
        if (not isinstance(data, dict) or not {"profile_id", "pack_id"} <= data.keys()
                or not data.keys() <= {"profile_id", "pack_id", "assignment_id", "delivery_id"}
                or {"assignment_id", "delivery_id"} <= data.keys()
                or any(not manifest_routes._valid_id(value) for value in data.values())):
            raise ValueError()
    except (ValueError, UnicodeError, RecursionError):
        return _response(400, {"detail": "invalid request"})
    try:
        result = await run_in_threadpool(load_authorized_knowledge, token, data)
        return _response(200, result)
    except Unauthorized:
        return _response(401, {"detail": "unauthorized"})
    except NotFound:
        return _response(404, {"detail": "not found"})
    except Unavailable:
        return _response(503, {"detail": "service unavailable"})


@router.post("/v1/reader/answer")
async def post_reader_answer(request: Request):
    token = manifest_routes._extract_bearer_token(request.headers.get("authorization"))
    if not manifest_routes._valid_token_shape(token):
        return _response(401, {"detail": "unauthorized"})
    if request.query_params:
        return _response(400, {"detail": "invalid request"})
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY:
            return _response(413, {"detail": "request too large"})
    try:
        data = parse_request(bytes(raw))
        context = await run_in_threadpool(load_authorized_context, token, data)
        try:
            async with make_provider() as provider:
                answer = await answer_with_context(context, provider)
        except DeepSeekError:
            return _response(200, {"status": "unavailable", "text": None, "citations": [], "elapsed_ms": 0})
        if answer.status == "answered":
            # Rights can change while the model is responding.
            current = await run_in_threadpool(load_authorized_context, token, data)
            if current != context:
                raise NotFound()
        payload = {"status": answer.status, "text": answer.text,
                   "citations": list(answer.citations), "elapsed_ms": answer.elapsed_ms}
        if answer.rewritten:
            payload["answer_kind"] = "grounded_rewrite"
        return _response(200, payload)
    except Unauthorized:
        return _response(401, {"detail": "unauthorized"})
    except NotFound:
        return _response(404, {"detail": "not found"})
    except ValueError:
        return _response(400, {"detail": "invalid request"})
    except Unavailable:
        return _response(503, {"detail": "service unavailable"})
