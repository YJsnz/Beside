"""Verify opt-in phrase prewarming without loading an audio model."""

import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.ai.reader_qa import zipvoice_engine as engine, zipvoice_warmup as warmup


class PhrasePrewarmTests(unittest.TestCase):
    def setUp(self):
        engine._pcm_cache.clear()
        engine._cache_settings = None
        self.addCleanup(engine._pcm_cache.clear)
        self.env = patch.dict(os.environ, {
            "BESIDE_TTS_BACKEND": "zipvoice", "BESIDE_TTS_VOICE_ID": "voice",
            "BESIDE_ZIPVOICE_CACHE_PHRASES": '["我们读故事。", "继续读吧。"]',
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_prewarm_reuses_audio_for_stream(self):
        with patch.object(engine, "_settings", return_value="settings"), \
             patch.object(engine, "_synthesize", return_value=b"pcm") as synth:
            async def run():
                await warmup.prewarm_zipvoice_phrases()
                return [block async for block in engine.stream_pcm("voice", "我们读故事。")]

            self.assertEqual(asyncio.run(run()), [b"pcm"])
            self.assertEqual(synth.call_count, 2)
            self.assertEqual(set(engine._pcm_cache), {"我们读故事。", "继续读吧。"})

    def test_disabled_or_invalid_configuration_does_not_synthesize(self):
        with patch.object(engine, "_settings") as settings, patch.object(engine, "_synthesize") as synth:
            for key, value in (("BESIDE_TTS_BACKEND", "http"), ("BESIDE_ZIPVOICE_CACHE_PHRASES", "invalid"),
                               ("BESIDE_ZIPVOICE_CACHE_PHRASES", '["一句。两句。"]')):
                with patch.dict(os.environ, {key: value}):
                    asyncio.run(warmup.prewarm_zipvoice_phrases())
            settings.assert_not_called()
            synth.assert_not_called()

    def test_failure_is_sanitized_and_not_cached(self):
        with patch.object(engine, "_settings", return_value="settings"), \
             patch.object(engine, "_synthesize", side_effect=RuntimeError("private path")), \
             self.assertLogs(warmup.__name__, level="WARNING") as logs:
            asyncio.run(warmup.prewarm_zipvoice_phrases())
        self.assertFalse(engine._pcm_cache)
        self.assertNotIn("private path", " ".join(logs.output))

    def test_lifespan_cancels_background_prewarm(self):
        from app import main

        events = []

        async def warmup_model():
            return True

        async def prewarm():
            events.append("started")
            try:
                await asyncio.Event().wait()
            finally:
                events.append("stopped")

        async def run():
            async with main.lifespan(None):
                await asyncio.sleep(0)
                self.assertEqual(events, ["started"])

        with patch.object(main, "warmup_zipvoice", warmup_model), \
             patch.object(main, "prewarm_zipvoice_phrases", prewarm):
            asyncio.run(run())
        self.assertEqual(events, ["started", "stopped"])


if __name__ == "__main__":
    unittest.main()
