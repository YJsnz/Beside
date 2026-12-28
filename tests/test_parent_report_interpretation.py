"""P04-03：统计依据与模型建议的引用边界。"""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path("software/server").resolve()))
from app.ai.parent_assistant.report import interpret
from app.ai.provider.deepseek import DeepSeekError


class ReportInterpretationTests(unittest.IsolatedAsyncioTestCase):
    async def test_insufficient_and_cited_suggestions(self):
        evidence = {"weekStart": "2026-12-28", "updatedAt": "private-time", "recordCount": 1,
                    "metrics": [{"id": "time", "value": 60000, "unit": "ms"},
                                {"id": "questions", "value": 2, "unit": "count"}]}
        class Provider:
            def __init__(self, text):
                self.text = text
                self.messages = []
            async def generate(self, messages, **kwargs):
                self.messages.append(messages)
                return {"text": self.text}
        provider = Provider('{"suggestions":[{"metric":"questions","advice":"一起回顾孩子提出的问题。"}]}')
        result = await interpret(evidence, provider)
        self.assertTrue(result["insufficient"])
        self.assertEqual(provider.messages, [])
        evidence["recordCount"] = 2
        result = await interpret(evidence, provider)
        self.assertFalse(result["insufficient"])
        self.assertEqual(result["suggestions"][0]["metric"], "questions")
        self.assertNotIn("private-time", str(provider.messages))
        self.assertNotIn("2026-12-28", str(provider.messages))
        for invalid in ['{"suggestions":[{"metric":"unknown","advice":"一起读。"}]}',
                        '{"suggestions":[{"metric":"time","advice":"读了99分钟。"}]}']:
            with self.assertRaises(DeepSeekError):
                await interpret(evidence, Provider(invalid))
