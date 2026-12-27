import os
from pathlib import Path
import sys
import tempfile
import unittest
import wave

from device.reader.speech.zipformer import ZipformerError, ZipformerRecognizer
from device.reader.speech.zipformer_stream import ZipformerStream


FAKE_WORKER = """#!/usr/bin/env python3
import sys, time
def reply(s):
    print(s, flush=True)
reply("READY")
for line in sys.stdin.buffer:
    command = line.decode().strip()
    if command == "START":
        reply("STARTED")
    elif command.startswith("A "):
        data = sys.stdin.buffer.read(int(command[2:]))
        if data.startswith(bytes([255, 255])):
            reply("ERROR")
        elif data.startswith(bytes([1, 0])):
            time.sleep(3)
        else:
            reply("PARTIAL " + "ok".encode().hex())
    elif command == "END":
        reply("FINAL " + "done".encode().hex())
    elif command == "CANCEL":
        reply("CANCELLED")
    elif command == "QUIT":
        reply("BYE")
        break
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux pipe protocol required")
class StreamProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "model").mkdir()
        for name in ("encoder", "decoder", "joiner"):
            (self.root / "model" / f"{name}-epoch-99-avg-1.rknn").touch()
        (self.root / "model/vocab.txt").touch()
        worker = self.root / "rknn_zipformer_stream"
        worker.write_text(FAKE_WORKER)
        worker.chmod(0o755)

    def test_multiple_turns_cancel_and_bounds(self):
        with ZipformerStream(self.root) as stream:
            with self.assertRaises(ValueError):
                stream.feed(b"ab")
            stream.start()
            with self.assertRaises(ValueError):
                stream.start()
            for data in (b"", b"x", bytes(960002)):
                with self.assertRaises(ValueError):
                    stream.feed(data)
            self.assertEqual(stream.feed(bytes(64000)), "ok")
            stream.cancel()
            stream.cancel()
            stream.start()
            self.assertEqual(stream.feed(b"ab"), "ok")
            self.assertEqual(stream.finish(), "done")
            with self.assertRaises(ValueError):
                stream.finish()
        stream.close()

    def test_protocol_error_closes_worker(self):
        with ZipformerStream(self.root) as stream:
            stream.start()
            with self.assertRaises(ZipformerError):
                stream.feed(bytes([255, 255]))
            with self.assertRaises(ZipformerError):
                stream.start()

    def test_timeout_closes_worker(self):
        with ZipformerStream(self.root, timeout=1) as stream:
            stream.start()
            with self.assertRaises(ZipformerError):
                stream.feed(bytes([1, 0]))
            self.assertIsNone(stream._process)


@unittest.skipUnless(os.environ.get("BESIDE_ZIPFORMER_ROOT"), "K1 Mini RKNN deployment required")
class StreamHardwareTests(unittest.TestCase):
    def test_sample_matches_batch_after_cancel_and_repeat(self):
        root = Path(os.environ["BESIDE_ZIPFORMER_ROOT"]).resolve()
        with wave.open(str(root / "model/test.wav"), "rb") as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (16000, 1, 2))
            pcm = wav.readframes(wav.getnframes())
        expected = ZipformerRecognizer(root).transcribe(pcm)
        self.assertTrue(expected)
        with ZipformerStream(root) as stream:
            stream.start()
            stream.feed(pcm[:64000])
            stream.cancel()
            for size in (3200, 16000):
                stream.start()
                partials = [stream.feed(pcm[i:i + size]) for i in range(0, len(pcm), size)]
                self.assertTrue(any(partials))
                self.assertEqual(stream.finish(), expected)


if __name__ == "__main__":
    unittest.main()
