"""FAM-01 local account login and application session lifecycle.

Sessions are bound to one application audience (parent or teacher).  Raw
session tokens are returned once by :func:`login`; only their SHA-256 digest is
stored.  Every authentication query rechecks the account's disabled state, the
session's expiry/revocation state and that the password credential used to log
in is still current, so account disable, logout and password rotation all
invalidate sessions immediately.  Login never grants family or classroom role
permissions.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
import uuid
from datetime import datetime, timedelta
from typing import NamedTuple

from psycopg.rows import dict_row

from . import passwords

APPLICATIONS = ("parent", "teacher")
SESSION_TOKEN_BYTES = 32
SESSION_TOKEN_LENGTH = 43
MAX_TOKEN_LENGTH = 1024
# secrets.token_urlsafe(32) yields 43 unpadded base64url characters.
_TOKEN_PATTERN = re.compile(
    rf"[A-Za-z0-9_-]{{{SESSION_TOKEN_LENGTH}}}\Z", re.ASCII
)
SESSION_TTL_SECONDS = 12 * 60 * 60

MAX_LOGIN_FAILURES = 5
LOGIN_FAILURE_WINDOW_SECONDS = 15 * 60
LOGIN_LOCKOUT_SECONDS = 15 * 60


class InvalidCredentials(Exception):
    """Generic authentication failure for unknown/wrong/disabled credentials."""


class LoginRateLimited(Exception):
    """Raised when a login key is temporarily locked after repeated failures."""

    def __init__(self, retry_after: int) -> None:
        retry_after = int(retry_after)
        self.retry_after = retry_after if retry_after > 0 else 1
        super().__init__("too many login attempts")


class SessionToken(NamedTuple):
    """Result of a successful login."""

    token: str
    session_id: str
    application: str
    expires_at: datetime


class AppSessionPrincipal(NamedTuple):
    """Immutable authenticated application session principal."""

    session_id: str
    account_id: str
    application: str
    expires_at: datetime


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _login_key(application: str, auth_subject: str) -> str:
    material = (
        "login\x00" + application + "\x00" + auth_subject
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _require_application(application: object) -> str:
    if application not in APPLICATIONS:
        raise ValueError("invalid application")
    return application


def _validate_login_input(auth_subject: object, password: object) -> tuple[str, str]:
    if not isinstance(auth_subject, str):
        raise ValueError("auth_subject must be a string")
    if not isinstance(password, str):
        raise ValueError("password must be a string")
    if "\x00" in auth_subject:
        raise ValueError("auth_subject contains invalid characters")
    if len(auth_subject) > passwords.MAX_AUTH_SUBJECT_LENGTH:
        raise ValueError("auth_subject is too long")
    try:
        auth_subject.encode("utf-8")
        password_bytes = password.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("credentials are not valid UTF-8") from exc
    if len(password_bytes) > passwords.MAX_PASSWORD_BYTES:
        raise ValueError("password is too long")
    return auth_subject, password


def login(
    conn,
    application: str,
    auth_subject: object,
    password: object,
) -> SessionToken:
    """Authenticate an existing account and issue an application session.

    Unknown accounts, accounts without credentials, wrong passwords and
    disabled accounts all produce the same :class:`InvalidCredentials` failure
    and consume one PBKDF2 verification.  Failed attempts are counted in the
    same transaction that owns the login key row so concurrent failures cannot
    bypass the limit.
    """
    application = _require_application(application)
    auth_subject, password = _validate_login_input(auth_subject, password)
    login_key = _login_key(application, auth_subject)
    outcome = None

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                INSERT INTO auth_login_attempts (login_key)
                VALUES (%s)
                ON CONFLICT (login_key) DO NOTHING
                """,
                (login_key,),
            )
            cur.execute(
                """
                SELECT failure_count,
                       window_started_at,
                       locked_until,
                       now() AS db_now
                FROM auth_login_attempts
                WHERE login_key = %s
                FOR UPDATE
                """,
                (login_key,),
            )
            attempt = cur.fetchone()

            if (
                attempt is not None
                and attempt["locked_until"] is not None
                and attempt["locked_until"] > attempt["db_now"]
            ):
                retry_after = max(
                    1,
                    math.ceil(
                        (attempt["locked_until"] - attempt["db_now"]).total_seconds()
                    ),
                )
                outcome = ("rate_limited", retry_after)
            else:
                # Lock the account row before reading its credential snapshot.
                # This serializes login with account disable and password
                # rotation so a session can never be inserted between the
                # disable trigger's revocation and the disable commit.
                cur.execute(
                    """
                    SELECT id AS account_id,
                           disabled_at
                    FROM accounts
                    WHERE auth_subject = %s
                    FOR UPDATE
                    """,
                    (auth_subject,),
                )
                account = cur.fetchone()

                credential = None
                credential_id = None
                if account is not None:
                    cur.execute(
                        """
                        SELECT id AS credential_id,
                               algorithm,
                               iterations,
                               salt,
                               password_digest
                        FROM account_password_credentials
                        WHERE account_id = %s
                          AND retired_at IS NULL
                        """,
                        (account["account_id"],),
                    )
                    credential_row = cur.fetchone()
                    if credential_row is not None:
                        credential_id = credential_row["credential_id"]
                        credential = passwords.PasswordHash(
                            algorithm=credential_row["algorithm"],
                            iterations=credential_row["iterations"],
                            salt=bytes(credential_row["salt"]),
                            password_digest=bytes(
                                credential_row["password_digest"]
                            ),
                        )

                if credential is None:
                    passwords.verify_dummy_password(password)
                    verified = False
                else:
                    verified = passwords.verify_password(password, credential)

                if (
                    verified
                    and account is not None
                    and account["disabled_at"] is None
                    and credential is not None
                ):
                    token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
                    digest = _token_digest(token)
                    session_id = str(uuid.uuid4())
                    cur.execute(
                        """
                        INSERT INTO app_sessions
                            (id, account_id, password_credential_id,
                             application, token_digest, issued_at, expires_at)
                        VALUES
                            (%s, %s, %s, %s, %s, now(),
                             now() + make_interval(
                                 secs => %s::double precision))
                        RETURNING expires_at
                        """,
                        (
                            session_id,
                            account["account_id"],
                            credential_id,
                            application,
                            digest,
                            SESSION_TTL_SECONDS,
                        ),
                    )
                    session_row = cur.fetchone()
                    cur.execute(
                        """
                        DELETE FROM auth_login_attempts
                        WHERE login_key = %s
                        """,
                        (login_key,),
                    )
                    outcome = (
                        "ok",
                        token,
                        session_id,
                        session_row["expires_at"],
                    )
                else:
                    if attempt is None:
                        failure_count = 1
                        window_started_at = None
                        locked_until = None
                        db_now = None
                    else:
                        failure_count = int(attempt["failure_count"])
                        window_started_at = attempt["window_started_at"]
                        locked_until = attempt["locked_until"]
                        db_now = attempt["db_now"]

                    if db_now is None:
                        cur.execute("SELECT now() AS db_now")
                        db_now = cur.fetchone()["db_now"]

                    should_reset = (
                        window_started_at is not None
                        and window_started_at
                        <= db_now
                        - timedelta(seconds=LOGIN_FAILURE_WINDOW_SECONDS)
                    ) or (
                        locked_until is not None and locked_until <= db_now
                    )
                    if should_reset:
                        new_failure_count = 1
                        new_window_started_at = db_now
                    else:
                        new_failure_count = failure_count + 1
                        new_window_started_at = (
                            window_started_at
                            if window_started_at is not None
                            else db_now
                        )
                    new_locked_until = (
                        db_now + timedelta(seconds=LOGIN_LOCKOUT_SECONDS)
                        if new_failure_count >= MAX_LOGIN_FAILURES
                        else None
                    )
                    cur.execute(
                        """
                        UPDATE auth_login_attempts
                        SET failure_count = %s,
                            window_started_at = %s,
                            locked_until = %s,
                            updated_at = now()
                        WHERE login_key = %s
                        """,
                        (
                            new_failure_count,
                            new_window_started_at,
                            new_locked_until,
                            login_key,
                        ),
                    )
                    outcome = ("invalid",)

    if outcome is None:
        raise RuntimeError("login produced no outcome")
    if outcome[0] == "ok":
        return SessionToken(
            token=outcome[1],
            session_id=outcome[2],
            application=application,
            expires_at=outcome[3],
        )
    if outcome[0] == "rate_limited":
        raise LoginRateLimited(outcome[1])
    raise InvalidCredentials()


def authenticate_session(
    conn,
    application: str,
    token: object,
) -> AppSessionPrincipal | None:
    """Authenticate a raw session token for one application audience.

    Rechecks account disabled state, session expiry/revocation and current
    password credential on every call.  Any malformed input or inactive state
    returns None.
    """
    if application not in APPLICATIONS:
        return None
    if not isinstance(token, str):
        return None
    if len(token) > MAX_TOKEN_LENGTH:
        return None
    if _TOKEN_PATTERN.fullmatch(token) is None:
        return None

    digest = _token_digest(token)

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT s.id AS session_id,
                       s.account_id,
                       s.application,
                       s.expires_at,
                       s.token_digest
                FROM app_sessions AS s
                JOIN accounts AS a
                  ON a.id = s.account_id
                JOIN account_password_credentials AS c
                  ON c.id = s.password_credential_id
                 AND c.account_id = s.account_id
                WHERE s.token_digest = %s
                  AND s.application = %s
                  AND s.revoked_at IS NULL
                  AND s.expires_at > now()
                  AND a.disabled_at IS NULL
                  AND c.retired_at IS NULL
                """,
                (digest, application),
            )
            row = cur.fetchone()

    if row is None:
        return None
    if not isinstance(row["token_digest"], str):
        return None
    if not hmac.compare_digest(row["token_digest"], digest):
        return None

    return AppSessionPrincipal(
        session_id=row["session_id"],
        account_id=row["account_id"],
        application=row["application"],
        expires_at=row["expires_at"],
    )


def revoke_session(conn, application: str, token: object) -> bool:
    """Revoke an active session for one application audience.

    Returns True only when this call revoked a currently active session for the
    matching application.  A token from another audience, an expired session or
    an already revoked session returns False without affecting other sessions.
    """
    if application not in APPLICATIONS:
        return False
    if not isinstance(token, str):
        return False
    if len(token) > MAX_TOKEN_LENGTH:
        return False
    if _TOKEN_PATTERN.fullmatch(token) is None:
        return False

    digest = _token_digest(token)

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE app_sessions AS s
                SET revoked_at = now()
                WHERE s.token_digest = %s
                  AND s.application = %s
                  AND s.revoked_at IS NULL
                  AND s.expires_at > now()
                  AND EXISTS (
                      SELECT 1
                      FROM accounts AS a
                      WHERE a.id = s.account_id
                        AND a.disabled_at IS NULL
                  )
                  AND EXISTS (
                      SELECT 1
                      FROM account_password_credentials AS c
                      WHERE c.id = s.password_credential_id
                        AND c.account_id = s.account_id
                        AND c.retired_at IS NULL
                  )
                """,
                (digest, application),
            )
            return cur.rowcount == 1


# Internal aliases for readability at call sites.
login_account = login
authenticate_app_session = authenticate_session
logout = revoke_session
