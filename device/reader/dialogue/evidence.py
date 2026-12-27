"""R04-02: current-segment-first evidence retrieval from reviewed knowledge.

The module is deliberately deterministic and standard-library only.  It never
uses a language model, fuzzy matching, or substring matching to manufacture an
answer.  An answer is returned only when one or more reviewed entries match the
normalized question and all matching entries carry the same reviewed answer.

Public interface
----------------
Inputs
    ``segments``
        The formal manifest's segment list.  Each item is either a mapping with
        ``id`` (or ``segmentId``), ``text``, and version fields ``bookId`` /
        ``editionId`` (``book_id`` / ``edition_id`` are also accepted), or a
        :class:`Segment` instance.  Top-level :func:`retrieve_evidence` supplies
        the requested ``book_id`` / ``edition_id`` as defaults for unversioned
        segment mappings.
    ``knowledge_entries``
        Caller-reviewed knowledge entries.  Each item is either a mapping or a
        :class:`KnowledgeEntry`.  Required fields are ``id``, ``segmentId``
        (``segment_id``), ``questions`` (non-empty list of reviewed question
        strings), ``answer``, and ``quote``.  Optional fields ``bookId`` /
        ``editionId`` explicitly bind an entry to a manifest version.  Optional
        ``quoteStart`` / ``quoteEnd`` pin the quote to an exact text range.

Retrieval behaviour
    Whitespace is collapsed and common question marks (``?`` / ``？`` and their
    compatibility forms) are removed before comparing a query with each
    reviewed phrasing.  Comparison after normalization is exact: no fuzzy,
    token, substring, or semantic matching is performed.

    Matching entries on the current segment take priority.  Only when the
    current segment has no match are other segments of the same explicit
    ``bookId`` and ``editionId`` considered.  If selected matches carry more
    than one distinct reviewed answer, the result needs clarification and its
    ``answer`` is ``None``.  If nothing matches, the result is pending and its
    ``answer`` is also ``None``.

Validation
    Manifest segments and knowledge entries are validated eagerly.  Duplicate
    segment IDs within one version, duplicate knowledge-entry IDs, unknown or
    out-of-range current/target segments, malformed entries, and quotes that do
    not exist verbatim in the target segment are rejected with
    :class:`EvidenceValidationError` (or a more specific subclass).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
import unicodedata
from typing import Any, Optional

from .spoken_matching import normalize_spoken_question, select_spoken_alias


__all__ = [
    "DuplicateIdError",
    "EvidenceIndex",
    "EvidenceMatch",
    "EvidenceValidationError",
    "InvalidCitationError",
    "InvalidKnowledgeEntryError",
    "InvalidManifestError",
    "KnowledgeEntry",
    "RetrievalResult",
    "RetrievalStatus",
    "Segment",
    "VersionMismatchError",
    "normalize_question",
    "retrieve_evidence",
]


_MISSING = object()


class EvidenceValidationError(ValueError):
    """Base exception for rejected manifest, knowledge, or retrieval input."""


class InvalidManifestError(EvidenceValidationError):
    """The formal manifest's segments list is malformed."""


class InvalidKnowledgeEntryError(EvidenceValidationError):
    """A reviewed knowledge entry is malformed or references no valid segment."""


class InvalidCitationError(InvalidKnowledgeEntryError):
    """A quote is missing, out of bounds, or not present in its target segment."""


class DuplicateIdError(EvidenceValidationError):
    """A segment ID (within one version) or knowledge-entry ID is duplicated."""


class VersionMismatchError(EvidenceValidationError):
    """An entry's explicit book/edition does not match its target segment."""


@dataclass(frozen=True)
class Segment:
    """One manifest segment in an explicit book/edition version."""

    id: str
    text: str
    book_id: str
    edition_id: str


@dataclass(frozen=True)
class KnowledgeEntry:
    """One caller-reviewed knowledge entry bound to a manifest segment.

    ``questions`` holds the reviewed phrasings.  ``quote`` must be an exact
    substring of the target segment's original ``text``.  ``book_id`` and
    ``edition_id`` are optional when the target segment ID is unique across all
    supplied versions; otherwise they are required to resolve the version.
    ``quote_start`` and ``quote_end`` are optional explicit offsets that must
    agree with the quote and remain inside the target segment.
    """

    id: str
    segment_id: str
    questions: tuple[str, ...]
    answer: str
    quote: str
    book_id: Optional[str] = None
    edition_id: Optional[str] = None
    quote_start: Optional[int] = None
    quote_end: Optional[int] = None


class RetrievalStatus(str, Enum):
    """Outcome category for a retrieval request."""

    ANSWERED = "answered"
    NEEDS_CLARIFICATION = "needs_clarification"
    PENDING = "pending"


@dataclass(frozen=True)
class EvidenceMatch:
    """Traceable provenance for one reviewed entry that matched the query."""

    entry_id: str
    segment_id: str
    book_id: str
    edition_id: str
    answer: str
    quote: str
    quote_start: int
    quote_end: int
    matched_questions: tuple[str, ...]
    in_current_segment: bool


@dataclass(frozen=True)
class RetrievalResult:
    """A retrieval outcome.  ``answer`` is populated only when ``ANSWERED``."""

    status: RetrievalStatus
    answer: Optional[str]
    matches: tuple[EvidenceMatch, ...]
    candidate_answers: tuple[str, ...]


@dataclass(frozen=True)
class _IndexedEntry:
    entry: KnowledgeEntry
    segment: Segment
    normalized_questions: tuple[str, ...]
    quote_start: int
    quote_end: int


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


def _require_nonempty_str(
    value: Any,
    *,
    field: str,
    error: type[EvidenceValidationError],
    context: str,
) -> str:
    if not isinstance(value, str) or not value.strip():
        raise error(f"{context}: {field} must be a non-empty string")
    return value


def _read_alias(
    mapping: Mapping[str, Any],
    aliases: tuple[str, ...],
    *,
    field: str,
    required: bool,
    error: type[EvidenceValidationError],
    context: str,
) -> Any:
    found = [(alias, mapping[alias]) for alias in aliases if alias in mapping]
    if not found:
        if required:
            raise error(f"{context}: missing required field {field!r}")
        return _MISSING
    first_key, first_value = found[0]
    for other_key, other_value in found[1:]:
        if other_value != first_value:
            raise error(
                f"{context}: conflicting values for {field!r} "
                f"({first_key!r} vs {other_key!r})"
            )
    return first_value


def _coerce_offset(
    value: Any,
    *,
    field: str,
    context: str,
) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidKnowledgeEntryError(f"{context}: {field} must be an integer")
    return value


def _coerce_optional_version(
    value: Any,
    *,
    field: str,
    context: str,
) -> Optional[str]:
    if value is None:
        return None
    return _require_nonempty_str(
        value,
        field=field,
        error=InvalidKnowledgeEntryError,
        context=context,
    )


def _coerce_segment(
    raw: Any,
    index: int,
    *,
    default_book_id: Optional[str],
    default_edition_id: Optional[str],
) -> Segment:
    context = f"segments[{index}]"
    if isinstance(raw, Segment):
        id_value = raw.id
        text_value = raw.text
        book_value = raw.book_id
        edition_value = raw.edition_id
    elif isinstance(raw, Mapping):
        id_value = _read_alias(
            raw,
            ("id", "segmentId", "segment_id"),
            field="id",
            required=True,
            error=InvalidManifestError,
            context=context,
        )
        text_value = _read_alias(
            raw,
            ("text",),
            field="text",
            required=True,
            error=InvalidManifestError,
            context=context,
        )
        book_raw = _read_alias(
            raw,
            ("bookId", "book_id"),
            field="bookId",
            required=False,
            error=InvalidManifestError,
            context=context,
        )
        edition_raw = _read_alias(
            raw,
            ("editionId", "edition_id"),
            field="editionId",
            required=False,
            error=InvalidManifestError,
            context=context,
        )
        book_value = default_book_id if book_raw is _MISSING else book_raw
        edition_value = default_edition_id if edition_raw is _MISSING else edition_raw
    else:
        raise InvalidManifestError(
            f"{context}: segment must be a mapping or Segment instance"
        )

    segment_id = _require_nonempty_str(
        id_value,
        field="id",
        error=InvalidManifestError,
        context=context,
    )
    segment_text = _require_nonempty_str(
        text_value,
        field="text",
        error=InvalidManifestError,
        context=context,
    )
    if book_value is None:
        raise InvalidManifestError(
            f"{context}: missing bookId; provide it on the segment or retrieval call"
        )
    if edition_value is None:
        raise InvalidManifestError(
            f"{context}: missing editionId; provide it on the segment or retrieval call"
        )
    book_id = _require_nonempty_str(
        book_value,
        field="bookId",
        error=InvalidManifestError,
        context=context,
    )
    edition_id = _require_nonempty_str(
        edition_value,
        field="editionId",
        error=InvalidManifestError,
        context=context,
    )
    return Segment(
        id=segment_id,
        text=segment_text,
        book_id=book_id,
        edition_id=edition_id,
    )


def _coerce_entry(raw: Any, index: int) -> KnowledgeEntry:
    context = f"knowledge_entries[{index}]"
    if isinstance(raw, KnowledgeEntry):
        id_value = raw.id
        segment_id_value = raw.segment_id
        questions_value = raw.questions
        answer_value = raw.answer
        quote_value = raw.quote
        book_value = raw.book_id
        edition_value = raw.edition_id
        quote_start_value = raw.quote_start
        quote_end_value = raw.quote_end
    elif isinstance(raw, Mapping):
        id_value = _read_alias(
            raw,
            ("id",),
            field="id",
            required=True,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        segment_id_value = _read_alias(
            raw,
            ("segmentId", "segment_id"),
            field="segmentId",
            required=True,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        questions_value = _read_alias(
            raw,
            ("questions",),
            field="questions",
            required=True,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        answer_value = _read_alias(
            raw,
            ("answer",),
            field="answer",
            required=True,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        quote_value = _read_alias(
            raw,
            ("quote",),
            field="quote",
            required=True,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        book_raw = _read_alias(
            raw,
            ("bookId", "book_id"),
            field="bookId",
            required=False,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        edition_raw = _read_alias(
            raw,
            ("editionId", "edition_id"),
            field="editionId",
            required=False,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        start_raw = _read_alias(
            raw,
            ("quoteStart", "quote_start"),
            field="quoteStart",
            required=False,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        end_raw = _read_alias(
            raw,
            ("quoteEnd", "quote_end"),
            field="quoteEnd",
            required=False,
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        book_value = None if book_raw is _MISSING else book_raw
        edition_value = None if edition_raw is _MISSING else edition_raw
        quote_start_value = None if start_raw is _MISSING else start_raw
        quote_end_value = None if end_raw is _MISSING else end_raw
    else:
        raise InvalidKnowledgeEntryError(
            f"{context}: knowledge entry must be a mapping or KnowledgeEntry instance"
        )

    entry_id = _require_nonempty_str(
        id_value,
        field="id",
        error=InvalidKnowledgeEntryError,
        context=context,
    )
    context = f"knowledge entry {entry_id!r}"
    segment_id = _require_nonempty_str(
        segment_id_value,
        field="segmentId",
        error=InvalidKnowledgeEntryError,
        context=context,
    )
    answer = _require_nonempty_str(
        answer_value,
        field="answer",
        error=InvalidKnowledgeEntryError,
        context=context,
    )
    quote = _require_nonempty_str(
        quote_value,
        field="quote",
        error=InvalidKnowledgeEntryError,
        context=context,
    )

    if isinstance(questions_value, (str, bytes)) or not isinstance(
        questions_value, Sequence
    ):
        raise InvalidKnowledgeEntryError(
            f"{context}: questions must be a non-empty sequence of strings"
        )
    if len(questions_value) == 0:
        raise InvalidKnowledgeEntryError(
            f"{context}: questions must contain at least one reviewed phrasing"
        )
    questions: list[str] = []
    for question_index, question in enumerate(questions_value):
        question_text = _require_nonempty_str(
            question,
            field=f"questions[{question_index}]",
            error=InvalidKnowledgeEntryError,
            context=context,
        )
        if not normalize_question(question_text):
            raise InvalidKnowledgeEntryError(
                f"{context}: questions[{question_index}] is empty after normalization"
            )
        questions.append(question_text)

    book_id = _coerce_optional_version(
        book_value,
        field="bookId",
        context=context,
    )
    edition_id = _coerce_optional_version(
        edition_value,
        field="editionId",
        context=context,
    )
    quote_start = _coerce_offset(
        quote_start_value,
        field="quoteStart",
        context=context,
    )
    quote_end = _coerce_offset(
        quote_end_value,
        field="quoteEnd",
        context=context,
    )
    if (quote_start is None) != (quote_end is None):
        raise InvalidCitationError(
            f"{context}: quoteStart and quoteEnd must be provided together"
        )

    return KnowledgeEntry(
        id=entry_id,
        segment_id=segment_id,
        questions=tuple(questions),
        answer=answer,
        quote=quote,
        book_id=book_id,
        edition_id=edition_id,
        quote_start=quote_start,
        quote_end=quote_end,
    )


def _validate_citation(entry: KnowledgeEntry, segment: Segment) -> tuple[int, int]:
    quote = entry.quote
    if entry.quote_start is None:
        start = segment.text.find(quote)
        if start < 0:
            raise InvalidCitationError(
                f"knowledge entry {entry.id!r}: quote does not exist verbatim "
                f"in segment {segment.id!r}"
            )
        return start, start + len(quote)

    start = entry.quote_start
    end = entry.quote_end
    assert end is not None  # ensured by _coerce_entry
    if start < 0 or end > len(segment.text) or start >= end:
        raise InvalidCitationError(
            f"knowledge entry {entry.id!r}: quote range [{start}, {end}) is "
            f"out of bounds for segment {segment.id!r} of length "
            f"{len(segment.text)}"
        )
    if segment.text[start:end] != quote:
        raise InvalidCitationError(
            f"knowledge entry {entry.id!r}: quote does not match segment "
            f"{segment.id!r} at [{start}, {end})"
        )
    return start, end


class EvidenceIndex:
    """Validated, immutable lookup table for manifest segments and entries.

    Construct once with the full formal manifest ``segments`` list and the
    reviewed ``knowledge_entries``.  ``default_book_id`` and
    ``default_edition_id`` fill in version fields only for segment mappings that
    omit them; explicitly versioned segments remain in their stated versions.
    """

    def __init__(
        self,
        segments: Sequence[Any],
        knowledge_entries: Sequence[Any],
        *,
        default_book_id: Optional[str] = None,
        default_edition_id: Optional[str] = None,
    ) -> None:
        if default_book_id is not None:
            default_book_id = _require_nonempty_str(
                default_book_id,
                field="default_book_id",
                error=EvidenceValidationError,
                context="EvidenceIndex",
            )
        if default_edition_id is not None:
            default_edition_id = _require_nonempty_str(
                default_edition_id,
                field="default_edition_id",
                error=EvidenceValidationError,
                context="EvidenceIndex",
            )
        if isinstance(segments, (str, bytes)) or not isinstance(segments, Sequence):
            raise InvalidManifestError("segments must be a sequence")
        if len(segments) == 0:
            raise InvalidManifestError("segments must contain at least one segment")
        if isinstance(knowledge_entries, (str, bytes)) or not isinstance(
            knowledge_entries, Sequence
        ):
            raise InvalidKnowledgeEntryError("knowledge_entries must be a sequence")

        coerced_segments: list[Segment] = []
        segment_by_key: dict[tuple[str, str, str], Segment] = {}
        segments_by_version: dict[tuple[str, str], list[Segment]] = {}
        segments_by_id: dict[str, list[Segment]] = {}
        for index, raw_segment in enumerate(segments):
            segment = _coerce_segment(
                raw_segment,
                index,
                default_book_id=default_book_id,
                default_edition_id=default_edition_id,
            )
            segment_key = (segment.book_id, segment.edition_id, segment.id)
            if segment_key in segment_by_key:
                raise DuplicateIdError(
                    f"duplicate segment id {segment.id!r} in book "
                    f"{segment.book_id!r} edition {segment.edition_id!r}"
                )
            segment_by_key[segment_key] = segment
            segments_by_version.setdefault(
                (segment.book_id, segment.edition_id), []
            ).append(segment)
            segments_by_id.setdefault(segment.id, []).append(segment)
            coerced_segments.append(segment)

        coerced_entries: list[KnowledgeEntry] = []
        seen_entry_ids: set[str] = set()
        for index, raw_entry in enumerate(knowledge_entries):
            entry = _coerce_entry(raw_entry, index)
            if entry.id in seen_entry_ids:
                raise DuplicateIdError(
                    f"duplicate knowledge entry id {entry.id!r}"
                )
            seen_entry_ids.add(entry.id)
            coerced_entries.append(entry)

        entries_by_segment: dict[tuple[str, str, str], list[_IndexedEntry]] = {}
        for entry in coerced_entries:
            segment = self._resolve_entry_segment(
                entry,
                segment_by_key=segment_by_key,
                segments_by_id=segments_by_id,
            )
            quote_start, quote_end = _validate_citation(entry, segment)
            indexed = _IndexedEntry(
                entry=entry,
                segment=segment,
                normalized_questions=tuple(
                    normalize_question(question) for question in entry.questions
                ),
                quote_start=quote_start,
                quote_end=quote_end,
            )
            entries_by_segment.setdefault(
                (segment.book_id, segment.edition_id, segment.id), []
            ).append(indexed)

        self._segments = tuple(coerced_segments)
        self._segments_by_version = {
            version: tuple(items) for version, items in segments_by_version.items()
        }
        self._entries_by_segment = {
            key: tuple(items) for key, items in entries_by_segment.items()
        }

    @staticmethod
    def _resolve_entry_segment(
        entry: KnowledgeEntry,
        *,
        segment_by_key: Mapping[tuple[str, str, str], Segment],
        segments_by_id: Mapping[str, list[Segment]],
    ) -> Segment:
        if entry.book_id is not None and entry.edition_id is not None:
            segment = segment_by_key.get(
                (entry.book_id, entry.edition_id, entry.segment_id)
            )
            if segment is not None:
                return segment
            other_versions = segments_by_id.get(entry.segment_id, [])
            if other_versions:
                available = ", ".join(
                    f"{item.book_id}/{item.edition_id}" for item in other_versions
                )
                raise VersionMismatchError(
                    f"knowledge entry {entry.id!r}: segment {entry.segment_id!r} "
                    f"does not exist in book {entry.book_id!r} edition "
                    f"{entry.edition_id!r}; available versions: {available}"
                )
            raise InvalidKnowledgeEntryError(
                f"knowledge entry {entry.id!r}: unknown segmentId "
                f"{entry.segment_id!r}"
            )

        candidates = list(segments_by_id.get(entry.segment_id, ()))
        if entry.book_id is not None:
            candidates = [
                item for item in candidates if item.book_id == entry.book_id
            ]
        if entry.edition_id is not None:
            candidates = [
                item for item in candidates if item.edition_id == entry.edition_id
            ]
        if not candidates:
            if entry.segment_id not in segments_by_id:
                raise InvalidKnowledgeEntryError(
                    f"knowledge entry {entry.id!r}: unknown segmentId "
                    f"{entry.segment_id!r}"
                )
            raise VersionMismatchError(
                f"knowledge entry {entry.id!r}: no segment "
                f"{entry.segment_id!r} in the specified book/edition version"
            )
        if len(candidates) > 1:
            versions = ", ".join(
                f"{item.book_id}/{item.edition_id}" for item in candidates
            )
            raise InvalidKnowledgeEntryError(
                f"knowledge entry {entry.id!r}: segmentId "
                f"{entry.segment_id!r} is ambiguous across versions "
                f"({versions}); specify bookId and editionId explicitly"
            )
        return candidates[0]

    def _matches_for(
        self,
        version: tuple[str, str],
        segment_id: str,
        normalized_query: str,
        *,
        in_current_segment: bool,
    ) -> list[EvidenceMatch]:
        matches: list[EvidenceMatch] = []
        for indexed in self._entries_by_segment.get(
            (version[0], version[1], segment_id), ()
        ):
            matched_questions = tuple(
                dict.fromkeys(
                    question
                    for question, normalized in zip(
                        indexed.entry.questions,
                        indexed.normalized_questions,
                    )
                    if normalized == normalized_query
                )
            )
            if not matched_questions:
                continue
            matches.append(
                EvidenceMatch(
                    entry_id=indexed.entry.id,
                    segment_id=indexed.segment.id,
                    book_id=indexed.segment.book_id,
                    edition_id=indexed.segment.edition_id,
                    answer=indexed.entry.answer,
                    quote=indexed.entry.quote,
                    quote_start=indexed.quote_start,
                    quote_end=indexed.quote_end,
                    matched_questions=matched_questions,
                    in_current_segment=in_current_segment,
                )
            )
        return matches

    def retrieve_spoken(self, *, query, current_segment_id, book_id, edition_id, visible_segment_ids):
        """Search only the current and actually read segments for a final ASR result."""
        version = (book_id, edition_id)
        segments = self._segments_by_version.get(version, ())
        allowed = {segment.id for segment in segments}
        visible = set(visible_segment_ids) | {current_segment_id}
        if current_segment_id not in allowed or not visible <= allowed:
            raise EvidenceValidationError("spoken search contains an unknown segment")
        if not isinstance(query, str):
            raise EvidenceValidationError("retrieve: query must be a string")
        ordered = [current_segment_id] + [s.id for s in segments if s.id in visible and s.id != current_segment_id]

        def matches_for(text, ids):
            return [match for sid in ids for match in self._matches_for(
                version, sid, normalize_question(text), in_current_segment=sid == current_segment_id)]

        selected = matches_for(query, ordered[:1]) or matches_for(query, ordered[1:])
        if not selected:
            # A known question about an unread segment must not be fuzzily
            # redirected to a different, already-read answer.
            spoken_key = normalize_spoken_question(query)
            if any(normalize_spoken_question(question) == spoken_key
                   for sid in allowed - visible
                   for item in self._entries_by_segment.get((*version, sid), ())
                   for question in item.entry.questions):
                return RetrievalResult(RetrievalStatus.PENDING, None, (), ())
            aliases = [(item.entry.answer, question) for sid in ordered
                       for item in self._entries_by_segment.get((*version, sid), ())
                       for question in item.entry.questions]
            alias = select_spoken_alias(query, aliases)
            if alias is not None:
                selected = matches_for(alias, ordered)
        answers = tuple(dict.fromkeys(match.answer for match in selected))
        status = (RetrievalStatus.PENDING if not answers else RetrievalStatus.ANSWERED
                  if len(answers) == 1 else RetrievalStatus.NEEDS_CLARIFICATION)
        return RetrievalResult(status, answers[0] if len(answers) == 1 else None, tuple(selected), answers)

    def retrieve(
        self,
        *,
        query: str,
        current_segment_id: str,
        book_id: str,
        edition_id: str,
    ) -> RetrievalResult:
        """Retrieve reviewed evidence for ``query`` from the explicit version.

        Raises :class:`EvidenceValidationError` if ``book_id``, ``edition_id``,
        or ``current_segment_id`` does not identify a manifest segment in that
        exact version.  Never raises for an ordinary unmatched query; that
        returns ``PENDING`` with no answer.
        """

        book_id = _require_nonempty_str(
            book_id,
            field="book_id",
            error=EvidenceValidationError,
            context="retrieve",
        )
        edition_id = _require_nonempty_str(
            edition_id,
            field="edition_id",
            error=EvidenceValidationError,
            context="retrieve",
        )
        current_segment_id = _require_nonempty_str(
            current_segment_id,
            field="current_segment_id",
            error=EvidenceValidationError,
            context="retrieve",
        )
        if not isinstance(query, str):
            raise EvidenceValidationError("retrieve: query must be a string")

        version = (book_id, edition_id)
        version_segments = self._segments_by_version.get(version)
        if not version_segments:
            raise EvidenceValidationError(
                f"retrieve: bookId {book_id!r} editionId {edition_id!r} "
                "does not exist in the manifest"
            )
        if current_segment_id not in {segment.id for segment in version_segments}:
            raise EvidenceValidationError(
                f"retrieve: current segment {current_segment_id!r} does not "
                f"exist in book {book_id!r} edition {edition_id!r}"
            )

        normalized_query = normalize_question(query)
        if not normalized_query:
            return RetrievalResult(
                status=RetrievalStatus.PENDING,
                answer=None,
                matches=(),
                candidate_answers=(),
            )

        selected = self._matches_for(
            version,
            current_segment_id,
            normalized_query,
            in_current_segment=True,
        )
        if not selected:
            for segment in version_segments:
                if segment.id == current_segment_id:
                    continue
                selected.extend(
                    self._matches_for(
                        version,
                        segment.id,
                        normalized_query,
                        in_current_segment=False,
                    )
                )

        if not selected:
            return RetrievalResult(
                status=RetrievalStatus.PENDING,
                answer=None,
                matches=(),
                candidate_answers=(),
            )

        selected_matches = tuple(selected)
        candidate_answers = tuple(
            dict.fromkeys(match.answer for match in selected_matches)
        )
        if len(candidate_answers) > 1:
            return RetrievalResult(
                status=RetrievalStatus.NEEDS_CLARIFICATION,
                answer=None,
                matches=selected_matches,
                candidate_answers=candidate_answers,
            )
        return RetrievalResult(
            status=RetrievalStatus.ANSWERED,
            answer=candidate_answers[0],
            matches=selected_matches,
            candidate_answers=candidate_answers,
        )


def retrieve_evidence(
    segments: Sequence[Any],
    knowledge_entries: Sequence[Any],
    *,
    query: str,
    current_segment_id: str,
    book_id: str,
    edition_id: str,
) -> RetrievalResult:
    """Validate inputs and retrieve evidence for one explicit version.

    This convenience function builds an :class:`EvidenceIndex` and immediately
    performs one retrieval.  ``book_id`` and ``edition_id`` serve both as the
    explicit retrieval version and as defaults for segment mappings that do not
    carry their own version fields.
    """

    index = EvidenceIndex(
        segments,
        knowledge_entries,
        default_book_id=book_id,
        default_edition_id=edition_id,
    )
    return index.retrieve(
        query=query,
        current_segment_id=current_segment_id,
        book_id=book_id,
        edition_id=edition_id,
    )
