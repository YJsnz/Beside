import asyncio
import json
import unittest

from software.server.app.ai.followup.question_drafts import BookEdition, Paragraph
from software.server.app.ai.followup.simulated_questions import (
    SimulationUnavailable, generate_simulated_questions,
)


class Provider:
    def __init__(self, candidate):
        self.candidate = candidate
        self.messages = []

    async def generate(self, messages, stream=False):
        self.messages.append(messages)
        return json.dumps([self.candidate], ensure_ascii=False)


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.edition = BookEdition("edition", "1", (Paragraph("p1", "小船漂到荷叶旁。"),
                                                    Paragraph("p2", "小猫走进树林。")))
        self.candidate = {"question": "小船去了哪里？", "reference_answer": "荷叶旁。",
                          "evidence_paragraph_id": "p1", "evidence_quote": "荷叶旁",
                          "insertion_paragraph_id": "p1", "edition_id": "edition", "version": "1"}

    def test_selected_paragraph_only_and_explicit_simulation(self):
        provider = Provider(self.candidate)
        first = asyncio.run(generate_simulated_questions("book", self.edition, "p1", provider))[0]
        self.assertTrue(first.simulated)
        self.assertEqual((first.book_id, first.edition_id, first.paragraph_id), ("book", "edition", "p1"))
        self.assertIn("小船漂到荷叶旁", str(provider.messages[0]))
        self.assertNotIn("小猫走进树林", str(provider.messages[0]))
        provider.candidate = dict(self.candidate, question="小猫去了哪里？", reference_answer="树林。",
                                  evidence_paragraph_id="p2", evidence_quote="树林", insertion_paragraph_id="p2")
        second = asyncio.run(generate_simulated_questions("book", self.edition, "p2", provider))[0]
        self.assertEqual(second.paragraph_id, "p2")
        self.assertNotIn("小船漂到荷叶旁", str(provider.messages[1]))

    def test_invalid_model_output_is_retryable_without_leaking(self):
        provider = Provider(dict(self.candidate, evidence_quote="不存在"))
        with self.assertRaises(SimulationUnavailable) as error:
            asyncio.run(generate_simulated_questions("book", self.edition, "p1", provider))
        self.assertNotIn("不存在", str(error.exception))
        provider.candidate = self.candidate
        self.assertEqual(len(asyncio.run(generate_simulated_questions("book", self.edition, "p1", provider))), 1)

    def test_invalid_scope_never_calls_provider(self):
        provider = Provider(self.candidate)
        for paragraph in ("missing", ""):
            with self.assertRaises(ValueError):
                asyncio.run(generate_simulated_questions("book", self.edition, paragraph, provider))
        self.assertFalse(provider.messages)

    def test_timeout_and_cancellation(self):
        class Slow:
            async def generate(self, messages, stream=False):
                await asyncio.sleep(10)

        with self.assertRaises(SimulationUnavailable):
            asyncio.run(generate_simulated_questions("book", self.edition, "p1", Slow(), timeout=0.01))

        async def cancel():
            task = asyncio.create_task(generate_simulated_questions("book", self.edition, "p1", Slow()))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        asyncio.run(cancel())


if __name__ == "__main__":
    unittest.main()
