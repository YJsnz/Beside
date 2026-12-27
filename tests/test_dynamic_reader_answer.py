"""Exercise grounded dynamic answers without network or child data."""

import asyncio
import json
import unittest

import httpx

from contracts.reader_context import build_reader_context
from software.server.app.ai.reader_qa.dynamic_answer import answer_with_context
from software.server.app.ai.provider.deepseek import DeepSeekTextProvider


class Provider:
    def __init__(self, text=None, delay=0):
        self.text, self.delay, self.calls = text, delay, []

    async def generate(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        await asyncio.sleep(self.delay)
        return {"text": self.text}


class SequenceProvider(Provider):
    def __init__(self, *responses):
        super().__init__()
        self.responses = iter(responses)

    async def generate(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return {"text": next(self.responses)}


class DynamicReaderAnswerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = build_reader_context({"bookId": "b", "editionId": "e", "packRevision": 1,
            "segments": [{"segmentId": "s1", "text": "纸船落水了。"},
                         {"segmentId": "s2", "text": "风吹着纸船漂走。"},
                         {"segmentId": "s3", "text": "纸船靠岸了。"}]},
            current_segment_id="s2", read_segment_ids=["s1"], question="纸船为什么漂走？")

    async def test_grounded_answer_and_prompt_scope(self):
        provider = Provider(json.dumps({"answer": "风吹着纸船漂走。", "citation": "s2"}, ensure_ascii=False))
        result = await answer_with_context(self.context, provider)
        self.assertEqual((result.status, result.text, result.citations), ("answered", "风吹着纸船漂走。", ("s2",)))
        messages, options = provider.calls[0]
        self.assertFalse(options["stream"])
        self.assertNotIn("靠岸", messages[1]["content"])
        self.assertIn("纸船落水了", messages[1]["content"])
        self.assertGreaterEqual(result.elapsed_ms, 0)

    async def test_invalid_or_unfounded_outputs_never_play(self):
        for raw in ('{"answer":"纸船靠岸了。","citation":"s3"}',
                    '{"answer":"纸船漂走。","citation":"s2"}',
                    '{"answer":"风吹着纸船漂走。","citation":"s1"}',
                    '{"answer":"a","answer":"b","citation":"s2"}',
                    '{"answer":"","citation":""}', 'not JSON', '[]'):
            with self.subTest(raw=raw):
                result = await answer_with_context(self.context, Provider(raw))
                self.assertEqual(result.status, "pending")
                self.assertIsNone(result.text)

    async def test_sentence_selection_uses_only_validated_evidence(self):
        provider = Provider('{"citation":"s2","sentence":0}')
        result = await answer_with_context(self.context, provider)
        self.assertEqual((result.status, result.text), ("answered", "风吹着纸船漂走。"))
        prompt = json.loads(provider.calls[0][0][1]["content"])
        self.assertEqual(prompt["evidence"][0]["sentences"], ["风吹着纸船漂走。"])
        for index in (-1, 1, True, 0.0, "0", None):
            raw = json.dumps({"citation": "s2", "sentence": index})
            self.assertEqual((await answer_with_context(self.context, Provider(raw))).status, "pending")
        result = await answer_with_context(self.context, Provider('{"citation":"s3","sentence":0}'))
        self.assertEqual(result.status, "pending")

    async def test_deadline_and_invalid_timeout(self):
        result = await answer_with_context(self.context, Provider(delay=1), timeout=0.01)
        self.assertEqual(result.status, "unavailable")
        for timeout in (0, True, float("inf")):
            with self.assertRaises(ValueError):
                await answer_with_context(self.context, Provider(), timeout=timeout)

    async def test_rewrite_requires_independent_evidence_verdict(self):
        candidate = '{"answer":"因为风吹着它，所以纸船漂走了。","citation":"s2"}'
        provider = SequenceProvider(candidate, '{"supported":true}')
        result = await answer_with_context(self.context, provider)
        self.assertEqual(result.status, "answered")
        self.assertTrue(result.rewritten)
        self.assertEqual(len(provider.calls), 2)
        review = json.loads(provider.calls[1][0][1]["content"])
        self.assertEqual(review["evidence"], "风吹着纸船漂走。")
        self.assertNotIn("靠岸", json.dumps(review, ensure_ascii=False))
        for verdict in ('{"supported":false}', '{"supported":1}', '{"supported":true,"extra":1}', 'bad'):
            with self.subTest(verdict=verdict):
                result = await answer_with_context(self.context, SequenceProvider(candidate, verdict))
                self.assertEqual(result.status, "pending")
                self.assertIsNone(result.text)

    async def test_deepseek_adapter_with_mock_transport(self):
        requests = []

        def respond(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content":
                json.dumps({"answer": "风吹着纸船漂走。", "citation": "s2"}, ensure_ascii=False)}}]})

        async with DeepSeekTextProvider(config={"baseUrl": "https://example.invalid/v1", "model": "test"},
                api_key="test-only", transport=httpx.MockTransport(respond)) as provider:
            result = await answer_with_context(self.context, provider)
        self.assertEqual(result.status, "answered")
        self.assertEqual(requests[0]["model"], "test")
        self.assertFalse(requests[0]["stream"])


if __name__ == "__main__":
    unittest.main()
