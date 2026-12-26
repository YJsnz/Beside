"""Offline spoken speed prompts for :class:`NavigationController`.

``SpeedPromptPlayer`` is a callable speed callback.  It accepts a playback
speed level, validates it with :func:`playback.normalize_speed`, loads the
matching bundled PCM WAV prompt, validates the WAV before output, and hands
the WAV bytes to the injected ``play_wav(bytes)`` function unchanged.  All
failures (invalid speed, unreadable/invalid prompt resource, or an error raised
by ``play_wav``) propagate to the caller; nothing is swallowed.

The four prompt files are local, read-only resources stored next to this
module in ``prompts/``.  The callback performs no network, hardware, or audio
device access itself.
"""

from __future__ import annotations

import io
import os
import wave
from pathlib import Path
from typing import Callable

from .playback import InvalidWavError, normalize_speed

__all__ = [
    "PROMPTS_DIR",
    "PROMPT_FILES",
    "SPEED_PROMPT_FILES",
    "SpeedPromptPlayer",
]

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

PROMPT_FILES: dict[float, str] = {
    0.75: "speed_075.wav",
    1.0: "speed_100.wav",
    1.25: "speed_125.wav",
    1.5: "speed_150.wav",
}
SPEED_PROMPT_FILES = PROMPT_FILES


def _validate_prompt_wav(data: bytes, path: Path) -> None:
    """Validate that ``data`` is a non-empty, uncompressed PCM WAV."""
    if not data:
        raise InvalidWavError(f"prompt WAV is empty: {path}")
    try:
        with wave.open(io.BytesIO(data), "rb") as wav_file:
            if wav_file.getcomptype() != "NONE":
                raise InvalidWavError(
                    f"prompt WAV must be uncompressed PCM: {path}"
                )
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            frame_rate = wav_file.getframerate()
            total_frames = wav_file.getnframes()
            if channels <= 0 or sample_width <= 0 or frame_rate <= 0:
                raise InvalidWavError(
                    "prompt WAV header must have positive channels, sample "
                    f"width, and frame rate: {path}"
                )
            if total_frames <= 0:
                raise InvalidWavError(
                    f"prompt WAV contains no audio frames: {path}"
                )
            expected_bytes = total_frames * channels * sample_width
            pcm = wav_file.readframes(total_frames)
    except InvalidWavError:
        raise
    except (wave.Error, EOFError, OSError, OverflowError) as exc:
        raise InvalidWavError(f"invalid PCM WAV resource {path}: {exc}") from exc

    if len(pcm) != expected_bytes:
        raise InvalidWavError(
            "prompt WAV PCM data is truncated: header declares "
            f"{expected_bytes} bytes but {len(pcm)} bytes are available: "
            f"{path}"
        )


class SpeedPromptPlayer:
    """Load and play a bundled speed prompt through an injected sink.

    ``play_wav`` is called with the raw WAV file bytes for every accepted
    speed.  ``prompts_dir`` defaults to :data:`PROMPTS_DIR`; an explicit
    directory may be supplied for tests or alternate prompt packs.
    """

    def __init__(
        self,
        play_wav: Callable[[bytes], object],
        prompts_dir: object = None,
        *,
        prompt_dir: object = None,
        directory: object = None,
        prompts_path: object = None,
    ) -> None:
        if not callable(play_wav):
            raise TypeError("play_wav must be callable")
        self._play_wav = play_wav

        candidates = [
            value
            for value in (prompts_dir, prompt_dir, directory, prompts_path)
            if value is not None
        ]
        if not candidates:
            selected: object = PROMPTS_DIR
        else:
            selected = candidates[0]
            selected_path = self._coerce_directory(selected)
            for candidate in candidates[1:]:
                if self._coerce_directory(candidate) != selected_path:
                    raise ValueError("conflicting prompt directory arguments")
            selected = selected_path
        self._prompts_dir = self._coerce_directory(selected)

    @staticmethod
    def _coerce_directory(value: object) -> Path:
        if not isinstance(value, (str, os.PathLike)):
            raise TypeError(
                "prompts directory must be a string or path-like object"
            )
        raw = os.fspath(value)
        if isinstance(raw, bytes):
            raw = os.fsdecode(raw)
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("prompts directory must be a non-empty path")
        return Path(raw)

    @property
    def play_wav(self) -> Callable[[bytes], object]:
        """The injected WAV output function."""
        return self._play_wav

    @property
    def prompts_dir(self) -> Path:
        """Directory containing the local speed prompt WAV files."""
        return self._prompts_dir

    def __call__(self, speed: object) -> object:
        """Play the prompt for ``speed``; return ``play_wav``'s result."""
        normalized = normalize_speed(speed)
        filename = PROMPT_FILES[normalized]
        path = self._prompts_dir / filename
        data = path.read_bytes()
        _validate_prompt_wav(data, path)
        return self._play_wav(data)
