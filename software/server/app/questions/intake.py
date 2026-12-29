"""Q-01 trusted question persistence and teacher-consent routing.

This module is an internal, server-side service operation only; it does not
define or call an HTTP route.  The caller supplies an already authenticated
device principal.  Inside a single PostgreSQL transaction the operation:

* validates bounded opaque identifiers and bounded non-blank question text;
* reuses :func:`app.catalog.manifest_access.read_published_manifest` so the
  active device/binding/profile context, device credential, publication,
  assignment or free-reading authorization are locked and rechecked;
* resolves the child and family strictly from the caller's active profile;
* verifies the segment exists in the verified published manifest;
* persists one immutable question row keyed idempotently by
  ``(device_id, source_event_id)``, returning the existing row for an
  identical replay and rejecting changed content as a conflict;
* for an assignment question only, creates one teacher delivery if a currently
  active unrevoked, unexpired ``question_text`` class grant exists for the exact
  same enrollment and was granted by an active guardian of this child in this
  family.  The grant, guardian-member, guardian-access and account rows are
  locked before the database wall clock is read and the time bounds are
  checked;
* never creates a teacher delivery for free reading, and never adds one during
  a duplicate replay even if consent has changed since the original intake.

No audio is stored.  Original question and delivery rows are immutable history;
revoking consent changes only the referenced class grant, and future readers
must recheck the current grant and active guardian relationship.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import NamedTuple, Optional

from psycopg.rows import dict_row

from ..catalog import manifest_access

MAX_ID_LENGTH = 128
MAX_QUESTION_TEXT_LENGTH = 500
QUESTION_TEXT_PURPOSE = "question_text"

# Opaque service-issued IDs: printable, non-whitespace ASCII, length bounded.
_SAFE_ID = re.compile(r"[\x21-\x7e]{1,128}\Z", re.ASCII)


class QuestionIntakeError(Exception):
    """Base class for sanitized question-intake failures."""


class InvalidQuestionInput(QuestionIntakeError, ValueError):
    """Raised when request identifiers or question text are malformed."""


class QuestionConflict(QuestionIntakeError):
    """Raised when a source event id is reused with different content."""


class QuestionNotFound(QuestionIntakeError):
    """Raised when the authorized question context is not available."""


class QuestionSegmentNotFound(QuestionNotFound):
    """Raised when the segment id is absent from the published manifest."""


class QuestionIntegrityError(QuestionIntakeError):
    """Raised when verified manifest bytes cannot be interpreted safely."""


class QuestionIntakeResult(NamedTuple):
    """Outcome of one question-intake call.

    ``teacher_delivery_id`` is the teacher delivery created by this invocation
    only.  It is ``None`` for a family-only question, for free reading, and for
    every duplicate replay (which never adds a delivery).
    """

    question_id: str
    teacher_delivery_id: Optional[str]
    created: bool

    @property
    def duplicate(self) -> bool:
        return not self.created


def _is_safe_id(value) -> bool:
    return type(value) is str and _SAFE_ID.fullmatch(value) is not None


def _require_id(value, field: str) -> str:
    if not _is_safe_id(value):
        raise InvalidQuestionInput(f"{field} is invalid")
    return value


def _validate_question_text(value) -> str:
    if type(value) is not str:
        raise InvalidQuestionInput("question_text must be a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidQuestionInput(
            "question_text is not valid UTF-8"
        ) from None
    if "\x00" in value:
        raise InvalidQuestionInput("question_text contains NUL")
    if not value or not value.strip():
        raise InvalidQuestionInput("question_text must be non-blank")
    if len(value) > MAX_QUESTION_TEXT_LENGTH:
        raise InvalidQuestionInput(
            f"question_text must be at most {MAX_QUESTION_TEXT_LENGTH} characters"
        )
    return value


def _manifest_contains_segment(manifest_bytes, segment_id: str) -> bool:
    """Return whether the verified published manifest lists ``segment_id``."""
    try:
        if isinstance(manifest_bytes, memoryview):
            manifest_bytes = manifest_bytes.tobytes()
        elif isinstance(manifest_bytes, bytearray):
            manifest_bytes = bytes(manifest_bytes)
        if not isinstance(manifest_bytes, bytes):
            raise QuestionIntegrityError("published manifest bytes are invalid")
        text = manifest_bytes.decode("utf-8")
        manifest = json.loads(text)
    except QuestionIntegrityError:
        raise
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise QuestionIntegrityError("published manifest is not valid JSON") from None

    if not isinstance(manifest, dict):
        raise QuestionIntegrityError("published manifest is not an object")
    segments = manifest.get("segments")
    if not isinstance(segments, list):
        return False
    for segment in segments:
        if (
            isinstance(segment, dict)
            and segment.get("segmentId") == segment_id
        ):
            return True
    return False


def _select_existing_question(cur, device_id: str, source_event_id: str):
    cur.execute(
        """
        SELECT id,
               device_id,
               source_event_id,
               profile_id,
               child_id,
               family_id,
               pack_id,
               segment_id,
               assignment_id,
               family_delivery_id,
               question_text
          FROM question_requests
         WHERE device_id = %s
           AND source_event_id = %s
         FOR SHARE
        """,
        (device_id, source_event_id),
    )
    return cur.fetchone()


def _resolve_duplicate(
    existing,
    *,
    profile_id: str,
    child_id: str,
    family_id: str,
    pack_id: str,
    segment_id: str,
    assignment_id: Optional[str],
    family_delivery_id: Optional[str],
    question_text: str,
) -> QuestionIntakeResult:
    if (
        existing["profile_id"] != profile_id
        or existing["child_id"] != child_id
        or existing["family_id"] != family_id
        or existing["pack_id"] != pack_id
        or existing["segment_id"] != segment_id
        or existing["assignment_id"] != assignment_id
        or existing["family_delivery_id"] != family_delivery_id
        or existing["question_text"] != question_text
    ):
        raise QuestionConflict(
            "source_event_id is already recorded with different content"
        )
    return QuestionIntakeResult(existing["id"], None, False)


def _load_assignment_context(cur, child_id: str, pack_id: str, assignment_id: str):
    cur.execute(
        """
        SELECT a.id AS assignment_id,
               a.enrollment_id,
               a.class_id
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
         WHERE a.id = %s
           AND a.child_id = %s
           AND a.pack_id = %s
           AND a.status IN ('pending', 'reading')
         LIMIT 1
         FOR SHARE OF a, t, e
        """,
        (assignment_id, child_id, pack_id),
    )
    return cur.fetchone()


def _lock_guardian_question_text_grant(
    cur,
    *,
    child_id: str,
    family_id: str,
    enrollment_id: str,
    class_id: str,
):
    """Lock the candidate consent grant and the granting guardian rows.

    The grant must be an unrevoked ``question_text`` grant for the exact same
    enrollment/child/class and its ``given_by`` account must be an active
    guardian of this child in this family.  Time bounds are intentionally
    checked by the caller with ``clock_timestamp()`` only after these locks are
    held.
    """
    cur.execute(
        """
        SELECT g.id AS grant_id,
               g.granted_at,
               g.expires_at,
               fm.id AS guardian_member_id
          FROM class_grants AS g
          JOIN accounts AS acc
            ON acc.id = g.given_by
           AND acc.disabled_at IS NULL
          JOIN family_members AS fm
            ON fm.account_id = g.given_by
           AND fm.family_id = %s
           AND fm.ended_at IS NULL
          JOIN child_access AS ca
            ON ca.member_id = fm.id
           AND ca.family_id = fm.family_id
           AND ca.child_id = %s
           AND ca.role = 'guardian'
         WHERE g.enrollment_id = %s
           AND g.child_id = %s
           AND g.class_id = %s
           AND g.purpose = 'question_text'
           AND g.revoked_at IS NULL
         LIMIT 1
         FOR SHARE OF g, acc, fm, ca
        """,
        (
            family_id,
            child_id,
            enrollment_id,
            child_id,
            class_id,
        ),
    )
    return cur.fetchone()


def _grant_is_currently_active(grant, db_now) -> bool:
    granted_at = grant["granted_at"]
    expires_at = grant["expires_at"]
    if granted_at is None or granted_at > db_now:
        return False
    if expires_at is not None and expires_at <= db_now:
        return False
    return True


def record_question(
    conn,
    principal,
    source_event_id,
    profile_id,
    pack_id,
    segment_id,
    question_text,
    assignment_id=None,
    delivery_id=None,
    teacher_grant_id=None,
) -> QuestionIntakeResult:
    """Persist one trusted child question and route teacher consent if valid.

    ``principal`` must be an authenticated device principal carrying
    ``device_id``, ``binding_id`` and ``credential_id``; it is revalidated by
    :func:`read_published_manifest` inside the transaction.  Child and family
    ownership are always derived from the active profile context, never from
    the request.  The operation participates in one PostgreSQL transaction
    (a savepoint when the caller already opened one); any failure rolls back
    the question and any teacher delivery atomically.
    """
    source_event_id = _require_id(source_event_id, "source_event_id")
    profile_id = _require_id(profile_id, "profile_id")
    pack_id = _require_id(pack_id, "pack_id")
    segment_id = _require_id(segment_id, "segment_id")
    question_text = _validate_question_text(question_text)
    if assignment_id is not None:
        assignment_id = _require_id(assignment_id, "assignment_id")
    if delivery_id is not None:
        delivery_id = _require_id(delivery_id, "delivery_id")
    if assignment_id is not None and delivery_id is not None:
        raise InvalidQuestionInput("reading sources are mutually exclusive")
    if teacher_grant_id is not None:
        teacher_grant_id = _require_id(teacher_grant_id, "teacher_grant_id")
        if assignment_id is None:
            raise InvalidQuestionInput("teacher grant requires an assignment")

    with conn.transaction():
        # One shared transaction: this nested transaction is a savepoint,
        # and every lock acquired by manifest access remains held until we
        # commit or roll back the outer transaction.
        manifest_bytes = manifest_access.read_published_manifest(
            conn,
            principal,
            pack_id=pack_id,
            profile_id=profile_id,
            assignment_id=assignment_id,
            delivery_id=delivery_id,
        )

        device_id = getattr(principal, "device_id", None)
        if not _is_safe_id(device_id):
            raise manifest_access.ManifestCredentialInvalid(
                "invalid device principal"
            )

        with conn.cursor(row_factory=dict_row) as cur:
            # Resolve child/family only from the now-locked active profile.
            cur.execute(
                """
                SELECT p.child_id,
                       p.family_id
                  FROM device_profiles AS p
                  JOIN device_bindings AS b
                    ON b.id = p.binding_id
                   AND b.family_id = p.family_id
                   AND b.ended_at IS NULL
                  JOIN devices AS d
                    ON d.id = b.device_id
                   AND d.state = 'ready'
                 WHERE p.id = %s
                   AND p.ended_at IS NULL
                 FOR SHARE OF p, b, d
                """,
                (profile_id,),
            )
            context = cur.fetchone()
            if context is None:
                raise manifest_access.ManifestNotFound(
                    "active profile context not found"
                )
            child_id = context["child_id"]
            family_id = context["family_id"]

            # A duplicate never creates a teacher delivery, regardless of any
            # later consent change.  Compare the full immutable content first.
            existing = _select_existing_question(
                cur, device_id, source_event_id
            )
            if existing is not None:
                return _resolve_duplicate(
                    existing,
                    profile_id=profile_id,
                    child_id=child_id,
                    family_id=family_id,
                    pack_id=pack_id,
                    segment_id=segment_id,
                    assignment_id=assignment_id,
                    family_delivery_id=delivery_id,
                    question_text=question_text,
                )

            if not _manifest_contains_segment(manifest_bytes, segment_id):
                raise QuestionSegmentNotFound(
                    "segment_id is not present in the published manifest"
                )

            assignment = None
            if assignment_id is not None:
                assignment = _load_assignment_context(
                    cur, child_id, pack_id, assignment_id
                )
                if assignment is None:
                    raise manifest_access.ManifestNotFound(
                        "authorized assignment not found"
                    )

            question_id = str(uuid.uuid4())
            cur.execute(
                """
                INSERT INTO question_requests
                    (id, device_id, source_event_id, profile_id, child_id,
                     family_id, pack_id, segment_id, assignment_id, family_delivery_id,
                     question_text)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (device_id, source_event_id) DO NOTHING
                RETURNING id
                """,
                (
                    question_id,
                    device_id,
                    source_event_id,
                    profile_id,
                    child_id,
                    family_id,
                    pack_id,
                    segment_id,
                    assignment_id,
                    delivery_id,
                    question_text,
                ),
            )
            inserted = cur.fetchone()
            if inserted is None:
                # A concurrent transaction inserted the same idempotency key
                # first.  Resolve only as an identical duplicate or conflict and
                # never add a teacher delivery from this replay.
                existing = _select_existing_question(
                    cur, device_id, source_event_id
                )
                if existing is None:
                    raise QuestionConflict(
                        "question request conflict could not be resolved"
                    )
                return _resolve_duplicate(
                    existing,
                    profile_id=profile_id,
                    child_id=child_id,
                    family_id=family_id,
                    pack_id=pack_id,
                    segment_id=segment_id,
                    assignment_id=assignment_id,
                    family_delivery_id=delivery_id,
                    question_text=question_text,
                )

            teacher_delivery_id = None
            if assignment is not None and teacher_grant_id is not None:
                grant = _lock_guardian_question_text_grant(
                    cur,
                    child_id=child_id,
                    family_id=family_id,
                    enrollment_id=assignment["enrollment_id"],
                    class_id=assignment["class_id"],
                )
                if grant is not None and grant["grant_id"] == teacher_grant_id:
                    cur.execute("SELECT clock_timestamp() AS db_now")
                    db_now = cur.fetchone()["db_now"]
                    if _grant_is_currently_active(grant, db_now):
                        teacher_delivery_id = str(uuid.uuid4())
                        cur.execute(
                            """
                            INSERT INTO question_teacher_deliveries
                                (id, question_id, child_id, family_id, pack_id,
                                 grant_id, enrollment_id, class_id, purpose)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                teacher_delivery_id,
                                question_id,
                                child_id,
                                family_id,
                                pack_id,
                                grant["grant_id"],
                                assignment["enrollment_id"],
                                assignment["class_id"],
                                QUESTION_TEXT_PURPOSE,
                            ),
                        )

            return QuestionIntakeResult(
                question_id,
                teacher_delivery_id,
                True,
            )
