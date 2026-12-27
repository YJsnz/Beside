"""Bounded energy-based endpoint detection for 16 kHz mono S16_LE PCM.

This detector is a configurable local baseline. It does not identify speakers
or distinguish speech from other loud sounds. Feed the returned PCM to ASR.
"""

from __future__ import annotations

from array import array
from collections import deque
from dataclasses import dataclass
from enum import Enum
import sys


class EndpointState(Enum):
    WAITING = "waiting"
    SPEECH = "speech"
    COMPLETE = "complete"
    NO_SPEECH = "no_speech"
    LIMIT = "limit"


@dataclass(frozen=True)
class EndpointUpdate:
    state: EndpointState
    pcm: bytes = b""

    @property
    def terminal(self) -> bool:
        return self.state in (EndpointState.COMPLETE, EndpointState.NO_SPEECH, EndpointState.LIMIT)


@dataclass(frozen=True)
class EndpointConfig:
    rms_threshold: int = 300
    preroll_ms: int = 200
    min_voice_ms: int = 120
    silence_ms: int = 700
    wait_ms: int = 4000
    max_speech_ms: int = 20000

    def __post_init__(self):
        if type(self.rms_threshold) is not int or not 1 <= self.rms_threshold <= 32768:
            raise ValueError("rms_threshold must be an integer in [1, 32768]")
        durations = (self.preroll_ms, self.min_voice_ms, self.silence_ms,
                     self.wait_ms, self.max_speech_ms)
        if any(type(n) is not int or n < 0 or n % 20 for n in durations):
            raise ValueError("durations must be nonnegative multiples of 20 ms")
        if min(self.min_voice_ms, self.silence_ms, self.wait_ms) <= 0:
            raise ValueError("voice, silence and wait durations must be positive")
        if self.max_speech_ms < self.min_voice_ms or self.preroll_ms + self.max_speech_ms > 30000:
            raise ValueError("speech and preroll must fit the 30 second ASR limit")


class SpeechEndpoint:
    """Consume arbitrary PCM chunks. Create a new instance for each turn.

    Only complete 20 ms frames are classified. The first confirmed voice run
    releases the preroll and subsequent updates contain audio through the
    endpoint. Bytes after a terminal endpoint in the same chunk are discarded.
    """

    FRAME_BYTES = 640

    def __init__(self, config: EndpointConfig = EndpointConfig()):
        self.config = config
        self.state = EndpointState.WAITING
        self._pending = bytearray()
        self._pre = deque(maxlen=(config.preroll_ms + config.min_voice_ms) // 20)
        self._wait = self._voiced = self._speech = self._silent = 0

    def _voiced_frame(self, frame: bytes) -> bool:
        samples = array("h")
        samples.frombytes(frame)
        if sys.byteorder != "little":
            samples.byteswap()
        return sum(v * v for v in samples) >= len(samples) * self.config.rms_threshold ** 2

    def feed(self, pcm: bytes) -> EndpointUpdate:
        if self.state not in (EndpointState.WAITING, EndpointState.SPEECH):
            raise ValueError("endpoint has already finished")
        if not isinstance(pcm, bytes) or len(pcm) % 2:
            raise ValueError("pcm must contain complete S16_LE samples")
        self._pending.extend(pcm)
        output = bytearray()
        pos = 0
        while pos + self.FRAME_BYTES <= len(self._pending):
            frame = bytes(self._pending[pos:pos + self.FRAME_BYTES])
            pos += self.FRAME_BYTES
            voiced = self._voiced_frame(frame)
            if self.state is EndpointState.WAITING:
                self._wait += 1
                self._pre.append(frame)
                self._voiced = self._voiced + 1 if voiced else 0
                if self._voiced * 20 >= self.config.min_voice_ms:
                    self.state = EndpointState.SPEECH
                    self._speech = self._voiced
                    output.extend(b"".join(self._pre))
                    self._pre.clear()
                elif self._wait * 20 >= self.config.wait_ms:
                    self.state = EndpointState.NO_SPEECH
            else:
                output.extend(frame)
                self._speech += 1
                self._silent = 0 if voiced else self._silent + 1
            if self.state is EndpointState.SPEECH:
                if self._silent * 20 >= self.config.silence_ms:
                    self.state = EndpointState.COMPLETE
                elif self._speech * 20 >= self.config.max_speech_ms:
                    self.state = EndpointState.LIMIT
            if self.state not in (EndpointState.WAITING, EndpointState.SPEECH):
                self._pending.clear()
                self._pre.clear()
                return EndpointUpdate(self.state, bytes(output))
        del self._pending[:pos]
        return EndpointUpdate(self.state, bytes(output))

    def finish(self) -> EndpointUpdate:
        """End manually. Preserve a final partial frame only after confirmed voice."""
        if self.state not in (EndpointState.WAITING, EndpointState.SPEECH):
            return EndpointUpdate(self.state)
        pcm = bytes(self._pending) if self.state is EndpointState.SPEECH else b""
        self.state = EndpointState.COMPLETE if self.state is EndpointState.SPEECH else EndpointState.NO_SPEECH
        self._pending.clear()
        self._pre.clear()
        return EndpointUpdate(self.state, pcm)
