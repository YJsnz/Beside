"""Play an approved evidence answer through local TTS while its reader is current."""

from ..adapters.alsa_output import AlsaPcmOutput
from .question_flow import (
    QuestionFlowStateError,
    _assert_state_unchanged,
    _capture_reader_state,
)


def current_answer_guard(reader):
    """Capture the current reading context before starting a spoken turn."""
    snapshot = _capture_reader_state(reader)

    def current(flow):
        if (flow.child_id, flow.book_id, flow.edition_id, flow.pack_revision,
                flow.session_id, flow.segment_id) != (
                snapshot.child_id, snapshot.book_id, snapshot.edition_id,
                snapshot.pack_revision, snapshot.session_id, snapshot.current_segment_id):
            return False
        try:
            _assert_state_unchanged(reader, snapshot)
        except QuestionFlowStateError:
            return False
        return True

    return current


class TtsAnswerPlayer:
    """Synchronous callback for handle_spoken_question. Caller owns the TTS worker."""

    def __init__(self, tts, *, is_current, device="plughw:CARD=Device,DEV=0",
                 output_factory=AlsaPcmOutput):
        if not callable(is_current):
            raise TypeError("is_current must be callable")
        self.tts = tts
        self.is_current = is_current
        self.device = device
        self.output_factory = output_factory

    def __call__(self, flow):
        if not flow.is_answered or not isinstance(flow.answer, str) or not flow.answer.strip():
            raise ValueError("an answered flow with nonempty text is required")

        def check():
            if not self.is_current(flow):
                raise QuestionFlowStateError("reading context changed before answer playback completed")

        check()
        speech = self.tts.synthesize(flow.answer)
        check()
        output = self.output_factory(sample_rate=speech.sample_rate, channels=1, device=self.device)
        try:
            for offset in range(0, len(speech.pcm), 4096):
                check()
                output.write(speech.pcm[offset:offset + 4096])
            check()
            output.close()
        except BaseException:
            output.abort()
            raise
