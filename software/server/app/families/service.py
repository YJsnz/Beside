"""FAM-02 family creation and guardian removal transactions.

Creation is idempotent per authenticated account and ``Idempotency-Key``:
the first successful request creates one family, an administrator member row,
the first child and its guardian permission inside one transaction, and records
the created IDs with a fingerprint of the request content.  Replays with the
same content return the original IDs; the same key with different content is
rejected as a conflict.  Concurrent requests serialize through the idempotency
primary key.

Guardian removal locks family, membership, access and child rows in the same
parent-before-child order used by the database guard triggers, and re-reads the
operator's family membership and guardian relationship on every request.  Only
the matching ``child_access`` row is deleted; the family member row and every
other child's permissions remain untouched.  The last effective guardian for a
child cannot be removed, downgraded to companion, or ended at the member level.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from typing import NamedTuple

import psycopg
from psycopg.rows import dict_row

MAX_ID_LENGTH = 128
MAX_FAMILY_LABEL_LENGTH = 200
MAX_CHILD_NICKNAME_LENGTH = 100
MAX_IDEMPOTENCY_KEY_LENGTH = 200

_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)
_IDEMPOTENCY_KEY = re.compile(
    rf"[\x21-\x7e]{{1,{MAX_IDEMPOTENCY_KEY_LENGTH}}}\Z", re.ASCII
)


class FamilyError(Exception):
    """Base class for sanitized family operation failures."""


class InvalidFamilyInput(FamilyError, ValueError):
    """Raised when request data fails strict validation."""


class UnauthorizedPrincipal(FamilyError):
    """Raised when the authenticated account is no longer usable."""


class Forbidden(FamilyError):
    """Raised when the operator is not a current guardian of the child."""


class NotFound(FamilyError):
    """Raised when the family, child or guardian relation does not exist."""


class IdempotencyConflict(FamilyError):
    """Raised when one idempotency key is reused with different content."""


class LastGuardianRemoval(FamilyError):
    """Raised when removal would leave a child without an effective guardian."""


class FamilyCreationResult(NamedTuple):
    family_id: str
    member_id: str
    child_id: str
    created: bool


def _validate_text(value: object, *, field: str, max_length: int) -> str:
    if type(value) is not str:
        raise InvalidFamilyInput(f"{field} must be a string")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InvalidFamilyInput(f"{field} is not valid UTF-8") from exc
    if not encoded:
        raise InvalidFamilyInput(f"{field} must be non-empty")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise InvalidFamilyInput(f"{field} contains control characters")
    if not value.strip():
        raise InvalidFamilyInput(f"{field} must be non-empty")
    if len(value) > max_length:
        raise InvalidFamilyInput(f"{field} is too long")
    return value


def validate_family_label(value: object) -> str:
    return _validate_text(
        value, field="family_label", max_length=MAX_FAMILY_LABEL_LENGTH
    )


def validate_child_nickname(value: object) -> str:
    return _validate_text(
        value, field="child_nickname", max_length=MAX_CHILD_NICKNAME_LENGTH
    )


def validate_idempotency_key(value: object) -> str:
    if type(value) is not str:
        raise InvalidFamilyInput("Idempotency-Key must be a string")
    if _IDEMPOTENCY_KEY.fullmatch(value) is None:
        raise InvalidFamilyInput("Idempotency-Key is invalid")
    return value


def validate_id(value: object, *, field: str) -> str:
    if type(value) is not str:
        raise InvalidFamilyInput(f"{field} must be a string")
    if _SAFE_ID.fullmatch(value) is None:
        raise InvalidFamilyInput(f"{field} is invalid")
    return value


def _request_fingerprint(family_label: str, child_nickname: str) -> str:
    canonical = json.dumps(
        {"family_label": family_label, "child_nickname": child_nickname},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _require_active_account(cur, account_id: str) -> None:
    cur.execute(
        """
        SELECT id
        FROM accounts
        WHERE id = %s
          AND disabled_at IS NULL
        FOR SHARE
        """,
        (account_id,),
    )
    if cur.fetchone() is None:
        raise UnauthorizedPrincipal()


def create_family(
    conn,
    account_id: object,
    idempotency_key: object,
    family_label: object,
    child_nickname: object,
) -> FamilyCreationResult:
    """Create a family, its admin member, first child and guardian access.

    The whole operation runs in one transaction on the caller's connection.
    Retries by the same account with the same key and content return the
    original IDs without creating additional rows.
    """
    account_id = validate_id(account_id, field="account_id")
    idempotency_key = validate_idempotency_key(idempotency_key)
    family_label = validate_family_label(family_label)
    child_nickname = validate_child_nickname(child_nickname)
    fingerprint = _request_fingerprint(family_label, child_nickname)

    family_id = str(uuid.uuid4())
    member_id = str(uuid.uuid4())
    child_id = str(uuid.uuid4())

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            _require_active_account(cur, account_id)

            # The deferred FKs let this claim be inserted before the family
            # rows.  A concurrent request with the same account/key blocks on
            # this primary key until the winner commits (or rolls back).
            cur.execute(
                """
                INSERT INTO family_creation_requests (
                    account_id, idempotency_key, request_fingerprint,
                    family_id, member_id, child_id
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (account_id, idempotency_key) DO NOTHING
                RETURNING family_id, member_id, child_id
                """,
                (
                    account_id,
                    idempotency_key,
                    fingerprint,
                    family_id,
                    member_id,
                    child_id,
                ),
            )
            claimed = cur.fetchone()

            if claimed is None:
                cur.execute(
                    """
                    SELECT request_fingerprint,
                           family_id,
                           member_id,
                           child_id
                    FROM family_creation_requests
                    WHERE account_id = %s
                      AND idempotency_key = %s
                    FOR UPDATE
                    """,
                    (account_id, idempotency_key),
                )
                existing = cur.fetchone()
                if existing is None:
                    # The conflicting row was rolled back between statements.
                    raise FamilyError("idempotency claim disappeared")
                if not hmac.compare_digest(
                    existing["request_fingerprint"], fingerprint
                ):
                    raise IdempotencyConflict()
                return FamilyCreationResult(
                    family_id=existing["family_id"],
                    member_id=existing["member_id"],
                    child_id=existing["child_id"],
                    created=False,
                )

            cur.execute(
                """
                INSERT INTO families (id, label)
                VALUES (%s, %s)
                """,
                (family_id, family_label),
            )
            cur.execute(
                """
                INSERT INTO family_members (
                    id, family_id, account_id, is_admin
                )
                VALUES (%s, %s, %s, true)
                """,
                (member_id, family_id, account_id),
            )
            cur.execute(
                """
                INSERT INTO children (id, family_id, nickname)
                VALUES (%s, %s, %s)
                """,
                (child_id, family_id, child_nickname),
            )
            cur.execute(
                """
                INSERT INTO child_access (
                    member_id, child_id, family_id, role
                )
                VALUES (%s, %s, %s, 'guardian')
                """,
                (member_id, child_id, family_id),
            )

    return FamilyCreationResult(
        family_id=family_id,
        member_id=member_id,
        child_id=child_id,
        created=True,
    )


def add_child(conn, account_id, family_id, idempotency_key, nickname):
    """Create a child and guardian grant atomically for the active family administrator."""
    account_id = validate_id(account_id, field="account_id")
    family_id = validate_id(family_id, field="family_id")
    key = validate_idempotency_key(idempotency_key)
    nickname = validate_child_nickname(nickname)
    # The same scoped request always addresses the same child, including after a lost response.
    child_id = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(
        ["beside:add-child", account_id, family_id, key], separators=(",", ":"))))
    with conn.transaction(), conn.cursor() as cur:
        _require_active_account(cur, account_id)
        cur.execute("SELECT id FROM families WHERE id=%s FOR UPDATE", (family_id,))
        if cur.fetchone() is None:
            raise NotFound()
        cur.execute("""SELECT id FROM family_members WHERE family_id=%s AND account_id=%s
                       AND is_admin AND ended_at IS NULL FOR SHARE""", (family_id, account_id))
        member = cur.fetchone()
        if member is None:
            raise Forbidden()
        cur.execute("""INSERT INTO children(id,family_id,nickname) VALUES (%s,%s,%s)
                       ON CONFLICT (id) DO NOTHING RETURNING id""", (child_id, family_id, nickname))
        if cur.fetchone() is not None:
            cur.execute("""INSERT INTO child_access(member_id,child_id,family_id,role)
                           VALUES (%s,%s,%s,'guardian')""", (member[0], child_id, family_id))
        else:
            cur.execute("""SELECT c.nickname FROM children c JOIN child_access a
                           ON a.child_id=c.id AND a.family_id=c.family_id
                           WHERE c.id=%s AND c.family_id=%s AND a.member_id=%s AND a.role='guardian'""",
                        (child_id, family_id, member[0]))
            existing = cur.fetchone()
            if existing is None or existing[0] != nickname:
                raise IdempotencyConflict()
    return child_id


def remove_guardian(
    conn,
    account_id: object,
    family_id: object,
    child_id: object,
    member_id: object,
) -> None:
    """Remove one member's guardian relation for one child.

    The family, membership, access and child rows are locked in that order so
    the transaction follows the same parent-before-child lock order as the
    database guard triggers on member end and role downgrade.  The operator's
    current membership and guardian relation are re-read inside the
    transaction, and the delete is scoped to exactly that child and member.
    The family member row and permissions for other children are never changed.
    """
    account_id = validate_id(account_id, field="account_id")
    family_id = validate_id(family_id, field="family_id")
    child_id = validate_id(child_id, field="child_id")
    member_id = validate_id(member_id, field="member_id")

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            _require_active_account(cur, account_id)

            cur.execute(
                """
                SELECT id
                FROM families
                WHERE id = %s
                FOR UPDATE
                """,
                (family_id,),
            )
            if cur.fetchone() is None:
                raise NotFound()

            # Lock the target member row before any child rows.  Ending an
            # active member locks the member row and then its children in
            # ascending id order, so taking the member/access locks first keeps
            # both paths deadlock-free.
            cur.execute(
                """
                SELECT id, ended_at
                FROM family_members
                WHERE id = %s
                  AND family_id = %s
                FOR UPDATE
                """,
                (member_id, family_id),
            )
            target_member = cur.fetchone()

            # Lock the operator's active membership and guardian access rows
            # before child rows as well; a concurrent member end or role
            # downgrade then serializes with this authorization decision.
            cur.execute(
                """
                SELECT fm.id
                FROM family_members AS fm
                WHERE fm.family_id = %s
                  AND fm.account_id = %s
                  AND fm.ended_at IS NULL
                FOR SHARE
                """,
                (family_id, account_id),
            )
            operator_member = cur.fetchone()

            operator_access = None
            if operator_member is not None:
                cur.execute(
                    """
                    SELECT ca.member_id
                    FROM child_access AS ca
                    JOIN family_members AS fm
                      ON fm.id = ca.member_id
                     AND fm.family_id = ca.family_id
                    WHERE ca.family_id = %s
                      AND ca.child_id = %s
                      AND ca.role = 'guardian'
                      AND ca.member_id = %s
                      AND fm.account_id = %s
                      AND fm.ended_at IS NULL
                    FOR SHARE OF fm, ca
                    """,
                    (
                        family_id,
                        child_id,
                        operator_member["id"],
                        account_id,
                    ),
                )
                operator_access = cur.fetchone()

            target = None
            if target_member is not None:
                cur.execute(
                    """
                    SELECT fm.ended_at
                    FROM child_access AS ca
                    JOIN family_members AS fm
                      ON fm.id = ca.member_id
                     AND fm.family_id = ca.family_id
                    WHERE ca.family_id = %s
                      AND ca.child_id = %s
                      AND ca.member_id = %s
                      AND ca.role = 'guardian'
                    FOR UPDATE OF ca, fm
                    """,
                    (family_id, child_id, member_id),
                )
                target = cur.fetchone()
                # Match the database guard triggers' stable child lock order.
                cur.execute(
                    """
                    SELECT c.id
                    FROM children AS c
                    WHERE c.family_id = %s
                      AND c.id IN (
                          SELECT ca.child_id
                          FROM child_access AS ca
                          WHERE ca.member_id = %s
                            AND ca.family_id = %s
                            AND ca.role = 'guardian'
                      )
                    ORDER BY c.id
                    FOR UPDATE
                    """,
                    (family_id, member_id, family_id),
                )
                cur.fetchall()

            cur.execute(
                """
                SELECT id
                FROM children
                WHERE id = %s
                  AND family_id = %s
                FOR UPDATE
                """,
                (child_id, family_id),
            )
            if cur.fetchone() is None:
                raise NotFound()

            if operator_member is None or operator_access is None:
                raise Forbidden()

            if target_member is None or target is None:
                raise NotFound()

            if target["ended_at"] is None:
                cur.execute(
                    """
                    SELECT count(*) AS guardian_count
                    FROM child_access AS ca
                    JOIN family_members AS fm
                      ON fm.id = ca.member_id
                     AND fm.family_id = ca.family_id
                    WHERE ca.family_id = %s
                      AND ca.child_id = %s
                      AND ca.role = 'guardian'
                      AND fm.ended_at IS NULL
                    """,
                    (family_id, child_id),
                )
                guardian_count = int(
                    cur.fetchone()["guardian_count"]
                )
                if guardian_count <= 1:
                    raise LastGuardianRemoval()

            try:
                cur.execute(
                    """
                    DELETE FROM child_access
                    WHERE family_id = %s
                      AND child_id = %s
                      AND member_id = %s
                      AND role = 'guardian'
                    """,
                    (family_id, child_id, member_id),
                )
            except psycopg.errors.CheckViolation:
                # Database trigger safeguard for the last guardian invariant.
                raise LastGuardianRemoval() from None
            if cur.rowcount != 1:
                raise NotFound()
