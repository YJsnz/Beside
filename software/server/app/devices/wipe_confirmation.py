"""PAIR-04 durable device wipe confirmation service.

A factory device confirms that it completed the local wipe for one exact ended
binding.  The caller authenticates the factory bearer credential before calling
this service; inside one transaction this service locks the device first, then
rechecks the factory credential with a shared row lock and the database wall
clock, then locks the exact wipe request and binding in a compatible order.

A fresh confirmation requires the device to be ``wipe_pending``, the request to
be pending for this device and binding, the exact binding to have ended, and no
active binding for the device.  It atomically marks the request confirmed and
the device ``ready``.  An already confirmed request is an idempotent historical
success that never changes the device, even when a later binding or wipe
exists.
"""

from __future__ import annotations

from typing import NamedTuple

from psycopg.rows import dict_row

from . import profiles
from .profiles import InvalidProfileInput

READY = "ready"
WIPE_PENDING = "wipe_pending"


class WipeConfirmationError(Exception):
    """Base class for sanitized device wipe confirmation failures."""


class InvalidWipeInput(WipeConfirmationError, ValueError):
    """Raised when wipe confirmation input fails strict identifier validation."""


class WipeUnauthorized(WipeConfirmationError):
    """Raised when the factory credential is missing, revoked or expired."""


class WipeNotFound(WipeConfirmationError):
    """Raised when the request/binding is missing or belongs to another device."""


class WipeConflict(WipeConfirmationError):
    """Raised when the device/binding/request is not in a confirmable state."""


class WipeConfirmationResult(NamedTuple):
    """Successful confirmation result reported by the HTTP route."""

    binding_id: str
    device_id: str
    requested_at: object
    confirmed_at: object
    state: str = READY
    replayed: bool = False


def _require_id(value: object, field: str) -> str:
    try:
        return profiles.validate_id(value, field=field)
    except InvalidProfileInput:
        raise InvalidWipeInput(f"{field} is invalid") from None


def confirm_device_wipe(
    conn,
    device_id: object,
    credential_id: object,
    binding_id: object,
) -> WipeConfirmationResult:
    """Confirm cleanup for one exact binding/request pair.

    Lock order is device (exclusive), factory credential (shared), wipe request
    (exclusive), then binding (shared).  The device lock serializes with
    unbinding and pairing/binding creation; the credential lock plus fresh
    wall-clock read detects revocation/expiry that happened before or while
    waiting on the device lock.
    """

    device_id = _require_id(device_id, "device_id")
    credential_id = _require_id(credential_id, "credential_id")
    binding_id = _require_id(binding_id, "binding_id")

    result: WipeConfirmationResult | None = None

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            # Lock order: device first, matching unbind and binding creation.
            cur.execute(
                """
                SELECT id, state
                FROM devices
                WHERE id = %s
                FOR UPDATE
                """,
                (device_id,),
            )
            device = cur.fetchone()
            if device is None:
                raise WipeNotFound()

            # Recheck the factory credential while holding a shared row lock,
            # then read the actual database wall clock after the lock.
            cur.execute(
                """
                SELECT id, device_id, expires_at, revoked_at
                FROM device_factory_credentials
                WHERE id = %s
                  AND device_id = %s
                FOR SHARE
                """,
                (credential_id, device_id),
            )
            credential = cur.fetchone()
            if (
                credential is None
                or credential["device_id"] != device_id
                or credential["revoked_at"] is not None
            ):
                raise WipeUnauthorized()

            cur.execute("SELECT clock_timestamp() AS db_now")
            credential_now = cur.fetchone()["db_now"]
            expires_at = credential["expires_at"]
            if expires_at is not None and expires_at <= credential_now:
                raise WipeUnauthorized()

            # Lock the exact request belonging to this device, then the exact
            # binding.  A request owned by another device is indistinguishable
            # from a missing request (404).
            cur.execute(
                """
                SELECT binding_id, device_id, requested_at, confirmed_at
                FROM device_wipe_requests
                WHERE binding_id = %s
                  AND device_id = %s
                FOR UPDATE
                """,
                (binding_id, device_id),
            )
            request = cur.fetchone()
            if request is None:
                raise WipeNotFound()

            cur.execute(
                """
                SELECT id, device_id, ended_at
                FROM device_bindings
                WHERE id = %s
                  AND device_id = %s
                FOR SHARE
                """,
                (binding_id, device_id),
            )
            binding = cur.fetchone()
            if (
                binding is None
                or binding["id"] != request["binding_id"]
                or binding["device_id"] != request["device_id"]
                or request["device_id"] != device_id
                or request["binding_id"] != binding_id
            ):
                raise WipeNotFound()
            if binding["ended_at"] is None:
                raise WipeConflict()

            if request["confirmed_at"] is not None:
                # Historical success: never modify the device or any request
                # row, even when a later binding or wipe exists.
                result = WipeConfirmationResult(
                    binding_id=binding_id,
                    device_id=device_id,
                    requested_at=request["requested_at"],
                    confirmed_at=request["confirmed_at"],
                    state=READY,
                    replayed=True,
                )
            else:
                if device["state"] != WIPE_PENDING:
                    raise WipeConflict()

                cur.execute(
                    """
                    SELECT 1
                    FROM device_bindings
                    WHERE device_id = %s
                      AND ended_at IS NULL
                    LIMIT 1
                    """,
                    (device_id,),
                )
                if cur.fetchone() is not None:
                    raise WipeConflict()

                # Read actual wall-clock time after all locks are held.
                cur.execute("SELECT clock_timestamp() AS db_now")
                db_now = cur.fetchone()["db_now"]

                cur.execute(
                    """
                    UPDATE device_wipe_requests
                    SET confirmed_at = GREATEST(requested_at, %s)
                    WHERE binding_id = %s
                      AND device_id = %s
                      AND confirmed_at IS NULL
                    RETURNING requested_at, confirmed_at
                    """,
                    (db_now, binding_id, device_id),
                )
                confirmed_request = cur.fetchone()
                if confirmed_request is None or cur.rowcount != 1:
                    raise WipeConflict()

                cur.execute(
                    """
                    UPDATE devices
                    SET state = %s
                    WHERE id = %s
                      AND state = %s
                    """,
                    (READY, device_id, WIPE_PENDING),
                )
                if cur.rowcount != 1:
                    raise WipeConflict()

                result = WipeConfirmationResult(
                    binding_id=binding_id,
                    device_id=device_id,
                    requested_at=confirmed_request["requested_at"],
                    confirmed_at=confirmed_request["confirmed_at"],
                    state=READY,
                    replayed=False,
                )

    if result is None:
        raise WipeConfirmationError("wipe confirmation produced no outcome")
    return result
