"""AI-01: trusted reviewed reader knowledge access over PostgreSQL (psycopg3).

This module is deliberately deterministic.  It contains no language model, no
fuzzy matching, and no public HTTP endpoint.  Reviewed entries are published
and revoked only through the trusted internal database functions in
``005_reviewed_reader_knowledge.sql``; retrieval is scoped to one exact
``pack_id`` and current ``segment_id``.

Normalization matches ``device/reader/dialogue/evidence.py`` exactly: NFKC,
remove ``?`` and ``？``, collapse whitespace to one ASCII space, and trim.  No
case folding or semantic matching is applied.  A child's query is normalized
for lookup only and is never written to any table.

Database helpers accept either a psycopg3 connection or cursor.  They do not
commit or roll back; transaction boundaries belong to the caller.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
import json
import unicodedata
from typing import Any, Optional


__all__ = [
    "EvidenceMatch",
    "EvidenceReference",
    "PENDING_STATUS",
    "RetrievalResult",
    "RetrievalStatus",
    "ReviewedKnowledgeError",
    "ReviewedKnowledgeValidationError",
    "normalize_question",
    "normalize_question_key",
    "publish_reviewed_knowledge",
    "publish_reviewed_reader_knowledge",
    "retrieve_reviewed_knowledge",
    "retrieve_reviewed_reader_knowledge",
    "revoke_reviewed_knowledge",
    "revoke_reviewed_reader_knowledge",
]


class ReviewedKnowledgeError(ValueError):
    """Base error for invalid reviewed-knowledge wrapper input/result data."""


class ReviewedKnowledgeValidationError(ReviewedKnowledgeError):
    """A Python-side argument or result shape is malformed."""


def normalize_question(text: str) -> str:
    """Normalize whitespace and common question marks for exact comparison.

    Unicode compatibility forms are folded (so ``？`` becomes ``?``), question
    marks are removed, and every run of whitespace is collapsed to one ASCII
    space with leading/trailing whitespace trimmed.  No case folding or other
    semantic normalization is applied.
    """

    if not isinstance(text, str):
        raise TypeError("question must be a string")
    normalized = unicodedata.normalize("NFKC", text)
    normalized = normalized.replace("?", "").replace("？", "")
    return " ".join(normalized.split())


normalize_question_key = normalize_question


class RetrievalStatus(str, Enum):
    """Outcome category for a retrieval request."""

    ANSWERED = "answered"
    NEEDS_CLARIFICATION = "needs_clarification"
    PENDING = "pending"


PENDING_STATUS = RetrievalStatus.PENDING


@dataclass(frozen=True)
class EvidenceReference:
    """Traceable provenance for one reviewed entry that matched the query."""

    entry_id: str
    pack_id: str
    segment_id: str
    review_reference: str
    answer: str
    quote: str
    quote_start: int
    quote_end: int
    in_current_segment: bool
    matched_question: Optional[str] = None


EvidenceMatch = EvidenceReference


@dataclass(frozen=True)
class RetrievalResult:
    """A retrieval outcome.  ``answer`` is populated only when ``ANSWERED``."""

    status: RetrievalStatus
    answer: Optional[str]
    matches: tuple[EvidenceReference, ...]
    candidate_answers: tuple[str, ...]

    @property
    def evidence(self) -> tuple[EvidenceReference, ...]:
        return self.matches

    @property
    def quotes(self) -> tuple[str, ...]:
        return tuple(match.quote for match in self.matches)


def _resolve_alias(
    primary: Any,
    alias: Any,
    *,
    primary_name: str,
    alias_name: str,
) -> Any:
    if primary is None:
        return alias
    if alias is not None and alias != primary:
        raise ReviewedKnowledgeValidationError(
            f"conflicting values for {primary_name!r} and alias {alias_name!r}"
        )
    return primary


def _execute_one(db: Any, sql: str, params: tuple[Any, ...]) -> Any:
    """Execute one query on a psycopg3 connection or cursor and fetch a row."""
    if hasattr(db, "cursor"):
        with db.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()
    result = db.execute(sql, params)
    if result is None:
        return db.fetchone()
    return result.fetchone()


def _coerce_questions(questions: Any) -> Optional[list[str]]:
    if questions is None:
        return None
    if isinstance(questions, (str, bytes, bytearray)) or not isinstance(
        questions, Iterable
    ):
        raise TypeError(
            "questions must be an iterable of reviewed question phrasings"
        )
    result: list[str] = []
    for index, question in enumerate(questions):
        if not isinstance(question, str):
            raise TypeError(f"questions[{index}] must be a string")
        result.append(question)
    return result


def publish_reviewed_knowledge(
    db: Any,
    entry_id: Optional[str] = None,
    pack_id: Optional[str] = None,
    segment_id: Optional[str] = None,
    segment_text: Optional[str] = None,
    quote: Optional[str] = None,
    answer: Optional[str] = None,
    questions: Optional[Iterable[str]] = None,
    review_reference: Optional[str] = None,
    *,
    id: Optional[str] = None,
    published_at: Any = None,
) -> str:
    """Publish one immutable reviewed entry through the trusted DB function.

    ``segment_text`` must be the original source segment text from the trusted
    verified manifest supplied by the publisher.  ``quote`` must be an exact
    substring of it.  ``questions`` is the non-empty list of reviewed question
    phrasings; the database stores normalized keys and rejects empty or
    duplicate normalized keys.  ``id`` is accepted as an alias for
    ``entry_id``.  Returns the published entry id.
    """

    resolved_id = _resolve_alias(
        entry_id, id, primary_name="entry_id", alias_name="id"
    )
    question_list = _coerce_questions(questions)
    sql = (
        "SELECT publish_reviewed_reader_knowledge("
        "%s::text, %s::text, %s::text, %s::text, %s::text, %s::text, "
        "%s::text[], %s::text, %s::timestamptz)"
    )
    row = _execute_one(
        db,
        sql,
        (
            resolved_id,
            pack_id,
            segment_id,
            segment_text,
            quote,
            answer,
            question_list,
            review_reference,
            published_at,
        ),
    )
    return row[0]


publish_reviewed_reader_knowledge = publish_reviewed_knowledge


def revoke_reviewed_knowledge(
    db: Any,
    entry_id: Optional[str] = None,
    *,
    id: Optional[str] = None,
    revoked_at: Any = None,
) -> bool:
    """Revoke an entry through the trusted internal DB function.

    Returns ``True`` only for the transition from live to revoked; revoking an
    already-revoked or unknown id returns ``False``.  Revocation is terminal.
    """

    resolved_id = _resolve_alias(
        entry_id, id, primary_name="entry_id", alias_name="id"
    )
    sql = "SELECT revoke_reviewed_reader_knowledge(%s::text, %s::timestamptz)"
    row = _execute_one(db, sql, (resolved_id, revoked_at))
    return bool(row[0])


revoke_reviewed_reader_knowledge = revoke_reviewed_knowledge


def retrieve_reviewed_knowledge(
    db: Any,
    pack_id: Optional[str] = None,
    current_segment_id: Optional[str] = None,
    query: Optional[str] = None,
    *,
    pack: Optional[str] = None,
    segment_id: Optional[str] = None,
    current_segment: Optional[str] = None,
    question: Optional[str] = None,
) -> RetrievalResult:
    """Retrieve reviewed evidence for ``query`` in one pack/current segment.

    Matching is exact after normalization.  Current-segment matches are
    preferred; other entries in the same pack are considered only if the
    current segment has no match.  A single distinct reviewed answer returns
    ``answered`` with evidence references and quotes, conflicting distinct
    answers return ``needs_clarification`` with no answer, and no matches
    return ``pending`` with no answer.  The query is never stored.
    """

    pack_id = _resolve_alias(
        pack_id, pack, primary_name="pack_id", alias_name="pack"
    )
    current_segment_id = _resolve_alias(
        current_segment_id,
        segment_id,
        primary_name="current_segment_id",
        alias_name="segment_id",
    )
    current_segment_id = _resolve_alias(
        current_segment_id,
        current_segment,
        primary_name="current_segment_id",
        alias_name="current_segment",
    )
    query = _resolve_alias(
        query, question, primary_name="query", alias_name="question"
    )
    if not isinstance(query, str):
        raise ReviewedKnowledgeValidationError("query must be a string")

    sql = (
        "SELECT retrieve_reviewed_reader_knowledge("
        "%s::text, %s::text, %s::text)"
    )
    row = _execute_one(db, sql, (pack_id, current_segment_id, query))
    return _parse_retrieval_result(row[0])


retrieve_reviewed_reader_knowledge = retrieve_reviewed_knowledge


def _parse_retrieval_result(raw: Any) -> RetrievalResult:
    if isinstance(raw, (str, bytes, bytearray)):
        try:
            raw = json.loads(raw)
        except Exception as exc:  # pragma: no cover - defensive
            raise ReviewedKnowledgeValidationError(
                "database returned malformed retrieval JSON"
            ) from exc
    if not isinstance(raw, Mapping):
        raise ReviewedKnowledgeValidationError(
            "database returned a non-object retrieval result"
        )
    try:
        status = RetrievalStatus(raw["status"])
        answer = raw.get("answer")
        if answer is not None:
            answer = str(answer)
        matches = tuple(
            EvidenceReference(
                entry_id=str(item["entry_id"]),
                pack_id=str(item["pack_id"]),
                segment_id=str(item["segment_id"]),
                review_reference=str(item["review_reference"]),
                answer=str(item["answer"]),
                quote=str(item["quote"]),
                quote_start=int(item["quote_start"]),
                quote_end=int(item["quote_end"]),
                in_current_segment=bool(item["in_current_segment"]),
                matched_question=(
                    None
                    if item.get("matched_question") is None
                    else str(item.get("matched_question"))
                ),
            )
            for item in (raw.get("matches") or ())
        )
        candidate_answers = tuple(
            str(value) for value in (raw.get("candidate_answers") or ())
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ReviewedKnowledgeValidationError(
            "database returned a malformed retrieval result"
        ) from exc
    return RetrievalResult(
        status=status,
        answer=answer,
        matches=matches,
        candidate_answers=candidate_answers,
    )
