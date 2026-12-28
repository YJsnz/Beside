"""Persistent, local-only Chinese TTS client for the Sherpa worker."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import select
import subprocess
import threading
import time

WORKER = Path(__file__).with_name("sherpa_tts_worker.py")


class TtsError(RuntimeError):
    """The local synthesis worker failed or returned an invalid response."""

    def __init__(self, message, *, started=False):
        super().__init__(message)
        self.started = started


@dataclass(frozen=True)
class PcmSpeech:
    sample_rate: int
    pcm: bytes


def split_text(text: str, limit: int = 120) -> tuple[str, ...]:
    """Split bounded text at punctuation where possible without losing content."""
    if not isinstance(text, str) or not text.strip() or len(text) > 600:
        raise ValueError("text must contain 1 to 600 characters")
    if any(ord(c) < 32 and c not in "\n\t\r" for c in text):
        raise ValueError("text contains control characters")
    if type(limit) is not int or not 1 <= limit <= 120:
        raise ValueError("limit must be in [1, 120]")
    parts = []
    remaining = text.strip()
    while remaining:
        if len(remaining) <= limit:
            parts.append(remaining)
            break
        window = remaining[:limit]
        boundaries = [i + 1 for i, c in enumerate(window) if c in "。！？!?；;，,\n"]
        cut = boundaries[-1] if boundaries else limit
        parts.append(remaining[:cut])
        remaining = remaining[cut:]
    return tuple(parts)


def split_spoken_text(text: str) -> tuple[str, ...]:
    """Prefer a short natural first phrase for a prompt response."""
    split_text(text)  # Validate the same input accepted by synthesize.
    remaining = text.strip()
    parts = []
    while len(remaining) > 40:
        window = remaining[:40]
        cuts = [i + 1 for i, c in enumerate(window) if i >= 7 and c in "。！？!?；;，,\n"]
        cut = cuts[0] if cuts else 40
        parts.append(remaining[:cut])
        remaining = remaining[cut:]
    if remaining:
        parts.append(remaining)
    return tuple(parts)


class SherpaTts:
    """One model per worker. Calls are serialized; PCM is never written to disk."""

    def __init__(self, python: str | Path, model_dir: str | Path, *, speaker: int = 10,
                 timeout: float = 90):
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("timeout must be positive and finite")
        root = Path(model_dir).resolve()
        if type(speaker) is not int or not 0 <= speaker < 174:
            raise ValueError("speaker must be in [0, 173]")
        if not all((root / name).is_file() for name in
                   ("model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "date.fst", "number.fst")):
            raise TtsError("AISHELL-3 model files are missing")
        self.timeout = timeout
        self._lock = threading.RLock()
        self._buffer = bytearray()
        self._process = None
        self._python = str(python)
        self._root = root
        self._speaker = speaker
        self._closed = False
        self._start()

    def _start(self):
        if self._closed:
            raise TtsError("TTS worker is closed")
        self._buffer.clear()
        try:
            self._process = subprocess.Popen(
                [self._python, "-B", str(WORKER), str(self._root), str(self._speaker)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            os.set_blocking(self._process.stdin.fileno(), False)
            os.set_blocking(self._process.stdout.fileno(), False)
            header = self._line(time.monotonic() + self.timeout).split()
            if len(header) != 2 or header[0] != "READY" or not header[1].isdigit():
                raise TtsError("worker failed to start")
            rate = int(header[1])
            if not 8000 <= rate <= 96000:
                raise TtsError("invalid sample rate")
            self.sample_rate = rate
        except (OSError, TtsError) as error:
            self._abort()
            raise TtsError("could not start local TTS") from error

    def _begin_request(self):
        if self._closed:
            raise TtsError("TTS worker is closed")
        if self._process is None:
            self._start()
        return self._process

    def _abort(self):
        process, self._process = self._process, None
        self._buffer.clear()
        if process is None:
            return
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdin.close()
        process.stdout.close()

    def _read(self, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TtsError("TTS response timed out")
        fd = self._process.stdout.fileno()
        if not select.select([fd], [], [], remaining)[0]:
            raise TtsError("TTS response timed out")
        data = os.read(fd, 65536)
        if not data:
            raise TtsError("TTS worker closed its output")
        self._buffer.extend(data)

    def _line(self, deadline):
        while b"\n" not in self._buffer:
            if len(self._buffer) > 128:
                raise TtsError("invalid TTS header")
            self._read(deadline)
        line, _, rest = self._buffer.partition(b"\n")
        self._buffer = bytearray(rest)
        if len(line) > 128:
            raise TtsError("invalid TTS header")
        try:
            return line.decode("ascii")
        except UnicodeDecodeError as error:
            raise TtsError("invalid TTS header") from error

    def _send(self, data, deadline):
        fd = self._process.stdin.fileno()
        pending = memoryview(data)
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
                raise TtsError("TTS request timed out")
            try:
                n = os.write(fd, pending)
            except BlockingIOError:
                continue
            if n <= 0:
                raise TtsError("TTS input closed")
            pending = pending[n:]

    def _chunk(self, text, speed):
        if self._process is None:
            raise TtsError("TTS worker is closed")
        deadline = time.monotonic() + self.timeout
        try:
            self._send((json.dumps({"text": text, "speed": speed}, ensure_ascii=True) + "\n").encode(), deadline)
            header = self._line(deadline).split()
            if len(header) != 3 or header[0] != "PCM" or not all(s.isdigit() for s in header[1:]):
                raise TtsError("invalid TTS response")
            rate, size = map(int, header[1:])
            if rate != self.sample_rate or size <= 0 or size % 2 or size > rate * 2 * 45:
                raise TtsError("invalid TTS audio size")
            while len(self._buffer) < size:
                self._read(deadline)
            pcm = bytes(self._buffer[:size])
            del self._buffer[:size]
            return PcmSpeech(rate, pcm)
        except (OSError, TtsError) as error:
            self._abort()
            raise TtsError("local TTS failed") from error

    def synthesize(self, text: str, *, speed: float = 1.0) -> PcmSpeech:
        parts = split_text(text)
        if (isinstance(speed, bool) or not isinstance(speed, (int, float))
                or not math.isfinite(speed) or not 0.7 <= speed <= 1.3):
            raise ValueError("speed must be in [0.7, 1.3]")
        with self._lock:
            self._begin_request()
            chunks = []
            size = 0
            for part in parts:
                chunk = self._chunk(part, speed)
                size += len(chunk.pcm)
                if size > chunk.sample_rate * 2 * 90:
                    raise TtsError("synthesized audio exceeds 90 seconds")
                chunks.append(chunk.pcm)
            return PcmSpeech(self.sample_rate, b"".join(chunks))

    def synthesize_chunks(self, text: str, *, speed: float = 1.0):
        """Yield bounded phrases as soon as the resident worker renders each one."""
        parts = split_spoken_text(text)
        if (isinstance(speed, bool) or not isinstance(speed, (int, float))
                or not math.isfinite(speed) or not 0.7 <= speed <= 1.3):
            raise ValueError("speed must be in [0.7, 1.3]")
        size = 0
        process = None
        for part in parts:
            with self._lock:
                if process is None:
                    process = self._begin_request()
                elif self._process is not process:
                    raise TtsError("TTS worker changed during request")
                chunk = self._chunk(part, speed)
            size += len(chunk.pcm)
            if size > chunk.sample_rate * 2 * 90:
                raise TtsError("synthesized audio exceeds 90 seconds")
            yield chunk

    def close(self):
        with self._lock:
            self._closed = True
            if self._process is None:
                self._buffer.clear()
                return
            try:
                deadline = time.monotonic() + min(self.timeout, 5)
                self._send(b'{"command":"quit"}\n', deadline)
                self._line(deadline)
                self._process.wait(timeout=5)
            except (OSError, TtsError, subprocess.TimeoutExpired):
                pass
            finally:
                self._abort()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
