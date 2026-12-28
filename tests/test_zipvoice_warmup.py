"""Startup warmup uses the resident synthesis path and isolates failures."""

import asyncio
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

server = str(Path(__file__).resolve().parents[1] / "software/server")
if server not in sys.path:
    sys.path.insert(0, server)

from app.ai.reader_qa import zipvoice_engine, zipvoice_warmup
from app import main


class WarmupTests(unittest.TestCase):
    def test_other_backends_do_not_load_model(self):
        for backend in ("http", "", "unknown"):
            with patch.dict(os.environ, {"BESIDE_TTS_BACKEND": backend}), patch.object(
                    zipvoice_engine, "_settings") as settings:
                self.assertIsNone(asyncio.run(zipvoice_warmup.warmup_zipvoice()))
                settings.assert_not_called()

    def test_warmup_and_request_use_same_synthesis_path(self):
        settings = object()
        calls = []

        def synth(config, text):
            calls.append((config, text, threading.current_thread().name))
            return b"ab"

        with patch.dict(os.environ, {"BESIDE_TTS_BACKEND": "zipvoice", "BESIDE_TTS_VOICE_ID": "voice"}), \
             patch.object(zipvoice_engine, "_settings", return_value=settings), \
             patch.object(zipvoice_engine, "_synthesize", side_effect=synth):
            async def run():
                self.assertTrue(await zipvoice_warmup.warmup_zipvoice())
                return [block async for block in zipvoice_engine.stream_pcm("voice", "新句子。")]

            self.assertEqual(asyncio.run(run()), [b"ab"])
        self.assertEqual([c[:2] for c in calls], [(settings, "我们一起读故事。"), (settings, "新句子。")])
        self.assertTrue(all(name != "MainThread" for _, _, name in calls))

    def test_failure_is_sanitized_and_app_still_starts(self):
        with patch.dict(os.environ, {"BESIDE_TTS_BACKEND": "zipvoice"}), \
             patch.object(zipvoice_engine, "_settings", side_effect=RuntimeError("private path secret")), \
             self.assertLogs(zipvoice_warmup.__name__, level="WARNING") as logs:
            with TestClient(main.app) as client:
                self.assertEqual(client.get("/health/live").json(), {"status": "ok"})
        self.assertNotIn("private path secret", " ".join(logs.output))
        self.assertIn("ZipVoice warmup unavailable", " ".join(logs.output))

    def test_lifespan_runs_warmup(self):
        async def warmup():
            calls.append(True)

        calls = []
        with patch.object(main, "warmup_zipvoice", warmup):
            with TestClient(main.app) as client:
                self.assertEqual(client.get("/health/live").status_code, 200)
        self.assertEqual(calls, [True])

    def test_timeout_is_reported_as_failure(self):
        with patch.dict(os.environ, {"BESIDE_TTS_BACKEND": "zipvoice"}), \
             patch.object(zipvoice_warmup, "_WARMUP_TIMEOUT", 0.001), \
             patch.object(zipvoice_warmup, "_warmup", side_effect=lambda: time.sleep(0.03)), \
             self.assertLogs(zipvoice_warmup.__name__, level="WARNING"):
            self.assertFalse(asyncio.run(zipvoice_warmup.warmup_zipvoice()))


if __name__ == "__main__":
    unittest.main()
