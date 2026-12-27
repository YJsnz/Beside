"""Connect a bounded spoken turn to the existing evidence question flow."""

from __future__ import annotations

from dataclasses import dataclass

from ..session.question_interrupt import QuestionStatus
from ..session.voice_capture import VoiceCaptureResult, listen_for_question
from ..session.voice_question import VoiceQuestionSession
from ..speech.endpoint import EndpointState, SpeechEndpoint
from .question_flow import (
    QuestionFlowResult,
    QuestionFlowStateError,
    _assert_state_unchanged,
    _capture_reader_state,
    _verify_upload_binding,
    coerce_upload_binding,
    handle_reading_question,
)


@dataclass(frozen=True)
class SpokenQuestionResult:
    capture: VoiceCaptureResult
    flow: QuestionFlowResult | None


class _BoundReadingSession:
    """Avoid resuming a reader whose identity changed during capture."""

    def __init__(self, reader, snapshot):
        self.reader, self.snapshot = reader, snapshot

    @property
    def is_playing(self):
        return self.reader.is_playing

    @property
    def is_paused(self):
        return self.reader.is_paused

    def pause(self):
        _assert_state_unchanged(self.reader, self.snapshot)
        self.reader.pause()

    def resume(self):
        _assert_state_unchanged(self.reader, self.snapshot)
        self.reader.resume()


def handle_spoken_question(reader, recognizer, microphone, *, event_id, pending_store,
                           upload_binding, knowledge_entries, cancel=None,
                           endpoint_factory=SpeechEndpoint, on_partial=None) -> SpokenQuestionResult:
    """Capture on the reading thread and submit only a complete, current turn.

    The caller owns the recognizer and supplies trusted upload context. This
    function never uploads audio or plays the answer. A limit or empty turn
    returns without querying or enqueueing.
    """
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id must be a nonempty string")
    if getattr(reader, "is_question_active", False):
        raise QuestionFlowStateError("a scheduled question is already active")
    snapshot = _capture_reader_state(reader)
    binding = coerce_upload_binding(upload_binding)
    _verify_upload_binding(binding, snapshot)
    bound_session = _BoundReadingSession(reader, snapshot)
    capture = listen_for_question(VoiceQuestionSession(bound_session, recognizer), microphone,
                                 cancel=cancel, endpoint_factory=endpoint_factory,
                                 on_partial=on_partial)
    _assert_state_unchanged(reader, snapshot)
    if (capture.endpoint is not EndpointState.COMPLETE
            or capture.question.status is not QuestionStatus.ANSWER_READY):
        return SpokenQuestionResult(capture, None)
    flow = handle_reading_question(reader, event_id=event_id, question=capture.question.text,
                                  pending_store=pending_store, upload_binding=binding,
                                  knowledge_entries=knowledge_entries)
    return SpokenQuestionResult(capture, flow)
