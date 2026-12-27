"""Private process entry point for the offline AISHELL-3 TTS engine.

Run with the Python environment containing sherpa-onnx and numpy. The wire
contains length-prefixed PCM; diagnostics never go to the wire.
"""

import json
import os
from pathlib import Path
import sys


def main():
    wire = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)

    def reply(line):
        wire.write((line + "\n").encode("ascii"))

    def write_all(data):
        pending = memoryview(data)
        while pending:
            written = wire.write(pending)
            if not written:
                raise BrokenPipeError("TTS output closed")
            pending = pending[written:]

    try:
        import numpy as np
        import sherpa_onnx as sherpa

        root = Path(sys.argv[1]).resolve()
        speaker = int(sys.argv[2])
        vits = sherpa.OfflineTtsVitsModelConfig(
            model=str(root / "model.onnx"), lexicon=str(root / "lexicon.txt"),
            tokens=str(root / "tokens.txt"))
        rules = ",".join(str(root / name) for name in ("phone.fst", "date.fst", "number.fst"))
        config = sherpa.OfflineTtsConfig(model=sherpa.OfflineTtsModelConfig(
            vits=vits, num_threads=2, provider="cpu"), rule_fsts=rules, max_num_sentences=1)
        if not config.validate():
            raise ValueError("invalid model")
        engine = sherpa.OfflineTts(config)
        if not 0 <= speaker < engine.num_speakers:
            raise ValueError("invalid speaker")
        reply(f"READY {engine.sample_rate}")
        while True:
            line = sys.stdin.buffer.readline(8193)
            if not line:
                return
            if len(line) > 8192 or not line.endswith(b"\n"):
                raise ValueError("invalid request")
            request = json.loads(line)
            if request == {"command": "quit"}:
                reply("BYE")
                return
            text, speed = request["text"], request["speed"]
            if not isinstance(text, str) or not 0 < len(text) <= 120 or not 0.7 <= speed <= 1.3:
                raise ValueError("invalid request")
            audio = engine.generate(text, sid=speaker, speed=speed)
            samples = np.asarray(audio.samples, dtype=np.float32)
            if (samples.ndim != 1 or not samples.size or samples.size > audio.sample_rate * 45
                    or not np.isfinite(samples).all()):
                raise ValueError("invalid audio")
            pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
            reply(f"PCM {audio.sample_rate} {len(pcm)}")
            write_all(pcm)
    except Exception:
        reply("ERROR")
        raise SystemExit(1)
    finally:
        wire.close()


if __name__ == "__main__":
    main()
