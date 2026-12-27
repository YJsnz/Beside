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

from dataclasses import dataclass
from datetime import datetime

from psycopg.rows import dict_row

from app.catalog import manifest_access
from app.catalog.manifest_access import InvalidManifestInput, ManifestNotFound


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


# Convenient aliases for internal callers/tests using wording variations.
ack_family_delivery = ack_family_plan_delivery
acknowledge_family_delivery = ack_family_plan_delivery
acknowledge_family_plan_delivery = ack_family_plan_delivery
FamilyPlanDeliveryAckResult = FamilyDeliveryAckResult
DeliveryAckResult = FamilyDeliveryAckResult
