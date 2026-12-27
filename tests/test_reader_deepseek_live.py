"""Opt-in online smoke test using only the internal synthetic story."""

import os
import unittest

from content.knowledge.reader_sample import load_internal_sample
from contracts.reader_context import build_reader_context, source_sentences


@unittest.skipUnless(os.environ.get("BESIDE_LIVE_DEEPSEEK") == "1", "online test is opt-in")
class LiveReaderAnswerTests(unittest.IsolatedAsyncioTestCase):
    async def test_multiple_read_pages(self):
        from software.server.app.ai.provider.deepseek import DeepSeekTextProvider
        from software.server.app.ai.reader_qa.dynamic_answer import answer_with_context

        sample = load_internal_sample()
        cases = (
            ("pond-2", ["pond-1"], "纸船为什么向前漂？", "pond-qa-4"),
            ("pond-3", ["pond-1", "pond-2"], "纸船为什么停下来？", "pond-qa-6"),
            ("pond-4", ["pond-1", "pond-2", "pond-3"], "谁推了一下纸船？", "pond-qa-8"),
        )
        answers = {entry["id"]: entry for entry in sample["entries"]}
        async with DeepSeekTextProvider() as provider:
            for current, read, question, entry_id in cases:
                with self.subTest(segment=current):
                    expected = answers[entry_id]["segmentId"]
                    context = build_reader_context(sample, current_segment_id=current,
                                                   read_segment_ids=read, question=question)
                    result = await answer_with_context(context, provider, timeout=12)
                    print(f"{current}: {result.status}, {result.elapsed_ms} ms, rewritten={result.rewritten}")
                    self.assertEqual(result.status, "answered")
                    self.assertEqual(result.citations, (expected,))
                    if result.rewritten:
                        self.assertTrue(1 <= len(result.text) <= 120)
                    else:
                        self.assertIn(result.text, source_sentences(
                            next(item.text for item in context.evidence if item.segment_id == expected)))
                    evidence = {item.segment_id: item.text for item in context.evidence}
                    if not result.rewritten:
                        self.assertIn(result.text, source_sentences(evidence[expected]))
