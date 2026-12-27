"""FD-03 internal family plan delivery readiness acknowledgement service.

The caller supplies an already authenticated device principal.  Inside one
PostgreSQL transaction this operation reuses
:func:`app.catalog.manifest_access.read_published_manifest` to revalidate the
device credential and active profile, verify publication scope/expiry and
manifest integrity, and authorize the exact current-version family delivery.
The delivery row is locked ``FOR UPDATE`` after the plan and revision shared
locks, so the authorization check and the transition to ``ready`` are
serialized with concurrent acknowledgements, plan revisions and cancellation.

A repeat acknowledgement of a delivery that is already ``ready`` is idempotent
and does not update ``updated_at``.  Cancelled deliveries and stale revisions
are never restored or promoted.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import datetime

from psycopg.rows import dict_row

from app.catalog import manifest_access
from app.catalog.manifest_access import (
    InvalidManifestInput,
    ManifestCredentialInvalid,
    ManifestIntegrityError,
    ManifestNotFound,
)

DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 100

_CURSOR_PREFIX = b"v1:"
_CURSOR_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,256}\Z", re.ASCII)


@dataclass(frozen=True)
class FamilyDeliveryAckResult:
    """Result of one idempotent family delivery readiness acknowledgement."""

    delivery_id: str
    family_plan_id: str
    revision: int
    family_id: str
    child_id: str
    profile_id: str
    pack_id: str
    status: str
    previous_status: str
    updated_at: datetime | None
    duplicate: bool
    changed: bool
    acknowledged: bool = True

    @property
    def id(self) -> str:
        """Alias for ``delivery_id`` used by some callers."""
        return self.delivery_id

    @property
    def family_plan_delivery_id(self) -> str:
        """Explicit alias for the acknowledged delivery identifier."""
        return self.delivery_id

    @property
    def ready(self) -> bool:
        return self.status == "ready"

    @property
    def idempotent(self) -> bool:
        return self.duplicate


def _validate_id(value, field: str) -> str:
    if type(value) is not str or manifest_access._SAFE_ID.fullmatch(value) is None:
        raise InvalidManifestInput(f"{field} is invalid")
    return value


def ack_family_plan_delivery(
    conn,
    principal,
    delivery_id=None,
    profile_id=None,
    pack_id=None,
) -> FamilyDeliveryAckResult:
    """Confirm one authorized current-version delivery as ``ready``.

    ``principal`` must already be authenticated by the device-credential route;
    the credential is still revalidated inside this transaction by
    ``read_published_manifest``.  ``delivery_id``, ``profile_id`` and
    ``pack_id`` must all identify the same effective device profile and the
    current revision of an active family plan.  The operation opens its own
    transaction (or savepoint when an outer transaction already exists), so
    authorization, the delivery ``FOR UPDATE`` lock and the status update
    commit or roll back together.
    """
    delivery_id = _validate_id(delivery_id, "delivery_id")
    profile_id = _validate_id(profile_id, "profile_id")
    pack_id = _validate_id(pack_id, "pack_id")

    with conn.transaction():
        # Reuse the published-manifest authorization, credential expiry,
        # publication expiry and manifest integrity checks in update lock mode.
        # The delivery row remains FOR UPDATE locked until this outer
        # transaction finishes.
        manifest_access.read_published_manifest(
            conn,
            principal,
            pack_id=pack_id,
            profile_id=profile_id,
            delivery_id=delivery_id,
            lock_mode="update",
        )

        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT d.id AS delivery_id,
                       d.family_plan_id,
                       d.revision,
                       d.family_id,
                       d.child_id,
                       d.profile_id,
                       d.pack_id,
                       d.status,
                       d.updated_at
                  FROM family_plan_deliveries AS d
                 WHERE d.id = %s
                 FOR UPDATE OF d
                """,
                (delivery_id,),
            )
            delivery = cur.fetchone()
            if delivery is None:
                raise ManifestNotFound("authorized family delivery not found")
            if delivery["status"] == "cancelled":
                raise ManifestNotFound("family delivery is cancelled")

            previous_status = delivery["status"]
            if previous_status == "ready":
                return FamilyDeliveryAckResult(
                    delivery_id=delivery["delivery_id"],
                    family_plan_id=delivery["family_plan_id"],
                    revision=delivery["revision"],
                    family_id=delivery["family_id"],
                    child_id=delivery["child_id"],
                    profile_id=delivery["profile_id"],
                    pack_id=delivery["pack_id"],
                    status="ready",
                    previous_status="ready",
                    updated_at=delivery["updated_at"],
                    duplicate=True,
                    changed=False,
                )

            cur.execute(
                """
                UPDATE family_plan_deliveries
                   SET status = 'ready'
                 WHERE id = %s
                   AND status <> 'cancelled'
                   AND status <> 'ready'
                RETURNING status, updated_at
                """,
                (delivery_id,),
            )
            updated = cur.fetchone()
            if updated is None:
                raise ManifestNotFound("authorized family delivery not found")

            return FamilyDeliveryAckResult(
                delivery_id=delivery["delivery_id"],
                family_plan_id=delivery["family_plan_id"],
                revision=delivery["revision"],
                family_id=delivery["family_id"],
                child_id=delivery["child_id"],
                profile_id=delivery["profile_id"],
                pack_id=delivery["pack_id"],
                status=updated["status"],
                previous_status=previous_status,
                updated_at=updated["updated_at"],
                duplicate=False,
                changed=True,
            )


@dataclass(frozen=True)
class FamilyDeliveryListItem:
    """Minimal discovery view of one authorized family delivery."""

    delivery_id: str
    pack_id: str

    @property
    def id(self) -> str:
        return self.delivery_id

    def as_dict(self) -> dict:
        return {"delivery_id": self.delivery_id, "pack_id": self.pack_id}

    def keys(self):
        return ("delivery_id", "pack_id")

    def __getitem__(self, key):
        if key == "delivery_id":
            return self.delivery_id
        if key == "pack_id":
            return self.pack_id
        raise KeyError(key)


@dataclass(frozen=True)
class FamilyDeliveryListResult:
    """One page of authorized family delivery discovery results."""

    items: list[FamilyDeliveryListItem]
    next_cursor: str | None = None

    @property
    def cursor(self) -> str | None:
        """Alias for ``next_cursor``."""
        return self.next_cursor

    @property
    def next_page_cursor(self) -> str | None:
        """Explicit alias for ``next_cursor``."""
        return self.next_cursor

    def keys(self):
        return ("items", "next_cursor")

    def __getitem__(self, key):
        if key == "items":
            return self.items
        if key == "next_cursor":
            return self.next_cursor
        raise KeyError(key)


def encode_delivery_cursor(delivery_id) -> str:
    """Encode the last delivery id of a page as an opaque cursor."""
    delivery_id = _validate_id(delivery_id, "delivery_id")
    raw = _CURSOR_PREFIX + delivery_id.encode("ascii")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_delivery_cursor(cursor) -> str:
    """Strictly decode and validate an opaque delivery-list cursor."""
    if (
        type(cursor) is not str
        or not cursor
        or _CURSOR_PATTERN.fullmatch(cursor) is None
    ):
        raise InvalidManifestInput("cursor is invalid")
    padded = cursor + ("=" * (-len(cursor) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception:
        raise InvalidManifestInput("cursor is invalid")
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != cursor:
        raise InvalidManifestInput("cursor is invalid")
    if not raw.startswith(_CURSOR_PREFIX):
        raise InvalidManifestInput("cursor is invalid")
    try:
        delivery_id = raw[len(_CURSOR_PREFIX):].decode("ascii")
    except (UnicodeDecodeError, AttributeError):
        raise InvalidManifestInput("cursor is invalid")
    if not manifest_access._is_safe_id(delivery_id):
        raise InvalidManifestInput("cursor is invalid")
    return delivery_id


def _validate_limit(limit) -> int:
    if type(limit) is not int:
        raise InvalidManifestInput("limit is invalid")
    if limit < 1 or limit > MAX_LIST_LIMIT:
        raise InvalidManifestInput("limit is invalid")
    return limit


def _is_credential_expired(expires_at, db_now) -> bool:
    return not manifest_access._is_after(expires_at, db_now)


def list_family_plan_deliveries(
    conn,
    principal,
    profile_id=None,
    cursor=None,
    limit=DEFAULT_LIST_LIMIT,
) -> FamilyDeliveryListResult:
    """List currently authorized family deliveries for one device profile.

    ``principal`` must already be authenticated by the device-credential
    route; the credential and active device/binding/profile context are
    revalidated inside this read-only transaction using the same predicates and
    lock order as ``read_published_manifest``.  Only non-cancelled deliveries
    addressed to this exact active profile under an active plan's current
    revision and an authorized, unexpired publication are returned, ordered by
    stable delivery id.  The operation never changes delivery or plan state;
    downloading a manifest or acknowledging a delivery still has to
    reauthorize independently.
    """
    device_id = getattr(principal, "device_id", None)
    credential_id = getattr(principal, "credential_id", None)
    principal_binding_id = getattr(principal, "binding_id", None)
    if not (
        manifest_access._is_safe_id(device_id)
        and manifest_access._is_safe_id(credential_id)
        and manifest_access._is_safe_id(principal_binding_id)
    ):
        raise ManifestCredentialInvalid("invalid device principal")

    profile_id = _validate_id(profile_id, "profile_id")
    after_id = None if cursor is None else decode_delivery_cursor(cursor)
    limit = _validate_limit(limit)

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            # Same active device/binding/profile context and shared lock as
            # manifest authorization, blocking revocation/context updates
            # while remaining compatible with family-plan services' shared
            # profile locks.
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
                 FOR SHARE OF d, b, p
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
            if _is_credential_expired(
                credential["expires_at"], credential_now
            ):
                raise ManifestCredentialInvalid("credential is expired")

            # Read at most limit+1 candidate deliveries from an unlocked
            # snapshot first.  No plan rows are locked for the whole history;
            # only the plans of the candidates in this page window are locked
            # below, in the stable family-plan lock order.
            cursor_clause = ""
            snapshot_params: list = [
                context["family_id"],
                context["child_id"],
                profile_id,
                context["family_id"],
                context["child_id"],
            ]
            if after_id is not None:
                cursor_clause = 'AND d.id COLLATE "C" > %s'
                snapshot_params.append(after_id)
            snapshot_params.extend([context["family_id"], limit + 1])

            cur.execute(
                f"""
                SELECT d.id AS delivery_id,
                       d.family_plan_id AS family_plan_id
                  FROM family_plan_deliveries AS d
                  JOIN family_plans AS p
                    ON p.id = d.family_plan_id
                   AND p.family_id = d.family_id
                   AND p.child_id = d.child_id
                  JOIN family_plan_revisions AS r
                    ON r.family_plan_id = d.family_plan_id
                   AND r.revision = d.revision
                   AND r.family_id = d.family_id
                   AND r.child_id = d.child_id
                   AND r.pack_id = d.pack_id
                  JOIN story_packs AS sp
                    ON sp.id = d.pack_id
                  JOIN story_pack_publications AS pub
                    ON pub.pack_id = sp.id
                 WHERE p.family_id = %s
                   AND p.child_id = %s
                   AND p.status = 'active'
                   AND d.profile_id = %s
                   AND d.family_id = %s
                   AND d.child_id = %s
                   AND d.status <> 'cancelled'
                   AND d.revision = (
                       SELECT max(r2.revision)
                         FROM family_plan_revisions AS r2
                        WHERE r2.family_plan_id = d.family_plan_id
                   )
                   {cursor_clause}
                   AND (
                       (pub.visibility = 'public' AND pub.family_id IS NULL)
                       OR (pub.visibility = 'family' AND pub.family_id = %s)
                   )
                   AND pub.expires_at > clock_timestamp()
                 ORDER BY d.id COLLATE "C" ASC
                 LIMIT %s
                """,
                tuple(snapshot_params),
            )
            candidates = cur.fetchall()
            candidate_ids = []
            for candidate in candidates:
                delivery_id = candidate["delivery_id"]
                family_plan_id = candidate["family_plan_id"]
                if not (
                    manifest_access._is_safe_id(delivery_id)
                    and manifest_access._is_safe_id(family_plan_id)
                ):
                    raise ManifestIntegrityError(
                        "stored family delivery metadata is invalid"
                    )
                candidate_ids.append(delivery_id)

            if candidate_ids:
                plan_ids = sorted(
                    {row["family_plan_id"] for row in candidates}
                )
                # Lock only the plans involved in this candidate window, in a
                # deterministic order compatible with the family-plan service.
                cur.execute(
                    """
                    SELECT p.id AS family_plan_id
                      FROM family_plans AS p
                     WHERE p.id = ANY(%s::text[])
                     ORDER BY p.id COLLATE "C"
                     FOR SHARE OF p
                    """,
                    (plan_ids,),
                )
                cur.fetchall()

                # Re-check the candidate rows with a fresh statement snapshot
                # after any plan lock wait.  Concurrent cancellation, revision
                # insertion, status changes or scope changes therefore filter
                # the stale candidates out instead of leaking them.
                cur.execute(
                    """
                    SELECT d.id AS delivery_id,
                           d.pack_id AS pack_id,
                           pub.expires_at AS publication_expires_at
                      FROM family_plan_deliveries AS d
                      JOIN family_plans AS p
                        ON p.id = d.family_plan_id
                       AND p.family_id = d.family_id
                       AND p.child_id = d.child_id
                      JOIN family_plan_revisions AS r
                        ON r.family_plan_id = d.family_plan_id
                       AND r.revision = d.revision
                       AND r.family_id = d.family_id
                       AND r.child_id = d.child_id
                       AND r.pack_id = d.pack_id
                      JOIN story_packs AS sp
                        ON sp.id = d.pack_id
                      JOIN story_pack_publications AS pub
                        ON pub.pack_id = sp.id
                     WHERE d.id = ANY(%s::text[])
                       AND p.family_id = %s
                       AND p.child_id = %s
                       AND p.status = 'active'
                       AND d.profile_id = %s
                       AND d.family_id = %s
                       AND d.child_id = %s
                       AND d.status <> 'cancelled'
                       AND d.revision = (
                           SELECT max(r2.revision)
                             FROM family_plan_revisions AS r2
                            WHERE r2.family_plan_id = d.family_plan_id
                       )
                       AND (
                           (pub.visibility = 'public'
                            AND pub.family_id IS NULL)
                           OR (pub.visibility = 'family'
                               AND pub.family_id = %s)
                       )
                     ORDER BY d.id COLLATE "C" ASC
                     FOR SHARE OF d, p, r, sp, pub
                    """,
                    (
                        candidate_ids,
                        context["family_id"],
                        context["child_id"],
                        profile_id,
                        context["family_id"],
                        context["child_id"],
                        context["family_id"],
                    ),
                )
                verified_rows = {
                    row["delivery_id"]: row for row in cur.fetchall()
                }
            else:
                verified_rows = {}

            # Final check against the wall clock after every authorization
            # lock and re-check, including any wait for plan/delivery updates.
            cur.execute("SELECT clock_timestamp() AS db_now")
            db_now = cur.fetchone()["db_now"]
            if _is_credential_expired(credential["expires_at"], db_now):
                raise ManifestCredentialInvalid("credential is expired")

            valid_rows = []
            for candidate_id in candidate_ids:
                row = verified_rows.get(candidate_id)
                if row is None:
                    continue
                # Each returned publication must still be unexpired after the
                # page locks were acquired.
                if not manifest_access._is_after(
                    row["publication_expires_at"], db_now
                ):
                    continue
                valid_rows.append(row)

            filtered = len(valid_rows) < len(candidate_ids)
            if len(valid_rows) > limit:
                page_rows = valid_rows[:limit]
            else:
                page_rows = valid_rows

            items: list[FamilyDeliveryListItem] = []
            for row in page_rows:
                delivery_id = row["delivery_id"]
                pack_id = row["pack_id"]
                if not (
                    manifest_access._is_safe_id(delivery_id)
                    and manifest_access._is_safe_id(pack_id)
                ):
                    raise ManifestIntegrityError(
                        "stored family delivery metadata is invalid"
                    )
                items.append(
                    FamilyDeliveryListItem(
                        delivery_id=delivery_id, pack_id=pack_id
                    )
                )

            if len(valid_rows) > limit:
                next_cursor = encode_delivery_cursor(items[-1].delivery_id)
            elif filtered and len(candidate_ids) > limit:
                # Some scanned candidates were filtered out after locking.
                # Advance strictly past the last scanned candidate so the next
                # page cannot miss valid deliveries after that window.
                last_scanned = candidate_ids[-1]
                if not manifest_access._is_safe_id(last_scanned):
                    raise ManifestIntegrityError(
                        "stored family delivery metadata is invalid"
                    )
                next_cursor = encode_delivery_cursor(last_scanned)
            else:
                next_cursor = None
            return FamilyDeliveryListResult(
                items=items, next_cursor=next_cursor
            )


# Convenient aliases for internal callers/tests using wording variations.
ack_family_delivery = ack_family_plan_delivery
acknowledge_family_delivery = ack_family_plan_delivery
acknowledge_family_plan_delivery = ack_family_plan_delivery
FamilyPlanDeliveryAckResult = FamilyDeliveryAckResult
DeliveryAckResult = FamilyDeliveryAckResult

# FD-06 list aliases for callers/tests using wording variations.
list_family_deliveries = list_family_plan_deliveries
list_deliveries = list_family_plan_deliveries
FamilyPlanDeliveryListResult = FamilyDeliveryListResult
DeliveryListResult = FamilyDeliveryListResult
FamilyPlanDeliveryListItem = FamilyDeliveryListItem
DeliveryListItem = FamilyDeliveryListItem
