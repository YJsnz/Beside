import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.ai.reader_qa import zipvoice_engine as engine


class PhraseCacheTests(unittest.TestCase):
    def setUp(self):
        engine._pcm_cache.clear()
        engine._cache_settings = None
        self.env = patch.dict(os.environ, {"BESIDE_ZIPVOICE_CACHE_PHRASES": '["我们读故事。"]'})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(engine._pcm_cache.clear)

    def test_only_configured_phrases_are_cached(self):
        with patch.object(engine, "_synthesize", return_value=b"pcm") as synth:
            for phrase in ("我们读故事。", "我们读故事。", "私人问题。", "私人问题。"):
                self.assertEqual(engine._cached_synthesize("v2", phrase), b"pcm")
            self.assertEqual(synth.call_count, 3)
            self.assertEqual(list(engine._pcm_cache), ["我们读故事。"])

    def test_configuration_change_and_failure(self):
        with patch.object(engine, "_synthesize", side_effect=[b"a", RuntimeError(), b"b", b"c"]) as synth:
            self.assertEqual(engine._cached_synthesize("v2", "我们读故事。"), b"a")
            with self.assertRaises(RuntimeError):
                engine._cached_synthesize("new-reference", "我们读故事。")
            self.assertEqual(engine._cached_synthesize("new-reference", "我们读故事。"), b"b")
            os.environ["BESIDE_ZIPVOICE_CACHE_PHRASES"] = "[]"
            self.assertEqual(engine._cached_synthesize("new-reference", "我们读故事。"), b"c")
            self.assertEqual(synth.call_count, 4)
            self.assertFalse(engine._pcm_cache)

    def test_parallel_requests_and_invalid_configuration(self):
        with patch.object(engine, "_synthesize", return_value=b"pcm") as synth:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: engine._cached_synthesize("v2", "我们读故事。"), range(8)))
            self.assertEqual(synth.call_count, 1)
            os.environ["BESIDE_ZIPVOICE_CACHE_PHRASES"] = '["ok", 1]'
            engine._cached_synthesize("v2", "我们读故事。")
            self.assertFalse(engine._pcm_cache)
            self.assertEqual(synth.call_count, 2)

    def test_stream_uses_cache(self):
        with patch.object(engine, "_settings", return_value="v2"), \
             patch.object(engine, "_synthesize", return_value=b"pcm") as synth:
            async def run():
                blocks = []
                for _ in range(2):
                    blocks.extend([b async for b in engine.stream_pcm("v2", "我们读故事。")])
                return blocks
            self.assertEqual(asyncio.run(run()), [b"pcm", b"pcm"])
            synth.assert_called_once()


if __name__ == "__main__":
    unittest.main()
