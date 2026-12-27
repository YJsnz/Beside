import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from device.reader.speech.zipformer import (
    ZipformerError, ZipformerRecognizer, parse_zipformer_output,
)


class ZipformerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "model").mkdir()
        (self.root / "rknn_zipformer_demo").touch()
        for name in ("encoder", "decoder", "joiner"):
            (self.root / "model" / f"{name}-epoch-99-avg-1.rknn").touch()
        (self.root / "model/vocab.txt").touch()

    def test_output_marker_required_even_if_exit_code_is_zero(self):
        self.assertEqual(parse_zipformer_output("log\nZipformer output: 小船\n".encode()), "小船")
        self.assertEqual(parse_zipformer_output(b"Zipformer output: \n"), "")
        for output in (b"init failed", b"Zipformer output: a\nZipformer output: b"):
            with self.assertRaises(ZipformerError):
                parse_zipformer_output(output)

    def test_missing_assets_and_invalid_input(self):
        with self.assertRaises(ZipformerError):
            ZipformerRecognizer(self.root / "missing")
        for timeout in (0, -1, float("nan"), True):
            with self.assertRaises(ValueError):
                ZipformerRecognizer(self.root, timeout=timeout)
        recognizer = ZipformerRecognizer(self.root)
        for pcm in (b"", b"x", bytes(960002), "text"):
            with self.assertRaises(ValueError):
                recognizer.transcribe(pcm)

    @unittest.skipUnless(hasattr(os, "memfd_create"), "Linux memfd required")
    def test_memory_wav_and_failure_cleanup(self):
        descriptors = []
        def run(command, **kwargs):
            fd = kwargs["pass_fds"][0]
            descriptors.append(fd)
            self.assertEqual(command[-1], f"/proc/self/fd/{fd}")
            self.assertEqual(os.pread(fd, 4, 0), b"RIFF")
            return subprocess.CompletedProcess(command, 0, b"Zipformer output: ok\n", b"")
        recognizer = ZipformerRecognizer(self.root)
        with patch("device.reader.speech.zipformer.subprocess.run", side_effect=run):
            self.assertEqual(recognizer.transcribe(bytes(3200)), "ok")
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])
        with patch("device.reader.speech.zipformer.subprocess.run", side_effect=subprocess.TimeoutExpired("demo", 1)):
            with self.assertRaises(ZipformerError):
                recognizer.transcribe(bytes(3200))


if __name__ == "__main__":
    unittest.main()
