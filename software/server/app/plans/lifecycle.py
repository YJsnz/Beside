"""PLAN-03/PLAN-04 internal family plan lifecycle services.

This module revises or cancels an existing family plan for one authenticated
account.  The caller supplies the already authenticated ``account_id``;
authorization is rechecked inside the same PostgreSQL transaction that
performs the lifecycle change.

``update_family_plan`` locks the active account, the family plan itself and the
active guardian relationship for the plan's child ``FOR UPDATE``/``FOR SHARE``,
verifies that the plan is active and that ``expected_revision`` is the current
revision, reuses the plan creation checks for the publication and selected
segments, inserts an immutable new revision, cancels non-cancelled deliveries
of older revisions, and queues deliveries for every currently effective device
profile of the child.

``cancel_family_plan`` locks the active account, the family plan itself and the
active guardian relationship for the plan's child, verifies the current
revision, marks the plan ``cancelled`` and cancels every non-cancelled
delivery.  Repeating a cancel for an already cancelled plan with the matching
revision is idempotent and preserves the original cancellation timestamp.

Both operations are terminal for cancellation: existing revisions and reading
sessions are never changed, and a cancelled plan can never be restored or
receive new deliveries.

The functions are internal server-side operations.  They do not implement
HTTP routes.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime

from psycopg.rows import dict_row

from app.plans import service
from app.plans.service import (
    FamilyPlanAccessDenied,
    FamilyPlanError,
    FamilyPlanManifestIntegrityError,
    FamilyPlanPackUnavailable,
    InvalidFamilyPlanDates,
    InvalidFamilyPlanInput,
    InvalidFamilyPlanSegments,
)


class FamilyPlanRevisionConflict(FamilyPlanError, ValueError):
    """Raised when a plan is cancelled or ``expected_revision`` is stale."""


# Convenient aliases used by callers/tests wording revision or general conflict.
FamilyPlanConflict = FamilyPlanRevisionConflict
FamilyPlanStaleRevision = FamilyPlanRevisionConflict
FamilyPlanCancelConflict = FamilyPlanRevisionConflict


@dataclass(frozen=True)
class FamilyPlanRevisionResult:
    """Result of one successful family plan revision update."""

    family_plan_id: str
    family_id: str
    child_id: str
    pack_id: str
    previous_revision: int
    revision: int
    start_date: date
    end_date: date
    rules: dict
    delivery_ids: tuple[str, ...]
    cancelled_delivery_ids: tuple[str, ...] = ()
    updated: bool = True

    @property
    def expected_revision(self) -> int:
        return self.previous_revision

    @property
    def old_revision(self) -> int:
        return self.previous_revision

    @property
    def new_revision(self) -> int:
        return self.revision

    @property
    def created(self) -> bool:
        return False

    @property
    def duplicate(self) -> bool:
        return False


FamilyPlanUpdateResult = FamilyPlanRevisionResult


@dataclass(frozen=True)
class FamilyPlanCancelResult:
    """Result of one idempotent family plan cancellation."""

    family_plan_id: str
    family_id: str
    child_id: str
    revision: int
    status: str
    cancelled_at: datetime | None
    cancelled_delivery_ids: tuple[str, ...] = ()
    cancelled: bool = True
    updated: bool = True
    duplicate: bool = False

    @property
    def family_plan_status(self) -> str:
        return self.status

    @property
    def current_revision(self) -> int:
        return self.revision

    @property
    def expected_revision(self) -> int:
        return self.revision

    @property
    def previous_revision(self) -> int:
        return self.revision

    @property
    def is_cancelled(self) -> bool:
        return self.status == "cancelled"

    @property
    def already_cancelled(self) -> bool:
        return self.duplicate

    @property
    def idempotent(self) -> bool:
        return self.duplicate

    @property
    def changed(self) -> bool:
        return self.updated

    @property
    def created(self) -> bool:
        return False


FamilyPlanCancellationResult = FamilyPlanCancelResult


def _validate_expected_revision(value) -> int:
    if type(value) is not int or value <= 0:
        raise InvalidFamilyPlanInput(
            "expected_revision must be a positive integer"
        )
    return value


def _lock_publication(cur, pack_id: str, family_id: str) -> tuple[str, ...]:
    """Lock and validate one publication exactly like plan creation.

    Returns the manifest segment order so the selected segments can be checked
    against it by the creation service helper.
    """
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
        raise FamilyPlanPackUnavailable("published story pack not found")

    cur.execute("SELECT clock_timestamp() AS db_now")
    db_now = cur.fetchone()["db_now"]
    if not service._is_after(publication["expires_at"], db_now):
        raise FamilyPlanPackUnavailable("story pack publication is expired")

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

    return service._verify_publication_manifest(publication)


def update_family_plan(
    conn,
    account_id,
    plan_id,
    expected_revision,
    pack_id,
    segment_ids,
    start_date,
    end_date,
):
    """Revise an active family plan inside one transaction.

    ``account_id`` must already be authenticated by the caller.  The operation
    revalidates and locks the active account, the plan's active guardian
    relationship, the plan row itself and the published story pack inside its
    own transaction (or savepoint when the caller has an outer transaction).
    A stale ``expected_revision`` or cancelled plan is rejected as a conflict,
    and any failure rolls back the new revision, delivery cancellation and new
    deliveries together.
    """
    account_id = service._validate_id(account_id, "account_id")
    plan_id = service._validate_id(plan_id, "plan_id")
    expected_revision = _validate_expected_revision(expected_revision)
    pack_id = service._validate_id(pack_id, "pack_id")
    selected_segments = service._validate_segment_ids(segment_ids)
    start_date, end_date = service._validate_dates(start_date, end_date)
    rules = service._build_rules(selected_segments)
    rules_json = json.dumps(
        rules,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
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
                    "account is not active for family plan revision"
                )

            # Lock the family plan itself and read its immutable scope.
            cur.execute(
                """
                SELECT p.id AS family_plan_id,
                       p.family_id,
                       p.child_id,
                       p.status
                  FROM family_plans AS p
                 WHERE p.id = %s
                 FOR UPDATE OF p
                """,
                (plan_id,),
            )
            plan = cur.fetchone()
            if plan is None:
                raise FamilyPlanAccessDenied(
                    "family plan is not available for revision"
                )

            # Lock the active guardian relationship for this plan's child.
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
                (account_id, plan["child_id"]),
            )
            relationship = cur.fetchone()
            if relationship is None:
                raise FamilyPlanAccessDenied(
                    "active guardian relationship not found"
                )
            family_id = relationship["family_id"]
            child_id = relationship["child_id"]
            if family_id != plan["family_id"]:
                raise FamilyPlanAccessDenied(
                    "family plan is not in this guardian family"
                )

            # A cancelled plan is terminal and cannot be modified.
            if plan["status"] != "active":
                raise FamilyPlanRevisionConflict(
                    "cancelled family plan cannot be revised"
                )

            # The expected revision must be the current (highest) revision.
            cur.execute(
                """
                SELECT max(r.revision) AS current_revision
                  FROM family_plan_revisions AS r
                 WHERE r.family_plan_id = %s
                """,
                (plan_id,),
            )
            current_revision = cur.fetchone()["current_revision"]
            if current_revision is None:
                raise FamilyPlanManifestIntegrityError(
                    "family plan has no current revision"
                )
            if expected_revision != current_revision:
                raise FamilyPlanRevisionConflict(
                    "expected_revision does not match current revision"
                )

            # Lock and validate the story pack publication with the same
            # publication scope, expiry and manifest integrity checks used by
            # family plan creation.
            manifest_order = _lock_publication(cur, pack_id, family_id)
            service._validate_selected_segments(
                selected_segments, manifest_order
            )

            # Find currently effective device profiles of this child, locking
            # the active device/binding/profile context used by deliveries.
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

            new_revision = current_revision + 1
            cur.execute(
                """
                INSERT INTO family_plan_revisions
                    (family_plan_id, revision, family_id, child_id, pack_id,
                     start_date, end_date, rules)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                """,
                (
                    plan_id,
                    new_revision,
                    family_id,
                    child_id,
                    pack_id,
                    start_date,
                    end_date,
                    rules_json,
                ),
            )

            # Cancel every non-cancelled delivery of older revisions, while
            # preserving the delivery rows and already-cancelled history.
            cur.execute(
                """
                UPDATE family_plan_deliveries
                   SET status = 'cancelled'
                 WHERE family_plan_id = %s
                   AND revision < %s
                   AND status <> 'cancelled'
                RETURNING id
                """,
                (plan_id, new_revision),
            )
            cancelled_delivery_ids = tuple(
                sorted(row["id"] for row in cur.fetchall())
            )

            # Queue deliveries for the new revision only for effective child
            # profiles, exactly like plan creation.
            delivery_ids = []
            for profile_id in profile_ids:
                delivery_id = str(uuid.uuid4())
                cur.execute(
                    """
                    INSERT INTO family_plan_deliveries
                        (id, family_plan_id, revision, family_id, profile_id,
                         child_id, pack_id, status)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 'queued')
                    """,
                    (
                        delivery_id,
                        plan_id,
                        new_revision,
                        family_id,
                        profile_id,
                        child_id,
                        pack_id,
                    ),
                )
                delivery_ids.append(delivery_id)

            return FamilyPlanRevisionResult(
                family_plan_id=plan_id,
                family_id=family_id,
                child_id=child_id,
                pack_id=pack_id,
                previous_revision=current_revision,
                revision=new_revision,
                start_date=start_date,
                end_date=end_date,
                rules=rules,
                delivery_ids=tuple(delivery_ids),
                cancelled_delivery_ids=cancelled_delivery_ids,
                updated=True,
            )


def cancel_family_plan(conn, account_id, plan_id, expected_revision):
    """Cancel a family plan idempotently inside one transaction.

    ``account_id`` must already be authenticated by the caller.  The operation
    revalidates and locks the active account, the plan row itself ``FOR
    UPDATE`` and the plan's active same-family guardian relationship inside its
    own transaction (or savepoint when the caller has an outer transaction).
    The current revision must match ``expected_revision``, otherwise a stale
    version conflict is raised without changing anything.

    An active plan is marked ``cancelled`` and every non-cancelled delivery of
    the plan (across all revisions) is marked ``cancelled``.  Revisions,
    reading sessions and existing delivery rows are preserved; a cancelled
    plan can never be restored.  Repeating the call for an already cancelled
    plan with the matching revision is idempotent, preserves the original
    ``cancelled_at`` timestamp and returns a duplicate result.  Any failure
    rolls the plan and delivery cancellation back together.
    """
    account_id = service._validate_id(account_id, "account_id")
    plan_id = service._validate_id(plan_id, "plan_id")
    expected_revision = _validate_expected_revision(expected_revision)

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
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
                    "account is not active for family plan cancellation"
                )

            # Lock the family plan itself and read its immutable scope and
            # current lifecycle state.
            cur.execute(
                """
                SELECT p.id AS family_plan_id,
                       p.family_id,
                       p.child_id,
                       p.status,
                       p.cancelled_at
                  FROM family_plans AS p
                 WHERE p.id = %s
                 FOR UPDATE OF p
                """,
                (plan_id,),
            )
            plan = cur.fetchone()
            if plan is None:
                raise FamilyPlanAccessDenied(
                    "family plan is not available for cancellation"
                )

            # Lock the active guardian relationship for this plan's child.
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
                (account_id, plan["child_id"]),
            )
            relationship = cur.fetchone()
            if relationship is None:
                raise FamilyPlanAccessDenied(
                    "active guardian relationship not found"
                )
            family_id = relationship["family_id"]
            child_id = relationship["child_id"]
            if family_id != plan["family_id"]:
                raise FamilyPlanAccessDenied(
                    "family plan is not in this guardian family"
                )

            # The expected revision must be the current (highest) revision.
            # This is checked even for an already cancelled plan so only the
            # matching revision is accepted as an idempotent replay.
            cur.execute(
                """
                SELECT max(r.revision) AS current_revision
                  FROM family_plan_revisions AS r
                 WHERE r.family_plan_id = %s
                """,
                (plan_id,),
            )
            current_revision = cur.fetchone()["current_revision"]
            if current_revision is None:
                raise FamilyPlanManifestIntegrityError(
                    "family plan has no current revision"
                )
            if expected_revision != current_revision:
                raise FamilyPlanRevisionConflict(
                    "expected_revision does not match current revision"
                )

            already_cancelled = plan["status"] == "cancelled"
            if already_cancelled:
                # Cancellation is one-way: never touch the plan row again and
                # preserve the original cancelled_at timestamp.
                cancelled_at = plan["cancelled_at"]
                if cancelled_at is None:
                    raise FamilyPlanManifestIntegrityError(
                        "cancelled family plan has no cancellation timestamp"
                    )
            else:
                cur.execute(
                    """
                    UPDATE family_plans
                       SET status = 'cancelled'
                     WHERE id = %s
                       AND status = 'active'
                    RETURNING status, cancelled_at
                    """,
                    (plan_id,),
                )
                cancelled_row = cur.fetchone()
                if cancelled_row is None:
                    raise FamilyPlanManifestIntegrityError(
                        "family plan cancellation did not update the plan"
                    )
                cancelled_at = cancelled_row["cancelled_at"]

            # Cancel every non-cancelled delivery of the plan across all
            # revisions.  Delivery rows are preserved and already cancelled
            # history is left untouched; revisions and reading sessions are
            # never modified.
            cur.execute(
                """
                UPDATE family_plan_deliveries
                   SET status = 'cancelled'
                 WHERE family_plan_id = %s
                   AND status <> 'cancelled'
                RETURNING id
                """,
                (plan_id,),
            )
            cancelled_delivery_ids = tuple(
                sorted(row["id"] for row in cur.fetchall())
            )

            return FamilyPlanCancelResult(
                family_plan_id=plan_id,
                family_id=family_id,
                child_id=child_id,
                revision=current_revision,
                status="cancelled",
                cancelled_at=cancelled_at,
                cancelled_delivery_ids=cancelled_delivery_ids,
                cancelled=not already_cancelled,
                updated=not already_cancelled,
                duplicate=already_cancelled,
            )
