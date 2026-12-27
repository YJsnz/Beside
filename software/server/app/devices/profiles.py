"""PAIR-02 device profile enable/disable on a family device binding.

A device profile links one active device binding to one child of the same
family.  Enabling an already active profile is idempotent and returns its
existing id; re-enabling after a disable always inserts a new profile id and
never reactivates an ended row.  Disabling marks the active profile ended and is
idempotent when no active profile exists.

Every operation runs in a PostgreSQL transaction and locks rows in the order
account/session (handled by the route), family, family member, device, binding,
child and child access.  The exclusive device lock serializes concurrent
profile changes and matches the device/binding/profile lock order used by
reading-event ingestion.
"""

from __future__ import annotations

import re
import uuid
from typing import NamedTuple

from psycopg.rows import dict_row

_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)


class ProfileError(Exception):
    """Base class for sanitized device profile operation failures."""


class InvalidProfileInput(ProfileError, ValueError):
    """Raised when profile input fails strict identifier or type validation."""


class ProfileForbidden(ProfileError):
    """Raised when the caller or target state is not authorized."""


class ProfileNotFound(ProfileError):
    """Raised when the binding or child object is missing."""


class ProfileUpdateResult(NamedTuple):
    """Result of enabling or disabling a profile for one binding/child pair."""

    enabled: bool
    profile_id: str | None


def validate_id(value: object, *, field: str = "id") -> str:
    """Validate an opaque service-issued identifier."""
    if type(value) is not str:
        raise InvalidProfileInput(f"{field} must be a string")
    if _SAFE_ID.fullmatch(value) is None:
        raise InvalidProfileInput(f"{field} is invalid")
    return value


def set_profile_enabled(
    conn,
    account_id: object,
    binding_id: object,
    child_id: object,
    enabled: object,
) -> ProfileUpdateResult:
    """Enable or disable the profile for one binding and child.

    Authorization requires both an active family administrator membership and
    guardian access to the specified child.  The binding and child must belong
    to the same family, the binding must be active and its device ready.
    """
    account_id = validate_id(account_id, field="account_id")
    binding_id = validate_id(binding_id, field="binding_id")
    child_id = validate_id(child_id, field="child_id")
    if type(enabled) is not bool:
        raise InvalidProfileInput("enabled must be a boolean")

    result: ProfileUpdateResult | None = None

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            # Read unlocked hints first to learn the family and device so the
            # real locks below can be taken in the required order.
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
                raise ProfileNotFound()

            cur.execute(
                """
                SELECT id, family_id
                FROM children
                WHERE id = %s
                """,
                (child_id,),
            )
            child_hint = cur.fetchone()
            if child_hint is None:
                raise ProfileNotFound()

            family_id = binding_hint["family_id"]
            device_id = binding_hint["device_id"]
            if child_hint["family_id"] != family_id:
                # Treat a cross-family pair exactly like a missing object.
                raise ProfileNotFound()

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
                raise ProfileNotFound()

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
                raise ProfileForbidden()

            # Lock order: device, then binding.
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
                raise ProfileNotFound()

            cur.execute(
                """
                SELECT id, device_id, family_id, ended_at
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
                raise ProfileNotFound()
            if binding["ended_at"] is not None:
                raise ProfileForbidden()
            if device["state"] != "ready":
                raise ProfileForbidden()

            # Lock order: child, then guardian access.
            cur.execute(
                """
                SELECT id, family_id
                FROM children
                WHERE id = %s
                FOR SHARE
                """,
                (child_id,),
            )
            child = cur.fetchone()
            if child is None or child["family_id"] != family_id:
                raise ProfileNotFound()

            cur.execute(
                """
                SELECT member_id, child_id, family_id, role
                FROM child_access
                WHERE member_id = %s
                  AND child_id = %s
                  AND family_id = %s
                FOR SHARE
                """,
                (member["id"], child_id, family_id),
            )
            access = cur.fetchone()
            if access is None or access["role"] != "guardian":
                raise ProfileForbidden()

            # Read the wall clock only after the device/binding locks are held.
            cur.execute("SELECT clock_timestamp() AS db_now")
            db_now = cur.fetchone()["db_now"]

            if enabled:
                cur.execute(
                    """
                    SELECT id
                    FROM device_profiles
                    WHERE binding_id = %s
                      AND child_id = %s
                      AND ended_at IS NULL
                    FOR UPDATE
                    """,
                    (binding_id, child_id),
                )
                active = cur.fetchone()
                if active is not None:
                    result = ProfileUpdateResult(
                        enabled=True, profile_id=active["id"]
                    )
                else:
                    new_profile_id = str(uuid.uuid4())
                    cur.execute(
                        """
                        INSERT INTO device_profiles
                            (id, binding_id, child_id, family_id, ended_at)
                        VALUES (%s, %s, %s, %s, NULL)
                        ON CONFLICT (binding_id, child_id)
                            WHERE ended_at IS NULL DO NOTHING
                        RETURNING id
                        """,
                        (new_profile_id, binding_id, child_id, family_id),
                    )
                    inserted = cur.fetchone()
                    if inserted is not None:
                        result = ProfileUpdateResult(
                            enabled=True, profile_id=inserted["id"]
                        )
                    else:
                        cur.execute(
                            """
                            SELECT id
                            FROM device_profiles
                            WHERE binding_id = %s
                              AND child_id = %s
                              AND ended_at IS NULL
                            """,
                            (binding_id, child_id),
                        )
                        existing = cur.fetchone()
                        if existing is None:
                            raise ProfileError(
                                "profile enable produced no outcome"
                            )
                        result = ProfileUpdateResult(
                            enabled=True, profile_id=existing["id"]
                        )
            else:
                cur.execute(
                    """
                    SELECT id
                    FROM device_profiles
                    WHERE binding_id = %s
                      AND child_id = %s
                      AND ended_at IS NULL
                    FOR UPDATE
                    """,
                    (binding_id, child_id),
                )
                active = cur.fetchone()
                if active is not None:
                    cur.execute(
                        """
                        UPDATE device_profiles
                        SET ended_at = %s
                        WHERE id = %s
                          AND ended_at IS NULL
                        """,
                        (db_now, active["id"]),
                    )
                # Disabling an absent profile is idempotent.
                result = ProfileUpdateResult(enabled=False, profile_id=None)

    if result is None:
        raise ProfileError("profile update produced no outcome")
    return result
