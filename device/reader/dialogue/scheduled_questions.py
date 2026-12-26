"""Scheduled questions injected while reading (R18-02).

The device receives *published* question records from the service.  Each
record explicitly identifies the reading edition (``book_id``, ``edition_id``,
``version``), the draft (``draft_id``), the paragraph boundary at which the
question must be asked (``insertion_paragraph_id``), the question text and its
published state.  Records that are unpublished, belong to another edition or
point outside the current book are rejected.

``ScheduledQuestions`` coordinates a reading session with a reader object.
The reader only has to provide the small playback surface used by real
reader implementations: ``is_playing`` / ``is_paused`` booleans, ``pause()``
and ``resume()`` methods, and either a ``speak(question)`` method or an
injected ``speak`` callback.  Optional position hooks (``get_position()``,
``seek(position)`` or a writable position attribute) are used when present so
skipping a question restores the original reading position.

Standard library only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
try:  # Python 3.8+ exposes frozenset as a generic; keep runtime annotation lazy.
    from typing import Any, Callable, Dict, List, Optional, Set, Tuple
except ImportError:  # pragma: no cover
    raise

PUBLISHED_STATUS = "published"
_MISSING = object()
_REQUIRED_TEXT_FIELDS = ("book_id", "edition_id", "version", "draft_id", "question")
_POSITION_GETTERS = ("get_position",)
_POSITION_METHODS = ("seek", "seek_to", "restore_position", "set_position")
_POSITION_ATTRS = ("current_position", "position", "current_paragraph_id", "paragraph_id")


class ScheduledQuestionsError(Exception):
    """Base error for the scheduled questions controller."""


class QuestionValidationError(ScheduledQuestionsError, ValueError):
    """A published question record is malformed or not usable."""


class NoActiveReadingError(QuestionValidationError):
    """Question data arrived while no reading edition is active."""


class EditionMismatchError(QuestionValidationError):
    """Question data belongs to another book, edition or version."""


class UnpublishedQuestionError(QuestionValidationError):
    """Question data is not in the published state."""


class ParagraphOutOfBoundsError(QuestionValidationError):
    """Insertion paragraph is outside the current reading edition."""


@dataclass(frozen=True)
class ScheduledQuestion:
    """Normalized published question record."""

    book_id: str
    edition_id: str
    version: str
    draft_id: str
    insertion_paragraph_id: Any
    question: str
    status: str = PUBLISHED_STATUS

    @property
    def published(self) -> bool:
        return self.status == PUBLISHED_STATUS


# Friendly alias for callers that name the record after the service payload.
PublishedQuestion = ScheduledQuestion


@dataclass(frozen=True)
class ReadingContext:
    """The reading edition currently open on the device."""

    book_id: str
    edition_id: str
    version: str
    paragraph_ids: Tuple[Any, ...]
    paragraph_id_set: frozenset
    session_token: Any = None

    @property
    def paragraph_count(self) -> int:
        return len(self.paragraph_ids)


@dataclass(frozen=True)
class BoundaryEvent:
    """Paragraph boundary event emitted by a reader.

    Identity fields are optional for convenience, but real readers should
    include them so events arriving after a book switch can be rejected.
    """

    paragraph_id: Any
    book_id: Optional[str] = None
    edition_id: Optional[str] = None
    version: Optional[str] = None
    session_token: Any = None


@dataclass(frozen=True)
class BoundaryResult:
    """Outcome of a paragraph boundary event."""

    triggered: bool
    reason: str
    question: Optional[ScheduledQuestion] = None
    paragraph_id: Any = None

    def __bool__(self) -> bool:
        return self.triggered


@dataclass(frozen=True)
class _PlaybackSnapshot:
    is_playing: bool
    is_paused: bool


@dataclass
class _ActiveRound:
    question: ScheduledQuestion
    paragraph_id: Any
    saved_position: Any
    playback: _PlaybackSnapshot


def _has_field(payload: Any, name: str) -> bool:
    if isinstance(payload, Mapping):
        return name in payload
    return hasattr(payload, name)


def _get_field(payload: Any, name: str) -> Any:
    if isinstance(payload, Mapping):
        return payload.get(name, _MISSING)
    return getattr(payload, name, _MISSING)


def _is_published_marker(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == PUBLISHED_STATUS
    return False


def _normalize_published_status(payload: Any) -> str:
    has_published = _has_field(payload, "published")
    has_status = _has_field(payload, "status")
    if not has_published and not has_status:
        raise UnpublishedQuestionError(
            "question must explicitly declare a published state"
        )
    if has_published:
        value = _get_field(payload, "published")
        if not _is_published_marker(value):
            raise UnpublishedQuestionError("question is not published")
    if has_status:
        value = _get_field(payload, "status")
        if not (
            isinstance(value, str)
            and value.strip().lower() == PUBLISHED_STATUS
        ):
            raise UnpublishedQuestionError("question is not published")
    return PUBLISHED_STATUS


def _coerce_question(payload: Any) -> ScheduledQuestion:
    if payload is None:
        raise QuestionValidationError("published question payload is missing")
    try:
        status = _normalize_published_status(payload)
    except UnpublishedQuestionError:
        raise
    except Exception as exc:
        raise QuestionValidationError(
            "unable to read published question state"
        ) from exc

    values: Dict[str, str] = {}
    for name in _REQUIRED_TEXT_FIELDS:
        value = _get_field(payload, name)
        if value is _MISSING or value is None:
            raise QuestionValidationError(
                "published question is missing required field: %s" % name
            )
        if not isinstance(value, str) or not value.strip():
            raise QuestionValidationError(
                "%s must be a non-empty string" % name
            )
        values[name] = value

    paragraph_id = _get_field(payload, "insertion_paragraph_id")
    if paragraph_id is _MISSING or paragraph_id is None:
        raise QuestionValidationError(
            "published question is missing required field: "
            "insertion_paragraph_id"
        )
    if isinstance(paragraph_id, bool):
        raise QuestionValidationError(
            "insertion_paragraph_id must be a paragraph identifier"
        )
    try:
        hash(paragraph_id)
    except TypeError as exc:
        raise QuestionValidationError(
            "insertion_paragraph_id must be hashable"
        ) from exc

    return ScheduledQuestion(
        book_id=values["book_id"],
        edition_id=values["edition_id"],
        version=values["version"],
        draft_id=values["draft_id"],
        insertion_paragraph_id=paragraph_id,
        question=values["question"],
        status=status,
    )


def validate_published_question(
    payload: Any, context: ReadingContext
) -> ScheduledQuestion:
    """Validate a service record against the current reading edition."""

    if context is None:
        raise NoActiveReadingError("no reading edition is active")
    question = _coerce_question(payload)
    if (
        question.book_id != context.book_id
        or question.edition_id != context.edition_id
        or question.version != context.version
    ):
        raise EditionMismatchError(
            "question edition %r/%r/%r does not match current edition "
            "%r/%r/%r"
            % (
                question.book_id,
                question.edition_id,
                question.version,
                context.book_id,
                context.edition_id,
                context.version,
            )
        )
    if question.insertion_paragraph_id not in context.paragraph_id_set:
        raise ParagraphOutOfBoundsError(
            "insertion_paragraph_id %r is outside the current reading edition"
            % (question.insertion_paragraph_id,)
        )
    return question


def _build_context(
    book_id: Any,
    edition_id: Any,
    version: Any,
    paragraph_ids: Any,
    session_token: Any,
) -> ReadingContext:
    for name, value in (
        ("book_id", book_id),
        ("edition_id", edition_id),
        ("version", version),
    ):
        if not isinstance(value, str) or not value.strip():
            raise QuestionValidationError(
                "%s must be a non-empty string" % name
            )

    if isinstance(paragraph_ids, bool):
        raise QuestionValidationError(
            "paragraph_ids must be an iterable of paragraph identifiers"
        )
    if isinstance(paragraph_ids, int):
        if paragraph_ids <= 0:
            raise QuestionValidationError(
                "paragraph_ids count must be positive"
            )
        iterable: Iterable = range(paragraph_ids)
    elif isinstance(paragraph_ids, (str, bytes, bytearray)):
        raise QuestionValidationError(
            "paragraph_ids must be an iterable of paragraph identifiers"
        )
    elif paragraph_ids is None:
        raise QuestionValidationError("paragraph_ids is required")
    else:
        iterable = paragraph_ids

    try:
        ids = tuple(iterable)
    except TypeError as exc:
        raise QuestionValidationError(
            "paragraph_ids must be an iterable of paragraph identifiers"
        ) from exc
    if not ids:
        raise QuestionValidationError("paragraph_ids must not be empty")

    seen: Set[Any] = set()
    for paragraph_id in ids:
        if paragraph_id is None or isinstance(paragraph_id, bool):
            raise QuestionValidationError(
                "paragraph identifiers must not be None or bool"
            )
        try:
            if paragraph_id in seen:
                raise QuestionValidationError(
                    "duplicate paragraph identifier: %r" % (paragraph_id,)
                )
            seen.add(paragraph_id)
        except TypeError as exc:
            raise QuestionValidationError(
                "paragraph identifiers must be hashable"
            ) from exc

    return ReadingContext(
        book_id=book_id,
        edition_id=edition_id,
        version=version,
        paragraph_ids=ids,
        paragraph_id_set=frozenset(ids),
        session_token=session_token,
    )


def _is_single_payload(value: Any) -> bool:
    if isinstance(value, (str, bytes, bytearray, Mapping)):
        return True
    if isinstance(value, Iterable):
        return False
    return True


def _coerce_event_fields(event: Any) -> Dict[str, Any]:
    fields: Dict[str, Any] = {}
    if event is None:
        return fields
    if isinstance(event, Mapping):
        for name in ("book_id", "edition_id", "version", "session_token"):
            if name in event and event[name] is not None:
                fields[name] = event[name]
        for name in (
            "paragraph_id",
            "insertion_paragraph_id",
            "boundary_paragraph_id",
        ):
            if name in event and event[name] is not None:
                fields["paragraph_id"] = event[name]
                break
        return fields
    if isinstance(
        event, (str, bytes, bytearray, int, float, bool)
    ):
        fields["paragraph_id"] = event
        return fields

    for name in ("book_id", "edition_id", "version", "session_token"):
        if hasattr(event, name):
            value = getattr(event, name)
            if value is not None:
                fields[name] = value
    for name in (
        "paragraph_id",
        "insertion_paragraph_id",
        "boundary_paragraph_id",
    ):
        if hasattr(event, name):
            value = getattr(event, name)
            if value is not None:
                fields["paragraph_id"] = value
                break
    return fields


class ScheduledQuestions:
    """Coordinates scheduled questions with a reader session.

    A reading session is opened with :meth:`open_book` (or
    :meth:`switch_book`).  Published question records are supplied through
    :meth:`receive_published`.  Paragraph boundary events are delivered to
    :meth:`on_paragraph_boundary`; a matching, not-yet-triggered question
    pauses the main text, runs ``speak(question)`` and waits for
    :meth:`skip`.  Skipping restores the original position and playback state
    and consumes the boundary so it never triggers again in this round.
    """

    def __init__(
        self,
        reader: Any,
        speak: Optional[Callable[[str], Any]] = None,
    ) -> None:
        if reader is None:
            raise TypeError("reader is required")
        for attr in ("is_playing", "is_paused"):
            if not hasattr(reader, attr):
                raise TypeError("reader must expose %s bool attribute" % attr)
        for method_name in ("pause", "resume"):
            if not callable(getattr(reader, method_name, None)):
                raise TypeError("reader must provide %s()" % method_name)
        if speak is None:
            speak = getattr(reader, "speak", None)
        if not callable(speak):
            raise TypeError(
                "a callable speak(question) is required on the reader or "
                "injected via speak="
            )
        self._reader = reader
        self._speak = speak
        self._context: Optional[ReadingContext] = None
        self._questions_by_paragraph: Dict[Any, List[ScheduledQuestion]] = {}
        self._questions_by_draft: Dict[str, ScheduledQuestion] = {}
        self._triggered_drafts: Set[str] = set()
        self._consumed_boundaries: Set[Any] = set()
        self._active: Optional[_ActiveRound] = None
        self._generation = 0
        self._session_token: Any = None

    # ------------------------------------------------------------------
    # Reading session lifecycle
    # ------------------------------------------------------------------
    @property
    def context(self) -> Optional[ReadingContext]:
        return self._context

    @property
    def book_id(self) -> Optional[str]:
        return self._context.book_id if self._context is not None else None

    @property
    def edition_id(self) -> Optional[str]:
        return self._context.edition_id if self._context is not None else None

    @property
    def version(self) -> Optional[str]:
        return self._context.version if self._context is not None else None

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def session_token(self) -> Any:
        return self._session_token

    @property
    def active_question(self) -> Optional[ScheduledQuestion]:
        return self._active.question if self._active is not None else None

    @property
    def is_question_active(self) -> bool:
        return self._active is not None

    @property
    def paused_position(self) -> Any:
        return self._active.saved_position if self._active is not None else None

    def open_book(
        self,
        book_id: str,
        edition_id: str,
        version: str,
        paragraph_ids: Any,
        *,
        session_token: Any = None,
    ) -> ReadingContext:
        """Open (or switch to) a reading edition.

        Any active question from the previous edition is cancelled without
        resuming the old book.  Its scheduled questions are discarded and its
        boundary events are rejected as stale.
        """

        new_context = _build_context(
            book_id, edition_id, version, paragraph_ids, session_token
        )
        self._generation += 1
        if session_token is None:
            new_context = ReadingContext(
                book_id=new_context.book_id,
                edition_id=new_context.edition_id,
                version=new_context.version,
                paragraph_ids=new_context.paragraph_ids,
                paragraph_id_set=new_context.paragraph_id_set,
                session_token=self._generation,
            )
        self._active = None
        self._context = new_context
        self._session_token = new_context.session_token
        self._questions_by_paragraph = {}
        self._questions_by_draft = {}
        self._triggered_drafts = set()
        self._consumed_boundaries = set()
        return new_context

    def start_reading(
        self,
        book_id: str,
        edition_id: str,
        version: str,
        paragraph_ids: Any,
        *,
        session_token: Any = None,
    ) -> ReadingContext:
        return self.open_book(
            book_id,
            edition_id,
            version,
            paragraph_ids,
            session_token=session_token,
        )

    def switch_book(
        self,
        book_id: str,
        edition_id: str,
        version: str,
        paragraph_ids: Any,
        *,
        session_token: Any = None,
    ) -> ReadingContext:
        """Switch reading edition, cancelling any active question round."""

        return self.open_book(
            book_id,
            edition_id,
            version,
            paragraph_ids,
            session_token=session_token,
        )

    def exit_reading(self) -> bool:
        """Leave the current book, cancelling any active question."""

        cancelled = self._active is not None
        self._active = None
        self._context = None
        self._session_token = None
        self._generation += 1
        self._questions_by_paragraph = {}
        self._questions_by_draft = {}
        self._triggered_drafts = set()
        self._consumed_boundaries = set()
        return cancelled

    def close_book(self) -> bool:
        return self.exit_reading()

    # ------------------------------------------------------------------
    # Published question intake
    # ------------------------------------------------------------------
    def receive_published(self, payloads: Any) -> Tuple[ScheduledQuestion, ...]:
        """Validate and schedule one or more published question records.

        Validation is atomic: if any record is malformed, unpublished, from
        another edition or out of bounds, no record in the call is added.
        Re-sending an identical record with the same ``draft_id`` is
        idempotent; a conflicting record with the same ``draft_id`` is
        rejected.
        """

        if self._context is None:
            raise NoActiveReadingError(
                "cannot receive questions without an active reading edition"
            )
        context = self._context
        if _is_single_payload(payloads):
            items = [payloads]
        else:
            if isinstance(payloads, (str, bytes, bytearray)):
                items = [payloads]
            else:
                try:
                    items = list(payloads)
                except TypeError:
                    items = [payloads]

        normalized = [
            validate_published_question(item, context) for item in items
        ]

        staged: List[ScheduledQuestion] = []
        staged_by_draft: Dict[str, ScheduledQuestion] = {}
        for question in normalized:
            existing = self._questions_by_draft.get(question.draft_id)
            if existing is not None:
                if existing == question:
                    continue
                raise QuestionValidationError(
                    "conflicting question for draft_id %r"
                    % (question.draft_id,)
                )
            previous = staged_by_draft.get(question.draft_id)
            if previous is not None:
                if previous == question:
                    continue
                raise QuestionValidationError(
                    "conflicting question for draft_id %r"
                    % (question.draft_id,)
                )
            staged_by_draft[question.draft_id] = question
            staged.append(question)

        for question in staged:
            self._questions_by_draft[question.draft_id] = question
            self._questions_by_paragraph.setdefault(
                question.insertion_paragraph_id, []
            ).append(question)
        return tuple(staged)

    def receive_question(self, payload: Any) -> Tuple[ScheduledQuestion, ...]:
        return self.receive_published(payload)

    def register_published(
        self, payloads: Any
    ) -> Tuple[ScheduledQuestion, ...]:
        return self.receive_published(payloads)

    def register_published_questions(
        self, payloads: Any
    ) -> Tuple[ScheduledQuestion, ...]:
        return self.receive_published(payloads)

    # ------------------------------------------------------------------
    # Boundary handling
    # ------------------------------------------------------------------
    def on_paragraph_boundary(
        self,
        event: Any = None,
        *,
        book_id: Optional[str] = None,
        edition_id: Optional[str] = None,
        version: Optional[str] = None,
        paragraph_id: Any = None,
        session_token: Any = None,
    ) -> BoundaryResult:
        """Handle a paragraph boundary event from the reader.

        Accepts a mapping, a :class:`BoundaryEvent`-like object, a plain
        paragraph id, or explicit keyword arguments.  Stale events (wrong
        edition/session or after exit), out-of-bounds paragraphs, duplicate
        boundaries and events arriving while a question is active are
        rejected without side effects.
        """

        fields = _coerce_event_fields(event)
        if book_id is not None:
            fields["book_id"] = book_id
        if edition_id is not None:
            fields["edition_id"] = edition_id
        if version is not None:
            fields["version"] = version
        if paragraph_id is not None:
            fields["paragraph_id"] = paragraph_id
        if session_token is not None:
            fields["session_token"] = session_token

        target_paragraph = fields.get("paragraph_id")
        context = self._context
        if context is None:
            return BoundaryResult(
                False, "no_active_reading", paragraph_id=target_paragraph
            )

        event_token = fields.get("session_token")
        if (
            event_token is not None
            and self._session_token is not None
            and event_token != self._session_token
        ):
            return BoundaryResult(
                False, "stale_session", paragraph_id=target_paragraph
            )

        if fields.get("book_id") is not None and fields["book_id"] != context.book_id:
            return BoundaryResult(
                False, "stale_edition", paragraph_id=target_paragraph
            )
        if fields.get("edition_id") is not None and fields["edition_id"] != context.edition_id:
            return BoundaryResult(
                False, "stale_edition", paragraph_id=target_paragraph
            )
        if fields.get("version") is not None and fields["version"] != context.version:
            return BoundaryResult(
                False, "stale_edition", paragraph_id=target_paragraph
            )

        if target_paragraph is None:
            return BoundaryResult(False, "missing_paragraph_id")
        try:
            in_bounds = target_paragraph in context.paragraph_id_set
        except TypeError:
            in_bounds = False
        if not in_bounds:
            return BoundaryResult(
                False, "out_of_bounds", paragraph_id=target_paragraph
            )

        if self._active is not None:
            return BoundaryResult(
                False, "question_active", paragraph_id=target_paragraph
            )
        if target_paragraph in self._consumed_boundaries:
            return BoundaryResult(
                False, "duplicate_boundary", paragraph_id=target_paragraph
            )

        candidates = self._questions_by_paragraph.get(target_paragraph, ())
        question = None
        for candidate in candidates:
            if candidate.draft_id not in self._triggered_drafts:
                question = candidate
                break
        if question is None:
            reason = (
                "already_triggered"
                if target_paragraph in self._questions_by_paragraph
                else "no_question"
            )
            return BoundaryResult(
                False, reason, paragraph_id=target_paragraph
            )

        return self._trigger(question, target_paragraph)

    def on_boundary(
        self,
        event: Any = None,
        *,
        book_id: Optional[str] = None,
        edition_id: Optional[str] = None,
        version: Optional[str] = None,
        paragraph_id: Any = None,
        session_token: Any = None,
    ) -> BoundaryResult:
        return self.on_paragraph_boundary(
            event,
            book_id=book_id,
            edition_id=edition_id,
            version=version,
            paragraph_id=paragraph_id,
            session_token=session_token,
        )

    def handle_boundary(
        self,
        event: Any = None,
        *,
        book_id: Optional[str] = None,
        edition_id: Optional[str] = None,
        version: Optional[str] = None,
        paragraph_id: Any = None,
        session_token: Any = None,
    ) -> BoundaryResult:
        return self.on_paragraph_boundary(
            event,
            book_id=book_id,
            edition_id=edition_id,
            version=version,
            paragraph_id=paragraph_id,
            session_token=session_token,
        )

    def skip(self) -> bool:
        """End the active question round, restoring position and playback.

        Returns ``True`` if a round was active and ended, ``False`` if no
        question is active.  The consumed boundary is never triggered again.
        """

        active = self._active
        if active is None:
            return False
        self._active = None
        self._restore_round(active, suppress_errors=False)
        return True

    def skip_question(self) -> bool:
        return self.skip()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _trigger(
        self, question: ScheduledQuestion, paragraph_id: Any
    ) -> BoundaryResult:
        playback = self._capture_playback()
        saved_position = self._capture_position(paragraph_id)

        self._consumed_boundaries.add(paragraph_id)
        self._triggered_drafts.add(question.draft_id)

        active = _ActiveRound(
            question=question,
            paragraph_id=paragraph_id,
            saved_position=saved_position,
            playback=playback,
        )
        self._active = active
        try:
            self._pause_body(playback)
        except BaseException:
            self._active = None
            self._restore_round(active, suppress_errors=True)
            raise
        try:
            self._speak(question.question)
        except BaseException:
            self._active = None
            self._restore_round(active, suppress_errors=True)
            raise
        return BoundaryResult(
            True,
            "triggered",
            question=question,
            paragraph_id=paragraph_id,
        )

    def _reader_flag(self, name: str) -> bool:
        return bool(getattr(self._reader, name, False))

    def _capture_playback(self) -> _PlaybackSnapshot:
        return _PlaybackSnapshot(
            is_playing=self._reader_flag("is_playing"),
            is_paused=self._reader_flag("is_paused"),
        )

    def _pause_body(self, playback: _PlaybackSnapshot) -> None:
        # Pause main text if it is playing, or not already in a paused state.
        if playback.is_playing or not playback.is_paused:
            self._reader.pause()

    def _restore_playback(self, playback: _PlaybackSnapshot) -> None:
        playing = self._reader_flag("is_playing")
        paused = self._reader_flag("is_paused")

        if playback.is_playing and not playback.is_paused:
            if (not playing) or paused:
                self._reader.resume()
        elif playback.is_paused and not playback.is_playing:
            if playing or (not paused):
                self._reader.pause()
        elif playback.is_playing and playback.is_paused:
            if not playing:
                self._reader.resume()
            if not self._reader_flag("is_paused"):
                self._reader.pause()
        else:
            if playing or paused:
                self._reader.pause()

    def _capture_position(self, fallback: Any) -> Any:
        for getter_name in _POSITION_GETTERS:
            getter = getattr(self._reader, getter_name, None)
            if callable(getter):
                try:
                    value = getter()
                except Exception:
                    value = None
                if value is not None:
                    return value
        for attr in _POSITION_ATTRS:
            if hasattr(self._reader, attr):
                try:
                    value = getattr(self._reader, attr)
                except Exception:
                    continue
                if value is not None and not callable(value):
                    return value
        return fallback

    def _restore_position(self, position: Any) -> None:
        for method_name in _POSITION_METHODS:
            method = getattr(self._reader, method_name, None)
            if callable(method):
                method(position)
                return
        for attr in _POSITION_ATTRS:
            if hasattr(self._reader, attr):
                try:
                    setattr(self._reader, attr, position)
                    return
                except (AttributeError, TypeError, RuntimeError):
                    continue

    def _restore_round(
        self, active: _ActiveRound, *, suppress_errors: bool
    ) -> None:
        errors: List[BaseException] = []
        try:
            self._restore_position(active.saved_position)
        except Exception as exc:
            errors.append(exc)
        try:
            self._restore_playback(active.playback)
        except Exception as exc:
            errors.append(exc)
        if errors and not suppress_errors:
            raise errors[0]


# Convenience aliases.
QuestionScheduler = ScheduledQuestions

__all__ = [
    "BoundaryEvent",
    "BoundaryResult",
    "EditionMismatchError",
    "NoActiveReadingError",
    "ParagraphOutOfBoundsError",
    "PublishedQuestion",
    "QuestionScheduler",
    "QuestionValidationError",
    "ReadingContext",
    "ScheduledQuestion",
    "ScheduledQuestions",
    "ScheduledQuestionsError",
    "UnpublishedQuestionError",
    "validate_published_question",
]
