"""Server-side scope control for idle questions (R04-03).

The caller must supply an explicit, trusted classification for every idle
question.  This module never infers a scope from the question text and never
generates answer text: answers are copied verbatim from reviewed knowledge
returned by the injected retrieval function.

Only questions explicitly classified as literacy, science, or common sense
may reach the retrieval function.  Chat and uncertain classifications are
refused without retrieval and without creating a work order.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence as SequenceABC
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional, Sequence, Tuple


LOGGER = logging.getLogger(__name__)


class QuestionCategory(str, Enum):
    """Explicit classification supplied by the trusted upstream caller."""

    LITERACY = "literacy"
    SCIENCE = "science"
    COMMON_SENSE = "common_sense"
    CHAT = "chat"
    UNCERTAIN = "uncertain"
    OUT_OF_SCOPE = "out_of_scope"


class IdleQuestionStatus(str, Enum):
    """Outcome of handling an idle question."""

    ANSWERED = "answered"
    PENDING_AUTHORIZATION = "pending_authorization"
    REFUSED = "refused"
    ERROR = "error"


class RefusalReason(str, Enum):
    """Machine-readable reason for a refused idle question."""

    CHAT = "chat"
    UNCERTAIN = "uncertain"
    OUT_OF_SCOPE = "out_of_scope"
    INVALID_CLASSIFICATION = "invalid_classification"
    INVALID_QUESTION = "invalid_question"
    CROSS_SCOPE = "cross_scope"
    MISSING_CITATIONS = "missing_citations"
    INVALID_CITATION = "invalid_citation"
    INVALID_EVIDENCE = "invalid_evidence"


class ErrorCode(str, Enum):
    """Machine-readable error code for safe failure handling."""

    RETRIEVAL_ERROR = "retrieval_error"


@dataclass(frozen=True)
class Citation:
    """A citation attached to reviewed knowledge."""

    source_id: str
    title: str
    url: str = ""
    locator: str = ""


@dataclass(frozen=True)
class ReviewedEvidence:
    """A reviewed knowledge item returned by the injected retrieval function."""

    scope: QuestionCategory
    content: str
    citations: Tuple[Citation, ...]


@dataclass(frozen=True)
class Answer:
    """Structured answer whose text comes verbatim from reviewed evidence."""

    text: str
    scope: QuestionCategory
    citations: Tuple[Citation, ...]


@dataclass(frozen=True)
class IdleQuestionResult:
    """Structured result returned to the caller."""

    status: IdleQuestionStatus
    category: Optional[QuestionCategory]
    answers: Tuple[Answer, ...] = ()
    refusal_reason: Optional[RefusalReason] = None
    trace_id: str = ""
    error_code: Optional[ErrorCode] = None
    ticket_created: bool = False

    @property
    def answer(self) -> Optional[Answer]:
        """Return the single answer when present, otherwise ``None``."""

        return self.answers[0] if len(self.answers) == 1 else None

    @property
    def citations(self) -> Tuple[Citation, ...]:
        """Return all citations from all structured answers."""

        return tuple(
            citation
            for answer in self.answers
            for citation in answer.citations
        )

    @property
    def requires_authorization(self) -> bool:
        """Whether the question must be handed to the authorization flow."""

        return self.status is IdleQuestionStatus.PENDING_AUTHORIZATION


_ALLOWED_SCOPES = frozenset(
    (
        QuestionCategory.LITERACY,
        QuestionCategory.SCIENCE,
        QuestionCategory.COMMON_SENSE,
    )
)

_CATEGORY_ALIASES = {
    "literacy": QuestionCategory.LITERACY,
    "识字": QuestionCategory.LITERACY,
    "science": QuestionCategory.SCIENCE,
    "科普": QuestionCategory.SCIENCE,
    "common_sense": QuestionCategory.COMMON_SENSE,
    "common-sense": QuestionCategory.COMMON_SENSE,
    "commonsense": QuestionCategory.COMMON_SENSE,
    "常识": QuestionCategory.COMMON_SENSE,
    "chat": QuestionCategory.CHAT,
    "chitchat": QuestionCategory.CHAT,
    "闲聊": QuestionCategory.CHAT,
    "聊天": QuestionCategory.CHAT,
    "uncertain": QuestionCategory.UNCERTAIN,
    "不确定": QuestionCategory.UNCERTAIN,
    "out_of_scope": QuestionCategory.OUT_OF_SCOPE,
    "out-of-scope": QuestionCategory.OUT_OF_SCOPE,
    "other": QuestionCategory.OUT_OF_SCOPE,
    "跨范围": QuestionCategory.OUT_OF_SCOPE,
}


def _coerce_classification(value: object) -> Optional[QuestionCategory]:
    if isinstance(value, QuestionCategory):
        return value
    if isinstance(value, str):
        return _CATEGORY_ALIASES.get(value.strip().casefold())
    return None


def _is_non_empty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _refused(
    category: Optional[QuestionCategory],
    reason: RefusalReason,
    trace_id: str,
) -> IdleQuestionResult:
    return IdleQuestionResult(
        status=IdleQuestionStatus.REFUSED,
        category=category,
        refusal_reason=reason,
        trace_id=trace_id,
        ticket_created=False,
    )


def _normalize_evidence_items(
    raw: object,
) -> Optional[Tuple[object, ...]]:
    if raw is None:
        return ()
    if isinstance(raw, ReviewedEvidence):
        return (raw,)
    if isinstance(raw, (str, bytes, bytearray)):
        return None
    if isinstance(raw, SequenceABC):
        return tuple(raw)
    return None


def _build_answers(
    items: Sequence[object],
    category: QuestionCategory,
) -> Tuple[Tuple[Answer, ...], Optional[RefusalReason]]:
    answers = []
    for item in items:
        if not isinstance(item, ReviewedEvidence):
            return (), RefusalReason.INVALID_EVIDENCE

        evidence_scope = _coerce_classification(item.scope)
        if evidence_scope is None:
            return (), RefusalReason.INVALID_EVIDENCE
        if evidence_scope is not category:
            return (), RefusalReason.CROSS_SCOPE

        if not _is_non_empty_text(item.content):
            return (), RefusalReason.INVALID_EVIDENCE

        raw_citations = item.citations
        if raw_citations is None:
            return (), RefusalReason.MISSING_CITATIONS
        if isinstance(raw_citations, (str, bytes, bytearray)):
            return (), RefusalReason.INVALID_CITATION
        if not isinstance(raw_citations, SequenceABC):
            return (), RefusalReason.INVALID_CITATION

        citations = tuple(raw_citations)
        if not citations:
            return (), RefusalReason.MISSING_CITATIONS

        validated_citations = []
        for citation in citations:
            if not isinstance(citation, Citation):
                return (), RefusalReason.INVALID_CITATION
            if not _is_non_empty_text(citation.source_id):
                return (), RefusalReason.INVALID_CITATION
            if not _is_non_empty_text(citation.title):
                return (), RefusalReason.INVALID_CITATION
            if not isinstance(citation.url, str):
                return (), RefusalReason.INVALID_CITATION
            if not isinstance(citation.locator, str):
                return (), RefusalReason.INVALID_CITATION
            if citation.url and not citation.url.strip():
                return (), RefusalReason.INVALID_CITATION
            if citation.locator and not citation.locator.strip():
                return (), RefusalReason.INVALID_CITATION
            validated_citations.append(citation)

        answers.append(
            Answer(
                text=item.content,
                scope=evidence_scope,
                citations=tuple(validated_citations),
            )
        )

    return tuple(answers), None


class IdleQuestionHandler:
    """Apply idle-question scope control with an injected knowledge retriever."""

    def __init__(
        self,
        retrieve: Callable[[str], object],
        *,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        if not callable(retrieve):
            raise TypeError("retrieve must be callable")
        self._retrieve = retrieve
        self._logger = logger if logger is not None else LOGGER

    def handle(
        self,
        question: object,
        classification: object,
    ) -> IdleQuestionResult:
        trace_id = uuid.uuid4().hex
        category = _coerce_classification(classification)

        if category is None:
            return _refused(
                None,
                RefusalReason.INVALID_CLASSIFICATION,
                trace_id,
            )

        if category is QuestionCategory.CHAT:
            return _refused(category, RefusalReason.CHAT, trace_id)

        if category is QuestionCategory.UNCERTAIN:
            return _refused(category, RefusalReason.UNCERTAIN, trace_id)

        if category not in _ALLOWED_SCOPES:
            return _refused(category, RefusalReason.OUT_OF_SCOPE, trace_id)

        if not _is_non_empty_text(question):
            return _refused(
                category,
                RefusalReason.INVALID_QUESTION,
                trace_id,
            )

        try:
            raw_evidence = self._retrieve(question)  # type: ignore[arg-type]
        except Exception as exc:
            error_type = type(exc).__name__
            self._logger.warning(
                "idle_question.retrieval_error trace_id=%s category=%s error_type=%s",
                trace_id,
                category.value,
                error_type,
                extra={
                    "trace_id": trace_id,
                    "category": category.value,
                    "error_type": error_type,
                },
            )
            return IdleQuestionResult(
                status=IdleQuestionStatus.ERROR,
                category=category,
                trace_id=trace_id,
                error_code=ErrorCode.RETRIEVAL_ERROR,
                ticket_created=False,
            )

        items = _normalize_evidence_items(raw_evidence)
        if items is None:
            reason = RefusalReason.INVALID_EVIDENCE
            self._log_evidence_rejection(trace_id, category, reason)
            return _refused(category, reason, trace_id)

        if not items:
            return IdleQuestionResult(
                status=IdleQuestionStatus.PENDING_AUTHORIZATION,
                category=category,
                trace_id=trace_id,
                ticket_created=False,
            )

        answers, refusal_reason = _build_answers(items, category)
        if refusal_reason is not None:
            self._log_evidence_rejection(trace_id, category, refusal_reason)
            return _refused(category, refusal_reason, trace_id)

        return IdleQuestionResult(
            status=IdleQuestionStatus.ANSWERED,
            category=category,
            answers=answers,
            trace_id=trace_id,
            ticket_created=False,
        )

    def _log_evidence_rejection(
        self,
        trace_id: str,
        category: QuestionCategory,
        reason: RefusalReason,
    ) -> None:
        self._logger.warning(
            "idle_question.evidence_rejected trace_id=%s category=%s reason=%s",
            trace_id,
            category.value,
            reason.value,
            extra={
                "trace_id": trace_id,
                "category": category.value,
                "reason": reason.value,
            },
        )


def handle_idle_question(
    question: object,
    classification: object,
    *,
    retrieve: Callable[[str], object],
    logger: Optional[logging.Logger] = None,
) -> IdleQuestionResult:
    """Convenience wrapper around :class:`IdleQuestionHandler`."""

    return IdleQuestionHandler(retrieve, logger=logger).handle(
        question,
        classification,
    )
