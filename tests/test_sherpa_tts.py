"""Local TTS protocol tests and optional K1 model checks."""

import math
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from device.reader.speech import sherpa_tts


FAKE = '''import json,sys,time
print("READY 16000",flush=True)
for line in sys.stdin:
 r=json.loads(line)
 if r.get("command")=="quit":
  print("BYE",flush=True); break
 if r["text"]=="fail":
  print("ERROR",flush=True); continue
 if r["text"]=="slow":
  time.sleep(3)
 print("PCM 16000 4",flush=True)
 sys.stdout.buffer.write(bytes([1,0,2,0])); sys.stdout.buffer.flush()
'''


class SplitTests(unittest.TestCase):
    def test_split_preserves_text_and_boundaries(self):
        text = "第一句话。第二句话，第三句话。" * 12
        parts = sherpa_tts.split_text(text, limit=12)
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(0 < len(part) <= 12 for part in parts))
        for bad in ("", "  ", "a\x00b", "a" * 601, None):
            with self.assertRaises(ValueError):
                sherpa_tts.split_text(bad)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux pipe client required")
class ProtocolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "date.fst", "number.fst"):
            (self.root / name).touch()
        worker = self.root / "worker.py"
        worker.write_text(FAKE)
        self.patch = patch.object(sherpa_tts, "WORKER", worker)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_reuse_bounds_and_multichunk(self):
        with sherpa_tts.SherpaTts(sys.executable, self.root) as tts:
            self.assertEqual(tts.synthesize("你好").pcm, bytes([1, 0, 2, 0]))
            self.assertEqual(len(tts.synthesize("字" * 121).pcm), 8)
            for speed in (0, 2, float("nan"), True):
                with self.assertRaises(ValueError):
                    tts.synthesize("你好", speed=speed)
        with self.assertRaises(sherpa_tts.TtsError):
            tts.synthesize("你好")

    def test_failure_and_timeout_close_worker(self):
        for text in ("fail", "slow"):
            with self.subTest(text=text), sherpa_tts.SherpaTts(sys.executable, self.root, timeout=1) as tts:
                with self.assertRaises(sherpa_tts.TtsError):
                    tts.synthesize(text)
                self.assertIsNone(tts._process)


@unittest.skipUnless(os.environ.get("BESIDE_TTS_ROOT"), "K1 AISHELL-3 deployment required")
class HardwareTests(unittest.TestCase):
    def test_short_long_and_repeat(self):
        root = Path(os.environ["BESIDE_TTS_ROOT"])
        with sherpa_tts.SherpaTts(root / "venv/bin/python", root / "vits-icefall-zh-aishell3") as tts:
            for text in ("因为没有风了。", "纸船漂向荷叶旁边。" * 16, "我们继续读下一页。"):
                result = tts.synthesize(text)
                self.assertTrue(8000 <= result.sample_rate <= 96000)
                self.assertGreater(len(result.pcm), result.sample_rate // 2)
                samples = struct.unpack(f"<{len(result.pcm) // 2}h", result.pcm)
                self.assertGreater(max(abs(s) for s in samples), 100)
                self.assertTrue(all(math.isfinite(s) for s in samples))


if __name__ == "__main__":
    unittest.main()
