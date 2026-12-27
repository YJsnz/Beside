"""Coordinate streaming recognition with a reading session on one event loop.

The caller owns audio capture and the recognizer's lifetime. All calls must be
serialized on the reading thread. Attempt IDs must accompany every audio chunk
and completion so late callbacks cannot affect a newer session.
"""

from __future__ import annotations

from typing import Callable, Protocol

from .question_interrupt import (
    QuestionInterruptStateMachine,
    QuestionResult,
    QuestionStatus,
    ReadingSession,
)


class StreamingRecognizer(Protocol):
    def start(self) -> None: ...
    def feed(self, pcm: bytes) -> str: ...
    def finish(self) -> str: ...
    def cancel(self) -> None: ...


class VoiceQuestionSession:
    """Pause before recognition, restore playback, and reject stale callbacks.

    Only a final ANSWER_READY result may be passed to the evidence question
    flow. A partial hypothesis is for display only.
    """

    def __init__(self, session: ReadingSession, recognizer: StreamingRecognizer):
        self._recognizer = recognizer
        self._interrupt = QuestionInterruptStateMachine(
            session, on_radio_start=recognizer.start, on_radio_end=recognizer.cancel
        )

    def begin(self) -> QuestionResult:
        """Pause reading and start a recognition turn. Repeated presses are safe."""
        return self._interrupt.press_question_key()

    def _matches(self, attempt_id: int) -> bool:
        return (type(attempt_id) is int and self._interrupt.attempt_id is not None
                and self._interrupt.attempt_id == attempt_id)

    def feed(self, attempt_id: int, pcm: bytes, *,
             before_restore: Callable[[], None] | None = None) -> str | None:
        """Return a cumulative candidate, or None for a stale chunk."""
        if not self._matches(attempt_id):
            return None
        try:
            return self._recognizer.feed(pcm)
        except Exception as error:
            if before_restore is not None:
                try:
                    before_restore()
                except Exception as cleanup_error:
                    if hasattr(error, "add_note"):
                        error.add_note(f"capture cleanup failed: {cleanup_error!r}")
            self._interrupt.fail_listening(error, attempt_id=attempt_id)

    def finish(self, attempt_id: int) -> QuestionResult:
        if not self._matches(attempt_id):
            return QuestionResult(QuestionStatus.IGNORED, attempt_id=attempt_id)
        try:
            text = self._recognizer.finish()
        except Exception as error:
            self._interrupt.fail_listening(error, attempt_id=attempt_id)
        return self._interrupt.finish_listening(text, attempt_id=attempt_id)

    def cancel(self, attempt_id: int) -> QuestionResult:
        if not self._matches(attempt_id):
            return QuestionResult(QuestionStatus.IGNORED, attempt_id=attempt_id)
        return self._interrupt.cancel()

    def finish_empty(self, attempt_id: int) -> QuestionResult:
        """End a no-speech turn without asking the recognizer for text."""
        if not self._matches(attempt_id):
            return QuestionResult(QuestionStatus.IGNORED, attempt_id=attempt_id)
        return self._interrupt.finish_listening(None, attempt_id=attempt_id)

    def switch_book(self, session: ReadingSession) -> QuestionResult:
        """Discard the old turn without resuming the old book."""
        if session is None:
            raise ValueError("a new reading session is required")
        return self._interrupt.switch_book(session)

    def exit_session(self) -> QuestionResult:
        return self._interrupt.exit_session()
