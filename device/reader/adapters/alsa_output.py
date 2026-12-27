"""Synchronous S16_LE PCM output through ALSA's aplay executable.

Pause drains and closes the device. Resume opens a fresh stream. The sink
accepts bytes into aplay's pipe, so accepted frames are not a measurement of
the exact instant sound reaches the speaker. Call pause/resume alongside the
playback controller's corresponding state changes.
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Callable
from typing import Any


class AlsaOutputError(RuntimeError):
    """The output device or its aplay process failed."""


class AlsaPcmOutput:
    """A whole-chunk PCM sink. Use close() or a context manager when finished."""

    def __init__(
        self,
        sample_rate: int = 22050,
        channels: int = 1,
        device: str = "plughw:CARD=Device,DEV=0",
        *,
        process_factory: Callable[..., Any] = subprocess.Popen,
        stop_timeout: float = 10.0,
    ) -> None:
        for name, value in (("sample_rate", sample_rate), ("channels", channels)):
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if not isinstance(device, str) or not device.strip() or "\x00" in device:
            raise ValueError("device must be a nonempty ALSA device name")
        if isinstance(stop_timeout, bool) or not isinstance(stop_timeout, (int, float)) or not math.isfinite(stop_timeout) or stop_timeout <= 0:
            raise ValueError("stop_timeout must be positive")
        self._command = ["aplay", "-q", "-D", device, "-t", "raw", "-f", "S16_LE", "-r", str(sample_rate), "-c", str(channels)]
        self._frame_bytes = 2 * channels
        self._factory = process_factory
        self._timeout = stop_timeout
        self._process: Any = None
        self._paused = False
        self._closed = False
        self._failed = False
        self.bytes_written = 0
        self.chunks = 0
        self._sample_rate = sample_rate
        self._channels = channels

    def validate_format(self, sample_rate: int, channels: int, sample_width: int) -> None:
        if (sample_rate, channels, sample_width) != (self._sample_rate, self._channels, 2):
            raise ValueError("WAV format does not match the ALSA S16_LE output configuration")

    def _open(self) -> None:
        try:
            self._process = self._factory(self._command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, bufsize=0)
        except OSError as error:
            self._failed = True
            raise AlsaOutputError("could not start aplay") from error

    def _abort(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
        except OSError:
            pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=self._timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def _drain(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
            code = process.wait(timeout=self._timeout)
            if code != 0:
                raise AlsaOutputError(f"aplay exited with status {code}")
        except (OSError, subprocess.TimeoutExpired, AlsaOutputError) as error:
            self._failed = True
            self._process = process
            self._abort()
            if isinstance(error, AlsaOutputError):
                raise
            raise AlsaOutputError("could not drain aplay") from error

    def write(self, pcm: bytes) -> int:
        if self._closed or self._failed or self._paused:
            raise AlsaOutputError("output is closed, failed or paused")
        if not isinstance(pcm, bytes) or len(pcm) % self._frame_bytes:
            raise ValueError("pcm must contain whole S16_LE frames")
        if not pcm:
            return 0
        if self._process is None:
            self._open()
        process = self._process
        try:
            code = process.poll()
            if code is not None:
                raise AlsaOutputError(f"aplay exited with status {code}")
            remaining = memoryview(pcm)
            while remaining:
                count = process.stdin.write(remaining)
                if type(count) is not int or count <= 0 or count > len(remaining):
                    raise AlsaOutputError("aplay pipe did not accept the complete chunk")
                remaining = remaining[count:]
            process.stdin.flush()
        except (OSError, AlsaOutputError) as error:
            self._failed = True
            self._abort()
            if isinstance(error, AlsaOutputError):
                raise
            raise AlsaOutputError("could not write to aplay") from error
        self.bytes_written += len(pcm)
        self.chunks += 1
        return len(pcm)

    def pause(self) -> None:
        if self._closed or self._failed:
            raise AlsaOutputError("output is closed or failed")
        if not self._paused:
            self._drain()
            self._paused = True

    def resume(self) -> None:
        if self._closed or self._failed:
            raise AlsaOutputError("output is closed or failed")
        if self._paused:
            self._open()
            self._paused = False

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._drain()

    def abort(self) -> None:
        """Discard queued audio and close the output without draining."""
        if not self._closed:
            self._closed = True
            self._abort()

    # Optional navigation lifecycle protocol. The caller owns final close().
    pause_output = pause
    resume_output = resume

    def __enter__(self) -> AlsaPcmOutput:
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()
