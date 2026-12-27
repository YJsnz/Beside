"""PLAN-01 internal family plan creation service.

This module creates a family plan for one authenticated account.  The caller
supplies the already authenticated ``account_id``; authorization is rechecked
inside the same PostgreSQL transaction that creates the plan.  The operation
locks the active account, the active guardian relationship for the child, and
the published story pack publication, verifies the publication scope and
manifest integrity, validates the selected page segments and dates, and then
creates the plan, immutable revision 1, queued deliveries for every effective
device profile of the child, and an idempotent request record.

The function is an internal server-side operation.  It does not implement an
HTTP route.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime

from psycopg.rows import dict_row

try:  # Keep plan errors compatible with the published-manifest errors.
    from app.catalog.manifest_access import (
        ManifestIntegrityError,
        ManifestNotFound,
    )
except ImportError:  # pragma: no cover - only for isolated imports

    class ManifestNotFound(Exception):
        """Fallback base used when manifest_access is unavailable."""

    class ManifestIntegrityError(Exception):
        """Fallback base used when manifest_access is unavailable."""


_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)


class FamilyPlanError(Exception):
    """Base class for sanitized family plan creation failures."""


class InvalidFamilyPlanInput(FamilyPlanError, ValueError):
    """Raised when a caller supplied argument is malformed."""


class InvalidFamilyPlanSegments(InvalidFamilyPlanInput):
    """Raised when selected segments are malformed, missing or out of order."""


class InvalidFamilyPlanDates(InvalidFamilyPlanInput):
    """Raised when the plan date range is malformed or reversed."""


class FamilyPlanAccessDenied(FamilyPlanError, ManifestNotFound):
    """Raised when the account, guardian relationship or pack is unavailable."""


class FamilyPlanPackUnavailable(FamilyPlanAccessDenied):
    """Raised when the story pack is unpublished, expired or out of scope."""


class FamilyPlanManifestIntegrityError(
    FamilyPlanError, ManifestIntegrityError
):
    """Raised when the stored publication fails manifest integrity checks."""


class FamilyPlanIdempotencyConflict(FamilyPlanError, ValueError):
    """Raised when an idempotency key is reused for different content."""


@dataclass(frozen=True)
class FamilyPlanCreationResult:
    """Result of an idempotent family plan creation request."""

    family_plan_id: str
    family_id: str
    child_id: str
    pack_id: str
    revision: int
    start_date: date
    end_date: date
    rules: dict
    delivery_ids: tuple[str, ...]
    created: bool
    duplicate: bool


def _is_safe_id(value) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


def _validate_id(value, field: str) -> str:
    if not _is_safe_id(value):
        raise InvalidFamilyPlanInput(f"{field} is invalid")
    return value


def _validate_segment_ids(value) -> tuple[str, ...]:
    if type(value) not in (list, tuple):
        raise InvalidFamilyPlanSegments(
            "segment_ids must be a non-empty ordered list"
        )
    if not value:
        raise InvalidFamilyPlanSegments("segment_ids must not be empty")

    validated = []
    seen = set()
    for item in value:
        if not _is_safe_id(item):
            raise InvalidFamilyPlanSegments(
                "segment_ids contains an invalid identifier"
            )
        if item in seen:
            raise InvalidFamilyPlanSegments(
                "segment_ids must not contain duplicates"
            )
        seen.add(item)
        validated.append(item)
    return tuple(validated)


def _validate_date(value, field: str) -> date:
    if type(value) is not date:
        raise InvalidFamilyPlanDates(f"{field} must be a date")
    return value


def _validate_dates(start_date, end_date) -> tuple[date, date]:
    start_date = _validate_date(start_date, "start_date")
    end_date = _validate_date(end_date, "end_date")
    if end_date < start_date:
        raise InvalidFamilyPlanDates(
            "end_date must not be before start_date"
        )
    return start_date, end_date


def _request_fingerprint(
    child_id: str,
    pack_id: str,
    segment_ids: tuple[str, ...],
    start_date: date,
    end_date: date,
) -> str:
    payload = {
        "childId": child_id,
        "packId": pack_id,
        "segmentIds": list(segment_ids),
        "startDate": start_date.isoformat(),
        "endDate": end_date.isoformat(),
    }
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _build_rules(segment_ids: tuple[str, ...]) -> dict:
    return {
        "segmentIds": list(segment_ids),
        "completion": "all",
    }


def _reject_constant(value):
    raise ValueError("non-standard JSON constant")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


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


def _parse_canonical_manifest(stored: bytes) -> dict:
    try:
        text = stored.decode("utf-8")
        parsed = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise FamilyPlanManifestIntegrityError(
            "stored story pack manifest is not valid JSON"
        )

    if type(parsed) is not dict:
        raise FamilyPlanManifestIntegrityError(
            "stored story pack manifest is not a JSON object"
        )

    try:
        canonical = json.dumps(
            parsed,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
        raise FamilyPlanManifestIntegrityError(
            "stored story pack manifest cannot be canonicalized"
        )

    if not canonical:
        raise FamilyPlanManifestIntegrityError(
            "stored story pack manifest is empty"
        )
    if canonical != stored:
        raise FamilyPlanManifestIntegrityError(
            "stored story pack manifest is not canonical JSON"
        )
    return parsed


def _manifest_segment_ids(manifest: dict) -> tuple[str, ...]:
    segments = manifest.get("segments")
    if type(segments) is not list or not segments:
        raise FamilyPlanManifestIntegrityError(
            "stored story pack manifest has no valid segments"
        )

    ordered = []
    seen = set()
    previous_page = None
    for segment in segments:
        if type(segment) is not dict:
            raise FamilyPlanManifestIntegrityError(
                "stored story pack manifest contains an invalid segment"
            )
        segment_id = segment.get("segmentId")
        if not _is_safe_id(segment_id):
            raise FamilyPlanManifestIntegrityError(
                "stored story pack manifest contains an invalid segment id"
            )
        if segment_id in seen:
            raise FamilyPlanManifestIntegrityError(
                "stored story pack manifest repeats a segment id"
            )
        if "page" in segment:
            page = segment["page"]
            if type(page) is not int or isinstance(page, bool) or page <= 0:
                raise FamilyPlanManifestIntegrityError(
                    "stored story pack manifest contains an invalid page"
                )
            if previous_page is not None and page < previous_page:
                raise FamilyPlanManifestIntegrityError(
                    "stored story pack manifest page order is invalid"
                )
            previous_page = page
        seen.add(segment_id)
        ordered.append(segment_id)
    return tuple(ordered)


def _verify_publication_manifest(publication) -> tuple[str, ...]:
    stored = _as_bytes(publication["manifest_bytes"])
    expected_sha256 = publication["manifest_sha256"]
    manifest_key = publication["manifest_key"]
    if (
        stored is None
        or type(expected_sha256) is not str
        or type(manifest_key) is not str
    ):
        raise FamilyPlanManifestIntegrityError(
            "stored story pack manifest metadata is invalid"
        )

    actual_sha256 = hashlib.sha256(stored).hexdigest()
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise FamilyPlanManifestIntegrityError(
            "story pack manifest hash mismatch"
        )
    if not hmac.compare_digest(actual_sha256, manifest_key):
        raise FamilyPlanManifestIntegrityError(
            "story pack manifest key mismatch"
        )

    manifest = _parse_canonical_manifest(stored)
    return _manifest_segment_ids(manifest)


def _validate_selected_segments(
    segment_ids: tuple[str, ...], manifest_order: tuple[str, ...]
) -> None:
    positions = {
        segment_id: index
        for index, segment_id in enumerate(manifest_order)
    }
    previous = -1
    for segment_id in segment_ids:
        position = positions.get(segment_id)
        if position is None:
            raise InvalidFamilyPlanSegments(
                "selected segment is not in the story pack manifest"
            )
        if position <= previous:
            raise InvalidFamilyPlanSegments(
                "selected segments must follow manifest order without duplicates"
            )
        previous = position


def _load_existing_result(cur, plan_id: str) -> FamilyPlanCreationResult:
    cur.execute(
        """
        SELECT p.id AS family_plan_id,
               p.family_id,
               p.child_id,
               r.pack_id,
               r.start_date,
               r.end_date,
               r.rules
          FROM family_plans AS p
          JOIN family_plan_revisions AS r
            ON r.family_plan_id = p.id
           AND r.revision = 1
         WHERE p.id = %s
        """,
        (plan_id,),
    )
    plan = cur.fetchone()
    if plan is None:
        raise FamilyPlanManifestIntegrityError(
            "original family plan is unavailable"
        )

    cur.execute(
        """
        SELECT id
          FROM family_plan_deliveries
         WHERE family_plan_id = %s
           AND revision = 1
         ORDER BY created_at, id
        """,
        (plan_id,),
    )
    delivery_ids = tuple(row["id"] for row in cur.fetchall())
    rules = plan["rules"]
    if type(rules) is not dict:
        raise FamilyPlanManifestIntegrityError(
            "original family plan rules are invalid"
        )
    return FamilyPlanCreationResult(
        family_plan_id=plan["family_plan_id"],
        family_id=plan["family_id"],
        child_id=plan["child_id"],
        pack_id=plan["pack_id"],
        revision=1,
        start_date=plan["start_date"],
        end_date=plan["end_date"],
        rules=rules,
        delivery_ids=delivery_ids,
        created=False,
        duplicate=True,
    )


def create_family_plan(
    conn,
    account_id,
    idempotency_key=None,
    child_id=None,
    pack_id=None,
    segment_ids=None,
    start_date=None,
    end_date=None,
):
    """Create a family plan idempotently inside one transaction.

    ``account_id`` must already be authenticated by the caller.  The operation
    validates and locks all authorization context again inside its own
    transaction (or savepoint when the caller has an outer transaction), so a
    replay also requires the account, guardian relationship and story pack to
    be currently valid.
    """
    account_id = _validate_id(account_id, "account_id")
    idempotency_key = _validate_id(idempotency_key, "idempotency_key")
    child_id = _validate_id(child_id, "child_id")
    pack_id = _validate_id(pack_id, "pack_id")
    selected_segments = _validate_segment_ids(segment_ids)
    start_date, end_date = _validate_dates(start_date, end_date)

    fingerprint = _request_fingerprint(
        child_id,
        pack_id,
        selected_segments,
        start_date,
        end_date,
    )
    rules = _build_rules(selected_segments)

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            # Serialize concurrent requests for the same account and key.
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))",
                (account_id, idempotency_key),
            )

            # Lock and verify the active account.
            cur.execute(
                """
                SELECT a.id AS account_id
                  FROM accounts AS a
                 WHERE a.id = %s
                   AND a.disabled_at IS NULL
                 FOR SHARE OF a
                """,
                (account_id,),
            )
            if cur.fetchone() is None:
                raise FamilyPlanAccessDenied(
                    "account is not active for family plan creation"
                )

            # Lock the active guardian relationship in the child's family.
            cur.execute(
                """
                SELECT m.id AS member_id,
                       c.id AS child_id,
                       c.family_id AS family_id
                  FROM family_members AS m
                  JOIN child_access AS ca
                    ON ca.member_id = m.id
                   AND ca.family_id = m.family_id
                  JOIN children AS c
                    ON c.id = ca.child_id
                   AND c.family_id = ca.family_id
                 WHERE m.account_id = %s
                   AND m.ended_at IS NULL
                   AND ca.child_id = %s
                   AND ca.role = 'guardian'
                 ORDER BY m.id
                 LIMIT 1
                 FOR SHARE OF m, ca, c
                """,
                (account_id, child_id),
            )
            relationship = cur.fetchone()
            if relationship is None:
                raise FamilyPlanAccessDenied(
                    "active guardian relationship not found"
                )
            member_id = relationship["member_id"]
            family_id = relationship["family_id"]

            # Lock the story pack and its publication and verify that it is
            # published, unexpired, in scope, and integrity-checked.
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
                raise FamilyPlanPackUnavailable(
                    "published story pack not found"
                )

            cur.execute("SELECT clock_timestamp() AS db_now")
            db_now = cur.fetchone()["db_now"]
            if not _is_after(publication["expires_at"], db_now):
                raise FamilyPlanPackUnavailable(
                    "story pack publication is expired"
                )

            visibility = publication["visibility"]
            publication_family_id = publication["family_id"]
            if visibility == "public":
                if publication_family_id is not None:
                    raise FamilyPlanPackUnavailable(
                        "story pack publication scope is invalid"
                    )
            elif visibility == "family":
                if (
                    publication_family_id is None
                    or publication_family_id != family_id
                ):
                    raise FamilyPlanPackUnavailable(
                        "story pack is not available to this family"
                    )
            else:
                raise FamilyPlanPackUnavailable(
                    "story pack publication scope is invalid"
                )

            manifest_order = _verify_publication_manifest(publication)
            _validate_selected_segments(selected_segments, manifest_order)

            # Replay the stored request only after current permissions and
            # pack state have been revalidated above.
            cur.execute(
                """
                SELECT req.family_plan_id,
                       req.request_fingerprint
                  FROM family_plan_requests AS req
                 WHERE req.account_id = %s
                   AND req.idempotency_key = %s
                 FOR UPDATE OF req
                """,
                (account_id, idempotency_key),
            )
            existing_request = cur.fetchone()
            if existing_request is not None:
                stored_fingerprint = existing_request["request_fingerprint"]
                if (
                    type(stored_fingerprint) is not str
                    or not hmac.compare_digest(
                        stored_fingerprint, fingerprint
                    )
                ):
                    raise FamilyPlanIdempotencyConflict(
                        "idempotency key was already used with different content"
                    )
                return _load_existing_result(
                    cur, existing_request["family_plan_id"]
                )

            # Find effective device profiles of this child, locking the
            # active device/binding/profile context used by deliveries.
            cur.execute(
                """
                SELECT p.id AS profile_id
                  FROM device_profiles AS p
                  JOIN device_bindings AS b
                    ON b.id = p.binding_id
                   AND b.family_id = p.family_id
                   AND b.ended_at IS NULL
                  JOIN devices AS d
                    ON d.id = b.device_id
                   AND d.state = 'ready'
                 WHERE p.child_id = %s
                   AND p.family_id = %s
                   AND p.ended_at IS NULL
                 ORDER BY p.id
                 FOR SHARE OF p, b, d
                """,
                (child_id, family_id),
            )
            profile_ids = [row["profile_id"] for row in cur.fetchall()]

            plan_id = str(uuid.uuid4())
            cur.execute(
                """
                INSERT INTO family_plans
                    (id, family_id, child_id, created_by_member_id)
                VALUES (%s, %s, %s, %s)
                """,
                (plan_id, family_id, child_id, member_id),
            )
            cur.execute(
                """
                INSERT INTO family_plan_revisions
                    (family_plan_id, revision, family_id, child_id, pack_id,
                     start_date, end_date, rules)
                VALUES (%s, 1, %s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    plan_id,
                    family_id,
                    child_id,
                    pack_id,
                    start_date,
                    end_date,
                    json.dumps(
                        rules,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                        allow_nan=False,
                    ),
                ),
            )

            delivery_ids = []
            for profile_id in profile_ids:
                delivery_id = str(uuid.uuid4())
                cur.execute(
                    """
                    INSERT INTO family_plan_deliveries
                        (id, family_plan_id, revision, family_id, profile_id,
                         child_id, pack_id, status)
                    VALUES (%s, %s, 1, %s, %s, %s, %s, 'queued')
                    """,
                    (
                        delivery_id,
                        plan_id,
                        family_id,
                        profile_id,
                        child_id,
                        pack_id,
                    ),
                )
                delivery_ids.append(delivery_id)

            cur.execute(
                """
                INSERT INTO family_plan_requests
                    (account_id, idempotency_key, request_fingerprint,
                     family_plan_id)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    account_id,
                    idempotency_key,
                    fingerprint,
                    plan_id,
                ),
            )

            return FamilyPlanCreationResult(
                family_plan_id=plan_id,
                family_id=family_id,
                child_id=child_id,
                pack_id=pack_id,
                revision=1,
                start_date=start_date,
                end_date=end_date,
                rules=rules,
                delivery_ids=tuple(delivery_ids),
                created=True,
                duplicate=False,
            )
