"""Play reviewed, pre-rendered answers from a trusted local content directory."""

from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
import re
import wave

from ..adapters.alsa_output import AlsaPcmOutput
from .question_flow import QuestionFlowStateError


class PreparedAnswerError(RuntimeError):
    """A reviewed recording is missing, ambiguous or invalid."""


class MissingPreparedAnswer(PreparedAnswerError):
    """No recording exists for this exact answer and scope."""


@dataclass(frozen=True)
class PreparedAnswer:
    book_id: str
    edition_id: str
    pack_revision: int
    segment_id: str
    text: str
    voice_id: str
    audio_path: str
    sha256: str

    @property
    def key(self):
        return (self.book_id, self.edition_id, self.pack_revision, self.segment_id, self.text, self.voice_id)


class PreparedAnswerPlayer:
    """Use only records supplied by the caller's verified content manifest.

    The manifest must have been reviewed and authorized before construction.
    Missing audio fails closed. The caller owns the current-session guard.
    """

    def __init__(self, root, records, *, voice_id, is_current,
                 device="plughw:CARD=Device,DEV=0", output_factory=AlsaPcmOutput, before_output=None):
        if not isinstance(voice_id, str) or not voice_id.strip() or not callable(is_current):
            raise ValueError("voice_id and a current-session guard are required")
        self.root = Path(root).resolve()
        self.voice_id = voice_id
        self.is_current = is_current
        self.device = device
        self.output_factory = output_factory
        self.before_output = before_output
        self.records = {}
        for record in records:
            if (not isinstance(record, PreparedAnswer) or type(record.pack_revision) is not int
                    or record.pack_revision < 1 or record.voice_id != voice_id
                    or not all(isinstance(s, str) and s.strip() for s in
                               (record.book_id, record.edition_id, record.segment_id, record.text,
                                record.audio_path, record.sha256))
                    or not re.fullmatch(r"[0-9a-f]{64}", record.sha256)):
                raise ValueError("invalid prepared answer record")
            path = Path(record.audio_path)
            if path.is_absolute() or ".." in path.parts or "\\" in record.audio_path:
                raise ValueError("audio path must be a relative portable path")
            if record.key in self.records:
                raise ValueError("duplicate prepared answer")
            self.records[record.key] = record

    def _load(self, record):
        try:
            path = (self.root / record.audio_path).resolve()
            if not path.is_relative_to(self.root) or not path.is_file() or path.stat().st_size > 40_000_000:
                raise PreparedAnswerError("invalid audio path or size")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != record.sha256:
                raise PreparedAnswerError("audio digest mismatch")
            with wave.open(io.BytesIO(data), "rb") as wav:
                rate, channels, width, frames = (wav.getframerate(), wav.getnchannels(),
                                                  wav.getsampwidth(), wav.getnframes())
                if (wav.getcomptype() != "NONE" or width != 2 or channels not in (1, 2)
                        or not 8000 <= rate <= 96000 or not 0 < frames <= rate * 90):
                    raise PreparedAnswerError("unsupported WAV format")
                pcm = wav.readframes(frames)
                if len(pcm) != frames * channels * width:
                    raise PreparedAnswerError("truncated WAV")
                return rate, channels, pcm
        except (OSError, EOFError, wave.Error) as error:
            raise PreparedAnswerError("could not load prepared audio") from error

    def __call__(self, flow):
        if not flow.is_answered or not isinstance(flow.answer, str):
            raise PreparedAnswerError("an answered flow is required")
        key = (flow.book_id, flow.edition_id, flow.pack_revision, flow.segment_id, flow.answer, self.voice_id)
        record = self.records.get(key)
        if record is None:
            raise MissingPreparedAnswer("no matching reviewed recording")

        def check():
            if not self.is_current(flow):
                raise QuestionFlowStateError("reading context changed during prepared answer playback")

        check()
        rate, channels, pcm = self._load(record)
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
