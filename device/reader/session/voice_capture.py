"""Run one bounded microphone question turn on the reading thread."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from typing import Callable

from ..adapters.alsa_input import AlsaCaptureError, CaptureCancelled
from ..speech.endpoint import EndpointState, SpeechEndpoint
from .question_interrupt import QuestionResult, QuestionStatus
from .voice_question import VoiceQuestionSession


@dataclass(frozen=True)
class VoiceCaptureResult:
    question: QuestionResult
    endpoint: EndpointState


def listen_for_question(voice: VoiceQuestionSession, microphone, *, cancel=None,
                        endpoint_factory: Callable = SpeechEndpoint,
                        on_partial: Callable[[str], None] | None = None) -> VoiceCaptureResult:
    """Pause, capture until endpoint, close the microphone, then restore playback.

    Cancellation and capture failures propagate after cleanup. A LIMIT result
    may be truncated and should be reviewed by the caller before submission.
    """
    endpoint = endpoint_factory()
    turn = voice.begin()
    if turn.status is not QuestionStatus.LISTENING:
        raise AlsaCaptureError("could not begin voice question")
    attempt_id = turn.attempt_id
    try:
        with closing(microphone.chunks(cancel=cancel)) as chunks:
            for chunk in chunks:
                update = endpoint.feed(chunk)
                if update.pcm:
                    text = voice.feed(attempt_id, update.pcm, before_restore=chunks.close)
                    if text and on_partial is not None:
                        on_partial(text)
                if update.terminal:
                    break
            else:
                raise AlsaCaptureError("microphone ended before the endpoint")
        if cancel is not None and cancel.is_set():
            raise CaptureCancelled("capture cancelled")
        if update.state is EndpointState.NO_SPEECH:
            result = voice.finish_empty(attempt_id)
        else:
            result = voice.finish(attempt_id)
        return VoiceCaptureResult(result, update.state)
    except BaseException as error:
        try:
            voice.cancel(attempt_id)
        except BaseException as cleanup_error:
            if hasattr(error, "add_note"):
                error.add_note(f"voice cleanup failed: {cleanup_error!r}")
        raise
