"""Reuse an exact, authorized narration segment as a spoken answer."""

import io
import wave

from .prepared_answer_player import MissingPreparedAnswer, PreparedAnswerError
from .question_flow import QuestionFlowStateError
from ..adapters.alsa_output import AlsaPcmOutput


class NarrationAnswerPlayer:
    """Play only complete cited segments already available in the reader's pack.

    The reader verifies and frame-slices its installed pack at open time.
    No word boundaries are inferred from a multi-sentence recording.
    """

    def __init__(self, reader, *, voice_id, is_current, device="plughw:CARD=Device,DEV=0",
                 output_factory=AlsaPcmOutput, before_output=None):
        self.reader, self.voice_id, self.is_current = reader, voice_id, is_current
        self.device, self.output_factory = device, output_factory
        self.before_output = before_output

    def __call__(self, flow):
        def check():
            if not self.is_current(flow):
                raise QuestionFlowStateError("reading context changed during narration answer")

        if not flow.is_answered or not isinstance(flow.answer, str):
            raise MissingPreparedAnswer("no answered flow")
        manifest = self.reader.manifest
        if manifest.get("narrationId") != self.voice_id:
            raise PreparedAnswerError("narration voice does not match selected voice")
        check()
        visible = {sid for sid, intervals in self.reader.coverage.items() if intervals}
        visible.add(flow.segment_id)
        cited = {match.segment_id for match in flow.matches
                 if (match.book_id, match.edition_id, match.answer) ==
                    (flow.book_id, flow.edition_id, flow.answer)}
        candidates = [s["segmentId"] for s in manifest["segments"]
                      if s["segmentId"] in visible & cited and s["text"] == flow.answer]
        if not candidates:
            raise MissingPreparedAnswer("no exact visible narration segment")
        data = self.reader.segment_wavs.get(candidates[0])
        if not isinstance(data, bytes):
            raise PreparedAnswerError("narration audio is missing")
        try:
            with wave.open(io.BytesIO(data), "rb") as wav:
                rate, channels, width, frames = (wav.getframerate(), wav.getnchannels(),
                                                  wav.getsampwidth(), wav.getnframes())
                if (wav.getcomptype() != "NONE" or width != 2 or channels not in (1, 2)
                        or not 8000 <= rate <= 192000 or not 0 < frames <= rate * 90):
                    raise PreparedAnswerError("unsupported narration WAV")
                pcm = wav.readframes(frames)
                if len(pcm) != frames * channels * width:
                    raise PreparedAnswerError("truncated narration WAV")
        except (wave.Error, EOFError, OSError) as error:
            raise PreparedAnswerError("invalid narration WAV") from error
        check()
        if self.before_output is not None:
            self.before_output(flow)
            check()
        output = self.output_factory(sample_rate=rate, channels=channels, device=self.device)
        try:
            for offset in range(0, len(pcm), 4096):
                check()
                output.write(pcm[offset:offset + 4096])
            check()
            output.close()
        except BaseException:
            output.abort()
            raise
