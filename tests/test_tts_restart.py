"""Regression tests for resident TTS worker recovery without a model or audio device."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from device.reader.speech import sherpa_tts


class FakeWorker:
    def __init__(self, command, **kwargs):
        self.command = command
        self.stdin = self.stdout = self
        self.output = bytearray(b"READY 16000\n")
        self.requests = []
        self.dead = False

    def fileno(self):
        return 42

    def poll(self):
        return 0 if self.dead else None

    def kill(self):
        self.dead = True

    def wait(self, **kwargs):
        return 0

    def close(self):
        pass


class RestartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("model.onnx", "lexicon.txt", "tokens.txt", "phone.fst", "date.fst", "number.fst"):
            (self.root / name).touch()
        self.workers = []

        def spawn(*args, **kwargs):
            worker = FakeWorker(*args, **kwargs)
            self.workers.append(worker)
            return worker

        def read(client, deadline):
            worker = client._process
            if not worker.output:
                raise sherpa_tts.TtsError("worker closed")
            client._buffer.extend(worker.output)
            worker.output.clear()

        def send(client, data, deadline):
            worker = client._process
            request = json.loads(data)
            worker.requests.append(request)
            if request.get("command") == "quit":
                worker.output.extend(b"BYE\n")
            elif request["text"] == "fail":
                worker.output.extend(b"PCM 16000 8\nxx")
            else:
                worker.output.extend(b"PCM 16000 4\n1234")

        for context in (
            patch.object(sherpa_tts.subprocess, "Popen", side_effect=spawn),
            patch.object(sherpa_tts.os, "set_blocking"),
            patch.object(sherpa_tts.SherpaTts, "_read", read),
            patch.object(sherpa_tts.SherpaTts, "_send", send),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.tts = sherpa_tts.SherpaTts("python-test", self.root, speaker=23)
        self.addCleanup(self.tts.close)

    def test_failure_is_not_replayed_and_next_request_uses_same_configuration(self):
        first = self.workers[0]
        with self.assertRaises(sherpa_tts.TtsError):
            self.tts.synthesize("fail")
        self.assertEqual(len(self.workers), 1)
        self.assertEqual([r["text"] for r in first.requests], ["fail"])
        self.assertTrue(first.dead)
        self.assertEqual(self.tts._buffer, b"")
        self.assertEqual(self.tts.synthesize("next").pcm, b"1234")
        self.assertEqual(len(self.workers), 2)
        self.assertEqual(first.command, self.workers[1].command)

    def test_stream_cannot_restart_after_another_request_fails(self):
        stream = self.tts.synthesize_chunks("字" * 81)
        self.assertEqual(next(stream).pcm, b"1234")
        with self.assertRaises(sherpa_tts.TtsError):
            self.tts.synthesize("fail")
        with self.assertRaises(sherpa_tts.TtsError):
            next(stream)
        self.assertEqual(len(self.workers), 1)
        self.tts.synthesize("next")
        self.assertEqual(len(self.workers), 2)

    def test_close_after_failure_prevents_restart(self):
        with self.assertRaises(sherpa_tts.TtsError):
            self.tts.synthesize("fail")
        self.tts.close()
        with self.assertRaises(sherpa_tts.TtsError):
            self.tts.synthesize("next")
        with self.assertRaises(sherpa_tts.TtsError):
            next(self.tts.synthesize_chunks("next"))
        self.assertEqual(len(self.workers), 1)

    def test_close_during_stream_prevents_further_chunks(self):
        stream = self.tts.synthesize_chunks("字" * 81)
        next(stream)
        self.tts.close()
        with self.assertRaises(sherpa_tts.TtsError):
            next(stream)
        self.assertEqual(len(self.workers), 1)


if __name__ == "__main__":
    unittest.main()
