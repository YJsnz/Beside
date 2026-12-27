"""FAM-05 pairing challenge issuance HTTP endpoint.

``POST /v1/pairings`` accepts only a valid factory device bearer credential.
The device identity comes exclusively from that credential, never from the
request body or the public ``bootstrap_ref``.  Issuance locks the device,
requires it to be ready and unbound, and returns the short code and private
confirmation token once with no-store headers.  Secrets are never logged and
all failures use sanitized responses.

There is intentionally no public endpoint for provisioning/revoking factory
credentials or for claiming a code; those remain trusted internal functions.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..auth import sessions
from . import service

MAX_BODY_BYTES = 1024
DB_CONNECT_TIMEOUT_SECONDS = 2

router = APIRouter()


class _BodyTooLarge(Exception):
    """Internal sentinel for a request body exceeding MAX_BODY_BYTES."""


class _InvalidRequest(Exception):
    """Internal sentinel for malformed pairing request input."""


def authenticate_factory_device(conn, token):
    """Indirection around factory credential authentication for testability."""
    return service.authenticate_factory_credential(conn, token)


def issue_challenge(conn, device_id):
    """Indirection around challenge issuance for testability."""
    return service.issue_pairing_challenge(conn, device_id)


def authenticate_parent_session(conn, token):
    """Indirection around parent session authentication for testability."""
    return sessions.authenticate_session(conn, "parent", token)


def claim_pairing(conn, device_id, code, admin_member_id):
    """Indirection around service.claim_pairing_code for testability."""
    return service.claim_pairing_code(
        conn, device_id, code, admin_member_id
    )


def confirm_pairing(conn, device_id, challenge_id, confirmation_token):
    """Indirection around service.confirm_pairing_challenge for testability."""
    return service.confirm_pairing_challenge(
        conn, device_id, challenge_id, confirmation_token
    )


_BEARER_TOKEN_PATTERN = service._CONFIRMATION_TOKEN_PATTERN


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


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("non-standard JSON constant")


def _parse_pairing_request(body: bytes) -> None:
    """Allow an empty body or an empty JSON object; reject everything else."""
    if not body or not body.strip():
        return
    try:
        text = body.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise _InvalidRequest()
    if type(payload) is not dict or payload:
        raise _InvalidRequest()


def _parse_json_object(body: bytes) -> dict:
    if not body or not body.strip():
        raise _InvalidRequest()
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
    return payload


def _parse_claim_request(body: bytes):
    payload = _parse_json_object(body)
    if set(payload.keys()) != {"family_id", "device_id", "code"}:
        raise _InvalidRequest()
    try:
        family_id = service._require_id(payload["family_id"], "family_id")
        device_id = service._require_id(payload["device_id"], "device_id")
        code = service._require_short_code_input(payload["code"])
    except service.InvalidPairingInput:
        raise _InvalidRequest()
    return family_id, device_id, code


def _parse_confirm_request(body: bytes):
    payload = _parse_json_object(body)
    if set(payload.keys()) != {"confirmation_token"}:
        raise _InvalidRequest()
    try:
        confirmation_token = service.validate_confirmation_token(
            payload["confirmation_token"]
        )
    except service.InvalidPairingInput:
        raise _InvalidRequest()
    return confirmation_token


def _valid_bearer_token_shape(token: str | None) -> bool:
    if not isinstance(token, str) or len(token) != 43:
        return False
    return _BEARER_TOKEN_PATTERN.fullmatch(token) is not None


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


def _no_store(**extra: str) -> dict[str, str]:
    headers = {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
    }
    headers.update(extra)
    return headers


def _issue_sync(token: str):
    try:
        service.load_code_hmac_key()
    except service.PairingConfigurationError:
        return 503, {"detail": "service unavailable"}, _no_store()

    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, _no_store()
    try:
        try:
            with connection.transaction():
                try:
                    principal = authenticate_factory_device(connection, token)
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()
                if (
                    principal is None
                    or not isinstance(
                        getattr(principal, "device_id", None), str
                    )
                    or not principal.device_id
                ):
                    return (
                        401,
                        {"detail": "unauthorized"},
                        _no_store(**{"WWW-Authenticate": "Bearer"}),
                    )

                try:
                    challenge = issue_challenge(
                        connection, principal.device_id
                    )
                except service.PairingRateLimited as exc:
                    return (
                        429,
                        {"detail": "too many pairing requests"},
                        _no_store(**{"Retry-After": str(exc.retry_after)}),
                    )
                except service.DeviceNotPairable:
                    return (
                        409,
                        {"detail": "device not pairable"},
                        _no_store(),
                    )
                except service.InvalidPairingInput:
                    return 400, {"detail": "invalid request"}, _no_store()
                except service.PairingConfigurationError:
                    return 503, {"detail": "service unavailable"}, _no_store()
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()

                expires_at = getattr(challenge, "expires_at", None)
                expires_text = (
                    expires_at.isoformat()
                    if hasattr(expires_at, "isoformat")
                    else None
                )
                return (
                    201,
                    {
                        "challenge_id": challenge.challenge_id,
                        "code": challenge.code,
                        "expires_at": expires_text,
                        "confirmation_token": challenge.confirmation_token,
                    },
                    _no_store(),
                )
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
    finally:
        _close_quietly(connection)


@router.post("/v1/pairings")
async def post_pairing(request: Request) -> JSONResponse:
    """Issue a short-lived pairing challenge to an authenticated device."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_no_store(**{"WWW-Authenticate": "Bearer"}),
        )

    try:
        service.load_code_hmac_key()
    except service.PairingConfigurationError:
        return JSONResponse(
            status_code=503,
            content={"detail": "service unavailable"},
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

    try:
        _parse_pairing_request(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    status_code, content, headers = await run_in_threadpool(
        _issue_sync, token
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


def _locked_parent_session(connection, token: str, principal):
    """Lock account then session and revalidate with wall-clock time."""

    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    account_id = getattr(principal, "account_id", None)
    expected_session_id = getattr(principal, "session_id", None)
    if type(account_id) is not str or not account_id:
        return None

    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT id, disabled_at
            FROM accounts
            WHERE id = %s
            FOR SHARE
            """,
            (account_id,),
        )
        account_row = cur.fetchone()
        if account_row is None:
            return None

        cur.execute(
            """
            SELECT id,
                   account_id,
                   application,
                   expires_at,
                   revoked_at,
                   password_credential_id,
                   token_digest
            FROM app_sessions
            WHERE token_digest = %s
              AND account_id = %s
              AND application = 'parent'
            FOR SHARE
            """,
            (digest, account_id),
        )
        session_row = cur.fetchone()
        if session_row is None:
            return None

        (
            session_id,
            session_account_id,
            application,
            expires_at,
            revoked_at,
            password_credential_id,
            stored_digest,
        ) = session_row

        cur.execute("SELECT clock_timestamp()")
        db_now = cur.fetchone()[0]

        cur.execute(
            """
            SELECT 1
            FROM account_password_credentials
            WHERE id = %s
              AND account_id = %s
              AND retired_at IS NULL
            """,
            (password_credential_id, account_id),
        )
        credential_row = cur.fetchone()

    if not isinstance(stored_digest, str):
        return None
    if not hmac.compare_digest(stored_digest, digest):
        return None
    if account_row[1] is not None:
        return None
    if revoked_at is not None or expires_at <= db_now:
        return None
    if application != "parent" or session_account_id != account_id:
        return None
    if expected_session_id is not None and session_id != expected_session_id:
        return None
    if credential_row is None:
        return None
    return sessions.AppSessionPrincipal(
        session_id=session_id,
        account_id=account_id,
        application="parent",
        expires_at=expires_at,
    )


def _resolve_family_admin(connection, account_id: str, family_id: str):
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT fm.id
            FROM family_members AS fm
            JOIN accounts AS a
              ON a.id = fm.account_id
            JOIN families AS f
              ON f.id = fm.family_id
            WHERE fm.family_id = %s
              AND fm.account_id = %s
              AND fm.is_admin = true
              AND fm.ended_at IS NULL
              AND a.disabled_at IS NULL
            LIMIT 1
            """,
            (family_id, account_id),
        )
        row = cur.fetchone()
    return row[0] if row is not None else None


def _unauthorized_no_store(include_challenge: bool = True):
    extra = {"WWW-Authenticate": "Bearer"} if include_challenge else {}
    return 401, {"detail": "unauthorized"}, _no_store(**extra)


def _claim_sync(token: str, family_id: str, device_id: str, code: str):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, _no_store()
    try:
        try:
            with connection.transaction():
                try:
                    principal = authenticate_parent_session(connection, token)
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()
                if (
                    principal is None
                    or getattr(principal, "application", None) != "parent"
                    or not isinstance(
                        getattr(principal, "account_id", None), str
                    )
                    or not principal.account_id
                ):
                    return _unauthorized_no_store()

                try:
                    locked_principal = _locked_parent_session(
                        connection, token, principal
                    )
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()
                if locked_principal is None:
                    return _unauthorized_no_store()

                try:
                    admin_member_id = _resolve_family_admin(
                        connection,
                        locked_principal.account_id,
                        family_id,
                    )
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()
                if admin_member_id is None:
                    return 403, {"detail": "forbidden"}, _no_store()

                try:
                    result = claim_pairing(
                        connection,
                        device_id,
                        code,
                        admin_member_id,
                    )
                except service.InvalidPairingInput:
                    return 400, {"detail": "invalid request"}, _no_store()
                except service.InvalidFamilyAdmin:
                    return 403, {"detail": "forbidden"}, _no_store()
                except service.InvalidPairingCode:
                    # Failure counter was updated in the service savepoint.
                    # Returning normally here commits it with the outer
                    # transaction even though the request is reported failed.
                    return (
                        400,
                        {"detail": "invalid pairing code"},
                        _no_store(),
                    )
                except service.PairingChallengeAlreadyClaimed:
                    return (
                        409,
                        {"detail": "pairing already claimed"},
                        _no_store(),
                    )
                except service.PairingChallengeExpired:
                    return 409, {"detail": "pairing expired"}, _no_store()
                except service.PairingChallengeExhausted:
                    return 409, {"detail": "pairing exhausted"}, _no_store()
                except service.PairingChallengeInvalidated:
                    return 409, {"detail": "pairing invalidated"}, _no_store()
                except service.PairingChallengeNotFound:
                    return 404, {"detail": "not found"}, _no_store()
                except service.DeviceNotPairable:
                    return (
                        409,
                        {"detail": "device not pairable"},
                        _no_store(),
                    )
                except service.PairingConfigurationError:
                    return 503, {"detail": "service unavailable"}, _no_store()
                except service.PairingError:
                    return 409, {"detail": "pairing unavailable"}, _no_store()
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()

                return (
                    200,
                    {
                        "challenge_id": result.challenge_id,
                        "device_id": result.device_id,
                        "family_id": result.family_id,
                        "admin_member_id": result.admin_member_id,
                        "claimed_by": result.claimed_by,
                    },
                    _no_store(),
                )
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
    finally:
        _close_quietly(connection)


def _confirm_sync(token: str, challenge_id: str, confirmation_token: str):
    connection = _open_connection()
    if connection is None:
        return 503, {"detail": "service unavailable"}, _no_store()
    try:
        try:
            with connection.transaction():
                try:
                    principal = authenticate_factory_device(connection, token)
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()
                if (
                    principal is None
                    or not isinstance(
                        getattr(principal, "device_id", None), str
                    )
                    or not principal.device_id
                ):
                    return _unauthorized_no_store()

                try:
                    result = confirm_pairing(
                        connection,
                        principal.device_id,
                        challenge_id,
                        confirmation_token,
                    )
                except service.InvalidPairingInput:
                    return 400, {"detail": "invalid request"}, _no_store()
                except service.PairingChallengeNotFound:
                    return 404, {"detail": "not found"}, _no_store()
                except service.InvalidFamilyAdmin:
                    return 403, {"detail": "forbidden"}, _no_store()
                except service.PairingChallengeNotClaimed:
                    return (
                        409,
                        {"detail": "pairing not claimed"},
                        _no_store(),
                    )
                except service.InvalidConfirmationToken:
                    return (
                        401,
                        {"detail": "unauthorized"},
                        _no_store(),
                    )
                except service.PairingChallengeInvalidated:
                    return 409, {"detail": "pairing invalidated"}, _no_store()
                except service.PairingChallengeExhausted:
                    return 409, {"detail": "pairing exhausted"}, _no_store()
                except service.PairingChallengeExpired:
                    return 409, {"detail": "pairing expired"}, _no_store()
                except service.PairingConfirmationUnavailable:
                    return (
                        409,
                        {"detail": "pairing confirmation unavailable"},
                        _no_store(),
                    )
                except service.DeviceNotPairable:
                    return (
                        409,
                        {"detail": "device not pairable"},
                        _no_store(),
                    )
                except service.PairingConfigurationError:
                    return 503, {"detail": "service unavailable"}, _no_store()
                except service.PairingError:
                    return 409, {"detail": "pairing unavailable"}, _no_store()
                except Exception:
                    return 503, {"detail": "service unavailable"}, _no_store()

                return (
                    200,
                    {
                        "challenge_id": result.challenge_id,
                        "device_id": result.device_id,
                        "family_id": result.family_id,
                        "binding_id": result.binding_id,
                        "credential_id": result.credential_id,
                        "device_token": result.device_token,
                        "expires_at": result.expires_at.isoformat(),
                    },
                    _no_store(),
                )
        except Exception:
            return 503, {"detail": "service unavailable"}, _no_store()
    finally:
        _close_quietly(connection)


@router.post("/v1/pairings/claim")
async def post_pairing_claim(request: Request) -> JSONResponse:
    """Claim a live pairing challenge as a parent family administrator."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None or not _valid_bearer_token_shape(token):
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_no_store(**{"WWW-Authenticate": "Bearer"}),
        )

    try:
        service.load_code_hmac_key()
    except service.PairingConfigurationError:
        return JSONResponse(
            status_code=503,
            content={"detail": "service unavailable"},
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

    try:
        family_id, device_id, code = _parse_claim_request(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    status_code, content, headers = await run_in_threadpool(
        _claim_sync, token, family_id, device_id, code
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )


@router.post("/v1/pairings/{challenge_id}/confirm")
async def post_pairing_confirm(
    challenge_id: str,
    request: Request,
) -> JSONResponse:
    """Confirm a claimed pairing on the device and issue its credential."""
    token = _extract_bearer_token(request.headers.get("authorization"))
    if token is None or not _valid_bearer_token_shape(token):
        return JSONResponse(
            status_code=401,
            content={"detail": "unauthorized"},
            headers=_no_store(**{"WWW-Authenticate": "Bearer"}),
        )

    try:
        challenge_id = service._require_id(challenge_id, "challenge_id")
    except service.InvalidPairingInput:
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

    try:
        confirmation_token = _parse_confirm_request(body)
    except _InvalidRequest:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid request"},
            headers=_no_store(),
        )

    status_code, content, headers = await run_in_threadpool(
        _confirm_sync, token, challenge_id, confirmation_token
    )
    return JSONResponse(
        status_code=status_code,
        content=content,
        headers=headers,
    )
