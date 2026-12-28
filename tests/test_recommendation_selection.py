"""P02-02：容量、日期和模型候选边界。"""
from datetime import date, timedelta
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path("software/server").resolve()))
from app.ai.recommendations.suggestions import _dates, eligible, choose
from app.ai.provider.deepseek import DeepSeekError


class RecommendationTests(unittest.IsolatedAsyncioTestCase):
    async def test_dates_capacity_and_model_ids(self):
        today = date(2026, 12, 29)
        _, _, capacity = _dates("2026-12-29", "2026-12-30", 2, today)
        self.assertEqual(capacity, 240000)
        for start, end, daily in [("2026-12-28", "2026-12-30", 2), ("2026-12-29", "2026-12-28", 2),
                                   ("2026-12-29", "2026-12-30", True), ("2026-12-29", "2027-03-01", 1)]:
            with self.assertRaises(ValueError):
                _dates(start, end, daily, today)
        items = [{"packId": "a", "title": "故事", "category": "fiction", "durationMs": 120000,
                  "readCount": 0, "segmentIds": ["s"], "segmentDurations": [120000]},
                 {"packId": "long", "title": "长书", "category": "fiction", "durationMs": 300000,
                  "readCount": 0, "segmentIds": ["s"], "segmentDurations": [300000]}]
        candidates = eligible(items, capacity, 120000)
        self.assertEqual([p["packId"] for p in candidates], ["a"])
        packed = {"packId": "b", "durationMs": 180000, "readCount": 0,
                  "segmentIds": ["a", "b", "c"], "segmentDurations": [60000, 60000, 60000]}
        self.assertEqual(eligible([packed], 180000, 90000), [])
        class Provider:
            def __init__(self, text): self.text = text
            async def generate(self, messages, **kwargs): return {"text": self.text}
        self.assertEqual(await choose(candidates, Provider('{"ids":["a"]}')), ["a"])
        with self.assertRaises(DeepSeekError):
            await choose(candidates, Provider('{"ids":["invented"]}'))
        self.assertEqual(await choose([], None), [])
