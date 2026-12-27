"""PACK-02 authenticated access to published StoryPack manifests.

This module is an internal, server-side authorization and retrieval operation.
The HTTP route authenticates the device bearer credential first with
``devices.credentials.authenticate_device``.  This module then revalidates the
credential and authorizes access to one immutable published manifest inside a
single PostgreSQL transaction, using row locks compatible with reading-event
ingestion and explicit wall-clock checks after those locks.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime

from psycopg.rows import dict_row

_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)


class ManifestAccessError(Exception):
    """Base class for sanitized published-manifest access failures."""


class InvalidManifestInput(ManifestAccessError, ValueError):
    """Raised when an identifier or argument is malformed."""


class ManifestCredentialInvalid(ManifestAccessError):
    """Raised when the authenticated credential fails inside-tx revalidation."""


class ManifestNotFound(ManifestAccessError):
    """Raised when the resource is missing or the caller is not authorized."""


class ManifestIntegrityError(ManifestAccessError):
    """Raised when stored manifest data fails integrity verification."""


def _is_safe_id(value) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


def _validate_id(value, field: str) -> str:
    if not _is_safe_id(value):
        raise InvalidManifestInput(f"{field} is invalid")
    return value


def _reject_constant(value):
    raise ValueError("non-standard JSON constant")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _canonical_manifest_bytes(stored: bytes) -> bytes:
    """Verify stored bytes are canonical JSON and return the exact bytes."""
    try:
        text = stored.decode("utf-8")
        parsed = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise ManifestIntegrityError("stored manifest is not valid JSON")

    if type(parsed) is not dict:
        raise ManifestIntegrityError("stored manifest is not a JSON object")

    try:
        canonical = json.dumps(
            parsed,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
        raise ManifestIntegrityError("stored manifest cannot be canonicalized")

    if not canonical:
        raise ManifestIntegrityError("stored manifest is empty")
    if canonical != stored:
        raise ManifestIntegrityError("stored manifest is not canonical JSON")
    return stored


def _as_bytes(value):
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    return None


def _is_after(left, right) -> bool:
    if not isinstance(left, datetime) or not isinstance(right, datetime):
        return False
    try:
        return left > right
    except (TypeError, ValueError, OverflowError):
        return False


def _is_on_or_before(left, right) -> bool:
    if not isinstance(left, datetime) or not isinstance(right, datetime):
        return False
    try:
        return left <= right
    except (TypeError, ValueError, OverflowError):
        return False


def read_published_manifest(
    conn,
    principal,
    *,
    pack_id,
    profile_id,
    assignment_id=None,
) -> bytes:
    """Return verified canonical manifest bytes for one authorized request.

    The caller must already have authenticated ``principal`` with the device
    credential.  This operation opens a transaction (or a savepoint when the
    caller already has one), locks the active device/binding/profile context
    and credential consistently with reading-event ingestion, revalidates the
    credential including expiry against ``clock_timestamp()`` after locks, and
    authorizes either the exact assignment path or the explicit free-reading
    grant path without any fallback from an invalid assignment.
    """
    device_id = getattr(principal, "device_id", None)
    credential_id = getattr(principal, "credential_id", None)
    principal_binding_id = getattr(principal, "binding_id", None)
    if not (
        _is_safe_id(device_id)
        and _is_safe_id(credential_id)
        and _is_safe_id(principal_binding_id)
    ):
        raise ManifestCredentialInvalid("invalid device principal")

    pack_id = _validate_id(pack_id, "pack_id")
    profile_id = _validate_id(profile_id, "profile_id")
    if assignment_id is not None:
        assignment_id = _validate_id(assignment_id, "assignment_id")

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            # Lock the active device/binding/profile context in the same order
            # and with the same predicates as reading-event ingestion.
            cur.execute(
                """
                SELECT d.id AS device_id,
                       b.id AS binding_id,
                       b.family_id AS family_id,
                       p.id AS profile_id,
                       p.child_id AS child_id
                  FROM devices AS d
                  JOIN device_bindings AS b
                    ON b.device_id = d.id
                   AND b.ended_at IS NULL
                  JOIN device_profiles AS p
                    ON p.binding_id = b.id
                   AND p.family_id = b.family_id
                   AND p.ended_at IS NULL
                 WHERE d.id = %s
                   AND p.id = %s
                   AND d.state = 'ready'
                 FOR UPDATE OF d, b, p
                """,
                (device_id, profile_id),
            )
            context = cur.fetchone()
            if context is None:
                raise ManifestNotFound("active profile context not found")
            if context["binding_id"] != principal_binding_id:
                raise ManifestCredentialInvalid(
                    "credential binding does not match active context"
                )

            # Lock the credential FOR SHARE, then read the wall clock after
            # the lock so expiry is checked against clock_timestamp().
            cur.execute(
                """
                SELECT c.id,
                       c.device_id,
                       c.binding_id,
                       c.revoked_at,
                       c.expires_at
                  FROM device_credentials AS c
                 WHERE c.id = %s
                 FOR SHARE OF c
                """,
                (credential_id,),
            )
            credential = cur.fetchone()
            if credential is None:
                raise ManifestCredentialInvalid("credential not found")
            if (
                credential["device_id"] != device_id
                or credential["binding_id"] != context["binding_id"]
            ):
                raise ManifestCredentialInvalid(
                    "credential does not match active context"
                )

            cur.execute("SELECT clock_timestamp() AS db_now")
            credential_now = cur.fetchone()["db_now"]
            if credential["revoked_at"] is not None:
                raise ManifestCredentialInvalid("credential is revoked")
            if not _is_after(credential["expires_at"], credential_now):
                raise ManifestCredentialInvalid("credential is expired")

            # Require the immutable publication row and its story pack key.
            cur.execute(
                """
                SELECT sp.manifest_key,
                       pub.manifest_bytes,
                       pub.manifest_sha256,
                       pub.visibility,
                       pub.family_id,
                       pub.expires_at
                  FROM story_packs AS sp
                  JOIN story_pack_publications AS pub
                    ON pub.pack_id = sp.id
                 WHERE sp.id = %s
                 FOR SHARE OF sp, pub
                """,
                (pack_id,),
            )
            publication = cur.fetchone()
            if publication is None:
                raise ManifestNotFound("published story pack not found")

            visibility = publication["visibility"]
            publication_family_id = publication["family_id"]
            if visibility == "public":
                if publication_family_id is not None:
                    raise ManifestNotFound("invalid publication scope")
            elif visibility == "family":
                if (
                    publication_family_id is None
                    or publication_family_id != context["family_id"]
                ):
                    raise ManifestNotFound("publication is not in this family")
            else:
                raise ManifestNotFound("invalid publication scope")

            # Authorize exactly one access path.  An invalid assignment never
            # falls back to a free-reading grant.
            if assignment_id is not None:
                cur.execute(
                    """
                    SELECT a.id AS assignment_id,
                           g.expires_at AS grant_expires_at
                      FROM assignments AS a
                      JOIN tasks AS t
                        ON t.id = a.task_id
                       AND t.class_id = a.class_id
                       AND t.cancelled_at IS NULL
                      JOIN enrollments AS e
                        ON e.id = a.enrollment_id
                       AND e.child_id = a.child_id
                       AND e.class_id = a.class_id
                       AND e.status = 'active'
                      JOIN class_grants AS g
                        ON g.id = a.feedback_grant_id
                       AND g.enrollment_id = a.enrollment_id
                       AND g.child_id = a.child_id
                       AND g.class_id = a.class_id
                       AND g.purpose = 'task_feedback'
                       AND g.revoked_at IS NULL
                     WHERE a.child_id = %s
                       AND a.pack_id = %s
                       AND a.id = %s
                       AND a.status IN ('pending', 'reading')
                     LIMIT 1 FOR SHARE OF a, t, e, g
                    """,
                    (context["child_id"], pack_id, assignment_id),
                )
                assignment = cur.fetchone()
                if assignment is None:
                    raise ManifestNotFound("authorized assignment not found")

                cur.execute("SELECT clock_timestamp() AS db_now")
                db_now = cur.fetchone()["db_now"]
                expires_at = assignment["grant_expires_at"]
                if expires_at is not None and not _is_after(expires_at, db_now):
                    raise ManifestNotFound("assignment grant is expired")
            else:
                cur.execute(
                    """
                    SELECT g.id AS grant_id,
                           g.granted_at AS grant_granted_at
                      FROM device_pack_grants AS g
                     WHERE g.profile_id = %s
                       AND g.pack_id = %s
                       AND g.revoked_at IS NULL
                     LIMIT 1 FOR SHARE OF g
                    """,
                    (profile_id, pack_id),
                )
                free_grant = cur.fetchone()
                if free_grant is None:
                    raise ManifestNotFound("free-reading grant not found")

                cur.execute("SELECT clock_timestamp() AS db_now")
                db_now = cur.fetchone()["db_now"]
                if not _is_on_or_before(
                    free_grant["grant_granted_at"], db_now
                ):
                    raise ManifestNotFound("free-reading grant is not active")

            if not _is_after(publication["expires_at"], db_now):
                raise ManifestNotFound("publication rights are expired")

            stored = _as_bytes(publication["manifest_bytes"])
            expected_sha256 = publication["manifest_sha256"]
            manifest_key = publication["manifest_key"]
            if (
                stored is None
                or type(expected_sha256) is not str
                or type(manifest_key) is not str
            ):
                raise ManifestIntegrityError("stored manifest metadata is invalid")

            actual_sha256 = hashlib.sha256(stored).hexdigest()
            if not hmac.compare_digest(actual_sha256, expected_sha256):
                raise ManifestIntegrityError("manifest metadata hash mismatch")
            if not hmac.compare_digest(actual_sha256, manifest_key):
                raise ManifestIntegrityError("story pack manifest key mismatch")

            return _canonical_manifest_bytes(stored)
