"""Local, bounded PCM transcription using the Rockchip Zipformer demo.

The upstream executable loads the models per invocation. This is an initial
batch adapter and does not provide a persistent streaming recognizer.
"""

from __future__ import annotations

import io
import math
import os
from pathlib import Path
import subprocess
import wave


class ZipformerError(RuntimeError):
    """The local RKNN recognizer could not complete transcription."""


def parse_zipformer_output(output: bytes) -> str:
    """The upstream demo can exit successfully even on initialization errors."""
    text = output.decode("utf-8", errors="replace")
    marker = "Zipformer output: "
    lines = [line[len(marker):] for line in text.splitlines() if line.startswith(marker)]
    if len(lines) != 1:
        raise ZipformerError("Zipformer output marker missing or duplicated")
    return lines[0].strip()


class ZipformerRecognizer:
    """Transcribe mono 16 kHz S16_LE PCM on Linux without writing audio to disk."""

    def __init__(self, root: str | Path, *, timeout: float = 60.0) -> None:
        self.root = Path(root).resolve()
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive")
        self.timeout = timeout
        self.executable = self.root / "rknn_zipformer_demo"
        self.models = tuple(self.root / "model" / f"{name}-epoch-99-avg-1.rknn"
                            for name in ("encoder", "decoder", "joiner"))
        if not all(path.is_file() for path in (self.executable, *self.models, self.root / "model/vocab.txt")):
            raise ZipformerError("Zipformer executable or model files are missing")

    def transcribe(self, pcm: bytes) -> str:
        if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2 or len(pcm) > 16000 * 2 * 30:
            raise ValueError("pcm must contain 1 to 480000 mono S16_LE frames")
        if not hasattr(os, "memfd_create"):
            raise ZipformerError("Linux memfd is required")
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(pcm)
        fd = os.memfd_create("beside-zipformer", os.MFD_CLOEXEC)
        try:
            with os.fdopen(os.dup(fd), "wb") as stream:
                stream.write(buffer.getvalue())
            os.lseek(fd, 0, os.SEEK_SET)
            command = [str(self.executable), *(str(path) for path in self.models), f"/proc/self/fd/{fd}"]
            try:
                result = subprocess.run(command, cwd=self.root, pass_fds=(fd,),
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        timeout=self.timeout, check=False)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise ZipformerError("Zipformer process failed or timed out") from error
            if result.returncode != 0:
                raise ZipformerError(f"Zipformer exited with status {result.returncode}")
            return parse_zipformer_output(result.stdout)
        finally:
            os.close(fd)
