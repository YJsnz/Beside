"""Bounded, in-memory S16_LE microphone capture through ALSA arecord.

Capture is a finite utterance, not a streaming ASR interface. The caller owns
the returned bytes and must not persist or transmit them without permission.
"""

from __future__ import annotations

import math
import subprocess
import time
from collections.abc import Callable
from typing import Any


class AlsaCaptureError(RuntimeError):
    """The capture device or arecord failed."""


class CaptureCancelled(AlsaCaptureError):
    """Capture was cancelled; partial audio is discarded."""


class CaptureTimeout(AlsaCaptureError):
    """arecord exceeded the capture deadline."""


class AlsaPcmInput:
    """Capture a bounded utterance without creating an audio file."""

    MAX_SECONDS = 30
    MAX_PCM_BYTES = 32 * 1024 * 1024

    def __init__(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        device: str = "plughw:CARD=Device,DEV=0",
        *,
        process_factory: Callable[..., Any] = subprocess.Popen,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(sample_rate) is not int or not 0 < sample_rate <= 192000:
            raise ValueError("sample_rate must be an integer in [1, 192000]")
        if type(channels) is not int or not 0 < channels <= 8:
            raise ValueError("channels must be an integer in [1, 8]")
        if not isinstance(device, str) or not device.strip() or "\x00" in device:
            raise ValueError("device must be a nonempty ALSA device name")
        self.sample_rate = sample_rate
        self.channels = channels
        self.device = device
        self._factory = process_factory
        self._clock = clock

    @staticmethod
    def _stop(process: Any) -> None:
        if process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
        try:
            process.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.communicate(timeout=1)

    def capture(self, seconds: float = 5.0, *, cancel: Any = None) -> bytes:
        """Return exactly the requested frames, or raise without returning audio.

        An optional threading.Event-like object can cancel the operation. The
        arecord duration is rounded up to seconds and surplus frames are dropped.
        """
        if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                or not math.isfinite(seconds) or not 0 < seconds <= self.MAX_SECONDS):
            raise ValueError(f"seconds must be in (0, {self.MAX_SECONDS}]")
        frames = round(seconds * self.sample_rate)
        if frames < 1:
            raise ValueError("duration must contain at least one frame")
        if math.ceil(seconds) * self.sample_rate * self.channels * 2 > self.MAX_PCM_BYTES:
            raise ValueError("capture exceeds the PCM memory limit")
        if cancel is not None and cancel.is_set():
            raise CaptureCancelled("capture cancelled")
        command = ["arecord", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                   "-r", str(self.sample_rate), "-c", str(self.channels), "-d", str(math.ceil(seconds))]
        try:
            process = self._factory(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as error:
            raise AlsaCaptureError("could not start arecord") from error
        deadline = self._clock() + math.ceil(seconds) + 3.0
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise CaptureCancelled("capture cancelled")
                remaining = deadline - self._clock()
                if remaining <= 0:
                    raise CaptureTimeout("arecord timed out")
                try:
                    pcm, _stderr = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if cancel is not None and cancel.is_set():
                raise CaptureCancelled("capture cancelled")
            if process.returncode != 0:
                raise AlsaCaptureError(f"arecord exited with status {process.returncode}")
            expected = frames * self.channels * 2
            if len(pcm) < expected or len(pcm) % (self.channels * 2):
                raise AlsaCaptureError("arecord returned incomplete PCM frames")
            return pcm[:expected]
        except BaseException:
            self._stop(process)
            raise
