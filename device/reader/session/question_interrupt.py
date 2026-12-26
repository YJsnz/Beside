"""Question-key interrupt state machine for the reader device.

The state machine coordinates a reading session and a speech-recognition
("radio") session.  It uses only the Python standard library and never talks
to real microphone hardware: the radio is driven either through injected
callbacks or through explicit events.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable, NoReturn, Optional, Protocol

__all__ = [
    "PlaybackState",
    "QuestionInterruptError",
    "QuestionInterruptStateMachine",
    "QuestionResult",
    "QuestionState",
    "QuestionStatus",
    "ReadingSession",
]


class ReadingSession(Protocol):
    """Minimal interface the state machine needs from a reading session.

    ``is_playing`` and ``is_paused`` may be boolean attributes/properties or
    zero-argument methods; the state machine accepts either form.
    """

    is_playing: bool | Callable[[], bool]
    is_paused: bool | Callable[[], bool]

    def pause(self) -> None:
        """Pause playback without changing reading position."""

    def resume(self) -> None:
        """Resume playback from the paused position."""


class PlaybackState(Enum):
    """Playback state captured before the question started."""

    PLAYING = "playing"
    PAUSED = "paused"


class QuestionState(Enum):
    """High-level state of the interrupt state machine."""

    IDLE = "idle"
    LISTENING = "listening"


class QuestionStatus(Enum):
    """Outcome of handling a question-key or radio event."""

    LISTENING = "listening"
    ANSWER_READY = "answer_ready"
    REPEAT_REQUIRED = "repeat_required"
    CANCELLED = "cancelled"
    IGNORED = "ignored"


@dataclass(frozen=True)
class QuestionResult:
    """Result returned by state-machine transition methods.

    ``ANSWER_READY`` carries the recognised question in ``text``.
    ``REPEAT_REQUIRED`` has ``text=None`` and asks the caller to prompt the
    user to repeat.  ``IGNORED`` marks duplicate or stale events.
    """

    status: QuestionStatus
    text: Optional[str] = None
    attempt_id: Optional[int] = None
    original_state: Optional[PlaybackState] = None

    @property
    def is_answer_ready(self) -> bool:
        return self.status is QuestionStatus.ANSWER_READY

    @property
    def requires_repeat(self) -> bool:
        return self.status is QuestionStatus.REPEAT_REQUIRED

    @property
    def answer_text(self) -> Optional[str]:
        return self.text if self.status is QuestionStatus.ANSWER_READY else None


class QuestionInterruptError(RuntimeError):
    """Raised when the state machine cannot start or restore a question."""


class _Attempt:
    __slots__ = ("attempt_id", "session", "original_state")

    def __init__(
        self,
        attempt_id: int,
        session: ReadingSession,
        original_state: PlaybackState,
    ) -> None:
        self.attempt_id = attempt_id
        self.session = session
        self.original_state = original_state


def _normalize_recognized_text(text: Optional[str]) -> Optional[str]:
    """Return stripped valid text, or ``None`` for invalid/empty input."""

    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    return cleaned


def _read_session_flag(session: ReadingSession, name: str) -> bool:
    """Read a playback flag exposed as either a bool attribute or a method."""

    value = getattr(session, name)
    if callable(value):
        value = value()
    return bool(value)


def _add_note(error: BaseException, note: str) -> None:
    add_note = getattr(error, "add_note", None)
    if add_note is not None:
        try:
            add_note(note)
        except Exception:
            pass


class QuestionInterruptStateMachine:
    """Interrupt playback for a short question-key press and restore it.

    Parameters
    ----------
    session:
        Reading session implementing :class:`ReadingSession`.
    on_radio_start:
        Optional callback invoked when listening starts.
    on_radio_stop / on_radio_end:
        Optional callback invoked when listening ends (normal finish,
        cancellation, book switch, exit, or failure).  ``on_radio_stop`` and
        ``on_radio_end`` are aliases; passing both raises ``ValueError``.

    Explicit event methods (``radio_started``, ``finish_listening`` /
    ``on_radio_result``, ``fail_listening`` / ``on_radio_failure``,
    ``cancel``, ``switch_book``, ``exit_session``) can be used instead of, or
    alongside, injected callbacks.
    """

    def __init__(
        self,
        session: ReadingSession,
        *,
        on_radio_start: Optional[Callable[[], None]] = None,
        on_radio_end: Optional[Callable[[], None]] = None,
        on_radio_stop: Optional[Callable[[], None]] = None,
    ) -> None:
        if on_radio_end is not None and on_radio_stop is not None:
            raise ValueError("pass only one of on_radio_end and on_radio_stop")
        self._session: Optional[ReadingSession] = session
        self._on_radio_start = on_radio_start
        self._on_radio_end = on_radio_stop if on_radio_stop is not None else on_radio_end
        self._active_attempt: Optional[_Attempt] = None
        self._state = QuestionState.IDLE
        self._next_attempt_id = 1

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    @property
    def state(self) -> QuestionState:
        return self._state

    @property
    def is_listening(self) -> bool:
        return self._active_attempt is not None

    @property
    def attempt_id(self) -> Optional[int]:
        attempt = self._active_attempt
        return attempt.attempt_id if attempt is not None else None

    @property
    def session(self) -> Optional[ReadingSession]:
        return self._session

    # ------------------------------------------------------------------
    # Question key / listening start
    # ------------------------------------------------------------------
    def press_question_key(self) -> QuestionResult:
        """Handle a short question-key press.

        Records whether the session was playing or paused, pauses playback
        when needed, and starts listening.  Repeated presses while already
        listening are idempotent and do not re-record the original state or
        call ``pause`` again.
        """

        if self._active_attempt is not None:
            attempt = self._active_attempt
            return QuestionResult(
                status=QuestionStatus.LISTENING,
                attempt_id=attempt.attempt_id,
                original_state=attempt.original_state,
            )

        session = self._session
        if session is None:
            raise QuestionInterruptError("no active reading session")

        original_state = self._capture_playback_state(session)
        if original_state is PlaybackState.PLAYING:
            session.pause()

        attempt = _Attempt(self._next_attempt_id, session, original_state)
        self._next_attempt_id += 1
        self._active_attempt = attempt
        self._state = QuestionState.LISTENING

        if self._on_radio_start is not None:
            try:
                self._on_radio_start()
            except BaseException as start_error:
                if self._active_attempt is attempt:
                    self._active_attempt = None
                    self._state = QuestionState.IDLE
                    try:
                        self._restore_playback(attempt)
                    except BaseException as restore_error:
                        _add_note(
                            start_error,
                            "restoring playback also failed: {!r}".format(restore_error),
                        )
                raise

        if self._active_attempt is attempt:
            return QuestionResult(
                status=QuestionStatus.LISTENING,
                attempt_id=attempt.attempt_id,
                original_state=attempt.original_state,
            )
        # A callback completed or cancelled the attempt re-entrantly.
        return QuestionResult(
            status=QuestionStatus.IGNORED,
            attempt_id=attempt.attempt_id,
            original_state=attempt.original_state,
        )

    # Common aliases for the short-press entry point.
    begin_listening = press_question_key
    start_listening = press_question_key
    on_question_key_short_press = press_question_key

    def radio_started(self, attempt_id: Optional[int] = None) -> QuestionResult:
        """Explicit radio-start event; idempotent confirmation of listening."""

        attempt = self._active_attempt
        if attempt is None or (
            attempt_id is not None and attempt_id != attempt.attempt_id
        ):
            return QuestionResult(
                status=QuestionStatus.IGNORED,
                attempt_id=attempt_id,
            )
        return QuestionResult(
            status=QuestionStatus.LISTENING,
            attempt_id=attempt.attempt_id,
            original_state=attempt.original_state,
        )

    on_radio_started = radio_started
    handle_radio_started = radio_started

    # ------------------------------------------------------------------
    # Listening completion
    # ------------------------------------------------------------------
    def finish_listening(
        self,
        recognized_text: Optional[str] = None,
        *,
        attempt_id: Optional[int] = None,
    ) -> QuestionResult:
        """Handle a recognition result (valid, invalid, or empty).

        The radio is stopped and the original playback state is restored
        before returning.  A stale result (wrong ``attempt_id``, or no active
        listening attempt) is ignored without touching any session.  Calling
        this repeatedly after completion is also ignored.
        """

        attempt = self._active_attempt
        if attempt is None or (
            attempt_id is not None and attempt_id != attempt.attempt_id
        ):
            return QuestionResult(
                status=QuestionStatus.IGNORED,
                attempt_id=attempt_id,
            )

        # Invalidate first so re-entrant or duplicate events are ignored.
        self._active_attempt = None
        self._state = QuestionState.IDLE
        valid_text = _normalize_recognized_text(recognized_text)

        self._teardown_attempt(attempt, restore_playback=True)

        if valid_text is None:
            return QuestionResult(
                status=QuestionStatus.REPEAT_REQUIRED,
                text=None,
                attempt_id=attempt.attempt_id,
                original_state=attempt.original_state,
            )
        return QuestionResult(
            status=QuestionStatus.ANSWER_READY,
            text=valid_text,
            attempt_id=attempt.attempt_id,
            original_state=attempt.original_state,
        )

    on_radio_result = finish_listening
    handle_recognized_text = finish_listening
    radio_finished = finish_listening
    handle_radio_end = finish_listening

    def fail_listening(
        self,
        error: BaseException,
        *,
        attempt_id: Optional[int] = None,
    ) -> NoReturn:
        """Handle a radio failure: restore playback, then re-raise ``error``.

        A stale failure does not modify any session or active attempt, but the
        original exception is still propagated.  Even if stopping the radio or
        restoring playback itself raises, the original ``error`` is re-raised
        and the session restoration is attempted.
        """

        if not isinstance(error, BaseException):
            raise TypeError("error must be a BaseException instance")

        attempt = self._active_attempt
        if attempt is None or (
            attempt_id is not None and attempt_id != attempt.attempt_id
        ):
            raise error

        self._active_attempt = None
        self._state = QuestionState.IDLE

        try:
            self._teardown_attempt(attempt, restore_playback=True)
        except BaseException as teardown_error:
            _add_note(
                error,
                "cleanup while handling radio failure also failed: {!r}".format(
                    teardown_error
                ),
            )
        raise error

    on_radio_failure = fail_listening
    handle_radio_failure = fail_listening
    radio_failed = fail_listening

    # ------------------------------------------------------------------
    # Cancellation / session changes
    # ------------------------------------------------------------------
    def cancel(self) -> QuestionResult:
        """Cancel an active question and restore the original playback state.

        A late recognition result arriving afterwards is ignored.  Repeated
        cancellation is idempotent.
        """

        attempt = self._active_attempt
        if attempt is None:
            return QuestionResult(status=QuestionStatus.IGNORED)
        self._active_attempt = None
        self._state = QuestionState.IDLE
        self._teardown_attempt(attempt, restore_playback=True)
        return QuestionResult(
            status=QuestionStatus.CANCELLED,
            attempt_id=attempt.attempt_id,
            original_state=attempt.original_state,
        )

    cancel_listening = cancel
    radio_cancelled = cancel

    def switch_book(
        self,
        new_session: Optional[ReadingSession] = None,
    ) -> QuestionResult:
        """Leave the old book/session without restoring the old session.

        Any active listening attempt is invalidated immediately, the radio is
        stopped, and late results for the old attempt are ignored.  If
        ``new_session`` is given, it becomes the bound reading session.
        """

        attempt = self._active_attempt
        self._active_attempt = None
        self._state = QuestionState.IDLE

        try:
            if attempt is None:
                return QuestionResult(status=QuestionStatus.IGNORED)
            self._teardown_attempt(attempt, restore_playback=False)
            return QuestionResult(
                status=QuestionStatus.CANCELLED,
                attempt_id=attempt.attempt_id,
                original_state=attempt.original_state,
            )
        finally:
            if new_session is not None:
                self._session = new_session

    on_book_switched = switch_book

    def exit_session(self) -> QuestionResult:
        """Exit the reader: stop listening, drop the session, never restore it."""

        try:
            return self.switch_book(None)
        finally:
            self._session = None

    def attach_session(self, session: ReadingSession) -> None:
        """Bind a new reading session when no question is in progress."""

        if self._active_attempt is not None:
            raise QuestionInterruptError(
                "cannot replace session while listening; cancel or switch_book first"
            )
        self._session = session

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _capture_playback_state(session: ReadingSession) -> PlaybackState:
        if _read_session_flag(session, "is_playing"):
            return PlaybackState.PLAYING
        if _read_session_flag(session, "is_paused"):
            return PlaybackState.PAUSED
        raise QuestionInterruptError(
            "reading session is neither playing nor paused"
        )

    def _restore_playback(self, attempt: _Attempt) -> None:
        session = attempt.session
        if attempt.original_state is PlaybackState.PLAYING:
            session.resume()
        else:
            # Originally paused: only pause if something changed it meanwhile.
            if not _read_session_flag(session, "is_paused"):
                session.pause()

    def _teardown_attempt(
        self,
        attempt: _Attempt,
        *,
        restore_playback: bool,
    ) -> None:
        first_error: Optional[BaseException] = None
        if self._on_radio_end is not None:
            try:
                self._on_radio_end()
            except BaseException as end_error:
                first_error = end_error
        if restore_playback:
            try:
                self._restore_playback(attempt)
            except BaseException as restore_error:
                if first_error is None:
                    first_error = restore_error
                else:
                    _add_note(
                        first_error,
                        "restoring playback also failed: {!r}".format(restore_error),
                    )
        if first_error is not None:
            raise first_error

    # Explicit event aliases accepting the same signatures as the methods.
    handle_radio_result = finish_listening
    handle_radio_error = fail_listening
