"""R15-01: book-scan resume flow for reading sessions.

A reading session is opened for one ``(child_id, book_id, edition_id)``
identity.  Opening (scanning) the book looks up the saved checkpoint through
``ProgressStore.get_checkpoint``:

* No checkpoint: playback starts from the first segment at frame zero.
* Checkpoint present and valid: the session waits for an explicit choice
  between ``continue`` and ``start over``.  No ``NavigationController`` is
  created, no audio is emitted, and no injected navigation factory is called
  until that choice is made.
* Checkpoint present but invalid or stale (unknown segment, malformed data,
  identity mismatch, or an offset beyond the segment duration): ``continue``
  is rejected with :class:`InvalidResumeCheckpointError` and no player is
  created.  The checkpoint is never silently mapped onto another segment or
  clamped to a different incompatible position.  An explicit ``start over``
  is still allowed and starts from the first segment at frame zero.

Continuing constructs a :class:`NavigationController` at the saved segment
and seeks its active :class:`PlaybackController` to the saved ``offset_ms``
converted to frames (bounded by the audio duration).  Starting over constructs
it at the first segment and frame zero.  Finishing, event identity generation,
button handling, and checkpoint persistence are delegated to the existing
``NavigationController`` implementation, so ``ProgressStore.save`` and the
identity/event rules are reused unchanged.

Public API
----------
``ReadingResumeSession(...)`` / ``scan_book(...)``
    Scan the book and return a session.  It is awaiting a choice only when a
    checkpoint exists; otherwise it already starts at the beginning.
``session.continue_reading()`` (aliases ``continue_session``, ``resume_reading``)
    Resolve the choice as continue.  Raises ``InvalidResumeCheckpointError``
    for an invalid/stale checkpoint without changing state.
``session.start_over()`` (aliases ``restart``, ``choose_start_over``)
    Resolve the choice as start over (always available).
``session.choose("continue" | "start_over")``
    Token-based choice helper.
``session.step()``, ``pause()``, ``resume()``, ``toggle_pause()``,
``session.handle_button(event)``, ``session.finish()``
    Delegate to the active ``NavigationController`` after a choice.

``navigation_factory`` may be injected to build the navigation object.  It
is called with keyword arguments matching ``NavigationController``'s
constructor (including ``initial_segment_id``) and must return an object
exposing an active player with ``start(offset_frames)`` (the existing
``NavigationController`` does).
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..player.navigation import NavigationController
from ..player.playback import DEFAULT_CHUNK_FRAMES, PlaybackController

__all__ = [
    "CHOICE_CONTINUE",
    "CHOICE_START_OVER",
    "BookReadingSession",
    "BookScanSession",
    "InvalidCheckpointError",
    "InvalidResumeCheckpointError",
    "ReaderResumeSession",
    "ReadingResumeController",
    "ReadingResumeSession",
    "ReadingSession",
    "ReadingSessionError",
    "ResumeCheckpointError",
    "ResumeController",
    "ResumeRejectedError",
    "ResumeSession",
    "SessionStateError",
    "StaleCheckpointError",
    "open_book",
    "scan_book",
]

CHOICE_CONTINUE = "continue"
CHOICE_START_OVER = "start_over"

_IDENTITY_FIELDS = ("child_id", "book_id", "edition_id", "session_id")
_CHECKPOINT_FIELDS = (
    "child_id",
    "book_id",
    "edition_id",
    "session_id",
    "segment_id",
    "offset_ms",
)

_CONTINUE_TOKENS = frozenset(
    {
        "continue",
        "continue_reading",
        "continue_session",
        "resume",
        "resume_reading",
        "resume_session",
        "yes",
        "y",
    }
)
_START_OVER_TOKENS = frozenset(
    {
        "start_over",
        "startover",
        "start over",
        "restart",
        "restart_from_beginning",
        "start_again",
        "over",
        "from_beginning",
        "beginning",
        "new",
        "no",
        "n",
    }
)


class ReadingSessionError(Exception):
    """Base error for the reading-resume session."""


class InvalidResumeCheckpointError(ReadingSessionError, ValueError):
    """Raised when a saved checkpoint cannot be resumed safely.

    ``reason`` is a short machine-friendly token and ``checkpoint`` is the
    rejected checkpoint mapping (or ``None`` when it was malformed beyond
    recovery).
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str = "invalid_checkpoint",
        checkpoint: Optional[dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.checkpoint = dict(checkpoint) if isinstance(checkpoint, Mapping) else checkpoint


class SessionStateError(ReadingSessionError, RuntimeError):
    """Raised when a session operation is not valid in the current state."""


# Common alternative names for the rejection error.
ResumeCheckpointError = InvalidResumeCheckpointError
InvalidCheckpointError = InvalidResumeCheckpointError
ResumeRejectedError = InvalidResumeCheckpointError
StaleCheckpointError = InvalidResumeCheckpointError


@dataclass(frozen=True)
class _ResumePlan:
    segment_id: str
    offset_ms: int
    offset_frames: int
    frame_rate: int
    total_frames: int


def _require_nonempty_string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _looks_like_identity(value: object) -> bool:
    if isinstance(value, Mapping):
        try:
            return all(field in value for field in _IDENTITY_FIELDS)
        except Exception:
            return False
    try:
        return all(hasattr(value, field) for field in _IDENTITY_FIELDS)
    except Exception:
        return False


def _read_identity(source: object) -> dict[str, str]:
    if isinstance(source, Mapping):
        missing = [field for field in _IDENTITY_FIELDS if field not in source]
        if missing:
            raise ValueError(
                "identity is missing field(s): " + ", ".join(missing)
            )
        values = {field: source[field] for field in _IDENTITY_FIELDS}
    elif source is not None:
        values = {}
        for field in _IDENTITY_FIELDS:
            try:
                if not hasattr(source, field):
                    raise ValueError(f"identity is missing field: {field}")
                values[field] = getattr(source, field)
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(
                    f"identity could not provide field {field!r}"
                ) from exc
    else:
        raise ValueError("identity is required")

    return {
        field: _require_nonempty_string(values[field], field)
        for field in _IDENTITY_FIELDS
    }


def _validate_segment_ids(segment_ids: object) -> tuple[str, ...]:
    if isinstance(
        segment_ids,
        (str, bytes, bytearray, memoryview, Mapping, set, frozenset),
    ):
        raise TypeError("segment_ids must be an ordered sequence of strings")
    if not isinstance(segment_ids, Sequence):
        raise TypeError("segment_ids must be an ordered sequence of strings")

    ids = tuple(segment_ids)
    if not ids:
        raise ValueError("segment_ids must not be empty")

    seen: set[str] = set()
    for index, segment_id in enumerate(ids):
        if not isinstance(segment_id, str):
            raise TypeError(
                f"segment_ids[{index}] must be a string, not "
                f"{type(segment_id).__name__}"
            )
        if not segment_id.strip():
            raise ValueError(
                f"segment_ids[{index}] must be a non-empty string"
            )
        if segment_id in seen:
            raise ValueError(f"duplicate segment id: {segment_id!r}")
        seen.add(segment_id)
    return ids


def _resolve_wav_sources(
    segment_ids: tuple[str, ...], wav_sources: object
) -> list[object]:
    if isinstance(wav_sources, Mapping):
        expected = set(segment_ids)
        try:
            supplied = set(wav_sources.keys())
        except TypeError as exc:
            raise TypeError("wav_sources keys must be segment ids") from exc
        missing = [
            segment_id for segment_id in segment_ids if segment_id not in supplied
        ]
        if missing:
            raise ValueError(
                "wav_sources is missing segment(s): " + ", ".join(missing)
            )
        extra = [key for key in wav_sources.keys() if key not in expected]
        if extra:
            raise ValueError(
                "wav_sources contains unknown segment(s): "
                + ", ".join(repr(key) for key in extra)
            )
        return [wav_sources[segment_id] for segment_id in segment_ids]

    if isinstance(
        wav_sources, (str, bytes, bytearray, memoryview, set, frozenset)
    ):
        raise TypeError("wav_sources must be a sequence or mapping of sources")
    if not isinstance(wav_sources, Sequence):
        raise TypeError("wav_sources must be a sequence or mapping of sources")

    sources = list(wav_sources)
    if len(sources) != len(segment_ids):
        raise ValueError(
            f"wav_sources has {len(sources)} source(s) for "
            f"{len(segment_ids)} segment id(s)"
        )
    return sources


def _checkpoint_to_dict(source: object) -> dict[str, Any]:
    """Extract exactly the checkpoint fields from a mapping or object."""
    if isinstance(source, Mapping):
        missing = [field for field in _CHECKPOINT_FIELDS if field not in source]
        if missing:
            raise InvalidResumeCheckpointError(
                "checkpoint is missing field(s): " + ", ".join(missing),
                reason="malformed_checkpoint",
                checkpoint=None,
            )
        return {field: source[field] for field in _CHECKPOINT_FIELDS}

    if source is None:
        raise InvalidResumeCheckpointError(
            "checkpoint is missing",
            reason="malformed_checkpoint",
            checkpoint=None,
        )

    values: dict[str, Any] = {}
    for field in _CHECKPOINT_FIELDS:
        try:
            values[field] = getattr(source, field)
        except Exception as exc:
            raise InvalidResumeCheckpointError(
                f"checkpoint could not provide field {field!r}",
                reason="malformed_checkpoint",
                checkpoint=None,
            ) from exc
    return values


def _offset_ms_to_frames(
    offset_ms: int, frame_rate: int, total_frames: int
) -> int:
    """Convert saved milliseconds to a frame offset bounded by the audio."""
    frames = round(offset_ms * frame_rate / 1000)
    if frames < 0:
        frames = 0
    if frames > total_frames:
        frames = total_frames
    return frames


def _nav_player(navigation: object) -> object:
    for name in (
        "player",
        "current_player",
        "playback",
        "playback_controller",
    ):
        try:
            candidate = getattr(navigation, name)
        except Exception:
            continue
        if candidate is not None and callable(getattr(candidate, "start", None)):
            return candidate
    if callable(getattr(navigation, "start", None)):
        return navigation
    raise SessionStateError(
        "navigation object does not expose a playback controller with start()"
    )


class ReadingResumeSession:
    """Book-scan resume session coordinating storage and navigation.

    The constructor performs the scan for ``(child_id, book_id, edition_id)``
    and looks up the saved checkpoint.  With no checkpoint it immediately
    builds navigation at the first segment and frame zero.  With a checkpoint
    it does not build navigation or start audio until :meth:`continue_reading`
    or :meth:`start_over` is called.
    """

    def __init__(
        self,
        segment_ids: Sequence[str],
        wav_sources: object,
        sink: object,
        child_id: object = None,
        book_id: object = None,
        edition_id: object = None,
        session_id: object = None,
        progress_store: object = None,
        event_id_provider: object = None,
        sequence_provider: object = None,
        *,
        identity: object = None,
        store: object = None,
        progress: object = None,
        navigation_factory: object = None,
        chunk_frames: int = DEFAULT_CHUNK_FRAMES,
        **navigation_options: Any,
    ) -> None:
        self._segment_ids = _validate_segment_ids(segment_ids)
        self._wav_sources = _resolve_wav_sources(
            self._segment_ids, wav_sources
        )
        self._sink = sink
        self._chunk_frames = chunk_frames

        if (
            identity is None
            and child_id is not None
            and not isinstance(child_id, (str, bytes))
            and _looks_like_identity(child_id)
            and book_id is None
            and edition_id is None
            and session_id is None
        ):
            identity = child_id
            child_id = None

        if identity is not None:
            if any(
                value is not None
                for value in (child_id, book_id, edition_id, session_id)
            ):
                raise ValueError(
                    "provide either identity or the individual identity fields"
                )
            identity_values = _read_identity(identity)
        else:
            identity_values = {
                "child_id": _require_nonempty_string(child_id, "child_id"),
                "book_id": _require_nonempty_string(book_id, "book_id"),
                "edition_id": _require_nonempty_string(edition_id, "edition_id"),
                "session_id": _require_nonempty_string(session_id, "session_id"),
            }
        self._identity = identity_values
        self._child_id = identity_values["child_id"]
        self._book_id = identity_values["book_id"]
        self._edition_id = identity_values["edition_id"]
        self._session_id = identity_values["session_id"]

        store_candidates = [
            value
            for value in (progress_store, store, progress)
            if value is not None
        ]
        if not store_candidates:
            raise TypeError("a ProgressStore must be provided")
        selected_store = store_candidates[0]
        for candidate in store_candidates[1:]:
            if candidate is not selected_store:
                raise ValueError("conflicting ProgressStore arguments")
        if not callable(getattr(selected_store, "get_checkpoint", None)):
            raise TypeError(
                "progress store must expose a callable get_checkpoint() method"
            )
        if not callable(getattr(selected_store, "save", None)):
            raise TypeError("progress store must expose a callable save() method")
        self._store = selected_store

        if navigation_factory is not None and not callable(navigation_factory):
            raise TypeError("navigation_factory must be callable")
        self._navigation_factory = navigation_factory

        if "initial_segment_id" in navigation_options or (
            "start_segment_id" in navigation_options
        ):
            raise TypeError(
                "initial segment selection is managed by the resume session"
            )
        if "chunk_frames" in navigation_options:
            raise TypeError("chunk_frames must be supplied as a keyword argument")
        self._event_id_provider = event_id_provider
        self._sequence_provider = sequence_provider
        self._navigation_options = dict(navigation_options)

        self._navigation: Any = None
        self._closed = False
        self._awaiting_choice = False
        self._choice: Optional[str] = None
        self._checkpoint: Optional[dict[str, Any]] = None
        self._resume_plan: Optional[_ResumePlan] = None
        self._resume_error: Optional[InvalidResumeCheckpointError] = None

        # Book scan: lookup is scoped to the exact child/book/edition key.
        raw_checkpoint = self._store.get_checkpoint(
            self._child_id, self._book_id, self._edition_id
        )
        if raw_checkpoint is None:
            # Missing checkpoint starts from the beginning immediately.
            self._choice = "beginning"
            self._navigation = self._build_navigation(self._segment_ids[0])
            return

        self._awaiting_choice = True
        self._validate_checkpoint(raw_checkpoint)

    # -- scan / checkpoint validation -------------------------------------
    def _validate_checkpoint(self, raw_checkpoint: object) -> None:
        try:
            checkpoint = _checkpoint_to_dict(raw_checkpoint)
        except InvalidResumeCheckpointError as exc:
            self._resume_error = exc
            return

        # Keep a plain copy for presentation even if the checkpoint is invalid.
        self._checkpoint = dict(checkpoint)

        for field in ("child_id", "book_id", "edition_id"):
            if checkpoint[field] != self._identity[field]:
                self._resume_error = InvalidResumeCheckpointError(
                    f"checkpoint {field} does not match the requested identity",
                    reason="identity_mismatch",
                    checkpoint=self._checkpoint,
                )
                return

        for field in ("session_id", "segment_id"):
            value = checkpoint[field]
            if not isinstance(value, str) or not value.strip():
                self._resume_error = InvalidResumeCheckpointError(
                    f"checkpoint {field} must be a non-empty string",
                    reason="malformed_checkpoint",
                    checkpoint=self._checkpoint,
                )
                return

        offset_ms = checkpoint["offset_ms"]
        if (
            isinstance(offset_ms, bool)
            or not isinstance(offset_ms, int)
            or offset_ms < 0
        ):
            self._resume_error = InvalidResumeCheckpointError(
                "checkpoint offset_ms must be a non-negative integer",
                reason="invalid_offset",
                checkpoint=self._checkpoint,
            )
            return

        segment_id = checkpoint["segment_id"]
        if segment_id not in self._segment_ids:
            self._resume_error = InvalidResumeCheckpointError(
                f"saved segment {segment_id!r} does not exist in this book",
                reason="stale_segment",
                checkpoint=self._checkpoint,
            )
            return

        try:
            frame_rate, total_frames = self._probe_segment(segment_id)
        except InvalidResumeCheckpointError:
            raise
        except Exception as exc:
            # A malformed audio source is not a resumable position; reject
            # resume rather than guessing an incompatible offset.
            self._resume_error = InvalidResumeCheckpointError(
                f"could not inspect saved segment {segment_id!r}: {exc}",
                reason="invalid_audio",
                checkpoint=self._checkpoint,
            )
            return

        # The largest millisecond offset that the existing navigation layer
        # can produce for this segment is round(duration_ms).  An offset above
        # that is outside the audio and therefore stale/invalid; it is never
        # silently clamped to the end.  Values within rounding tolerance are
        # converted and bounded to total_frames below.
        duration_ms = round(total_frames * 1000 / frame_rate)
        if offset_ms > duration_ms:
            self._resume_error = InvalidResumeCheckpointError(
                f"saved offset_ms {offset_ms} exceeds segment duration "
                f"{duration_ms}ms",
                reason="offset_out_of_range",
                checkpoint=self._checkpoint,
            )
            return

        offset_frames = _offset_ms_to_frames(
            offset_ms, frame_rate, total_frames
        )
        self._resume_plan = _ResumePlan(
            segment_id=segment_id,
            offset_ms=offset_ms,
            offset_frames=offset_frames,
            frame_rate=frame_rate,
            total_frames=total_frames,
        )

    def _readable_source(self, index: int) -> object:
        """Return a source that can be inspected/reused without consumption."""
        source = self._wav_sources[index]
        if isinstance(source, (bytes, bytearray, memoryview)):
            return source
        if isinstance(source, (str, os.PathLike)):
            return source

        read = getattr(source, "read", None)
        if callable(read):
            data = read()
            if not isinstance(data, (bytes, bytearray, memoryview)):
                raise TypeError(
                    "wav_source.read() must return bytes, not "
                    f"{type(data).__name__}"
                )
            data = bytes(data)
            # Cache the bytes for every segment using this file-like object
            # so later navigation construction (or a retry after rejection)
            # does not see an exhausted stream.
            for other_index, other in enumerate(self._wav_sources):
                if other is source:
                    self._wav_sources[other_index] = data
            return data

        raise TypeError(
            "wav_source must be bytes, a path-like object, or a binary "
            "file-like object"
        )

    def _probe_segment(self, segment_id: str) -> tuple[int, int]:
        index = self._segment_ids.index(segment_id)
        source = self._readable_source(index)
        # PlaybackController validates and decodes the WAV on construction;
        # with no offset_frames it stays READY and never calls the sink.
        probe = PlaybackController(
            source, self._sink, chunk_frames=self._chunk_frames
        )
        return probe.frame_rate, probe.total_frames

    # -- session properties ------------------------------------------------
    @property
    def child_id(self) -> str:
        return self._child_id

    @property
    def book_id(self) -> str:
        return self._book_id

    @property
    def edition_id(self) -> str:
        return self._edition_id

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def identity(self) -> dict[str, str]:
        return dict(self._identity)

    @property
    def segment_ids(self) -> tuple[str, ...]:
        return self._segment_ids

    @property
    def progress_store(self) -> Any:
        return self._store

    @property
    def store(self) -> Any:
        return self._store

    @property
    def navigation(self) -> Any:
        return self._navigation

    @property
    def navigation_controller(self) -> Any:
        return self._navigation

    @property
    def nav(self) -> Any:
        return self._navigation

    @property
    def controller(self) -> Any:
        return self._navigation

    @property
    def checkpoint(self) -> Optional[dict[str, Any]]:
        if self._navigation is not None:
            return dict(self._navigation.checkpoint)
        if self._checkpoint is not None:
            return dict(self._checkpoint)
        return None

    def current_checkpoint(self) -> Optional[dict[str, Any]]:
        return self.checkpoint

    @property
    def saved_checkpoint(self) -> Optional[dict[str, Any]]:
        return dict(self._checkpoint) if self._checkpoint is not None else None

    @property
    def has_checkpoint(self) -> bool:
        return self._checkpoint is not None

    @property
    def has_saved_checkpoint(self) -> bool:
        return self.has_checkpoint

    @property
    def awaiting_choice(self) -> bool:
        return self._awaiting_choice

    @property
    def choice_required(self) -> bool:
        return self._awaiting_choice

    @property
    def awaiting_user_choice(self) -> bool:
        return self._awaiting_choice

    @property
    def needs_choice(self) -> bool:
        return self._awaiting_choice

    @property
    def choice_made(self) -> bool:
        return not self._awaiting_choice

    @property
    def selected_choice(self) -> Optional[str]:
        return self._choice

    @property
    def choice(self) -> Optional[str]:
        return self._choice

    @property
    def choices(self) -> tuple[str, ...]:
        if not self._awaiting_choice:
            return ()
        if self._resume_plan is None or self._resume_error is not None:
            return (CHOICE_START_OVER,)
        return (CHOICE_CONTINUE, CHOICE_START_OVER)

    @property
    def available_choices(self) -> tuple[str, ...]:
        return self.choices

    @property
    def can_continue(self) -> bool:
        return self._resume_plan is not None and self._resume_error is None

    @property
    def resume_available(self) -> bool:
        return self.can_continue

    @property
    def resume_error(self) -> Optional[InvalidResumeCheckpointError]:
        return self._resume_error

    @property
    def resume_plan(self) -> Optional[dict[str, Any]]:
        plan = self._resume_plan
        if plan is None:
            return None
        return {
            "segment_id": plan.segment_id,
            "offset_ms": plan.offset_ms,
            "offset_frames": plan.offset_frames,
            "frame_rate": plan.frame_rate,
            "total_frames": plan.total_frames,
        }

    @property
    def resume_position(self) -> Optional[dict[str, Any]]:
        return self.resume_plan

    # -- navigation/transport accessors -----------------------------------
    @property
    def player(self) -> Any:
        if self._navigation is None:
            return None
        return self._navigation.player

    @property
    def playback(self) -> Any:
        return self.player

    @property
    def current_player(self) -> Any:
        return self.player

    @property
    def playback_controller(self) -> Any:
        return self.player

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def state(self) -> Any:
        if self._navigation is None:
            return "awaiting_choice"
        return self._navigation.state

    @property
    def current_segment_id(self) -> Optional[str]:
        if self._navigation is None:
            return None
        return self._navigation.current_segment_id

    @property
    def segment_id(self) -> Optional[str]:
        return self.current_segment_id

    @property
    def current_index(self) -> Optional[int]:
        if self._navigation is None:
            return None
        return self._navigation.current_index

    @property
    def segment_index(self) -> Optional[int]:
        return self.current_index

    @property
    def position_frames(self) -> int:
        if self._navigation is None:
            return 0
        return self._navigation.position_frames

    @property
    def position_ms(self) -> int:
        if self._navigation is None:
            return 0
        return self._navigation.position_ms

    @property
    def offset_ms(self) -> int:
        if self._navigation is None:
            return 0
        return self._navigation.offset_ms

    @property
    def total_frames(self) -> int:
        if self._navigation is None:
            return 0
        return self._navigation.total_frames

    @property
    def total_played_frames(self) -> int:
        if self._navigation is None:
            return 0
        return self._navigation.played_frames

    @property
    def played_frames(self) -> int:
        if self._navigation is None:
            return 0
        return self._navigation.played_frames

    @property
    def elapsed_seconds(self) -> float:
        if self._navigation is None:
            return 0.0
        return self._navigation.elapsed_seconds

    @property
    def total_elapsed_seconds(self) -> float:
        return self.elapsed_seconds

    @property
    def duration_seconds(self) -> float:
        if self._navigation is None:
            return 0.0
        return self._navigation.duration_seconds

    @property
    def is_exited(self) -> bool:
        if self._navigation is None:
            return False
        return self._navigation.is_exited

    @property
    def exited(self) -> bool:
        return self.is_exited

    @property
    def is_playing(self) -> bool:
        if self._navigation is None:
            return False
        return self._navigation.is_playing

    @property
    def is_paused(self) -> bool:
        if self._navigation is None:
            return False
        return self._navigation.is_paused

    @property
    def is_finished(self) -> bool:
        if self._navigation is None:
            return False
        return self._navigation.is_finished

    # -- navigation construction and choices -------------------------------
    def _require_open(self) -> None:
        if self._closed:
            raise SessionStateError("cannot use a closed reading session")

    def _build_navigation(self, initial_segment_id: str) -> Any:
        self._require_open()
        kwargs: dict[str, Any] = dict(self._navigation_options)
        kwargs.update(
            {
                "segment_ids": self._segment_ids,
                "wav_sources": list(self._wav_sources),
                "sink": self._sink,
                "child_id": self._child_id,
                "book_id": self._book_id,
                "edition_id": self._edition_id,
                "session_id": self._session_id,
                "progress_store": self._store,
                "chunk_frames": self._chunk_frames,
                "initial_segment_id": initial_segment_id,
            }
        )
        if self._event_id_provider is not None:
            kwargs["event_id_provider"] = self._event_id_provider
        if self._sequence_provider is not None:
            kwargs["sequence_provider"] = self._sequence_provider

        factory = self._navigation_factory
        if factory is None:
            factory = NavigationController
        return factory(**kwargs)

    def _apply_resume_offset(
        self, navigation: object, plan: _ResumePlan
    ) -> None:
        if plan.offset_frames == 0:
            return
        player = _nav_player(navigation)
        total_frames = getattr(player, "total_frames", None)
        if isinstance(total_frames, int) and plan.offset_frames > total_frames:
            raise InvalidResumeCheckpointError(
                f"saved offset {plan.offset_frames} exceeds audio frames "
                f"{total_frames}",
                reason="offset_out_of_range",
                checkpoint=self._checkpoint,
            )
        try:
            start = getattr(player, "start")
            start(plan.offset_frames)
        except (TypeError, ValueError) as exc:
            raise InvalidResumeCheckpointError(
                f"could not resume at frame {plan.offset_frames}: {exc}",
                reason="offset_out_of_range",
                checkpoint=self._checkpoint,
            ) from exc

    def continue_reading(self) -> Any:
        """Resolve the pending choice as continue at the saved position."""
        self._require_open()
        if self._navigation is not None and not self._awaiting_choice:
            if self._choice == CHOICE_CONTINUE:
                return self._navigation
            raise SessionStateError(
                "a different choice has already started this session"
            )
        if not self._awaiting_choice:
            if self._navigation is not None:
                return self._navigation
            raise SessionStateError("no checkpoint is available to continue")
        if self._resume_error is not None or self._resume_plan is None:
            error = self._resume_error
            if error is None:
                error = InvalidResumeCheckpointError(
                    "saved checkpoint cannot be resumed safely",
                    reason="invalid_checkpoint",
                    checkpoint=self._checkpoint,
                )
            raise error

        plan = self._resume_plan
        navigation = self._build_navigation(plan.segment_id)
        try:
            self._apply_resume_offset(navigation, plan)
        except BaseException:
            # Do not keep or expose a partially prepared player.
            raise
        self._navigation = navigation
        self._choice = CHOICE_CONTINUE
        self._awaiting_choice = False
        return navigation

    continue_session = continue_reading
    resume_reading = continue_reading
    resume_session = continue_reading
    choose_continue = continue_reading

    def start_over(self) -> Any:
        """Resolve to (or restart at) the first segment at frame zero."""
        self._require_open()
        navigation = self._build_navigation(self._segment_ids[0])
        self._navigation = navigation
        self._choice = CHOICE_START_OVER
        self._awaiting_choice = False
        return navigation

    restart = start_over
    restart_from_beginning = start_over
    start_from_beginning = start_over
    choose_start_over = start_over
    begin = start_over

    def choose(self, choice: object) -> Any:
        """Select ``continue`` or ``start over`` using a string token."""
        self._require_open()
        if isinstance(choice, str):
            token = choice.strip().lower().replace("-", "_").replace(" ", "_")
        else:
            raise TypeError("choice must be a string")
        if token in _CONTINUE_TOKENS:
            return self.continue_reading()
        if token in _START_OVER_TOKENS:
            return self.start_over()
        raise ValueError(f"unknown reading choice: {choice!r}")

    select_choice = choose
    resolve_choice = choose

    # -- delegated playback / finish --------------------------------------
    def step(self) -> int:
        """Emit the next chunk after a choice; before a choice nothing plays."""
        self._require_open()
        if self._navigation is None:
            return 0
        return self._navigation.step()

    def pause(self) -> bool:
        self._require_open()
        if self._navigation is None:
            return False
        return self._navigation.pause()

    def resume(self) -> bool:
        # Before a choice, "resume" means continue from the saved checkpoint.
        self._require_open()
        if self._navigation is None:
            self.continue_reading()
            return True
        return self._navigation.resume()

    def toggle_pause(self) -> bool:
        self._require_open()
        if self._navigation is None:
            return False
        return self._navigation.toggle_pause()

    def go_previous(self) -> bool:
        self._require_open()
        if self._navigation is None:
            return False
        return self._navigation.go_previous()

    def go_next(self) -> bool:
        self._require_open()
        if self._navigation is None:
            return False
        return self._navigation.go_next()

    def finish(self) -> bool:
        """Persist the current checkpoint via the existing navigation rule."""
        self._require_open()
        if self._navigation is None:
            return False
        return self._navigation.finish()

    def handle_button(self, event: object) -> bool:
        """Route a button event after a choice, reusing navigation rules."""
        self._require_open()
        if self._navigation is None:
            return False
        return self._navigation.handle_button(event)

    handle_button_event = handle_button
    handle_event = handle_button

    def close(self) -> None:
        """Release session-owned resources without closing the injected store."""
        if self._closed:
            return
        self._closed = True
        navigation = self._navigation
        if navigation is not None:
            close = getattr(navigation, "close", None)
            if callable(close):
                close()

    def __enter__(self) -> "ReadingResumeSession":
        self._require_open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(child_id={self._child_id!r}, "
            f"book_id={self._book_id!r}, edition_id={self._edition_id!r}, "
            f"session_id={self._session_id!r}, "
            f"awaiting_choice={self._awaiting_choice!r}, "
            f"choice={self._choice!r})"
        )

    @classmethod
    def scan_book(cls, *args: Any, **kwargs: Any) -> "ReadingResumeSession":
        """Scan a book; equivalent to constructing the session."""
        return cls(*args, **kwargs)

    @classmethod
    def open_book(cls, *args: Any, **kwargs: Any) -> "ReadingResumeSession":
        return cls(*args, **kwargs)

    @classmethod
    def from_scan(cls, *args: Any, **kwargs: Any) -> "ReadingResumeSession":
        return cls(*args, **kwargs)


def scan_book(*args: Any, **kwargs: Any) -> ReadingResumeSession:
    """Module-level convenience wrapper around :class:`ReadingResumeSession`."""
    return ReadingResumeSession(*args, **kwargs)


open_book = scan_book

# Convenient aliases matching likely controller/session naming conventions.
ResumeSession = ReadingResumeSession
ReadingSession = ReadingResumeSession
BookReadingSession = ReadingResumeSession
BookScanSession = ReadingResumeSession
ReaderResumeSession = ReadingResumeSession
ResumeController = ReadingResumeSession
ReadingResumeController = ReadingResumeSession
