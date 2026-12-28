"""Compose an authorized offline reader with an owned ALSA narration output."""

import hashlib
import json
from pathlib import Path
import uuid

from .adapters.alsa_output import AlsaPcmOutput
from .session.offline_reader import OfflineReader


class NarrationOutput:
    """Validate the entire pack's PCM format before opening the audio device."""

    def __init__(self, device, output_factory=AlsaPcmOutput):
        self.device, self.output_factory = device, output_factory
        self.output = None
        self.format = None

    def validate_format(self, sample_rate, channels, sample_width):
        fmt = (sample_rate, channels, sample_width)
        if sample_width != 2 or (self.format is not None and self.format != fmt):
            raise ValueError("narration segments must share an S16_LE format")
        if self.output is None:
            self.output = self.output_factory(sample_rate=sample_rate, channels=channels, device=self.device)
            self.format = fmt

    def write(self, pcm):
        if self.output is None:
            raise RuntimeError("narration output has not been configured")
        return self.output.write(pcm)

    def pause_output(self):
        if self.output is not None:
            self.output.pause()

    def resume_output(self):
        if self.output is not None:
            self.output.resume()

    def close(self):
        if self.output is not None:
            self.output.close()

    def abort(self):
        if self.output is not None:
            self.output.abort()


def play_source_prompt(tts, text, *, device, output_factory=AlsaPcmOutput):
    """Play a short source-selection prompt with the configured local voice."""
    speech = tts.synthesize(text)
    if not speech.pcm:
        raise ValueError("empty source prompt")
    output = output_factory(sample_rate=speech.sample_rate, channels=1, device=device)
    try:
        for offset in range(0, len(speech.pcm), 4096):
            output.write(speech.pcm[offset:offset + 4096])
        output.close()
    except BaseException:
        output.abort()
        raise


def play_practice_clip(pcm, *, device, output_factory=AlsaPcmOutput):
    """Play validated mono 16 kHz PCM through the owned output."""
    output = output_factory(sample_rate=16000, channels=1, device=device)
    try:
        for offset in range(0, len(pcm), 4096):
            output.write(pcm[offset:offset + 4096])
        output.close()
    except BaseException:
        output.abort()
        raise


class AlsaOfflineReader(OfflineReader):
    """Own the narration sink for exactly the lifetime of this reader."""

    def __init__(self, *, device, output_factory=AlsaPcmOutput, **kwargs):
        self.narration_output = NarrationOutput(device, output_factory)
        try:
            super().__init__(sink=self.narration_output, **kwargs)
        except BaseException:
            self.narration_output.abort()
            raise

    def close(self):
        try:
            super().close()
        except BaseException:
            self.narration_output.abort()
            raise
        else:
            self.narration_output.close()

    def drain_narration(self):
        """Wait for the sentence to leave ALSA before opening follow capture."""
        self.narration_output.pause_output()
        self.narration_output.resume_output()


def make_alsa_reader_factory(*, library_root, sqlite_path, device="plughw:CARD=Device,DEV=0",
                             output_factory=AlsaPcmOutput, chunk_frames=1024):
    """Return a ReaderRuntime factory; the caller must authorize each binding."""

    def open_reader(binding, *, selected_segment_ids=()):
        progress_path = sqlite_path
        if binding.assignment_id is not None or binding.family_delivery_id is not None:
            # ProgressStore keys by child/book/edition. Separate task files keep
            # independent source checkpoints while preserving existing free progress.
            scope = json.dumps([binding.child_id, binding.profile_id, binding.pack_id,
                                binding.assignment_id, binding.family_delivery_id],
                               separators=(",", ":")).encode("utf-8")
            path = Path(sqlite_path)
            digest = hashlib.sha256(scope).hexdigest()
            progress_path = path.with_name(f"{path.stem}-{digest}{path.suffix}")
        return AlsaOfflineReader(library_root=library_root, sqlite_path=progress_path,
            book_id=binding.book_id, edition_id=binding.edition_id, pack_revision=binding.pack_revision,
            child_id=binding.child_id, session_id=uuid.uuid4().hex, device=device,
            output_factory=output_factory, chunk_frames=chunk_frames, selected_segment_ids=selected_segment_ids)

    return open_reader
