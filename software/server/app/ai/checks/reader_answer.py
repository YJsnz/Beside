"""R04-05 validation for child-friendly reader-answer rewrites.

Only the structural and provenance envelope is checked here:

* the candidate answer is non-empty and within the configured length limit;
* every cited ID exists in the reviewed evidence mapping; and
* every cited ID belongs to the reviewed original-sentence citations allowed
  for this answer.

This module deliberately does **not** perform factual entailment checks, and
in particular it does not treat a source sentence appearing inside the
candidate text as proof of support.  Factual review of the rewrite must be
performed upstream (by a human reviewer or a fact-checking callback), which
must be represented by either an explicit ``review_approved=True`` flag or a
``review_callback`` returning exactly ``True``.  Without one of those gates a
model rewrite is never returned as playable output.

Every failure path is fail-safe: malformed input, invalid citations, an
unapproved rewrite, or an exception from the review callback returns only the
reviewed original sentence(s) with their valid citations.  If that fallback
itself has no valid basis, the pending text ``待答`` is returned instead.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

STATUS_MODEL = "model"
STATUS_FALLBACK = "fallback"
STATUS_PENDING = "pending"

PENDING_TEXT = "待答"
DEFAULT_MAX_LENGTH = 120

REASON_INVALID_CANDIDATE = "invalid_candidate"
REASON_EMPTY_ANSWER = "empty_answer"
REASON_ANSWER_TOO_LONG = "answer_too_long"
REASON_MISSING_CITATIONS = "missing_citations"
REASON_INVALID_CITATIONS = "invalid_citations"
REASON_MISSING_EVIDENCE = "missing_evidence"
REASON_CITATION_OUT_OF_SCOPE = "citation_out_of_scope"
REASON_REVIEW_REQUIRED = "review_required"
REASON_REVIEW_NOT_APPROVED = "review_not_approved"
REASON_REVIEW_CALLBACK_ERROR = "review_callback_error"
REASON_INVALID_REVIEW_CALLBACK = "invalid_review_callback"
REASON_INVALID_MAX_LENGTH = "invalid_max_length"
REASON_INTERNAL_ERROR = "internal_error"

__all__ = [
    "DEFAULT_MAX_LENGTH",
    "ModelCandidate",
    "PENDING_TEXT",
    "REASON_ANSWER_TOO_LONG",
    "REASON_CITATION_OUT_OF_SCOPE",
    "REASON_EMPTY_ANSWER",
    "REASON_INTERNAL_ERROR",
    "REASON_INVALID_CANDIDATE",
    "REASON_INVALID_CITATIONS",
    "REASON_INVALID_MAX_LENGTH",
    "REASON_INVALID_REVIEW_CALLBACK",
    "REASON_MISSING_CITATIONS",
    "REASON_MISSING_EVIDENCE",
    "REASON_REVIEW_CALLBACK_ERROR",
    "REASON_REVIEW_NOT_APPROVED",
    "REASON_REVIEW_REQUIRED",
    "ReaderAnswerResult",
    "ReviewRequest",
    "STATUS_FALLBACK",
    "STATUS_MODEL",
    "STATUS_PENDING",
    "validate_reader_answer",
]


@dataclass(frozen=True)
class ModelCandidate:
    """Structured answer text and citation IDs produced by the model."""

    text: str
    citation_ids: tuple[str, ...]


@dataclass(frozen=True)
class ReviewRequest:
    """Read-only context given to the upstream factual-review callback.

    ``cited_evidence`` contains only the reviewed original sentences selected
    by the candidate's citation IDs.  A callback must return exactly ``True``
    only after it has completed whatever factual review it represents; any
    other return value rejects the model rewrite.
    """

    text: str
    citations: tuple[str, ...]
    cited_evidence: Mapping[str, str]
    reviewed_original_citations: tuple[str, ...]


@dataclass(frozen=True)
class ReaderAnswerResult:
    """The safe, playable result of validating a model rewrite.

    ``status`` is ``"model"`` only when the candidate passed all checks and
    its review gate.  It is ``"fallback"`` when reviewed original sentences
    are returned instead, and ``"pending"`` when no valid fallback exists.
    ``original_sentences`` is populated only for fallback results.
    """

    status: str
    text: str
    citations: tuple[str, ...]
    original_sentences: tuple[str, ...] = ()
    reason: str | None = None


def _normalize_evidence(raw: Any) -> dict[str, str]:
    """Keep only non-empty string sentences from a reviewed evidence mapping."""
    if not isinstance(raw, Mapping):
        return {}
    evidence: dict[str, str] = {}
    for key, value in raw.items():
        if (
            isinstance(key, str)
            and key.strip()
            and isinstance(value, str)
            and value.strip()
        ):
            evidence[key] = value
    return evidence


def _normalize_candidate_citations(raw: Any) -> tuple[str, ...] | None:
    """Return unique valid citation IDs, or None for malformed citation input."""
    if isinstance(raw, (str, bytes, bytearray, Mapping)):
        return None
    if not isinstance(raw, Iterable):
        return None

    citations: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            return None
        if item not in seen:
            seen.add(item)
            citations.append(item)
    return tuple(citations)


def _normalize_allowed_citations(raw: Any) -> tuple[str, ...]:
    """Keep ordered unique valid IDs from the reviewed original citations."""
    if isinstance(raw, str):
        raw = (raw,)
    elif isinstance(raw, (bytes, bytearray)) or raw is None:
        return ()
    if not isinstance(raw, Iterable):
        return ()

    citations: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str) and item.strip() and item not in seen:
            seen.add(item)
            citations.append(item)
    return tuple(citations)


def _extract_candidate(candidate: Any) -> tuple[Any, Any] | None:
    """Extract (text, citation IDs) from a dataclass or structured mapping."""
    if isinstance(candidate, ModelCandidate):
        return candidate.text, candidate.citation_ids
    if isinstance(candidate, Mapping):
        if "text" in candidate:
            text = candidate["text"]
        elif "answer" in candidate:
            text = candidate["answer"]
        else:
            return None

        if "citation_ids" in candidate:
            citations = candidate["citation_ids"]
        elif "citations" in candidate:
            citations = candidate["citations"]
        else:
            citations = ()
        return text, citations
    return None


def _fallback_result(
    evidence: Mapping[str, str],
    allowed_citations: tuple[str, ...],
    reason: str,
    pending_text: str,
) -> ReaderAnswerResult:
    citations: list[str] = []
    sentences: list[str] = []
    for citation_id in allowed_citations:
        sentence = evidence.get(citation_id)
        if isinstance(sentence, str) and sentence.strip():
            citations.append(citation_id)
            sentences.append(sentence)

    if not sentences:
        return ReaderAnswerResult(
            status=STATUS_PENDING,
            text=pending_text,
            citations=(),
            original_sentences=(),
            reason=reason,
        )

    return ReaderAnswerResult(
        status=STATUS_FALLBACK,
        text="\n".join(sentences),
        citations=tuple(citations),
        original_sentences=tuple(sentences),
        reason=reason,
    )


def validate_reader_answer(
    reviewed_evidence: Mapping[str, str],
    candidate: ModelCandidate | Mapping[str, Any],
    reviewed_original_citations: Iterable[str],
    *,
    max_length: int = DEFAULT_MAX_LENGTH,
    review_approved: bool | None = None,
    review_callback: Callable[[ReviewRequest], Any] | None = None,
    pending_text: str = PENDING_TEXT,
) -> ReaderAnswerResult:
    """Validate a model rewrite and return only playable, reviewed content.

    Args:
        reviewed_evidence: Mapping of reviewed evidence ID to its reviewed
            original sentence.  Entries with empty or non-string sentences
            are treated as missing.
        candidate: A :class:`ModelCandidate` or mapping with ``"text"`` (or
            ``"answer"``) and ``"citation_ids"`` (or ``"citations"``).
        reviewed_original_citations: Citation IDs of the reviewed original
            answer.  This is both the allowed citation scope for the candidate
            and the source of the fallback answer.
        max_length: Maximum character count of the trimmed candidate text.
        review_approved: Explicit upstream review decision.  It must be
            ``True`` for a model answer to be returned.  ``False`` explicitly
            vetoes the candidate even if a callback approves it.
        review_callback: Optional upstream factual-review callback receiving a
            :class:`ReviewRequest`.  It must return exactly ``True`` to
            approve.  Exceptions and all other return values reject the
            rewrite safely.
        pending_text: Text returned when neither a candidate nor a fallback
            basis is valid.  Defaults to ``"待答"``.

    Returns:
        A :class:`ReaderAnswerResult` whose text is always either a reviewed
        model rewrite, reviewed original sentence(s), or the pending text.
    """
    safe_pending_text = (
        pending_text
        if isinstance(pending_text, str) and pending_text.strip()
        else PENDING_TEXT
    )

    try:
        evidence = _normalize_evidence(reviewed_evidence)
        allowed_citations = _normalize_allowed_citations(
            reviewed_original_citations
        )
    except Exception:
        return ReaderAnswerResult(
            status=STATUS_PENDING,
            text=safe_pending_text,
            citations=(),
            original_sentences=(),
            reason=REASON_INTERNAL_ERROR,
        )

    try:
        if (
            isinstance(max_length, bool)
            or not isinstance(max_length, int)
            or max_length <= 0
        ):
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_INVALID_MAX_LENGTH,
                safe_pending_text,
            )

        extracted = _extract_candidate(candidate)
        if extracted is None:
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_INVALID_CANDIDATE,
                safe_pending_text,
            )

        raw_text, raw_citations = extracted
        if not isinstance(raw_text, str):
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_INVALID_CANDIDATE,
                safe_pending_text,
            )

        text = raw_text.strip()
        if not text:
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_EMPTY_ANSWER,
                safe_pending_text,
            )
        if len(text) > max_length:
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_ANSWER_TOO_LONG,
                safe_pending_text,
            )

        if raw_citations is None:
            citation_ids: tuple[str, ...] = ()
        else:
            normalized_citations = _normalize_candidate_citations(
                raw_citations
            )
            if normalized_citations is None:
                return _fallback_result(
                    evidence,
                    allowed_citations,
                    REASON_INVALID_CITATIONS,
                    safe_pending_text,
                )
            citation_ids = normalized_citations

        if not citation_ids:
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_MISSING_CITATIONS,
                safe_pending_text,
            )

        allowed_set = set(allowed_citations)
        for citation_id in citation_ids:
            if citation_id not in evidence:
                return _fallback_result(
                    evidence,
                    allowed_citations,
                    REASON_MISSING_EVIDENCE,
                    safe_pending_text,
                )
            if citation_id not in allowed_set:
                return _fallback_result(
                    evidence,
                    allowed_citations,
                    REASON_CITATION_OUT_OF_SCOPE,
                    safe_pending_text,
                )

        if review_approved is not None and not isinstance(review_approved, bool):
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_REVIEW_NOT_APPROVED,
                safe_pending_text,
            )
        if review_approved is False:
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_REVIEW_NOT_APPROVED,
                safe_pending_text,
            )

        if review_callback is not None:
            if not callable(review_callback):
                return _fallback_result(
                    evidence,
                    allowed_citations,
                    REASON_INVALID_REVIEW_CALLBACK,
                    safe_pending_text,
                )

            cited_evidence = MappingProxyType(
                {
                    citation_id: evidence[citation_id]
                    for citation_id in citation_ids
                }
            )
            request = ReviewRequest(
                text=text,
                citations=citation_ids,
                cited_evidence=cited_evidence,
                reviewed_original_citations=allowed_citations,
            )
            try:
                callback_result = review_callback(request)
            except Exception:
                return _fallback_result(
                    evidence,
                    allowed_citations,
                    REASON_REVIEW_CALLBACK_ERROR,
                    safe_pending_text,
                )
            if callback_result is not True:
                return _fallback_result(
                    evidence,
                    allowed_citations,
                    REASON_REVIEW_NOT_APPROVED,
                    safe_pending_text,
                )
        elif review_approved is not True:
            return _fallback_result(
                evidence,
                allowed_citations,
                REASON_REVIEW_REQUIRED,
                safe_pending_text,
            )

        return ReaderAnswerResult(
            status=STATUS_MODEL,
            text=text,
            citations=citation_ids,
            original_sentences=(),
            reason=None,
        )
    except Exception:
        return _fallback_result(
            evidence,
            allowed_citations,
            REASON_INTERNAL_ERROR,
            safe_pending_text,
        )
