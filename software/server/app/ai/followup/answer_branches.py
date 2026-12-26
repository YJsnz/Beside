"""R18-03: deterministic, reviewed branching for a child's answer.

The module turns a reviewed branch configuration (bound to one book edition,
one main question, and one evidence-citation scope) plus the child's current
answer into a follow-up question or a hint.  It deliberately does not call a
model or synthesize new answer text: every returned hint is either reviewed
configuration text or the fixed, safe fallback constant below.

Design rules:
* Correct: reviewed feedback, ends the current main question.
* Partially relevant: asks the single reviewed follow-up (at most one).
* Uncertain, uncovered, ambiguous, or empty answer: reviewed uncertain hint.
* Skip: reviewed skip text, ends immediately, never asks a follow-up.
* Citations are checked against the current question's allowed scope.  Any
  cross-edition citation or configuration is rejected via the safe fallback.
* All failures are contained and become an immutable uncertain fallback.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
import unicodedata
from typing import Any

MAX_FOLLOWUPS = 1
SAFE_UNCERTAIN_HINT = "我们一起再看一看题目里的线索，然后试一次吧。"


class BranchType(str, Enum):
    """The four reviewed answer branches."""

    CORRECT = "correct"
    PARTIALLY_RELEVANT = "partially_relevant"
    # Convenient, identical alias for PARTIALLY_RELEVANT.
    PARTIAL = "partially_relevant"
    UNCERTAIN = "uncertain"
    SKIP = "skip"


class BranchConfigError(ValueError):
    """The reviewed branch configuration is malformed or unreviewed."""


class InvalidCitationError(BranchConfigError):
    """A branch cites evidence outside the current question's allowed scope."""


class CrossEditionError(InvalidCitationError):
    """Configuration or a citation belongs to a different book edition."""


class ClassificationError(ValueError):
    """An upstream explicit classification is invalid or unusable."""


_BRANCH_ALIASES: dict[str, BranchType] = {
    "correct": BranchType.CORRECT,
    "correct_answer": BranchType.CORRECT,
    "right": BranchType.CORRECT,
    "accurate": BranchType.CORRECT,
    "fully_correct": BranchType.CORRECT,
    "答对": BranchType.CORRECT,
    "正确": BranchType.CORRECT,
    "partially_relevant": BranchType.PARTIALLY_RELEVANT,
    "partiallyrelevant": BranchType.PARTIALLY_RELEVANT,
    "partially_relevant_answer": BranchType.PARTIALLY_RELEVANT,
    "partly_relevant": BranchType.PARTIALLY_RELEVANT,
    "partial": BranchType.PARTIALLY_RELEVANT,
    "partial_relevant": BranchType.PARTIALLY_RELEVANT,
    "partial_match": BranchType.PARTIALLY_RELEVANT,
    "partly": BranchType.PARTIALLY_RELEVANT,
    "somewhat_relevant": BranchType.PARTIALLY_RELEVANT,
    "relevant_partial": BranchType.PARTIALLY_RELEVANT,
    "部分相关": BranchType.PARTIALLY_RELEVANT,
    "uncertain": BranchType.UNCERTAIN,
    "uncertain_hint": BranchType.UNCERTAIN,
    "unsure": BranchType.UNCERTAIN,
    "unclear": BranchType.UNCERTAIN,
    "not_sure": BranchType.UNCERTAIN,
    "unknown": BranchType.UNCERTAIN,
    "dont_know": BranchType.UNCERTAIN,
    "don't_know": BranchType.UNCERTAIN,
    "不确定": BranchType.UNCERTAIN,
    "不确定提示": BranchType.UNCERTAIN,
    "不清楚": BranchType.UNCERTAIN,
    "skip": BranchType.SKIP,
    "skipped": BranchType.SKIP,
    "pass": BranchType.SKIP,
    "give_up": BranchType.SKIP,
    "opt_out": BranchType.SKIP,
    "跳过": BranchType.SKIP,
    "跳过不答": BranchType.SKIP,
}

_PUNCTUATION = " \t\r\n.,!?;:'\"，。！？；：、…~～·“”‘’「」『』（）()[]【】{}"

_TEXT_KEYS = (
    "hint_text",
    "hint",
    "prompt_text",
    "prompt",
    "text",
    "message",
    "follow_up_text",
    "follow_up_prompt",
    "followup_text",
    "question_text",
    "question",
    "content",
)
_CITATION_KEYS = (
    "citations",
    "evidence_citations",
    "citation_ids",
    "evidence",
    "evidence_ids",
    "refs",
    "references",
    "evidence_refs",
)
_EXAMPLE_KEYS = (
    "examples",
    "reviewed_examples",
    "example_answers",
    "sample_answers",
    "answer_examples",
    "qa_examples",
)
_ANSWER_KEYS = (
    "answer_text",
    "answer",
    "child_answer",
    "response",
    "utterance",
    "text",
    "reply",
)
_LABEL_KEYS = (
    "branch_type",
    "branch",
    "label",
    "type",
    "kind",
    "classification",
    "category",
)
_EDITION_KEYS = ("book_edition", "book_version", "edition")
_QUESTION_KEYS = ("question_id", "main_question_id", "question_key")
_CITATION_ID_KEYS = ("evidence_id", "citation_id", "id", "ref_id")


def _normalize_answer(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    value = unicodedata.normalize("NFKC", text).strip().casefold()
    if not value:
        return ""
    value = " ".join(value.split())
    value = value.strip(_PUNCTUATION).strip()
    return value


def _branch_type_or_none(value: Any) -> BranchType | None:
    if isinstance(value, BranchType):
        return value
    if isinstance(value, Mapping):
        for key in _LABEL_KEYS:
            if key in value and value[key] is not None:
                return _branch_type_or_none(value[key])
        return None
    if not isinstance(value, str):
        enum_value = getattr(value, "value", None)
        if isinstance(enum_value, str):
            value = enum_value
        else:
            return None
    normalized = value.strip().casefold().replace("-", "_").replace(" ", "_")
    normalized = "_".join(part for part in normalized.split("_") if part)
    return _BRANCH_ALIASES.get(normalized)


def _require_text(value: Any, field_name: str) -> str:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
        raise BranchConfigError(f"{field_name} must not be empty")
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    raise BranchConfigError(f"{field_name} must be a non-empty string")


def _pick(mapping: Mapping[str, Any], keys: tuple[str, ...], default: Any = None) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def _coerce_bool(value: Any, field_name: str = "flag") -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in ("true", "1", "yes", "y", "reviewed", "approved"):
            return True
        if text in ("false", "0", "no", "n", "draft", "unreviewed"):
            return False
    raise BranchConfigError(f"{field_name} must be a boolean")


@dataclass(frozen=True)
class EvidenceRef:
    """An edition-qualified evidence citation."""

    book_edition: str
    evidence_id: str

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "book_edition",
            _require_text(self.book_edition, "book_edition"),
        )
        object.__setattr__(
            self,
            "evidence_id",
            _require_text(self.evidence_id, "evidence_id"),
        )

    @property
    def citation_id(self) -> str:
        return self.evidence_id

    @property
    def edition(self) -> str:
        return self.book_edition


@dataclass(frozen=True)
class ReviewedExample:
    """One reviewed example answer, optionally bound to an edition/question."""

    answer_text: str
    branch_type: BranchType | None = None
    book_edition: str | None = None
    question_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.answer_text, str):
            raise BranchConfigError("example answer_text must be a string")
        if self.branch_type is not None:
            branch = _branch_type_or_none(self.branch_type)
            if branch is None:
                raise BranchConfigError("example branch_type is not recognized")
            object.__setattr__(self, "branch_type", branch)
        if self.book_edition is not None:
            object.__setattr__(
                self,
                "book_edition",
                _require_text(self.book_edition, "example book_edition"),
            )
        if self.question_id is not None:
            object.__setattr__(
                self,
                "question_id",
                _require_text(self.question_id, "example question_id"),
            )

    @property
    def answer(self) -> str:
        return self.answer_text

    @property
    def branch(self) -> BranchType | None:
        return self.branch_type


@dataclass(frozen=True)
class BranchSpec:
    """Immutable reviewed text, citations, and examples for one branch."""

    hint_text: str
    citations: tuple[str, ...] = ()
    examples: tuple[ReviewedExample, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.hint_text, str) or not self.hint_text.strip():
            raise BranchConfigError("branch hint_text must be a non-empty string")
        object.__setattr__(
            self,
            "citations",
            _normalize_storage_citations(self.citations),
        )
        object.__setattr__(
            self,
            "examples",
            _normalize_branch_examples(self.examples),
        )

    @property
    def hint(self) -> str:
        return self.hint_text

    @property
    def prompt_text(self) -> str:
        return self.hint_text

    @property
    def text(self) -> str:
        return self.hint_text

    @property
    def evidence_citations(self) -> tuple[str, ...]:
        return self.citations

    @property
    def example_answers(self) -> tuple[str, ...]:
        return tuple(example.answer_text for example in self.examples)


@dataclass(frozen=True)
class BranchConfig:
    """Reviewed branches bound to a book edition and main-question scope."""

    book_edition: str
    main_question_id: str
    allowed_citations: tuple[str, ...]
    branches: Mapping[BranchType, BranchSpec]
    reviewed: bool = True
    examples: tuple[ReviewedExample, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.reviewed, bool):
            raise BranchConfigError("reviewed must be a boolean")
        edition = _require_text(self.book_edition, "book_edition")
        question_id = _require_text(self.main_question_id, "main_question_id")
        allowed = _normalize_allowed_citations(self.allowed_citations, edition)
        if not isinstance(self.branches, Mapping):
            raise BranchConfigError("branches must be a mapping")
        normalized_branches: dict[BranchType, BranchSpec] = {}
        for raw_key, raw_spec in self.branches.items():
            branch = _branch_type_or_none(raw_key)
            if branch is None:
                raise BranchConfigError(f"unknown branch key: {raw_key!r}")
            if branch in normalized_branches:
                raise BranchConfigError(f"duplicate branch key: {raw_key!r}")
            normalized_branches[branch] = _coerce_branch_spec(branch, raw_spec)
        if not normalized_branches:
            raise BranchConfigError("at least one reviewed branch is required")
        top_examples = _normalize_branch_examples(
            self.examples,
            default_branch=None,
            require_branch=True,
        )
        object.__setattr__(self, "book_edition", edition)
        object.__setattr__(self, "main_question_id", question_id)
        object.__setattr__(self, "allowed_citations", allowed)
        object.__setattr__(
            self,
            "branches",
            MappingProxyType(normalized_branches),
        )
        object.__setattr__(self, "examples", top_examples)

    @property
    def question_id(self) -> str:
        return self.main_question_id

    @property
    def main_question(self) -> str:
        return self.main_question_id

    @property
    def allowed_evidence_citations(self) -> tuple[str, ...]:
        return self.allowed_citations

    @property
    def allowed_citation_set(self) -> frozenset[str]:
        return frozenset(self.allowed_citations)


@dataclass(frozen=True)
class FollowupState:
    """Optional immutable tracking for repeated rounds."""

    follow_up_used: bool = False
    follow_up_count: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.follow_up_used, bool):
            raise BranchConfigError("follow_up_used must be a boolean")
        if not isinstance(self.follow_up_count, int) or isinstance(
            self.follow_up_count, bool
        ):
            raise BranchConfigError("follow_up_count must be an integer")
        if self.follow_up_count < 0:
            raise BranchConfigError("follow_up_count must not be negative")


@dataclass(frozen=True)
class AnswerBranchResult:
    """Immutable outcome of selecting one reviewed branch."""

    branch_type: BranchType
    hint_text: str
    citations: tuple[str, ...]
    ended: bool
    is_follow_up: bool = False
    reason: str = ""

    def __post_init__(self) -> None:
        branch = _branch_type_or_none(self.branch_type)
        if branch is None:
            raise BranchConfigError("result branch_type is not recognized")
        if not isinstance(self.hint_text, str) or not self.hint_text.strip():
            raise BranchConfigError("result hint_text must be a non-empty string")
        if self.citations is None:
            citations: tuple[Any, ...] = ()
        elif isinstance(self.citations, (str, bytes, bytearray)):
            raise BranchConfigError("result citations must be a sequence of ids")
        else:
            try:
                citations = tuple(self.citations)
            except TypeError as exc:
                raise BranchConfigError(
                    "result citations must be a sequence of ids"
                ) from exc
        normalized_citations: list[str] = []
        for citation in citations:
            if not isinstance(citation, str) or not citation.strip():
                raise BranchConfigError("result citations must be non-empty strings")
            normalized_citations.append(citation.strip())
        if not isinstance(self.ended, bool):
            raise BranchConfigError("result ended must be a boolean")
        if not isinstance(self.is_follow_up, bool):
            raise BranchConfigError("result is_follow_up must be a boolean")
        if not isinstance(self.reason, str):
            raise BranchConfigError("result reason must be a string")
        object.__setattr__(self, "branch_type", branch)
        object.__setattr__(self, "citations", tuple(normalized_citations))
        object.__setattr__(self, "is_follow_up", self.is_follow_up)

    @property
    def branch(self) -> BranchType:
        return self.branch_type

    @property
    def prompt_text(self) -> str:
        return self.hint_text

    @property
    def prompt(self) -> str:
        return self.hint_text

    @property
    def hint(self) -> str:
        return self.hint_text

    @property
    def text(self) -> str:
        return self.hint_text

    @property
    def message(self) -> str:
        return self.hint_text

    @property
    def evidence_citations(self) -> tuple[str, ...]:
        return self.citations

    @property
    def citation_ids(self) -> tuple[str, ...]:
        return self.citations

    @property
    def refs(self) -> tuple[str, ...]:
        return self.citations

    @property
    def is_ended(self) -> bool:
        return self.ended

    @property
    def follow_up(self) -> bool:
        return self.is_follow_up

    @property
    def used_fallback(self) -> bool:
        return self.reason not in ("", "matched_example", "explicit_classification")


BranchResult = AnswerBranchResult
FollowupResult = AnswerBranchResult


def _parse_citation(item: Any) -> tuple[str, str | None]:
    """Return ``(evidence_id, edition_or_none)`` for a supported citation."""
    if isinstance(item, EvidenceRef):
        return (
            _require_text(item.evidence_id, "evidence_id"),
            _require_text(item.book_edition, "book_edition"),
        )
    if isinstance(item, Mapping):
        edition_raw = _pick(item, _EDITION_KEYS)
        evidence_raw = _pick(item, _CITATION_ID_KEYS)
        if evidence_raw is None:
            raise BranchConfigError("citation mapping needs an evidence id")
        edition = (
            _require_text(edition_raw, "book_edition")
            if edition_raw is not None
            else None
        )
        return _require_text(evidence_raw, "evidence_id"), edition
    if isinstance(item, str):
        text = item.strip()
        if not text:
            raise BranchConfigError("citation must not be empty")
        if "::" in text:
            edition_text, evidence_text = text.split("::", 1)
            edition_text = edition_text.strip()
            evidence_text = evidence_text.strip()
            if not edition_text or not evidence_text:
                raise BranchConfigError(
                    "edition-qualified citation must look like edition::evidence_id"
                )
            return evidence_text, edition_text
        return text, None
    if isinstance(item, (bytes, bytearray)):
        raise BranchConfigError("citation must be a string or citation object")
    edition: str | None = None
    evidence: Any = None
    for attr in _EDITION_KEYS:
        candidate = getattr(item, attr, None)
        if candidate is not None:
            edition = _require_text(candidate, "book_edition")
            break
    for attr in _CITATION_ID_KEYS:
        candidate = getattr(item, attr, None)
        if candidate is not None:
            evidence = candidate
            break
    if evidence is None:
        raise BranchConfigError("citation object needs an evidence id")
    return _require_text(evidence, "evidence_id"), edition


def _is_single_citation(value: Any) -> bool:
    if isinstance(value, (str, EvidenceRef)):
        return True
    if isinstance(value, Mapping):
        return any(key in value for key in _CITATION_ID_KEYS)
    return any(hasattr(value, attr) for attr in _CITATION_ID_KEYS)


def _citation_to_storage(item: Any) -> str:
    evidence_id, edition = _parse_citation(item)
    if edition is not None:
        return f"{edition}::{evidence_id}"
    return evidence_id


def _normalize_allowed_citations(items: Any, book_edition: str) -> tuple[str, ...]:
    if items is None:
        return ()
    if _is_single_citation(items):
        raw_items = (items,)
    elif isinstance(items, Mapping):
        raw_items = tuple(items.keys())
    elif isinstance(items, (bytes, bytearray)):
        raise BranchConfigError("allowed citations must be an iterable of ids")
    else:
        try:
            raw_items = tuple(items)
        except TypeError as exc:
            raise BranchConfigError(
                "allowed citations must be an iterable of ids"
            ) from exc
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        evidence_id, edition = _parse_citation(item)
        if edition is not None and edition != book_edition:
            raise CrossEditionError(
                "an allowed citation belongs to a different book edition"
            )
        if evidence_id in seen:
            continue
        seen.add(evidence_id)
        normalized.append(evidence_id)
    return tuple(normalized)


def _normalize_storage_citations(citations: Any) -> tuple[str, ...]:
    if citations is None:
        return ()
    if _is_single_citation(citations):
        raw_items = (citations,)
    elif isinstance(citations, Mapping):
        raw_items = tuple(citations.keys())
    elif isinstance(citations, (bytes, bytearray)):
        raise BranchConfigError("citations must be an iterable of ids")
    else:
        try:
            raw_items = tuple(citations)
        except TypeError as exc:
            raise BranchConfigError(
                "citations must be an iterable of ids"
            ) from exc
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        storage = _citation_to_storage(item)
        if storage in seen:
            continue
        seen.add(storage)
        normalized.append(storage)
    return tuple(normalized)


def _normalize_branch_examples(
    examples: Any,
    default_branch: BranchType | None = None,
    require_branch: bool = False,
) -> tuple[ReviewedExample, ...]:
    if examples is None:
        return ()
    if isinstance(examples, ReviewedExample):
        raw_items = (examples,)
    elif isinstance(examples, str):
        raw_items = (examples,)
    elif isinstance(examples, Mapping):
        if _pick(examples, _ANSWER_KEYS) is None:
            raise BranchConfigError("example mapping needs an answer field")
        raw_items = (examples,)
    elif isinstance(examples, (bytes, bytearray)):
        raise BranchConfigError("examples must be an iterable of answers")
    else:
        try:
            raw_items = tuple(examples)
        except TypeError as exc:
            raise BranchConfigError(
                "examples must be an iterable of answers"
            ) from exc

    normalized: list[ReviewedExample] = []
    for item in raw_items:
        if isinstance(item, ReviewedExample):
            example = item
        elif isinstance(item, str):
            example = ReviewedExample(item, branch_type=default_branch)
        elif isinstance(item, Mapping):
            answer = _pick(item, _ANSWER_KEYS)
            if not isinstance(answer, str):
                raise BranchConfigError("example answer must be a string")
            label_raw = _pick(item, _LABEL_KEYS)
            if label_raw is None:
                label = default_branch
            else:
                label = _branch_type_or_none(label_raw)
                if label is None:
                    raise BranchConfigError("example branch label is unknown")
            edition_raw = _pick(item, _EDITION_KEYS)
            edition = (
                _require_text(edition_raw, "example book_edition")
                if edition_raw is not None
                else None
            )
            question_raw = _pick(item, _QUESTION_KEYS)
            question_id = (
                _require_text(question_raw, "example question_id")
                if question_raw is not None
                else None
            )
            example = ReviewedExample(
                answer,
                branch_type=label,
                book_edition=edition,
                question_id=question_id,
            )
        else:
            answer = None
            for attr in _ANSWER_KEYS:
                candidate = getattr(item, attr, None)
                if candidate is not None:
                    answer = candidate
                    break
            if not isinstance(answer, str):
                raise BranchConfigError("example answer must be a string")
            label_raw = None
            for attr in _LABEL_KEYS:
                candidate = getattr(item, attr, None)
                if candidate is not None:
                    label_raw = candidate
                    break
            if label_raw is None:
                label = default_branch
            else:
                label = _branch_type_or_none(label_raw)
                if label is None:
                    raise BranchConfigError("example branch label is unknown")
            edition = None
            for attr in _EDITION_KEYS:
                candidate = getattr(item, attr, None)
                if candidate is not None:
                    edition = _require_text(candidate, "example book_edition")
                    break
            question_id = None
            for attr in _QUESTION_KEYS:
                candidate = getattr(item, attr, None)
                if candidate is not None:
                    question_id = _require_text(candidate, "example question_id")
                    break
            example = ReviewedExample(
                answer,
                branch_type=label,
                book_edition=edition,
                question_id=question_id,
            )

        if example.branch_type is None:
            if default_branch is not None:
                example = ReviewedExample(
                    example.answer_text,
                    branch_type=default_branch,
                    book_edition=example.book_edition,
                    question_id=example.question_id,
                )
            elif require_branch:
                raise BranchConfigError(
                    "top-level reviewed example needs a branch label"
                )
        elif default_branch is not None and example.branch_type != default_branch:
            raise BranchConfigError(
                "reviewed example branch conflicts with its enclosing branch"
            )
        normalized.append(example)
    return tuple(normalized)


def _first_attr(item: Any, names: tuple[str, ...]) -> Any:
    for name in names:
        candidate = getattr(item, name, None)
        if candidate is not None:
            return candidate
    return None


def _coerce_branch_spec(branch: BranchType, raw: Any) -> BranchSpec:
    if isinstance(raw, BranchSpec):
        hint_text: Any = raw.hint_text
        citations: Any = raw.citations
        examples: Any = raw.examples
    elif isinstance(raw, str):
        hint_text = raw
        citations = ()
        examples = ()
    elif isinstance(raw, Mapping):
        hint_text = _pick(raw, _TEXT_KEYS)
        citations = _pick(raw, _CITATION_KEYS, ())
        examples = _pick(raw, _EXAMPLE_KEYS, ())
    else:
        hint_text = _first_attr(raw, _TEXT_KEYS)
        citations = _first_attr(raw, _CITATION_KEYS)
        if citations is None:
            citations = ()
        examples = _first_attr(raw, _EXAMPLE_KEYS)
        if examples is None:
            examples = ()
    if not isinstance(hint_text, str) or not hint_text.strip():
        raise BranchConfigError("branch needs a non-empty reviewed hint_text")
    storage_citations = _normalize_storage_citations(citations)
    bound_examples = _normalize_branch_examples(
        examples,
        default_branch=branch,
        require_branch=False,
    )
    return BranchSpec(hint_text, storage_citations, bound_examples)


def _coerce_config(raw: Any) -> BranchConfig:
    if isinstance(raw, BranchConfig):
        return raw
    if not isinstance(raw, Mapping):
        raise BranchConfigError(
            "branch configuration must be a BranchConfig or a mapping"
        )
    data = dict(raw)
    scope = data.get("scope")
    if isinstance(scope, Mapping):
        merged = dict(scope)
        for key, value in data.items():
            if key != "scope":
                merged[key] = value
        data = merged

    edition_raw = _pick(
        data,
        ("book_edition", "book_version", "book_edition_id", "edition"),
    )
    if isinstance(edition_raw, Mapping):
        edition_raw = _pick(edition_raw, ("book_edition", "book_version", "edition", "id"))
    edition = _require_text(edition_raw, "book_edition")

    question_raw = _pick(
        data,
        ("main_question_id", "question_id", "main_question", "main_question_key"),
    )
    if isinstance(question_raw, Mapping):
        question_raw = _pick(
            question_raw,
            ("main_question_id", "question_id", "id", "key"),
        )
    question_id = _require_text(question_raw, "main_question_id")

    allowed = _pick(
        data,
        (
            "allowed_citations",
            "allowed_citation_ids",
            "allowed_evidence_ids",
            "allowed_evidence",
            "allowed_refs",
            "allowed_evidence_citations",
            "allowed_evidence_references",
            "evidence_citations",
            "evidence_refs",
            "citation_scope",
        ),
        (),
    )

    reviewed_raw = _pick(data, ("reviewed", "is_reviewed", "approved"), True)
    reviewed = _coerce_bool(reviewed_raw, "reviewed")
    status = data.get("status")
    if status is not None:
        status_text = str(status).strip().casefold()
        if status_text not in ("reviewed", "approved", "published"):
            reviewed = False

    raw_branches = data.get("branches")
    if raw_branches is None:
        direct: dict[Any, Any] = {}
        for key, value in data.items():
            if _branch_type_or_none(key) is not None:
                direct[key] = value
        raw_branches = direct

    branches_input: dict[Any, Any] = {}
    if isinstance(raw_branches, Mapping):
        branches_input = dict(raw_branches)
    elif isinstance(raw_branches, Iterable) and not isinstance(
        raw_branches, (str, bytes, bytearray)
    ):
        for item in raw_branches:
            if not isinstance(item, Mapping):
                raise BranchConfigError("each branch entry must be a mapping")
            branch = _branch_type_or_none(_pick(item, _LABEL_KEYS))
            if branch is None:
                raise BranchConfigError("branch entry has no recognized label")
            if branch in branches_input:
                raise BranchConfigError("duplicate branch entry")
            branches_input[branch] = item
    else:
        raise BranchConfigError("branches must be a mapping or an iterable")

    examples = _pick(
        data,
        (
            "examples",
            "reviewed_examples",
            "reviewed_answer_examples",
            "answer_examples",
        ),
        (),
    )
    return BranchConfig(
        book_edition=edition,
        main_question_id=question_id,
        allowed_citations=allowed,
        branches=branches_input,
        reviewed=reviewed,
        examples=examples,
    )


def _assert_citations_same_edition(config: BranchConfig) -> None:
    for spec in config.branches.values():
        for raw_citation in spec.citations:
            _, edition = _parse_citation(raw_citation)
            if edition is not None and edition != config.book_edition:
                raise CrossEditionError(
                    "a branch citation belongs to a different book edition"
                )


def _validate_citations(
    config: BranchConfig,
    raw_citations: tuple[str, ...],
) -> tuple[str, ...]:
    allowed = config.allowed_citation_set
    result: list[str] = []
    seen: set[str] = set()
    for raw_citation in raw_citations:
        evidence_id, edition = _parse_citation(raw_citation)
        if edition is not None and edition != config.book_edition:
            raise CrossEditionError(
                "citation belongs to a different book edition"
            )
        if evidence_id not in allowed:
            raise InvalidCitationError(
                "citation is outside the current question's allowed scope"
            )
        if evidence_id not in seen:
            seen.add(evidence_id)
            result.append(evidence_id)
    return tuple(result)


def _safe_fallback(reason: str) -> AnswerBranchResult:
    return AnswerBranchResult(
        branch_type=BranchType.UNCERTAIN,
        hint_text=SAFE_UNCERTAIN_HINT,
        citations=(),
        ended=True,
        is_follow_up=False,
        reason=str(reason),
    )


def _uncertain_result(config: BranchConfig, reason: str) -> AnswerBranchResult:
    spec = config.branches.get(BranchType.UNCERTAIN)
    if spec is None:
        return _safe_fallback(reason)
    try:
        citations = _validate_citations(config, spec.citations)
    except CrossEditionError:
        return _safe_fallback("cross_edition")
    except InvalidCitationError:
        return _safe_fallback("invalid_citation")
    except Exception:
        return _safe_fallback(reason)
    return AnswerBranchResult(
        branch_type=BranchType.UNCERTAIN,
        hint_text=spec.hint_text,
        citations=citations,
        ended=False,
        is_follow_up=False,
        reason=reason,
    )


def _example_in_scope(example: ReviewedExample, config: BranchConfig) -> bool:
    if (
        example.book_edition is not None
        and example.book_edition != config.book_edition
    ):
        return False
    if (
        example.question_id is not None
        and example.question_id != config.main_question_id
    ):
        return False
    return True


def _match_reviewed_examples(
    config: BranchConfig,
    normalized_answer: str,
) -> set[BranchType]:
    matches: set[BranchType] = set()
    for branch, spec in config.branches.items():
        for example in spec.examples:
            if (
                _example_in_scope(example, config)
                and _normalize_answer(example.answer_text) == normalized_answer
            ):
                matches.add(branch)
    for example in config.examples:
        if example.branch_type is None:
            continue
        if (
            _example_in_scope(example, config)
            and _normalize_answer(example.answer_text) == normalized_answer
        ):
            matches.add(example.branch_type)
    return matches


def _collect_explicit_labels(*values: Any) -> set[BranchType]:
    labels: set[BranchType] = set()

    def add_label(value: Any) -> None:
        branch = _branch_type_or_none(value)
        if branch is None:
            raise ClassificationError(
                "explicit classification does not name a reviewed branch"
            )
        labels.add(branch)

    def add_value(value: Any) -> None:
        if value is None:
            return
        if isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                add_value(item)
            return
        if isinstance(value, Mapping):
            branch = _branch_type_or_none(value)
            if branch is not None:
                labels.add(branch)
                return
            matched = False
            for key, flag in value.items():
                if not flag:
                    continue
                candidate = _branch_type_or_none(key)
                if candidate is None:
                    raise ClassificationError(
                        "explicit classification mapping has an unknown branch"
                    )
                labels.add(candidate)
                matched = True
            if not matched and value:
                raise ClassificationError(
                    "explicit classification mapping has no selected branch"
                )
            return
        if not isinstance(value, str):
            for attr in _LABEL_KEYS:
                candidate = getattr(value, attr, None)
                if candidate is not None:
                    add_label(candidate)
                    return
            enum_value = getattr(value, "value", None)
            if isinstance(enum_value, str):
                add_label(enum_value)
                return
        add_label(value)

    for value in values:
        add_value(value)
    return labels


def _count(value: Any, field_name: str) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int):
        if value < 0:
            raise BranchConfigError(f"{field_name} must not be negative")
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    raise BranchConfigError(f"{field_name} must be a non-negative integer")


def _is_followup_used(
    *,
    follow_up_used: Any,
    prior_followups: Any,
    prior_follow_up_count: Any,
    state: Any,
) -> bool:
    used = False if follow_up_used is None else _coerce_bool(
        follow_up_used, "follow_up_used"
    )
    for value, field_name in (
        (prior_followups, "prior_followups"),
        (prior_follow_up_count, "prior_follow_up_count"),
    ):
        if _count(value, field_name) >= MAX_FOLLOWUPS:
            used = True
    if state is None:
        return bool(used)
    if isinstance(state, FollowupState):
        return bool(used or state.follow_up_used or state.follow_up_count >= MAX_FOLLOWUPS)
    if isinstance(state, bool):
        return bool(used or state)
    if isinstance(state, int):
        return bool(used or _count(state, "state") >= MAX_FOLLOWUPS)
    if isinstance(state, Mapping):
        for key in ("follow_up_used", "followups_used", "used"):
            if key in state and state[key] is not None:
                used = bool(used or _coerce_bool(state[key], key))
        for key in (
            "prior_followups",
            "prior_follow_up_count",
            "follow_up_count",
            "count",
        ):
            if key in state and state[key] is not None:
                if _count(state[key], key) >= MAX_FOLLOWUPS:
                    used = True
        return bool(used)
    has_attr = False
    for attr in ("follow_up_used", "followups_used", "is_follow_up", "follow_up"):
        if hasattr(state, attr):
            used = bool(used or _coerce_bool(getattr(state, attr), attr))
            has_attr = True
    for attr in ("follow_up_count", "prior_followups", "prior_follow_up_count"):
        if hasattr(state, attr):
            if _count(getattr(state, attr), attr) >= MAX_FOLLOWUPS:
                used = True
            has_attr = True
    if not has_attr:
        raise BranchConfigError("state does not describe follow-up usage")
    return bool(used)


def _build_branch_result(
    config: BranchConfig,
    selected: BranchType,
    followup_used: bool,
) -> AnswerBranchResult:
    spec = config.branches.get(selected)
    if spec is None:
        return _uncertain_result(config, "missing_branch")
    if selected == BranchType.PARTIALLY_RELEVANT and followup_used:
        return _uncertain_result(config, "followup_limit")
    try:
        citations = _validate_citations(config, spec.citations)
    except CrossEditionError:
        return _safe_fallback("cross_edition")
    except InvalidCitationError:
        return _uncertain_result(config, "invalid_citation")

    if selected in (BranchType.CORRECT, BranchType.SKIP):
        return AnswerBranchResult(
            branch_type=selected,
            hint_text=spec.hint_text,
            citations=citations,
            ended=True,
            is_follow_up=False,
        )
    if selected == BranchType.UNCERTAIN:
        return AnswerBranchResult(
            branch_type=selected,
            hint_text=spec.hint_text,
            citations=citations,
            ended=False,
            is_follow_up=False,
        )
    return AnswerBranchResult(
        branch_type=selected,
        hint_text=spec.hint_text,
        citations=citations,
        ended=False,
        is_follow_up=True,
    )


def _select_answer_branch(
    config: Any,
    answer_text: Any,
    *,
    explicit_branch: Any,
    classification: Any,
    semantic_branch: Any,
    book_edition: Any,
    question_id: Any,
    main_question_id: Any,
    follow_up_used: Any,
    prior_followups: Any,
    prior_follow_up_count: Any,
    state: Any,
) -> AnswerBranchResult:
    reviewed_config = _coerce_config(config)
    if reviewed_config.reviewed is not True:
        return _safe_fallback("unreviewed_config")

    if book_edition is not None:
        expected_edition = _require_text(book_edition, "book_edition")
        if expected_edition != reviewed_config.book_edition:
            return _safe_fallback("cross_edition")

    question_values: list[str] = []
    for candidate in (question_id, main_question_id):
        if candidate is not None:
            question_values.append(_require_text(candidate, "question_id"))
    if question_values:
        if (
            len(set(question_values)) > 1
            or question_values[0] != reviewed_config.main_question_id
        ):
            return _safe_fallback("question_mismatch")

    _assert_citations_same_edition(reviewed_config)
    followup_used = _is_followup_used(
        follow_up_used=follow_up_used,
        prior_followups=prior_followups,
        prior_follow_up_count=prior_follow_up_count,
        state=state,
    )

    normalized = _normalize_answer(answer_text)
    if not normalized:
        return _uncertain_result(reviewed_config, "empty_answer")

    try:
        explicit_labels = _collect_explicit_labels(
            explicit_branch,
            classification,
            semantic_branch,
        )
    except ClassificationError:
        return _uncertain_result(reviewed_config, "invalid_classification")
    if len(explicit_labels) > 1:
        return _uncertain_result(reviewed_config, "ambiguous_classification")
    explicit = next(iter(explicit_labels)) if explicit_labels else None

    matches = _match_reviewed_examples(reviewed_config, normalized)
    if len(matches) > 1:
        return _uncertain_result(reviewed_config, "ambiguous_examples")
    if len(matches) == 1:
        matched = next(iter(matches))
        if explicit is not None and explicit != matched:
            return _uncertain_result(
                reviewed_config,
                "conflicting_classification",
            )
        selected = matched
    elif explicit is not None:
        selected = explicit
    else:
        return _uncertain_result(reviewed_config, "uncovered_answer")

    return _build_branch_result(reviewed_config, selected, followup_used)


def select_answer_branch(
    config: BranchConfig | Mapping[str, Any],
    answer_text: Any,
    *,
    explicit_branch: Any = None,
    classification: Any = None,
    semantic_branch: Any = None,
    book_edition: str | None = None,
    question_id: str | None = None,
    main_question_id: str | None = None,
    follow_up_used: bool = False,
    prior_followups: int = 0,
    prior_follow_up_count: int | None = None,
    state: FollowupState | Mapping[str, Any] | bool | int | None = None,
) -> AnswerBranchResult:
    """Select a reviewed branch for ``answer_text`` without ever raising.

    ``explicit_branch`` / ``classification`` / ``semantic_branch`` let an
    upstream semantic classifier name one of the four reviewed branches.  The
    named branch must exist in ``config``; this function never manufactures
    answer text or an unreviewed branch.

    ``follow_up_used``, ``prior_followups``, ``prior_follow_up_count`` and
    ``state`` all describe earlier rounds.  Once one follow-up has been used,
    a repeated partially-relevant answer receives the uncertain hint instead
    of a second follow-up.  ``book_edition`` / ``question_id`` (or
    ``main_question_id``) pin the current question's scope.
    """
    try:
        return _select_answer_branch(
            config,
            answer_text,
            explicit_branch=explicit_branch,
            classification=classification,
            semantic_branch=semantic_branch,
            book_edition=book_edition,
            question_id=question_id,
            main_question_id=main_question_id,
            follow_up_used=follow_up_used,
            prior_followups=prior_followups,
            prior_follow_up_count=prior_follow_up_count,
            state=state,
        )
    except CrossEditionError:
        return _safe_fallback("cross_edition")
    except InvalidCitationError:
        return _safe_fallback("invalid_citation")
    except BranchConfigError:
        return _safe_fallback("invalid_config")
    except Exception:
        return _safe_fallback("exception")


# Short, clear aliases for callers that prefer a verb-only name.
select_branch = select_answer_branch
choose_answer_branch = select_answer_branch


__all__ = [
    "AnswerBranchResult",
    "BranchConfig",
    "BranchConfigError",
    "BranchResult",
    "BranchSpec",
    "BranchType",
    "ClassificationError",
    "CrossEditionError",
    "EvidenceRef",
    "FollowupResult",
    "FollowupState",
    "InvalidCitationError",
    "MAX_FOLLOWUPS",
    "ReviewedExample",
    "SAFE_UNCERTAIN_HINT",
    "choose_answer_branch",
    "select_answer_branch",
    "select_branch",
]
