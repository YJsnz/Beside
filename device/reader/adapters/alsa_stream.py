"""Linux ALSA microphone chunks, kept in memory and closed on early exit."""

from __future__ import annotations

import math
import os
import select
import subprocess
import time
from collections.abc import Callable, Iterator
from typing import Any

from .alsa_input import AlsaCaptureError, CaptureCancelled, CaptureTimeout


class AlsaStreamingInput:
    """Yield 100 ms blocks of 16 kHz mono S16_LE audio until closed.

    The consumer must close the iterator on early exit. No audio files are
    created. A stalled or failed device raises instead of returning silence.
    """

    BLOCK_BYTES = 3200

    def __init__(self, device: str = "plughw:CARD=Device,DEV=0", *,
                 stall_timeout: float = 3.0,
                 process_factory: Callable[..., Any] = subprocess.Popen):
        if not isinstance(device, str) or not device.strip() or "\x00" in device:
            raise ValueError("device must be a nonempty ALSA device name")
        if (isinstance(stall_timeout, bool) or not isinstance(stall_timeout, (int, float))
                or not math.isfinite(stall_timeout) or stall_timeout <= 0):
            raise ValueError("stall_timeout must be positive and finite")
        self.device = device
        self.stall_timeout = stall_timeout
        self._factory = process_factory

    @staticmethod
    def _stop(process):
        try:
            if process.poll() is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                process.wait(timeout=1)
        finally:
            process.stdout.close()

    def chunks(self, *, cancel=None) -> Iterator[bytes]:
        if cancel is not None and cancel.is_set():
            raise CaptureCancelled("capture cancelled")
        command = ["arecord", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                   "-r", "16000", "-c", "1"]
        try:
            process = self._factory(command, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as error:
            raise AlsaCaptureError("could not start arecord") from error
        try:
            fd = process.stdout.fileno()
            pending = bytearray()
            deadline = time.monotonic() + self.stall_timeout
            while True:
                if cancel is not None and cancel.is_set():
                    raise CaptureCancelled("capture cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CaptureTimeout("arecord stopped producing audio")
                if not select.select([fd], [], [], min(0.1, remaining))[0]:
                    continue
                data = os.read(fd, self.BLOCK_BYTES - len(pending))
                if not data:
                    raise AlsaCaptureError("arecord closed its output")
                deadline = time.monotonic() + self.stall_timeout
                pending.extend(data)
                if len(pending) == self.BLOCK_BYTES:
                    yield bytes(pending)
                    pending.clear()
        finally:
            self._stop(process)
