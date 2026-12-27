"""FAM-05 trusted factory credential provisioning for existing devices.

These are internal server-side operations, not public HTTP endpoints.  Raw
factory bearer tokens are returned exactly once by :func:`issue_factory_credential`;
only their SHA-256 digest is persisted.  ``devices.bootstrap_ref`` is a public
device identifier and is never accepted or looked up as a credential secret.

All operations participate in a PostgreSQL transaction.  If the supplied
connection is not already in a transaction, the operation runs in its own
transaction and commits on success.  If the caller has already opened a
transaction, the operation is scoped by a savepoint and the caller retains
commit/rollback control.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import NamedTuple

from psycopg.rows import dict_row

_TOKEN_BYTES = 32
_TOKEN_LENGTH = 43
_MAX_TOKEN_LENGTH = 1024
# secrets.token_urlsafe(32) yields 43 unpadded base64url characters.
_TOKEN_PATTERN = re.compile(
    rf"[A-Za-z0-9_-]{{{_TOKEN_LENGTH}}}\Z", re.ASCII
)
_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)


class FactoryCredentialError(ValueError):
    """Raised when factory credential provisioning or revocation input is invalid."""


class FactoryPrincipal(NamedTuple):
    """Immutable authenticated factory-device principal."""

    device_id: str
    credential_id: str


def _require_id(value: object, name: str) -> str:
    if type(value) is not str:
        raise FactoryCredentialError(f"{name} must be a string")
    if _SAFE_ID.fullmatch(value) is None:
        raise FactoryCredentialError(f"{name} is invalid")
    return value


def _require_expires_at(expires_at: object) -> datetime | None:
    if expires_at is None:
        return None
    if not isinstance(expires_at, datetime):
        raise FactoryCredentialError("expires_at must be a datetime")
    if expires_at.tzinfo is None or expires_at.utcoffset() is None:
        raise FactoryCredentialError("expires_at must be timezone-aware")
    if expires_at <= datetime.now(timezone.utc):
        raise FactoryCredentialError("expires_at must be in the future")
    return expires_at


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_factory_credential(
    conn,
    device_id: object,
    expires_at: datetime | None = None,
) -> str:
    """Issue a random factory bearer credential for an existing device.

    The raw token is returned exactly once; only its SHA-256 digest is stored.
    The device row is locked while the credential is created so provisioning
    serializes with concurrent device state changes.  Provisioning does not use
    or trust ``devices.bootstrap_ref`` as a secret.
    """

    device_id = _require_id(device_id, "device_id")
    expires_at = _require_expires_at(expires_at)

    credential_id = str(uuid.uuid4())
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    digest = _token_digest(token)

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM devices
                WHERE id = %s
                FOR SHARE
                """,
                (device_id,),
            )
            if cur.fetchone() is None:
                raise FactoryCredentialError("device not found")

            # Recheck expiry against the real wall clock once the device lock
            # is held; the pre-lock Python check may be stale after a lock
            # wait, and now() would be transaction-start time.
            cur.execute("SELECT clock_timestamp() AS db_now")
            db_now = cur.fetchone()[0]
            if expires_at is not None and expires_at <= db_now:
                raise FactoryCredentialError(
                    "expires_at must be in the future"
                )

            cur.execute(
                """
                INSERT INTO device_factory_credentials
                    (id, device_id, token_digest, issued_at, expires_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (credential_id, device_id, digest, db_now, expires_at),
            )

    return token


def revoke_factory_credential(conn, credential_id: object) -> bool:
    """Revoke one factory credential by its opaque credential id.

    Returns True only when this call revoked a currently active credential.
    The raw bearer token is deliberately not accepted for revocation.
    """

    credential_id = _require_id(credential_id, "credential_id")

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE device_factory_credentials
                SET revoked_at = clock_timestamp()
                WHERE id = %s
                  AND revoked_at IS NULL
                """,
                (credential_id,),
            )
            return cur.rowcount == 1


def revoke_device_factory_credentials(conn, device_id: object) -> int:
    """Revoke every active factory credential for one device.

    Returns the number of credentials revoked by this call.
    """

    device_id = _require_id(device_id, "device_id")

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE device_factory_credentials
                SET revoked_at = clock_timestamp()
                WHERE device_id = %s
                  AND revoked_at IS NULL
                """,
                (device_id,),
            )
            return int(cur.rowcount)


def authenticate_factory_credential(
    conn, token: object
) -> FactoryPrincipal | None:
    """Authenticate a raw factory bearer credential.

    Returns an immutable principal only when the credential exists, is not
    revoked, and is not expired.  Any other input or state returns None.
    ``devices.bootstrap_ref`` is never consulted.
    """

    if not isinstance(token, str):
        return None
    if len(token) > _MAX_TOKEN_LENGTH:
        return None
    if _TOKEN_PATTERN.fullmatch(token) is None:
        return None

    digest = _token_digest(token)

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT c.id AS credential_id,
                       c.device_id,
                       c.token_digest,
                       c.expires_at
                FROM device_factory_credentials AS c
                JOIN devices AS d
                  ON d.id = c.device_id
                WHERE c.token_digest = %s
                  AND c.revoked_at IS NULL
                FOR SHARE OF c
                """,
                (digest,),
            )
            row = cur.fetchone()
            if row is not None:
                # Check expiry only after the credential row lock is held and
                # against the real wall clock; now() is pinned to transaction
                # start and can accept a credential that expired while the
                # transaction or lock wait was pending.
                cur.execute("SELECT clock_timestamp() AS db_now")
                db_now = cur.fetchone()["db_now"]
                expires_at = row["expires_at"]
                if expires_at is not None and expires_at <= db_now:
                    row = None

    if row is None:
        return None
    if not isinstance(row["token_digest"], str):
        return None
    if not hmac.compare_digest(row["token_digest"], digest):
        return None

    return FactoryPrincipal(
        device_id=row["device_id"],
        credential_id=row["credential_id"],
    )


# Internal aliases for readability at call sites.
issue_device_factory_credential = issue_factory_credential
provision_factory_credential = issue_factory_credential
create_factory_credential = issue_factory_credential
revoke_device_factory_credential = revoke_factory_credential
authenticate_device_factory_credential = authenticate_factory_credential
