"""Connect a bounded spoken turn to the existing evidence question flow."""

from __future__ import annotations

from dataclasses import dataclass, replace
import inspect

from ..session.question_interrupt import QuestionStatus
from ..session.voice_capture import VoiceCaptureResult, listen_for_question
from ..session.voice_question import VoiceQuestionSession
from ..speech.endpoint import EndpointState, SpeechEndpoint
from ..speech.sherpa_tts import TtsError
from .question_flow import (
    QuestionFlowResult,
    QuestionFlowStateError,
    _assert_state_unchanged,
    _capture_reader_state,
    _verify_upload_binding,
    coerce_upload_binding,
    handle_reading_question,
)
from .evidence import RetrievalStatus
from .prepared_answer_player import MissingPreparedAnswer
from ..sync.https_client import ReadingSyncError


@dataclass(frozen=True)
class SpokenQuestionResult:
    capture: VoiceCaptureResult
    flow: QuestionFlowResult | None
    playback_status: str = "not_requested"


class _BoundReadingSession:
    """Avoid resuming a reader whose identity changed during capture."""

    def __init__(self, reader, snapshot, *, hold_resume=False):
        self.reader, self.snapshot = reader, snapshot
        self.hold_resume = hold_resume
        self.resume_requested = False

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
        if self.hold_resume:
            self.resume_requested = True
        else:
            self.reader.resume()

    def release(self):
        if self.resume_requested:
            self.resume_requested = False
            try:
                _assert_state_unchanged(self.reader, self.snapshot)
            except QuestionFlowStateError:
                return
            self.reader.resume()


def handle_spoken_question(reader, recognizer, microphone, *, event_id, pending_store,
                           upload_binding, knowledge_entries, cancel=None,
                           endpoint_factory=SpeechEndpoint, on_partial=None,
                           play_answer=None, dynamic_client=None) -> SpokenQuestionResult:
    """Capture on the reading thread and submit only a complete, current turn.

    The caller owns the recognizer and supplies trusted upload context. This
    function never uploads audio. If supplied, play_answer receives an answered
    flow and must return only after its audio has drained. The body stays paused
    until then. A limit or empty turn returns without querying or enqueueing.
    """
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id must be a nonempty string")
    if play_answer is not None and not callable(play_answer):
        raise TypeError("play_answer must be callable")
    if getattr(reader, "is_question_active", False):
        raise QuestionFlowStateError("a scheduled question is already active")
    snapshot = _capture_reader_state(reader)
    binding = coerce_upload_binding(upload_binding)
    _verify_upload_binding(binding, snapshot)
    bound_session = _BoundReadingSession(reader, snapshot,
                                         hold_resume=play_answer is not None or dynamic_client is not None)
    try:
        capture = listen_for_question(VoiceQuestionSession(bound_session, recognizer), microphone,
                                     cancel=cancel, endpoint_factory=endpoint_factory,
                                     on_partial=on_partial)
        _assert_state_unchanged(reader, snapshot)
        if (capture.endpoint is not EndpointState.COMPLETE
                or capture.question.status is not QuestionStatus.ANSWER_READY):
            return SpokenQuestionResult(capture, None)
        record_question = getattr(reader, "record_child_question", None)
        if callable(record_question):
            record_question(event_id)
        flow = handle_reading_question(reader, event_id=event_id, question=capture.question.text,
                                      pending_store=pending_store, upload_binding=binding,
                                      knowledge_entries=knowledge_entries, spoken=True,
                                      defer_pending=dynamic_client is not None)
        if flow.is_pending and dynamic_client is not None:
            try:
                dynamic = dynamic_client.ask(reader, binding, capture.question.text)
            except ReadingSyncError:
                dynamic = None
            _assert_state_unchanged(reader, snapshot)
            if dynamic is not None and dynamic.retrieval is not None:
                flow = replace(flow, status=RetrievalStatus.ANSWERED, retrieval=dynamic.retrieval, dynamic_voice=dynamic.voice)
            else:
                flow = handle_reading_question(reader, event_id=event_id, question=capture.question.text,
                    pending_store=pending_store, upload_binding=binding, knowledge_entries=knowledge_entries, spoken=True)
        playback_status = "not_requested"
        if play_answer is not None and flow.is_answered:
            _assert_state_unchanged(reader, snapshot)
            try:
                playback = play_answer(flow)
            except MissingPreparedAnswer:
                _assert_state_unchanged(reader, snapshot)
                return SpokenQuestionResult(capture, flow, "unavailable")
            except TtsError as error:
                _assert_state_unchanged(reader, snapshot)
                return SpokenQuestionResult(capture, flow, "interrupted" if error.started else "unavailable")
            if inspect.isawaitable(playback):
                if inspect.iscoroutine(playback):
                    playback.close()
                raise TypeError("play_answer must drain audio synchronously")
            _assert_state_unchanged(reader, snapshot)
            playback_status = "played"
        return SpokenQuestionResult(capture, flow, playback_status)
    finally:
        bound_session.release()
