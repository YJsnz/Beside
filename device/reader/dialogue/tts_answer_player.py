"""Play an approved evidence answer through local TTS while its reader is current."""

from contextlib import closing
from dataclasses import dataclass
import time

from ..adapters.alsa_output import AlsaPcmOutput
from ..speech.sherpa_tts import TtsError
from .question_flow import (
    QuestionFlowStateError,
    _assert_state_unchanged,
    _capture_reader_state,
)


@dataclass(frozen=True)
class AnswerPlaybackTiming:
    first_write_ms: int
    total_ms: int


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
                 output_factory=AlsaPcmOutput, before_output=None):
        if not callable(is_current):
            raise TypeError("is_current must be callable")
        self.tts = tts
        self.is_current = is_current
        self.device = device
        self.output_factory = output_factory
        self.before_output = before_output

    def __call__(self, flow):
        if not flow.is_answered or not isinstance(flow.answer, str) or not flow.answer.strip():
            raise ValueError("an answered flow with nonempty text is required")

        def check():
            if not self.is_current(flow):
                raise QuestionFlowStateError("reading context changed before answer playback completed")

        def chunks():
            if callable(getattr(type(self.tts), "synthesize_chunks", None)):
                yield from self.tts.synthesize_chunks(flow.answer)
            else:
                yield self.tts.synthesize(flow.answer)

        started = time.monotonic()
        output = None
        rate = None
        first_write = None
        try:
            with closing(chunks()) as stream:
                while True:
                    check()
                    try:
                        speech = next(stream)
                    except StopIteration:
                        break
                    check()
                    if not speech.pcm:
                        continue
                    if output is None:
                        if self.before_output is not None:
                            self.before_output(flow)
                            check()
                        rate = speech.sample_rate
                        output = self.output_factory(sample_rate=rate, channels=1, device=self.device)
                    if speech.sample_rate != rate:
                        raise ValueError("inconsistent speech sample rate")
                    for offset in range(0, len(speech.pcm), 4096):
                        check()
                        output.write(speech.pcm[offset:offset + 4096])
                        if first_write is None:
                            first_write = time.monotonic()
                check()
                if output is None or first_write is None:
                    raise TtsError("empty synthesized speech")
                output.close()
        except TtsError as error:
            if output is not None:
                output.abort()
            raise TtsError(str(error), started=first_write is not None or error.started) from error
        except BaseException:
            if output is not None:
                output.abort()
            raise
        return AnswerPlaybackTiming(round((first_write - started) * 1000),
                                    round((time.monotonic() - started) * 1000))
