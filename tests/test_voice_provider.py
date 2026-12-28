"""Mock-only tests for the streaming speech adapter."""

import asyncio
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from app.ai.reader_qa import voice_provider as provider

ENV = {
    "BESIDE_TTS_URL": "https://speech.example.test/v1/audio/speech",
    "BESIDE_TTS_KEY": "secret-key",
    "BESIDE_TTS_MODEL": "model",
    "BESIDE_TTS_VOICE": "authorized-voice",
    "BESIDE_TTS_VOICE_ID": "book-voice",
}


class Chunks(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


class VoiceProviderTests(unittest.IsolatedAsyncioTestCase):
    async def collect(self, handler):
        client_type = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        def client(**kwargs):
            return client_type(transport=transport, **kwargs)
        with patch.dict(os.environ, ENV, clear=True), patch.object(provider.httpx, "AsyncClient", client):
            return [chunk async for chunk in provider.stream_pcm("book-voice", "你好")]

    def test_configuration_requires_explicit_binding_and_https(self):
        with patch.dict(os.environ, ENV, clear=True):
            self.assertTrue(provider.configured("book-voice"))
            self.assertFalse(provider.configured("other"))
            os.environ["BESIDE_TTS_URL"] = "http://speech.example.test"
            self.assertFalse(provider.configured("book-voice"))
        for key in ENV:
            with patch.dict(os.environ, {k: v for k, v in ENV.items() if k != key}, clear=True):
                self.assertFalse(provider.configured("book-voice"))

    async def test_stream_request_and_alignment(self):
        def handler(request):
            self.assertEqual(str(request.url), ENV["BESIDE_TTS_URL"])
            self.assertEqual(request.headers["authorization"], "Bearer secret-key")
            self.assertEqual(json.loads(request.content), {"model": "model", "voice": "authorized-voice",
                                                          "input": "你好", "response_format": "pcm"})
            return httpx.Response(200, headers={"content-type": "audio/pcm"},
                                  stream=Chunks([b"a", b"bc", b"d" * 40000, b"e"]))
        chunks = await self.collect(handler)
        self.assertEqual(b"".join(chunks), b"abc" + b"d" * 40000 + b"e")
        self.assertTrue(all(0 < len(c) <= 32768 and len(c) % 2 == 0 for c in chunks))

    async def test_rejects_redirect_empty_odd_wrong_type_and_oversize(self):
        cases = [
            (302, {"location": "https://elsewhere.test"}, [b"aa"]),
            (200, {"content-type": "audio/pcm"}, []),
            (200, {"content-type": "audio/pcm"}, [b"a"]),
            (200, {"content-type": "audio/wav"}, [b"aa"]),
            (200, {"content-type": "audio/pcm"}, [b"a" * (provider.MAX_PCM_BYTES + 2)]),
        ]
        for status, headers, chunks in cases:
            with self.subTest(status=status, headers=headers, size=len(chunks)):
                with self.assertRaises(provider.VoiceProviderError) as error:
                    await self.collect(lambda _: httpx.Response(status, headers=headers, stream=Chunks(chunks)))
                self.assertEqual(str(error.exception), "voice provider unavailable")

    async def test_transport_errors_are_sanitized(self):
        def fail(request):
            raise httpx.ConnectError("secret-key private text", request=request)
        with self.assertRaises(provider.VoiceProviderError) as error:
            await self.collect(fail)
        self.assertIsNone(error.exception.__context__)
        self.assertNotIn("secret", str(error.exception))

    async def test_invalid_input_does_not_connect(self):
        with patch.dict(os.environ, ENV, clear=True):
            with self.assertRaises(provider.VoiceProviderError):
                await anext(provider.stream_pcm("other", "你好"))
            with self.assertRaises(provider.VoiceProviderError):
                await anext(provider.stream_pcm("book-voice", "x" * 121))


if __name__ == "__main__":
    unittest.main()
