"""SYNC-08 device credentials.

Internal, trusted provisioning only. Raw bearer tokens are returned exactly
once by ``issue_device_credential``; only their SHA-256 digest is persisted.
No raw token is ever logged or written to the database.

All operations participate in a PostgreSQL transaction. If the supplied
connection is not already in a transaction, the operation runs in its own
transaction and commits on success (whether or not the connection is in
autocommit mode). If the caller has already opened a transaction, the
operation is scoped by a savepoint and the caller retains commit/rollback
control.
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


class DeviceCredentialError(ValueError):
    """Raised when credential provisioning or revocation input is invalid."""


class DevicePrincipal(NamedTuple):
    """Immutable authenticated device principal."""

    device_id: str
    binding_id: str
    credential_id: str


def _require_id(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise DeviceCredentialError(f"{name} must be a string")
    if not value or not value.strip():
        raise DeviceCredentialError(f"{name} must be non-empty")
    if "\x00" in value:
        raise DeviceCredentialError(f"{name} contains invalid characters")
    return value


def _require_expires_at(expires_at: object) -> datetime:
    if not isinstance(expires_at, datetime):
        raise DeviceCredentialError("expires_at must be a datetime")
    if expires_at.tzinfo is None or expires_at.utcoffset() is None:
        raise DeviceCredentialError("expires_at must be timezone-aware")
    if expires_at <= datetime.now(timezone.utc):
        raise DeviceCredentialError("expires_at must be in the future")
    return expires_at


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_device_credential(
    conn,
    device_id: str,
    binding_id: str,
    *,
    expires_at: datetime,
) -> str:
    """Issue a new credential for an active binding on a ready device.

    Both the binding row and its device row are locked while the credential is
    created and the ready state is validated, so issuance is serialized with
    concurrent unlinking or device state changes. Returns the raw token once;
    only its SHA-256 digest is stored.
    """

    device_id = _require_id(device_id, "device_id")
    binding_id = _require_id(binding_id, "binding_id")
    expires_at = _require_expires_at(expires_at)

    credential_id = str(uuid.uuid4())
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    digest = _token_digest(token)

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT b.device_id,
                       b.ended_at,
                       d.state
                FROM device_bindings AS b
                JOIN devices AS d ON d.id = b.device_id
                WHERE b.id = %s
                FOR UPDATE OF b, d
                """,
                (binding_id,),
            )
            binding = cur.fetchone()

            if binding is None:
                raise DeviceCredentialError("binding not found")
            if binding["device_id"] != device_id:
                raise DeviceCredentialError("binding does not belong to device")
            if binding["ended_at"] is not None:
                raise DeviceCredentialError("binding is not active")
            if binding["state"] != "ready":
                raise DeviceCredentialError("device is not ready")

            cur.execute(
                """
                INSERT INTO device_credentials
                    (id, device_id, binding_id, token_digest, expires_at)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (credential_id, device_id, binding_id, digest, expires_at),
            )

    return token


def revoke_device_credential(conn, credential_id: str) -> bool:
    """Revoke a credential by its opaque credential id.

    Returns True if this call revoked an active credential and False if the id
    is unknown or was already revoked. The raw token is deliberately not an
    accepted identifier for revocation.
    """

    credential_id = _require_id(credential_id, "credential_id")

    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE device_credentials
                SET revoked_at = now()
                WHERE id = %s
                  AND revoked_at IS NULL
                """,
                (credential_id,),
            )
            revoked = cur.rowcount == 1

    return revoked


def authenticate_device(conn, token: object) -> DevicePrincipal | None:
    """Authenticate a raw device credential.

    Returns an immutable principal only when the credential exists, is not
    revoked, is not expired, its binding is active and belongs to the same
    device, and that device is ready. Any other input or state returns None.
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
                       c.binding_id,
                       c.token_digest
                FROM device_credentials AS c
                JOIN device_bindings AS b
                  ON b.id = c.binding_id
                 AND b.device_id = c.device_id
                JOIN devices AS d
                  ON d.id = c.device_id
                WHERE c.token_digest = %s
                  AND c.revoked_at IS NULL
                  AND c.expires_at > now()
                  AND b.ended_at IS NULL
                  AND d.state = 'ready'
                """,
                (digest,),
            )
            row = cur.fetchone()

    if row is None:
        return None
    if not isinstance(row["token_digest"], str):
        return None
    if not hmac.compare_digest(row["token_digest"], digest):
        return None

    return DevicePrincipal(
        device_id=row["device_id"],
        binding_id=row["binding_id"],
        credential_id=row["credential_id"],
    )
