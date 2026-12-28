"""Q-05: synchronous, audio-free evidence question flow for ``OfflineReader``.

The flow is deliberately small and standard-library only.  It connects the
reviewed-knowledge retrieval in :mod:`device.reader.dialogue.evidence` with the
pending-question persistence in
:mod:`device.reader.dialogue.pending_questions` for an already-running offline
reading session.

Contract
--------
* The caller explicitly supplies ``event_id``, ``question``, ``pending_store``,
  ``upload_binding`` and reviewed ``knowledge_entries``.
* The reader's current verified manifest segments and the caller's reviewed
  knowledge are validated together through :class:`EvidenceIndex`, using the
  reader's current ``book_id`` / ``edition_id``.
* The immutable :class:`UploadBinding` must match the reader's current child,
  book, edition and installed pack revision.  It also carries the upload
  context (``profile_id``, ``pack_id`` and optional ``assignment_id``) that is
  persisted with a pending question.
* Only an explicit non-empty question whose retrieval result is ``PENDING`` is
  enqueued.  A ``PENDING`` record uses the reading identity captured at the
  start of the call and the binding's upload context; the store performs the
  atomic idempotent enqueue.  ``ANSWERED`` returns the traceable retrieval
  result.  ``NEEDS_CLARIFICATION`` returns the ambiguous candidates without
  inventing an answer or creating a pending question.
* The reading session and segment are checked before retrieval, before any
  enqueue and after the call.  A closed/exited reader or any identity/segment
  switch fails closed with :class:`QuestionFlowStateError`; no automatic
  playback, background task, audio access or network work is performed.
* Every public call is synchronous and is intended to run on the reading event
  loop thread.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional

from .evidence import (
    EvidenceIndex,
    InvalidManifestError,
    RetrievalResult,
    RetrievalStatus,
)
from .pending_questions import PendingQuestion


try:  # pragma: no cover - optional compatibility when the session package exists
    from ..session.resume import SessionStateError as _SessionStateBase
except Exception:  # pragma: no cover - standalone/trimmed test environments
    _SessionStateBase = RuntimeError


__all__ = [
    "BindingMismatchError",
    "ImmutableUploadBinding",
    "InvalidQuestionFlowError",
    "InvalidQuestionFlowInputError",
    "QuestionBinding",
    "QuestionFlow",
    "QuestionFlowError",
    "QuestionFlowOutcome",
    "QuestionFlowResult",
    "QuestionFlowStateError",
    "QuestionFlowValidationError",
    "QuestionUploadBinding",
    "ReadingQuestionFlow",
    "ReadingStateChangedError",
    "SessionChangedError",
    "UploadBinding",
    "UploadBindingError",
    "UploadBindingMismatchError",
    "UploadContextBinding",
    "answer_free_question",
    "answer_reading_question",
    "ask_free_question",
    "ask_question",
    "ask_reading_question",
    "coerce_upload_binding",
    "handle_question",
    "handle_question_flow",
    "handle_reading_question",
    "process_question",
    "process_reading_question",
    "run_question_flow",
    "run_reading_question",
    "submit_question",
    "submit_reading_question",
]


class QuestionFlowError(Exception):
    """Base error raised by the synchronous reading question flow."""


class InvalidQuestionFlowError(QuestionFlowError, ValueError):
    """Raised when an explicit flow input is missing or malformed."""


QuestionFlowValidationError = InvalidQuestionFlowError
InvalidQuestionFlowInputError = InvalidQuestionFlowError


class UploadBindingError(InvalidQuestionFlowError):
    """Raised when an upload binding cannot be normalized or validated."""


class UploadBindingMismatchError(QuestionFlowError, ValueError):
    """Raised when an upload binding does not match the current reader."""


BindingMismatchError = UploadBindingMismatchError


if isinstance(_SessionStateBase, type) and issubclass(
    _SessionStateBase, RuntimeError
):
    _STATE_ERROR_BASES: tuple[type[BaseException], ...] = (
        QuestionFlowError,
        _SessionStateBase,
    )
else:
    _STATE_ERROR_BASES = (QuestionFlowError, _SessionStateBase, RuntimeError)


class QuestionFlowStateError(*_STATE_ERROR_BASES):
    """Raised when the reading session/segment changed or is no longer open."""


ReadingStateChangedError = QuestionFlowStateError
SessionChangedError = QuestionFlowStateError


_UNSET = object()


def _require_text(value: object, field: str, error: type[Exception]) -> str:
    if not isinstance(value, str):
        raise error(f"{field} must be a non-empty string")
    if not value.strip():
        raise error(f"{field} must not be empty or blank")
    return value


def _require_pack_revision(value: object, field: str, error: type[Exception]) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise error(f"{field} must be a positive integer")
    return value


@dataclass(frozen=True)
class UploadBinding:
    """Immutable identity/upload binding supplied explicitly by the caller."""

    child_id: str
    book_id: str
    edition_id: str
    pack_revision: int
    profile_id: str
    pack_id: str
    assignment_id: Optional[str] = None
    family_delivery_id: Optional[str] = None

    def __post_init__(self) -> None:
        _require_text(self.child_id, "upload_binding.child_id", UploadBindingError)
        _require_text(self.book_id, "upload_binding.book_id", UploadBindingError)
        _require_text(self.edition_id, "upload_binding.edition_id", UploadBindingError)
        _require_pack_revision(
            self.pack_revision, "upload_binding.pack_revision", UploadBindingError
        )
        _require_text(self.profile_id, "upload_binding.profile_id", UploadBindingError)
        _require_text(self.pack_id, "upload_binding.pack_id", UploadBindingError)
        if self.assignment_id is not None:
            _require_text(
                self.assignment_id, "upload_binding.assignment_id", UploadBindingError
            )
        if self.family_delivery_id is not None:
            _require_text(self.family_delivery_id, "upload_binding.family_delivery_id", UploadBindingError)
        if self.assignment_id is not None and self.family_delivery_id is not None:
            raise UploadBindingError("reading sources are mutually exclusive")

    def to_upload_context(self) -> dict[str, Any]:
        """Return the explicit upload context to persist with a pending miss."""

        context = {
            "profile_id": self.profile_id,
            "pack_id": self.pack_id,
            "assignment_id": self.assignment_id,
        }
        if self.family_delivery_id is not None:
            context["family_delivery_id"] = self.family_delivery_id
        return context

    @property
    def upload_context(self) -> dict[str, Any]:
        return self.to_upload_context()

    @property
    def packRevision(self) -> int:  # pragma: no cover - convenience alias
        return self.pack_revision

    def as_dict(self) -> dict[str, Any]:
        result = {
            "child_id": self.child_id,
            "book_id": self.book_id,
            "edition_id": self.edition_id,
            "pack_revision": self.pack_revision,
            "profile_id": self.profile_id,
            "pack_id": self.pack_id,
            "assignment_id": self.assignment_id,
        }
        if self.family_delivery_id is not None:
            result["family_delivery_id"] = self.family_delivery_id
        return result


QuestionUploadBinding = UploadBinding


def source_delivery_id(binding: UploadBinding, delivery_id: Optional[str] = None) -> Optional[str]:
    """Resolve the legacy explicit delivery argument without changing source scope."""
    if not isinstance(binding, UploadBinding):
        raise UploadBindingError("invalid upload binding")
    if delivery_id is not None:
        _require_text(delivery_id, "delivery_id", UploadBindingError)
    if (binding.assignment_id is not None and delivery_id is not None
            or binding.family_delivery_id is not None and delivery_id is not None
            and binding.family_delivery_id != delivery_id):
        raise UploadBindingError("conflicting reading sources")
    return binding.family_delivery_id or delivery_id


_BINDING_ALIASES = {
    "child_id": "child_id",
    "childId": "child_id",
    "book_id": "book_id",
    "bookId": "book_id",
    "edition_id": "edition_id",
    "editionId": "edition_id",
    "pack_revision": "pack_revision",
    "packRevision": "pack_revision",
    "profile_id": "profile_id",
    "profileId": "profile_id",
    "pack_id": "pack_id",
    "packId": "pack_id",
    "assignment_id": "assignment_id",
    "assignmentId": "assignment_id",
    "family_delivery_id": "family_delivery_id",
    "familyDeliveryId": "family_delivery_id",
}
_BINDING_REQUIRED = (
    "child_id",
    "book_id",
    "edition_id",
    "pack_revision",
    "profile_id",
    "pack_id",
)


def _binding_fields_from_mapping(raw: Mapping[Any, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or key not in _BINDING_ALIASES:
            raise UploadBindingError(
                f"upload_binding contains unexpected field {key!r}"
            )
        canonical = _BINDING_ALIASES[key]
        if canonical in fields and fields[canonical] != value:
            raise UploadBindingError(
                f"upload_binding contains conflicting values for {canonical!r}"
            )
        fields[canonical] = value
    return fields


def _binding_fields_from_object(raw: object) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for alias, canonical in _BINDING_ALIASES.items():
        try:
            value = getattr(raw, alias)
        except AttributeError:
            continue
        except Exception as exc:
            raise UploadBindingError(
                f"cannot read upload_binding.{alias}: {exc}"
            ) from exc
        if canonical in fields and fields[canonical] != value:
            raise UploadBindingError(
                f"upload_binding contains conflicting values for {canonical!r}"
            )
        fields[canonical] = value
    return fields


def coerce_upload_binding(raw: object) -> UploadBinding:
    """Return an immutable :class:`UploadBinding` snapshot.

    ``UploadBinding`` instances are accepted directly.  Mappings (including
    camelCase keys) and simple attribute objects are snapshotted into a new
    frozen binding so later mutation of caller data cannot change a stored
    upload context.
    """

    if isinstance(raw, UploadBinding):
        return raw
    if isinstance(raw, Mapping):
        fields = _binding_fields_from_mapping(raw)
    elif raw is not None and not isinstance(raw, (str, bytes, bytearray)):
        fields = _binding_fields_from_object(raw)
    else:
        raise UploadBindingError(
            "upload_binding must be an UploadBinding or a mapping with "
            "child_id, book_id, edition_id, pack_revision, profile_id and pack_id"
        )

    missing = [name for name in _BINDING_REQUIRED if name not in fields]
    if missing:
        raise UploadBindingError(
            "upload_binding is missing required field(s): " + ", ".join(missing)
        )
    assignment_id = fields.get("assignment_id")
    return UploadBinding(
        child_id=fields["child_id"],
        book_id=fields["book_id"],
        edition_id=fields["edition_id"],
        pack_revision=fields["pack_revision"],
        profile_id=fields["profile_id"],
        pack_id=fields["pack_id"],
        assignment_id=assignment_id,
        family_delivery_id=fields.get("family_delivery_id"),
    )


@dataclass(frozen=True)
class _ReadingSnapshot:
    child_id: str
    book_id: str
    edition_id: str
    pack_revision: int
    session_id: str
    current_segment_id: str
    session_object: Any


def _get_attribute(obj: object, names: tuple[str, ...], default: Any = _UNSET) -> Any:
    for name in names:
        try:
            return getattr(obj, name)
        except AttributeError:
            continue
        except QuestionFlowError:
            raise
        except Exception as exc:
            raise QuestionFlowStateError(
                f"cannot read reader state {name!r}: {exc}"
            ) from exc
    return default


def _is_truthy_flag(obj: object, names: tuple[str, ...]) -> bool:
    value = _get_attribute(obj, names, False)
    return bool(value)


def _capture_reader_state(reader: Any) -> _ReadingSnapshot:
    if reader is None:
        raise InvalidQuestionFlowInputError("reader is required")

    if _is_truthy_flag(reader, ("is_closed", "closed")):
        raise QuestionFlowStateError("cannot handle a question on a closed reader")

    session_object = _get_attribute(
        reader, ("session", "reading_session", "resume_session"), _UNSET
    )
    if _is_truthy_flag(reader, ("is_exited", "exited")):
        raise QuestionFlowStateError("the reading session has already exited")
    if session_object is not _UNSET and session_object is not None:
        if _is_truthy_flag(session_object, ("is_exited", "exited")):
            raise QuestionFlowStateError("the reading session has already exited")

    child_id = _require_text(
        _get_attribute(reader, ("child_id",)),
        "reader.child_id",
        QuestionFlowStateError,
    )
    book_id = _require_text(
        _get_attribute(reader, ("book_id",)),
        "reader.book_id",
        QuestionFlowStateError,
    )
    edition_id = _require_text(
        _get_attribute(reader, ("edition_id",)),
        "reader.edition_id",
        QuestionFlowStateError,
    )
    pack_revision = _require_pack_revision(
        _get_attribute(reader, ("pack_revision",)),
        "reader.pack_revision",
        QuestionFlowStateError,
    )
    session_id = _require_text(
        _get_attribute(reader, ("session_id",)),
        "reader.session_id",
        QuestionFlowStateError,
    )
    current_segment_id = _require_text(
        _get_attribute(reader, ("current_segment_id", "segment_id")),
        "reader.current_segment_id",
        QuestionFlowStateError,
    )
    return _ReadingSnapshot(
        child_id=child_id,
        book_id=book_id,
        edition_id=edition_id,
        pack_revision=pack_revision,
        session_id=session_id,
        current_segment_id=current_segment_id,
        session_object=session_object,
    )


def _assert_state_unchanged(reader: Any, snapshot: _ReadingSnapshot) -> None:
    current = _capture_reader_state(reader)
    if (
        current.child_id != snapshot.child_id
        or current.book_id != snapshot.book_id
        or current.edition_id != snapshot.edition_id
        or current.pack_revision != snapshot.pack_revision
        or current.session_id != snapshot.session_id
        or current.current_segment_id != snapshot.current_segment_id
        or current.session_object is not snapshot.session_object
    ):
        raise QuestionFlowStateError(
            "the reading session or current segment changed while handling "
            "the question; refusing to continue"
        )


def _verify_upload_binding(binding: UploadBinding, snapshot: _ReadingSnapshot) -> None:
    mismatches: list[str] = []
    if binding.child_id != snapshot.child_id:
        mismatches.append(
            f"child_id {binding.child_id!r} != current {snapshot.child_id!r}"
        )
    if binding.book_id != snapshot.book_id:
        mismatches.append(
            f"book_id {binding.book_id!r} != current {snapshot.book_id!r}"
        )
    if binding.edition_id != snapshot.edition_id:
        mismatches.append(
            f"edition_id {binding.edition_id!r} != current "
            f"{snapshot.edition_id!r}"
        )
    if binding.pack_revision != snapshot.pack_revision:
        mismatches.append(
            f"pack_revision {binding.pack_revision!r} != current "
            f"{snapshot.pack_revision!r}"
        )
    if mismatches:
        raise UploadBindingMismatchError(
            "upload binding does not match the current reading identity/edition: "
            + "; ".join(mismatches)
        )


def _manifest_segments(reader: Any) -> Any:
    manifest = _get_attribute(reader, ("manifest",), _UNSET)
    if not isinstance(manifest, Mapping):
        raise InvalidManifestError("reader manifest must be an object with segments")
    if "segments" not in manifest:
        raise InvalidManifestError("reader manifest has no segments field")
    return manifest["segments"]


@dataclass(frozen=True)
class QuestionFlowResult:
    """Outcome of one synchronous reading-question call."""

    status: RetrievalStatus
    retrieval: RetrievalResult
    event_id: str
    question: str
    child_id: str
    book_id: str
    edition_id: str
    pack_revision: int
    session_id: str
    segment_id: str
    upload_binding: UploadBinding
    pending_question: Optional[PendingQuestion] = None
    upload_context: Optional[dict[str, Any]] = None
    enqueued: bool = False
    dynamic_voice: object = None

    @property
    def answer(self) -> Optional[str]:
        return self.retrieval.answer

    @property
    def matches(self) -> tuple[Any, ...]:
        return self.retrieval.matches

    @property
    def candidate_answers(self) -> tuple[str, ...]:
        return self.retrieval.candidate_answers

    @property
    def retrieval_result(self) -> RetrievalResult:
        return self.retrieval

    @property
    def pending(self) -> Optional[PendingQuestion]:
        return self.pending_question

    @property
    def pending_record(self) -> Optional[PendingQuestion]:
        return self.pending_question

    @property
    def record(self) -> Optional[PendingQuestion]:
        return self.pending_question

    @property
    def is_answered(self) -> bool:
        return self.status is RetrievalStatus.ANSWERED

    @property
    def is_needs_clarification(self) -> bool:
        return self.status is RetrievalStatus.NEEDS_CLARIFICATION

    @property
    def is_pending(self) -> bool:
        return self.status is RetrievalStatus.PENDING


QuestionFlowOutcome = QuestionFlowResult


_ALIAS_TARGETS = {
    "eventId": "event_id",
    "event": "event_id",
    "questionText": "question",
    "question_text": "question",
    "query": "question",
    "store": "pending_store",
    "pending_question_store": "pending_store",
    "pending_questions": "pending_store",
    "question_store": "pending_store",
    "binding": "upload_binding",
    "uploadBinding": "upload_binding",
    "upload_context_binding": "upload_binding",
    "knowledge": "knowledge_entries",
    "reviewed_knowledge": "knowledge_entries",
    "knowledgeEntries": "knowledge_entries",
}


def _resolve_arguments(
    *,
    event_id: Any,
    question: Any,
    pending_store: Any,
    upload_binding: Any,
    knowledge_entries: Any,
    aliases: Mapping[str, Any],
) -> tuple[str, str, Any, UploadBinding, Sequence[Any]]:
    values: dict[str, Any] = {
        "event_id": event_id,
        "question": question,
        "pending_store": pending_store,
        "upload_binding": upload_binding,
        "knowledge_entries": knowledge_entries,
    }
    for alias, value in aliases.items():
        target = _ALIAS_TARGETS.get(alias)
        if target is None:
            raise TypeError(
                "handle_reading_question() got an unexpected keyword argument "
                f"{alias!r}"
            )
        if values[target] is not _UNSET:
            raise TypeError(
                "handle_reading_question() got multiple values for argument "
                f"{target!r}"
            )
        values[target] = value

    missing = [name for name, value in values.items() if value is _UNSET]
    if missing:
        raise TypeError(
            "handle_reading_question() missing required argument(s): "
            + ", ".join(missing)
        )

    # Tolerate positional callers that supplied reviewed knowledge before the
    # upload binding: a sequence in the binding slot paired with a binding-like
    # value in the knowledge slot is unambiguously the reverse order.
    if (
        isinstance(values["upload_binding"], Sequence)
        and not isinstance(values["upload_binding"], (str, bytes, bytearray))
        and isinstance(values["knowledge_entries"], (Mapping, UploadBinding))
    ):
        values["upload_binding"], values["knowledge_entries"] = (
            values["knowledge_entries"],
            values["upload_binding"],
        )

    event_id_value = _require_text(
        values["event_id"], "event_id", InvalidQuestionFlowInputError
    )
    question_value = _require_text(
        values["question"], "question", InvalidQuestionFlowInputError
    )
    store_value = values["pending_store"]
    if store_value is None or not callable(getattr(store_value, "enqueue", None)):
        raise InvalidQuestionFlowInputError(
            "pending_store must expose a callable enqueue() method"
        )

    knowledge = values["knowledge_entries"]
    if (
        knowledge is None
        or isinstance(knowledge, (str, bytes, bytearray))
        or not isinstance(knowledge, Sequence)
    ):
        raise InvalidQuestionFlowInputError(
            "knowledge_entries must be a sequence of reviewed knowledge entries"
        )

    binding = coerce_upload_binding(values["upload_binding"])
    return event_id_value, question_value, store_value, binding, knowledge


def handle_reading_question(
    reader: Any,
    event_id: Any = _UNSET,
    question: Any = _UNSET,
    pending_store: Any = _UNSET,
    upload_binding: Any = _UNSET,
    knowledge_entries: Any = _UNSET,
    spoken: bool = False,
    defer_pending: bool = False,
    **aliases: Any,
) -> QuestionFlowResult:
    """Run one synchronous, audio-free question against the current reader.

    Parameters explicitly include ``event_id``, ``question``, ``pending_store``
    and an immutable ``upload_binding``; reviewed ``knowledge_entries`` for the
    current edition are required as well.  No audio is produced and no
    background work is scheduled.
    """

    (
        event_id_value,
        question_value,
        store,
        binding,
        knowledge,
    ) = _resolve_arguments(
        event_id=event_id,
        question=question,
        pending_store=pending_store,
        upload_binding=upload_binding,
        knowledge_entries=knowledge_entries,
        aliases=aliases,
    )

    snapshot = _capture_reader_state(reader)
    _verify_upload_binding(binding, snapshot)
    _assert_state_unchanged(reader, snapshot)

    segments = _manifest_segments(reader)
    _assert_state_unchanged(reader, snapshot)

    index = EvidenceIndex(
        segments,
        knowledge,
        default_book_id=snapshot.book_id,
        default_edition_id=snapshot.edition_id,
    )
    _assert_state_unchanged(reader, snapshot)

    if spoken:
        coverage = _get_attribute(reader, ("coverage",), {})
        visible = {sid for sid, ranges in coverage.items() if ranges} if isinstance(coverage, Mapping) else set()
        retrieval = index.retrieve_spoken(query=question_value, current_segment_id=snapshot.current_segment_id,
            book_id=snapshot.book_id, edition_id=snapshot.edition_id, visible_segment_ids=visible)
    else:
        retrieval = index.retrieve(query=question_value, current_segment_id=snapshot.current_segment_id,
            book_id=snapshot.book_id, edition_id=snapshot.edition_id)
    _assert_state_unchanged(reader, snapshot)

    if retrieval.status is RetrievalStatus.ANSWERED:
        return QuestionFlowResult(
            status=RetrievalStatus.ANSWERED,
            retrieval=retrieval,
            event_id=event_id_value,
            question=question_value,
            child_id=snapshot.child_id,
            book_id=snapshot.book_id,
            edition_id=snapshot.edition_id,
            pack_revision=snapshot.pack_revision,
            session_id=snapshot.session_id,
            segment_id=snapshot.current_segment_id,
            upload_binding=binding,
            pending_question=None,
            upload_context=None,
            enqueued=False,
        )

    if retrieval.status is RetrievalStatus.NEEDS_CLARIFICATION:
        return QuestionFlowResult(
            status=RetrievalStatus.NEEDS_CLARIFICATION,
            retrieval=retrieval,
            event_id=event_id_value,
            question=question_value,
            child_id=snapshot.child_id,
            book_id=snapshot.book_id,
            edition_id=snapshot.edition_id,
            pack_revision=snapshot.pack_revision,
            session_id=snapshot.session_id,
            segment_id=snapshot.current_segment_id,
            upload_binding=binding,
            pending_question=None,
            upload_context=None,
            enqueued=False,
        )

    if retrieval.status is not RetrievalStatus.PENDING:
        raise QuestionFlowError(
            f"unexpected retrieval status: {retrieval.status!r}"
        )

    if defer_pending:
        return QuestionFlowResult(status=retrieval.status, retrieval=retrieval, event_id=event_id_value,
            question=question_value, child_id=snapshot.child_id, book_id=snapshot.book_id,
            edition_id=snapshot.edition_id, pack_revision=snapshot.pack_revision,
            session_id=snapshot.session_id, segment_id=snapshot.current_segment_id, upload_binding=binding)

    # A pending question is persisted only for an explicit non-empty question
    # (validated above) and only after rechecking the exact original reading
    # identity and segment.  The store's enqueue performs the atomic write.
    _assert_state_unchanged(reader, snapshot)
    upload_context = binding.to_upload_context()
    stored = store.enqueue(
        event_id=event_id_value,
        child_id=snapshot.child_id,
        book_id=snapshot.book_id,
        edition_id=snapshot.edition_id,
        segment_id=snapshot.current_segment_id,
        question=question_value,
        upload_context=upload_context,
    )
    if stored is None:
        getter = getattr(store, "get", None)
        if callable(getter):
            stored = getter(event_id_value)
    _assert_state_unchanged(reader, snapshot)

    return QuestionFlowResult(
        status=RetrievalStatus.PENDING,
        retrieval=retrieval,
        event_id=event_id_value,
        question=question_value,
        child_id=snapshot.child_id,
        book_id=snapshot.book_id,
        edition_id=snapshot.edition_id,
        pack_revision=snapshot.pack_revision,
        session_id=snapshot.session_id,
        segment_id=snapshot.current_segment_id,
        upload_binding=binding,
        pending_question=stored,
        upload_context=dict(upload_context),
        enqueued=True,
    )


# Explicit module-level aliases for callers preferring shorter names.
ask_question = handle_reading_question
handle_question = handle_reading_question
process_question = handle_reading_question
answer_reading_question = handle_reading_question
submit_question = handle_reading_question
handle_question_flow = handle_reading_question
run_question_flow = handle_reading_question
ask_reading_question = handle_reading_question
process_reading_question = handle_reading_question
submit_reading_question = handle_reading_question
run_reading_question = handle_reading_question
ask_free_question = handle_reading_question
answer_free_question = handle_reading_question


QuestionBinding = UploadBinding
ImmutableUploadBinding = UploadBinding
UploadContextBinding = UploadBinding


class ReadingQuestionFlow:
    """Reusable synchronous wrapper around :func:`handle_reading_question`.

    The wrapper stores only the reader and optional default arguments; it does
    not start threads, tasks, audio playback or network requests.
    """

    def __init__(
        self,
        reader: Any,
        pending_store: Any = _UNSET,
        upload_binding: Any = _UNSET,
        knowledge_entries: Any = _UNSET,
    ) -> None:
        self._reader = reader
        self._pending_store = pending_store
        self._upload_binding = upload_binding
        self._knowledge_entries = knowledge_entries

    @property
    def reader(self) -> Any:
        return self._reader

    def handle(
        self,
        event_id: Any = _UNSET,
        question: Any = _UNSET,
        pending_store: Any = _UNSET,
        upload_binding: Any = _UNSET,
        knowledge_entries: Any = _UNSET,
        **aliases: Any,
    ) -> QuestionFlowResult:
        if pending_store is _UNSET:
            pending_store = self._pending_store
        if upload_binding is _UNSET:
            upload_binding = self._upload_binding
        if knowledge_entries is _UNSET:
            knowledge_entries = self._knowledge_entries
        return handle_reading_question(
            self._reader,
            event_id=event_id,
            question=question,
            pending_store=pending_store,
            upload_binding=upload_binding,
            knowledge_entries=knowledge_entries,
            **aliases,
        )

    ask = handle
    process = handle
    handle_question = handle
    handle_reading_question = handle
    run = handle

    def __call__(self, *args: Any, **kwargs: Any) -> QuestionFlowResult:
        return self.handle(*args, **kwargs)


QuestionFlow = ReadingQuestionFlow
