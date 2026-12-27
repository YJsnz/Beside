"""Persistent Linux RKNN Zipformer worker. Calls on one instance are serialized."""

from __future__ import annotations

import math
import os
from pathlib import Path
import select
import subprocess
import threading
import time

from .zipformer import ZipformerError


class ZipformerStream:
    """Start once, then start/feed/finish or cancel each 16 kHz mono utterance.

    feed returns the latest cumulative hypothesis. finish returns the final
    hypothesis. The worker is closed on protocol errors and timeouts.
    """

    def __init__(self, root: str | Path, *, timeout: float = 30.0):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        self.root = Path(root).resolve()
        self.timeout = timeout
        self._lock = threading.RLock()
        self._active = False
        self._samples = 0
        self._buffer = bytearray()
        self._process = None
        models = [self.root / "model" / f"{name}-epoch-99-avg-1.rknn"
                  for name in ("encoder", "decoder", "joiner")]
        executable = self.root / "rknn_zipformer_stream"
        if not all(p.is_file() for p in (executable, *models, self.root / "model/vocab.txt")):
            raise ZipformerError("Zipformer stream executable or model files are missing")
        try:
            self._process = subprocess.Popen([str(executable), *(str(p) for p in models)],
                cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0)
            os.set_blocking(self._process.stdin.fileno(), False)
            os.set_blocking(self._process.stdout.fileno(), False)
            if self._readline(time.monotonic() + self.timeout) != "READY":
                raise ZipformerError("Zipformer worker did not become ready")
        except (OSError, ZipformerError) as error:
            self._abort()
            raise ZipformerError("could not start Zipformer stream") from error

    def _abort(self):
        process, self._process = self._process, None
        self._active = False
        if process is None:
            return
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdin.close()
        process.stdout.close()

    def _readline(self, deadline):
        while b"\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ZipformerError("Zipformer response timed out")
            fd = self._process.stdout.fileno()
            if not select.select([fd], [], [], remaining)[0]:
                raise ZipformerError("Zipformer response timed out")
            chunk = os.read(fd, 4096)
            if not chunk:
                raise ZipformerError("Zipformer worker closed its output")
            self._buffer.extend(chunk)
            if len(self._buffer) > 131072:
                raise ZipformerError("Zipformer response is too large")
        line, _, tail = self._buffer.partition(b"\n")
        self._buffer = bytearray(tail)
        try:
            return line.decode("ascii")
        except UnicodeDecodeError as error:
            raise ZipformerError("invalid Zipformer response") from error

    def _request(self, data: bytes, expected: str):
        if self._process is None:
            raise ZipformerError("Zipformer stream is closed")
        deadline = time.monotonic() + self.timeout
        try:
            fd = self._process.stdin.fileno()
            remaining_data = memoryview(data)
            while remaining_data:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
                    raise ZipformerError("Zipformer request timed out")
                try:
                    n = os.write(fd, remaining_data)
                except BlockingIOError:
                    continue
                if n <= 0:
                    raise ZipformerError("Zipformer input closed")
                remaining_data = remaining_data[n:]
            line = self._readline(deadline)
            if line == expected and expected not in ("PARTIAL", "FINAL"):
                return ""
            if expected in ("PARTIAL", "FINAL") and line.startswith(expected + " "):
                try:
                    return bytes.fromhex(line[len(expected) + 1:]).decode("utf-8")
                except (ValueError, UnicodeDecodeError) as error:
                    raise ZipformerError("invalid Zipformer text") from error
            raise ZipformerError("unexpected Zipformer response")
        except (OSError, ZipformerError) as error:
            self._abort()
            raise ZipformerError("Zipformer stream failed") from error

    def start(self):
        with self._lock:
            if self._active:
                raise ValueError("an utterance is already active")
            self._request(b"START\n", "STARTED")
            self._active = True
            self._samples = 0

    def feed(self, pcm: bytes) -> str:
        with self._lock:
            if not self._active:
                raise ValueError("start an utterance first")
            if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2:
                raise ValueError("pcm must contain complete mono S16_LE frames")
            if self._samples + len(pcm) // 2 > 16000 * 30:
                raise ValueError("utterance exceeds 30 seconds")
            result = ""
            for pos in range(0, len(pcm), 32000):
                chunk = pcm[pos:pos + 32000]
                result = self._request(f"A {len(chunk)}\n".encode("ascii") + chunk, "PARTIAL")
            self._samples += len(pcm) // 2
            return result

    def finish(self) -> str:
        with self._lock:
            if not self._active:
                raise ValueError("no active utterance")
            result = self._request(b"END\n", "FINAL")
            self._active = False
            return result

    def cancel(self):
        with self._lock:
            if self._active:
                self._request(b"CANCEL\n", "CANCELLED")
                self._active = False

    def close(self):
        with self._lock:
            if self._process is None:
                return
            try:
                self._request(b"QUIT\n", "BYE")
                self._process.wait(timeout=min(self.timeout, 5))
            except (ZipformerError, subprocess.TimeoutExpired):
                pass
            finally:
                self._abort()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
