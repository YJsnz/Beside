"""R18-01: server-side question drafts and human review workflow.

The module accepts original paragraph text for one specified book edition and
structured candidates produced by an upstream model provider.  It validates
candidates strictly, stores them as immutable draft snapshots, requires an
explicit human review decision before publication, and exposes only published
drafts to devices.

Pre-generation is an explicit async entry point that delegates to an injected
DeepSeekTextProvider-compatible provider via ``generate(messages, stream=False)``.
The module itself never fabricates candidate content or repairs a reference
answer, never swallows provider errors/timeouts/cancellation, and never
auto-approves or auto-publishes generated drafts.  Both the question and
reference answer must come from the upstream structured candidate.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import Enum
import json
import math
import threading
from typing import Any, Optional, Protocol, Tuple, Union


class QuestionDraftError(Exception):
    """Base class for question draft errors."""


class ValidationError(QuestionDraftError, ValueError):
    """Input data failed structural validation."""


class InvalidCandidateError(ValidationError):
    """A structured model candidate is malformed or invalid for the edition."""


class EditionMismatchError(InvalidCandidateError):
    """Candidate targets a different book edition or version."""


class EvidenceParagraphNotFoundError(InvalidCandidateError):
    """Evidence paragraph ID is not present in the specified edition."""


class QuoteMismatchError(InvalidCandidateError):
    """Evidence quote is not an exact substring of the evidence paragraph."""


class InsertionParagraphNotFoundError(InvalidCandidateError):
    """Insertion paragraph ID is not present in the specified edition."""


class DraftNotFoundError(QuestionDraftError, LookupError):
    """No draft exists for the requested ID."""


class ConflictError(QuestionDraftError):
    """Operation conflicts with the immutable state of a draft."""


class DraftStateError(QuestionDraftError):
    """Draft is not in a state that allows publication."""


class UnreviewedDraftError(DraftStateError):
    """Publication was requested for a draft without an approval review."""


class RejectedDraftError(DraftStateError):
    """Publication was requested for a draft rejected during review."""


class QuestionGenerationError(QuestionDraftError):
    """Pre-generation failed before drafts could be created."""


class InvalidModelOutputError(QuestionGenerationError, InvalidCandidateError):
    """Model output is not a valid JSON candidate list."""


class DeepSeekTextProvider(Protocol):
    """Structural protocol matching the existing DeepSeekTextProvider.

    Providers are injected into the async pre-generation entry point and called
    as ``await provider.generate(messages, stream=False)``.
    """

    async def generate(
        self,
        messages: list[dict[str, str]],
        stream: bool = False,
    ) -> Any:
        """Return model text (or a response object carrying text content)."""


class DraftStatus(str, Enum):
    DRAFT = "draft"
    APPROVED = "approved"
    REJECTED = "rejected"
    PUBLISHED = "published"


class ReviewDecision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"


def _require_non_empty_text(
    value: Any,
    field_name: str,
    *,
    error_type: type = ValidationError,
) -> str:
    if not isinstance(value, str):
        raise error_type(f"{field_name} must be a string")
    if not value.strip():
        raise error_type(f"{field_name} must not be blank")
    return value


def _require_exact_keys(
    data: Mapping,
    required: frozenset,
    optional: frozenset,
    label: str,
    error_type: type = ValidationError,
) -> None:
    keys = set(data.keys())
    missing = required - keys
    if missing:
        raise error_type(f"{label} missing required field(s): {', '.join(sorted(missing))}")
    unknown = keys - required - optional
    if unknown:
        raise error_type(f"{label} has unknown field(s): {', '.join(sorted(str(k) for k in unknown))}")


def _validate_optional_revision(expected_revision: Optional[int]) -> None:
    if expected_revision is None:
        return
    if (
        isinstance(expected_revision, bool)
        or not isinstance(expected_revision, int)
        or expected_revision < 1
    ):
        raise ValidationError("expected_revision must be a positive integer")


@dataclass(frozen=True)
class Paragraph:
    """One original paragraph of a book edition."""

    paragraph_id: str
    text: str

    def __post_init__(self) -> None:
        _require_non_empty_text(self.paragraph_id, "paragraph_id")
        _require_non_empty_text(self.text, "text")

    @classmethod
    def from_mapping(cls, data: Any) -> "Paragraph":
        if not isinstance(data, Mapping):
            raise ValidationError("paragraph must be a mapping")
        _require_exact_keys(
            data,
            frozenset({"paragraph_id", "text"}),
            frozenset(),
            "paragraph",
        )
        return cls(paragraph_id=data["paragraph_id"], text=data["text"])


@dataclass(frozen=True)
class BookEdition:
    """Immutable original paragraphs of one book edition/version."""

    edition_id: str
    version: str
    paragraphs: Tuple[Paragraph, ...]

    def __post_init__(self) -> None:
        _require_non_empty_text(self.edition_id, "edition_id")
        _require_non_empty_text(self.version, "version")
        if isinstance(self.paragraphs, (str, bytes)) or not isinstance(
            self.paragraphs, (tuple, list)
        ):
            raise ValidationError("paragraphs must be a list or tuple of Paragraph")
        if not self.paragraphs:
            raise ValidationError("paragraphs must not be empty")

        normalized = []
        seen_ids = set()
        for paragraph in self.paragraphs:
            if not isinstance(paragraph, Paragraph):
                raise ValidationError("paragraphs must contain only Paragraph objects")
            if paragraph.paragraph_id in seen_ids:
                raise ValidationError(
                    f"duplicate paragraph_id: {paragraph.paragraph_id}"
                )
            seen_ids.add(paragraph.paragraph_id)
            normalized.append(paragraph)
        object.__setattr__(self, "paragraphs", tuple(normalized))

    @classmethod
    def from_mapping(cls, data: Any) -> "BookEdition":
        if not isinstance(data, Mapping):
            raise ValidationError("edition must be a mapping")
        _require_exact_keys(
            data,
            frozenset({"edition_id", "version", "paragraphs"}),
            frozenset(),
            "edition",
        )
        raw_paragraphs = data["paragraphs"]
        if isinstance(raw_paragraphs, (str, bytes)) or not isinstance(
            raw_paragraphs, (tuple, list)
        ):
            raise ValidationError("paragraphs must be a list or tuple")
        paragraphs = []
        for raw in raw_paragraphs:
            if isinstance(raw, Paragraph):
                paragraphs.append(raw)
            elif isinstance(raw, Mapping):
                paragraphs.append(Paragraph.from_mapping(raw))
            else:
                raise ValidationError(
                    "paragraph entries must be Paragraph objects or mappings"
                )
        return cls(
            edition_id=data["edition_id"],
            version=data["version"],
            paragraphs=tuple(paragraphs),
        )


@dataclass(frozen=True)
class QuestionCandidate:
    """Structured candidate supplied by the upstream model provider.

    The provider owns both ``question`` and ``reference_answer``.  Optional
    ``edition_id``/``version`` metadata, when present, must match the edition
    against which the candidate is validated.
    """

    question: str
    reference_answer: str
    evidence_paragraph_id: str
    evidence_quote: str
    insertion_paragraph_id: str
    edition_id: Optional[str] = None
    version: Optional[str] = None

    def __post_init__(self) -> None:
        for field_name in (
            "question",
            "reference_answer",
            "evidence_paragraph_id",
            "evidence_quote",
            "insertion_paragraph_id",
        ):
            _require_non_empty_text(
                getattr(self, field_name),
                field_name,
                error_type=InvalidCandidateError,
            )
        for field_name in ("edition_id", "version"):
            value = getattr(self, field_name)
            if value is not None:
                _require_non_empty_text(
                    value,
                    field_name,
                    error_type=InvalidCandidateError,
                )

    @classmethod
    def from_mapping(cls, data: Any) -> "QuestionCandidate":
        if not isinstance(data, Mapping):
            raise InvalidCandidateError("candidate must be a mapping")
        required = frozenset(
            {
                "question",
                "reference_answer",
                "evidence_paragraph_id",
                "evidence_quote",
                "insertion_paragraph_id",
            }
        )
        optional = frozenset({"edition_id", "version"})
        _require_exact_keys(
            data,
            required,
            optional,
            "candidate",
            error_type=InvalidCandidateError,
        )
        return cls(
            question=data["question"],
            reference_answer=data["reference_answer"],
            evidence_paragraph_id=data["evidence_paragraph_id"],
            evidence_quote=data["evidence_quote"],
            insertion_paragraph_id=data["insertion_paragraph_id"],
            edition_id=data.get("edition_id"),
            version=data.get("version"),
        )


def validate_candidate(
    edition: BookEdition,
    candidate: Union[QuestionCandidate, Mapping],
) -> QuestionCandidate:
    """Strictly validate a candidate against the specified book edition.

    Checks the edition/version, exact evidence quote substring, evidence
    paragraph existence, and insertion paragraph existence.  Returns the parsed
    immutable candidate without modifying or filling any candidate content.
    """

    if not isinstance(edition, BookEdition):
        raise ValidationError("edition must be a BookEdition")
    if isinstance(candidate, QuestionCandidate):
        parsed = candidate
    elif isinstance(candidate, Mapping):
        parsed = QuestionCandidate.from_mapping(candidate)
    else:
        raise InvalidCandidateError(
            "candidate must be a QuestionCandidate or mapping"
        )

    if parsed.edition_id is not None and parsed.edition_id != edition.edition_id:
        raise EditionMismatchError(
            f"candidate edition_id {parsed.edition_id!r} does not match "
            f"edition {edition.edition_id!r}"
        )
    if parsed.version is not None and parsed.version != edition.version:
        raise EditionMismatchError(
            f"candidate version {parsed.version!r} does not match "
            f"edition version {edition.version!r}"
        )

    paragraph_index = {
        paragraph.paragraph_id: paragraph for paragraph in edition.paragraphs
    }

    evidence = paragraph_index.get(parsed.evidence_paragraph_id)
    if evidence is None:
        raise EvidenceParagraphNotFoundError(
            f"evidence paragraph {parsed.evidence_paragraph_id!r} "
            f"does not exist in edition {edition.edition_id!r}"
        )
    if parsed.evidence_quote not in evidence.text:
        raise QuoteMismatchError(
            f"evidence_quote is not an exact substring of paragraph "
            f"{parsed.evidence_paragraph_id!r}"
        )

    if parsed.insertion_paragraph_id not in paragraph_index:
        raise InsertionParagraphNotFoundError(
            f"insertion paragraph {parsed.insertion_paragraph_id!r} "
            f"does not exist in edition {edition.edition_id!r}"
        )

    return parsed


def _validate_timeout(timeout: Optional[float]) -> None:
    if timeout is None:
        return
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValidationError("timeout must be a positive number of seconds")


def _build_generation_messages(edition: BookEdition) -> list[dict[str, str]]:
    if not isinstance(edition, BookEdition):
        raise ValidationError("edition must be a BookEdition")
    paragraph_blocks = "\n\n".join(
        f"[paragraph_id={paragraph.paragraph_id}]\n{paragraph.text}"
        for paragraph in edition.paragraphs
    )
    system_content = (
        "你是教材主问题候选生成器。只能依据用户提供的指定书版段落原文生成候选，"
        "不得改写证据原文、编造内容或虚构参考答案。\n"
        "只输出一个 JSON 数组，不要输出 Markdown、解释或任何额外文本。\n"
        "数组中每个对象必须包含以下字段：\n"
        '- "question"：主问题（非空字符串）\n'
        '- "reference_answer"：参考答案（非空字符串，仅依据原文）\n'
        '- "evidence_paragraph_id"：证据段 ID（必须来自所给段落）\n'
        '- "evidence_quote"：证据段原文引用（必须是对应证据段原文中的逐字连续子串）\n'
        '- "insertion_paragraph_id"：插入段 ID（必须来自所给段落）\n'
        f'- "edition_id"：必须等于 "{edition.edition_id}"\n'
        f'- "version"：必须等于 "{edition.version}"\n'
        "没有符合条件的候选时输出 []。"
    )
    user_content = (
        f"指定书版：edition_id={edition.edition_id}，version={edition.version}\n"
        "书版段落原文如下：\n\n"
        f"{paragraph_blocks}\n\n"
        "请依据以上段落原文生成主问题 JSON 候选列表。"
    )
    return [
        {"role": "system", "content": system_content},
        {"role": "user", "content": user_content},
    ]


def _extract_response_text(response: Any) -> str:
    if isinstance(response, str):
        return response
    if isinstance(response, bytes):
        try:
            return response.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidModelOutputError(
                "provider response is not valid UTF-8"
            ) from exc
    if isinstance(response, Mapping):
        for key in ("content", "text", "response"):
            value = response.get(key)
            if isinstance(value, str):
                return value
        choices = response.get("choices")
        if isinstance(choices, (list, tuple)) and choices:
            first = choices[0]
            if isinstance(first, Mapping):
                message = first.get("message")
                if isinstance(message, Mapping) and isinstance(
                    message.get("content"), str
                ):
                    return message["content"]
                if isinstance(first.get("text"), str):
                    return first["text"]
        raise InvalidModelOutputError(
            "provider response mapping does not contain text content"
        )
    for attribute in ("content", "text"):
        value = getattr(response, attribute, None)
        if isinstance(value, str):
            return value
    raise InvalidModelOutputError(
        "provider response must contain text content"
    )


def _strip_markdown_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return stripped


def _parse_candidates_json(raw_text: str) -> list[Any]:
    text = _strip_markdown_fence(raw_text)
    if not text:
        raise InvalidModelOutputError("model returned empty output")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidModelOutputError("model output is not valid JSON") from exc
    if not isinstance(data, list):
        raise InvalidModelOutputError(
            "model output must be a JSON array of candidates"
        )
    if not data:
        raise InvalidModelOutputError("model returned an empty candidate list")
    for index, item in enumerate(data):
        if not isinstance(item, Mapping):
            raise InvalidModelOutputError(
                f"candidate at index {index} must be a JSON object"
            )
    return data


def _parse_decision(value: Any) -> ReviewDecision:
    if isinstance(value, ReviewDecision):
        return value
    if isinstance(value, str):
        try:
            return ReviewDecision(value)
        except ValueError:
            pass
    raise ValidationError("decision must be 'approve' or 'reject'")


@dataclass(frozen=True)
class QuestionDraft:
    """Immutable snapshot of a pre-generated question and its review state."""

    draft_id: str
    edition_id: str
    version: str
    question: str
    reference_answer: str
    evidence_paragraph_id: str
    evidence_quote: str
    insertion_paragraph_id: str
    status: DraftStatus = DraftStatus.DRAFT
    reviewer_id: Optional[str] = None
    review_decision: Optional[ReviewDecision] = None
    revision: int = 1

    def __post_init__(self) -> None:
        for field_name in (
            "draft_id",
            "edition_id",
            "version",
            "question",
            "reference_answer",
            "evidence_paragraph_id",
            "evidence_quote",
            "insertion_paragraph_id",
        ):
            _require_non_empty_text(getattr(self, field_name), field_name)
        if not isinstance(self.status, DraftStatus):
            raise ValidationError("status must be a DraftStatus")
        if (
            isinstance(self.revision, bool)
            or not isinstance(self.revision, int)
            or self.revision < 1
        ):
            raise ValidationError("revision must be a positive integer")
        if self.review_decision is not None and not isinstance(
            self.review_decision, ReviewDecision
        ):
            raise ValidationError("review_decision must be a ReviewDecision")

        if self.status is DraftStatus.DRAFT:
            if self.reviewer_id is not None or self.review_decision is not None:
                raise ValidationError("draft status must not carry review metadata")
        else:
            _require_non_empty_text(self.reviewer_id, "reviewer_id")
            if self.status is DraftStatus.APPROVED:
                if self.review_decision is not ReviewDecision.APPROVE:
                    raise ValidationError("approved draft requires approve decision")
            elif self.status is DraftStatus.REJECTED:
                if self.review_decision is not ReviewDecision.REJECT:
                    raise ValidationError("rejected draft requires reject decision")
            elif self.status is DraftStatus.PUBLISHED:
                if self.review_decision is not ReviewDecision.APPROVE:
                    raise ValidationError("published draft requires approve decision")


class QuestionDraftService:
    """Thread-safe in-memory registry for immutable question drafts.

    Drafts start in ``DRAFT`` and cannot be published until an explicit
    ``review(..., decision="approve", reviewer_id=...)`` succeeds.  Repeated
    identical review/publish calls are idempotent; conflicting decisions,
    reviewers, stale expected revisions, or duplicate draft IDs are rejected.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._drafts = {}
        self._next_id = 1

    def create_draft(
        self,
        edition: BookEdition,
        candidate: Union[QuestionCandidate, Mapping],
        *,
        draft_id: Optional[str] = None,
    ) -> QuestionDraft:
        if draft_id is not None:
            _require_non_empty_text(draft_id, "draft_id")
        parsed = validate_candidate(edition, candidate)

        with self._lock:
            if draft_id is None:
                draft_id = self._allocate_draft_id()
            elif draft_id in self._drafts:
                raise ConflictError(f"draft_id already exists: {draft_id!r}")

            draft = QuestionDraft(
                draft_id=draft_id,
                edition_id=edition.edition_id,
                version=edition.version,
                question=parsed.question,
                reference_answer=parsed.reference_answer,
                evidence_paragraph_id=parsed.evidence_paragraph_id,
                evidence_quote=parsed.evidence_quote,
                insertion_paragraph_id=parsed.insertion_paragraph_id,
            )
            self._drafts[draft_id] = draft
            return draft

    async def generate_drafts(
        self,
        edition: BookEdition,
        provider: DeepSeekTextProvider,
        *,
        timeout: Optional[float] = None,
    ) -> Tuple[QuestionDraft, ...]:
        """Pre-generate main question drafts through an injected provider.

        Generated candidates pass through the same strict validation as
        :meth:`create_draft` and are stored only as pending ``DRAFT`` records.
        Provider errors, timeouts, and cancellation propagate unchanged.  This
        method never approves or publishes drafts.
        """
        return await generate_question_drafts(
            self,
            edition,
            provider,
            timeout=timeout,
        )

    def review(
        self,
        draft_id: str,
        *,
        decision: Union[ReviewDecision, str],
        reviewer_id: str,
        expected_revision: Optional[int] = None,
    ) -> QuestionDraft:
        _require_non_empty_text(draft_id, "draft_id")
        parsed_decision = _parse_decision(decision)
        _require_non_empty_text(reviewer_id, "reviewer_id")
        _validate_optional_revision(expected_revision)

        with self._lock:
            current = self._require_draft(draft_id)

            if current.status is not DraftStatus.DRAFT:
                if (
                    current.review_decision is parsed_decision
                    and current.reviewer_id == reviewer_id
                ):
                    return current
                raise ConflictError(
                    f"draft {draft_id!r} already has a conflicting review "
                    f"({current.review_decision.value if current.review_decision else None} "
                    f"by {current.reviewer_id!r})"
                )

            if (
                expected_revision is not None
                and expected_revision != current.revision
            ):
                raise ConflictError(
                    f"expected revision {expected_revision}, "
                    f"current revision is {current.revision}"
                )

            target_status = (
                DraftStatus.APPROVED
                if parsed_decision is ReviewDecision.APPROVE
                else DraftStatus.REJECTED
            )
            updated = replace(
                current,
                status=target_status,
                reviewer_id=reviewer_id,
                review_decision=parsed_decision,
                revision=current.revision + 1,
            )
            self._drafts[draft_id] = updated
            return updated

    def publish(
        self,
        draft_id: str,
        *,
        expected_revision: Optional[int] = None,
    ) -> QuestionDraft:
        _require_non_empty_text(draft_id, "draft_id")
        _validate_optional_revision(expected_revision)

        with self._lock:
            current = self._require_draft(draft_id)

            if current.status is DraftStatus.PUBLISHED:
                return current
            if current.status is DraftStatus.DRAFT:
                raise UnreviewedDraftError(
                    f"draft {draft_id!r} has not been approved for publication"
                )
            if current.status is DraftStatus.REJECTED:
                raise RejectedDraftError(
                    f"draft {draft_id!r} was rejected and cannot be published"
                )

            if (
                expected_revision is not None
                and expected_revision != current.revision
            ):
                raise ConflictError(
                    f"expected revision {expected_revision}, "
                    f"current revision is {current.revision}"
                )

            updated = replace(
                current,
                status=DraftStatus.PUBLISHED,
                revision=current.revision + 1,
            )
            self._drafts[draft_id] = updated
            return updated

    def get_draft(self, draft_id: str) -> QuestionDraft:
        _require_non_empty_text(draft_id, "draft_id")
        with self._lock:
            return self._require_draft(draft_id)

    def published_drafts(
        self,
        *,
        edition_id: Optional[str] = None,
        version: Optional[str] = None,
    ) -> Tuple[QuestionDraft, ...]:
        if edition_id is not None:
            _require_non_empty_text(edition_id, "edition_id")
        if version is not None:
            _require_non_empty_text(version, "version")
        with self._lock:
            return tuple(
                draft
                for draft in self._drafts.values()
                if draft.status is DraftStatus.PUBLISHED
                and (edition_id is None or draft.edition_id == edition_id)
                and (version is None or draft.version == version)
            )

    def _allocate_draft_id(self) -> str:
        while True:
            candidate_id = f"draft-{self._next_id:04d}"
            self._next_id += 1
            if candidate_id not in self._drafts:
                return candidate_id

    def _require_draft(self, draft_id: str) -> QuestionDraft:
        try:
            return self._drafts[draft_id]
        except KeyError:
            raise DraftNotFoundError(f"draft not found: {draft_id!r}") from None


async def generate_question_drafts(
    service: QuestionDraftService,
    edition: BookEdition,
    provider: DeepSeekTextProvider,
    *,
    timeout: Optional[float] = None,
) -> Tuple[QuestionDraft, ...]:
    """Construct a prompt from one book edition and create pending drafts.

    ``provider.generate(messages, stream=False)`` is awaited once.  Its output
    must be a JSON array of candidate objects, which are parsed and validated
    through :func:`validate_candidate` before any draft is created.  Model
    errors, timeouts, and cancellation are never caught or converted here.
    Generated drafts are always ``DRAFT`` snapshots and require explicit human
    review before publication.
    """

    if not isinstance(service, QuestionDraftService):
        raise ValidationError("service must be a QuestionDraftService")
    if not isinstance(edition, BookEdition):
        raise ValidationError("edition must be a BookEdition")
    _validate_timeout(timeout)
    if not callable(getattr(provider, "generate", None)):
        raise ValidationError(
            "provider must expose generate(messages, stream=False)"
        )

    messages = _build_generation_messages(edition)
    if timeout is None:
        response = await provider.generate(messages, stream=False)
    else:
        response = await asyncio.wait_for(
            provider.generate(messages, stream=False),
            timeout=timeout,
        )

    raw_text = _extract_response_text(response)
    candidate_mappings = _parse_candidates_json(raw_text)
    validated_candidates = [
        validate_candidate(edition, candidate)
        for candidate in candidate_mappings
    ]
    return tuple(
        service.create_draft(edition, candidate)
        for candidate in validated_candidates
    )
