"""SYNC-10 trusted catalog functions for per-profile pack grants.

These functions are internal server-side operations.  They are intentionally
not exposed through any public HTTP endpoint.  All reads and writes use the
caller-supplied PostgreSQL psycopg3 connection so that an authorization check
runs inside the reading-event ingestion transaction, including its ``FOR SHARE``
lock on the grant row.
"""

from __future__ import annotations

import re

# Opaque service-issued IDs: printable, non-whitespace ASCII, length bounded.
_SAFE_ID = re.compile(r"^[\x21-\x7e]{1,128}$")


def _is_safe_id(value) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


def _scalar(conn, statement, params):
    with conn.cursor() as cur:
        cur.execute(statement, params)
        row = cur.fetchone()
    if row is None:
        return None
    if isinstance(row, dict):
        if not row:
            return None
        return next(iter(row.values()))
    return row[0]


def _is_idle(conn):
    status = getattr(getattr(conn, "info", None), "transaction_status", None)
    if status is None:
        return False
    return getattr(status, "value", status) == 0


def _write_scalar(conn, statement, params):
    """Run one trusted write in a transaction block on any connection mode.

    In autocommit mode the block commits on exit.  On an idle non-autocommit
    connection the block is committed here as well; when the caller already
    has a transaction open the write remains part of that transaction/savepoint.
    """
    if getattr(conn, "autocommit", None) is True:
        with conn.transaction():
            return _scalar(conn, statement, params)
    idle_before = _is_idle(conn)
    with conn.transaction():
        value = _scalar(conn, statement, params)
    if idle_before and not _is_idle(conn):
        conn.commit()
    return value


def grant_device_pack(conn, grant_id, profile_id, pack_id, granted_at=None):
    """Issue a new explicit free-reading grant for one profile and one pack.

    A previously revoked grant is never reused or reactivated: callers must
    supply a fresh ``grant_id``.  The database rejects duplicate live grants
    for the same profile/pack and rejects grants for unavailable profiles.
    """
    if not _is_safe_id(grant_id):
        raise ValueError("invalid grant_id")
    if not _is_safe_id(profile_id):
        raise ValueError("invalid profile_id")
    if not _is_safe_id(pack_id):
        raise ValueError("invalid pack_id")
    return _write_scalar(
        conn,
        "SELECT grant_device_pack_grant(%s, %s, %s, %s)",
        (grant_id, profile_id, pack_id, granted_at),
    )


def revoke_device_pack(conn, grant_id, revoked_at=None):
    """Revoke a live grant.  Returns True only when a live row was revoked."""
    if not _is_safe_id(grant_id):
        raise ValueError("invalid grant_id")
    value = _write_scalar(
        conn,
        "SELECT revoke_device_pack_grant(%s, %s)",
        (grant_id, revoked_at),
    )
    return value is True


def check_device_pack_grant(conn, device_id, profile_id, pack_id):
    """Return True only when this active profile may read this exact pack free.

    The SQL check verifies the active device, binding and profile, the exact
    pack, and an unrevoked grant, and locks the grant row ``FOR SHARE``.  Any
    malformed input, missing row, revoked grant or database failure denies by
    default.
    """
    if not (
        _is_safe_id(device_id)
        and _is_safe_id(profile_id)
        and _is_safe_id(pack_id)
    ):
        return False
    try:
        value = _scalar(
            conn,
            "SELECT device_pack_grant_allows(%s, %s, %s)",
            (device_id, profile_id, pack_id),
        )
    except Exception:
        return False
    return value is True


# Internal aliases for readability at call sites.
grant_device_pack_grant = grant_device_pack
grant_free_pack = grant_device_pack
grant_free_pack_grant = grant_device_pack
revoke_device_pack_grant = revoke_device_pack
revoke_free_pack = revoke_device_pack
revoke_free_pack_grant = revoke_device_pack
device_pack_grant_allows = check_device_pack_grant
has_device_pack_grant = check_device_pack_grant
has_free_pack_grant = check_device_pack_grant
check_free_pack_permission = check_device_pack_grant
allow_free_pack = check_device_pack_grant
