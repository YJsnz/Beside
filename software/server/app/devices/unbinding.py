"""PAIR-03 atomic device unbinding transaction.

Unbinding requires an active family administrator for the binding's family.
The caller (the HTTP route) authenticates and locks the parent account/session
before invoking this service.  Inside one transaction the service locks the
family, the caller's active member row, the device and the exact binding in
that order, then rechecks every mutable state before performing any write.

A successful unbind marks the device ``wipe_pending``, ends the exact active
binding and all of its active profiles, revokes the binding's unrevoked device
credentials and active profile pack grants, and invalidates outstanding device
pairing challenges.  Historical ended, revoked, consumed or invalidated rows
are never modified or deleted.  The database wall clock is read only after all
locks are held and all timestamps are chosen to preserve the schema's time
ordering constraints.
"""

from __future__ import annotations

from typing import NamedTuple

from psycopg.rows import dict_row

from . import profiles
from .profiles import InvalidProfileInput, validate_id

WIPE_PENDING = "wipe_pending"


class UnbindingError(Exception):
    """Base class for sanitized device unbinding operation failures."""


class InvalidUnbindingInput(UnbindingError, ValueError):
    """Raised when unbinding input fails strict identifier validation."""


class UnbindingUnauthorized(UnbindingError):
    """Raised when the account is missing or no longer active."""


class UnbindingForbidden(UnbindingError):
    """Raised when the caller is not an active administrator of the family."""


class UnbindingNotFound(UnbindingError):
    """Raised when the target binding or its device/family is missing."""


class UnbindingConflict(UnbindingError):
    """Raised when the binding or device is not in an unbindable state."""


class BindingEnded(UnbindingConflict):
    """Raised when the exact target binding has already ended."""


class DeviceNotReady(UnbindingConflict):
    """Raised when the bound device is not in the ready state."""


class UnbindingResult(NamedTuple):
    """Successful unbind result reported by the HTTP route."""

    binding_id: str
    state: str = WIPE_PENDING


def _require_id(value: object, field: str) -> str:
    try:
        return profiles.validate_id(value, field=field)
    except InvalidProfileInput:
        raise InvalidUnbindingInput(f"{field} is invalid") from None


def unbind_device(conn, account_id: object, binding_id: object) -> UnbindingResult:
    """Atomically unbind one exact active device binding.

    The caller's account/session shared locks are already held by the route
    when this is served over HTTP; the account row is also share-locked here so
    direct service callers get the same active-account guarantee.  Lock order
    is account, family, family member, device, binding.  An already ended
    binding raises :class:`BindingEnded` before any write, so a later binding
    for the same device is never affected.
    """

    account_id = _require_id(account_id, "account_id")
    binding_id = _require_id(binding_id, "binding_id")

    result: UnbindingResult | None = None

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            # Account lock/recheck (same lock already held by the route's
            # parent-session revalidation in the normal HTTP path).
            cur.execute(
                """
                SELECT id, disabled_at
                FROM accounts
                WHERE id = %s
                FOR SHARE
                """,
                (account_id,),
            )
            account = cur.fetchone()
            if account is None or account["disabled_at"] is not None:
                raise UnbindingUnauthorized()

            # Unlocked hint only to learn the family/device whose rows must be
            # locked first.  The exact binding is re-read FOR UPDATE below.
            cur.execute(
                """
                SELECT id, device_id, family_id
                FROM device_bindings
                WHERE id = %s
                """,
                (binding_id,),
            )
            binding_hint = cur.fetchone()
            if binding_hint is None:
                raise UnbindingNotFound()

            family_id = binding_hint["family_id"]
            device_id = binding_hint["device_id"]

            # Lock order: family, then the caller's active member row.
            cur.execute(
                """
                SELECT id
                FROM families
                WHERE id = %s
                FOR SHARE
                """,
                (family_id,),
            )
            if cur.fetchone() is None:
                raise UnbindingNotFound()

            cur.execute(
                """
                SELECT id, account_id, family_id, is_admin, ended_at
                FROM family_members
                WHERE family_id = %s
                  AND account_id = %s
                  AND ended_at IS NULL
                FOR SHARE
                """,
                (family_id, account_id),
            )
            member = cur.fetchone()
            if (
                member is None
                or not member["is_admin"]
                or member["ended_at"] is not None
                or member["account_id"] != account_id
                or member["family_id"] != family_id
            ):
                raise UnbindingForbidden()

            # Lock order: device, then the exact target binding.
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
                raise UnbindingNotFound()

            cur.execute(
                """
                SELECT id, device_id, family_id, bound_at, ended_at
                FROM device_bindings
                WHERE id = %s
                FOR UPDATE
                """,
                (binding_id,),
            )
            binding = cur.fetchone()
            if (
                binding is None
                or binding["device_id"] != device_id
                or binding["family_id"] != family_id
            ):
                raise UnbindingNotFound()

            # Recheck mutable state under all locks.  An ended exact binding is
            # rejected without touching the device or any later binding.
            if binding["ended_at"] is not None:
                raise BindingEnded()
            if device["state"] != "ready":
                raise DeviceNotReady()

            # Wall clock only after all locks are held.
            cur.execute("SELECT clock_timestamp() AS db_now")
            db_now = cur.fetchone()["db_now"]

            cur.execute(
                """
                UPDATE devices
                SET state = %s
                WHERE id = %s
                  AND state = 'ready'
                """,
                (WIPE_PENDING, device_id),
            )
            if cur.rowcount != 1:
                raise DeviceNotReady()

            cur.execute(
                """
                UPDATE device_bindings
                SET ended_at = GREATEST(bound_at, %s)
                WHERE id = %s
                  AND device_id = %s
                  AND family_id = %s
                  AND ended_at IS NULL
                RETURNING ended_at
                """,
                (db_now, binding_id, device_id, family_id),
            )
            ended_binding = cur.fetchone()
            if cur.rowcount != 1 or ended_binding is None:
                raise UnbindingConflict()

            # Create the durable wipe request immediately after ending the
            # exact binding in the same transaction.  requested_at matches the
            # binding's persisted ended_at timestamp.
            cur.execute(
                """
                INSERT INTO device_wipe_requests
                    (binding_id, device_id, requested_at, confirmed_at)
                VALUES (%s, %s, %s, NULL)
                """,
                (
                    binding_id,
                    device_id,
                    ended_binding["ended_at"],
                ),
            )

            # End only active profiles; historical ended rows stay unchanged.
            cur.execute(
                """
                UPDATE device_profiles
                SET ended_at = %s
                WHERE binding_id = %s
                  AND ended_at IS NULL
                """,
                (db_now, binding_id),
            )

            # Revoke only unrevoked credentials belonging to this binding.
            cur.execute(
                """
                UPDATE device_credentials
                SET revoked_at = GREATEST(issued_at, %s)
                WHERE binding_id = %s
                  AND revoked_at IS NULL
                """,
                (db_now, binding_id),
            )

            # Revoke active pack grants for every profile of this binding
            # (including profiles that were already ended earlier).
            cur.execute(
                """
                UPDATE device_pack_grants AS g
                SET revoked_at = GREATEST(g.granted_at, %s)
                WHERE g.revoked_at IS NULL
                  AND g.profile_id IN (
                      SELECT p.id
                      FROM device_profiles AS p
                      WHERE p.binding_id = %s
                  )
                """,
                (db_now, binding_id),
            )

            # Invalidate only outstanding (live) device pairing challenges.
            cur.execute(
                """
                UPDATE pairing_challenges
                SET invalidated_at = GREATEST(created_at, %s)
                WHERE device_id = %s
                  AND invalidated_at IS NULL
                  AND consumed_at IS NULL
                """,
                (db_now, device_id),
            )

            result = UnbindingResult(
                binding_id=binding_id,
                state=WIPE_PENDING,
            )

    if result is None:
        raise UnbindingError("unbind produced no outcome")
    return result
