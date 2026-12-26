"""Tests for the async DeepSeek text adapter using httpx.MockTransport only."""

from __future__ import annotations

import asyncio
import json
import sys
import time
import traceback
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

ROOT = Path(__file__).resolve().parents[1]
SERVER_ROOT = ROOT / "software" / "server"
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.ai.provider import deepseek  # noqa: E402
from app.ai.provider.deepseek import (  # noqa: E402
    DeepSeekConfigError,
    DeepSeekHTTPError,
    DeepSeekResponseError,
    DeepSeekStreamError,
    DeepSeekTextProvider,
    DeepSeekTimeoutError,
    DeepSeekTruncatedStreamError,
)

FAKE_KEY = "sk-test-fake-key-DO-NOT-LEAK-987654"
SECRET_PROMPT = "PRIVATE USER TEXT DO NOT LEAK 42"
DEFAULT_BASE_URL = "https://api.deepseek.com"


def _provider(handler: Any, **kwargs: Any) -> DeepSeekTextProvider:
    transport = httpx.MockTransport(handler)
    return DeepSeekTextProvider(
        transport=transport,
        env={"DEEPSEEK_API_KEY": FAKE_KEY},
        **kwargs,
    )


class DeepSeekProviderTests(unittest.TestCase):
    def _assert_error_sanitized(self, exc: BaseException) -> None:
        formatted = "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        )
        for rendered in (str(exc), repr(exc), formatted):
            self.assertNotIn(FAKE_KEY, rendered)
            self.assertNotIn(SECRET_PROMPT, rendered)
            self.assertNotIn("SECRET_RESPONSE_BODY", rendered)
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)

    def test_default_config_path_targets_server_config_example(self) -> None:
        expected = SERVER_ROOT / "config.example.json"
        with mock.patch.object(deepseek.Path, "is_file", return_value=True):
            self.assertEqual(deepseek._default_config_path(), expected)

    def test_non_streaming_request_format_and_result(self) -> None:
        seen: dict[str, Any] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen["method"] = request.method
            seen["url"] = str(request.url)
            seen["authorization"] = request.headers.get("authorization")
            seen["content_type"] = request.headers.get("content-type")
            seen["accept"] = request.headers.get("accept")
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "hello back",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 5,
                        "completion_tokens": 3,
                        "total_tokens": 8,
                    },
                },
            )

        async def run() -> None:
            provider = _provider(handler)
            try:
                result = await provider.generate(
                    [{"role": "user", "content": SECRET_PROMPT}],
                    stream=False,
                )
                self.assertEqual(result["text"], "hello back")
                self.assertEqual(result.text, "hello back")
                self.assertIsInstance(result, dict)
                self.assertEqual(result["usage"]["prompt_tokens"], 5)
                self.assertEqual(result["usage"]["completion_tokens"], 3)
                self.assertEqual(result["usage"]["total_tokens"], 8)
                self.assertEqual(result.usage.total_tokens, 8)
                self.assertIsNotNone(provider.client)
                self.assertTrue(provider.client.is_closed)
            finally:
                await provider.aclose()

        asyncio.run(run())

        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["url"], f"{DEFAULT_BASE_URL}/chat/completions")
        self.assertEqual(seen["authorization"], f"Bearer {FAKE_KEY}")
        self.assertTrue(seen["content_type"].startswith("application/json"))
        self.assertEqual(seen["accept"], "application/json")
        self.assertEqual(
            seen["body"],
            {
                "model": "deepseek-flash",
                "messages": [{"role": "user", "content": SECRET_PROMPT}],
                "stream": False,
                "thinking": {"type": "disabled"},
            },
        )

    def test_streaming_concatenates_deltas_and_collects_usage(self) -> None:
        seen: dict[str, Any] = {}
        sse_body = (
            'data: {"choices":[{"delta":{"role":"assistant"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{"content":"Hel"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{"content":"lo"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{"content":"!"},"finish_reason":"stop"}]}\n\n'
            'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":3,"total_tokens":10}}\n\n'
            "data: [DONE]\n\n"
        )

        async def handler(request: httpx.Request) -> httpx.Response:
            seen["authorization"] = request.headers.get("authorization")
            seen["accept"] = request.headers.get("accept")
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse_body.encode("utf-8"),
            )

        async def run() -> None:
            provider = _provider(handler)
            try:
                result = await provider.generate(prompt=SECRET_PROMPT)
                self.assertEqual(result.text, "Hello!")
                self.assertEqual(result.usage["prompt_tokens"], 7)
                self.assertEqual(result.usage["completion_tokens"], 3)
                self.assertEqual(result.usage.total_tokens, 10)
                self.assertIsNotNone(provider.client)
                self.assertTrue(provider.client.is_closed)
            finally:
                await provider.aclose()

        asyncio.run(run())

        self.assertEqual(seen["authorization"], f"Bearer {FAKE_KEY}")
        self.assertEqual(seen["accept"], "text/event-stream")
        self.assertEqual(
            seen["body"],
            {
                "model": "deepseek-flash",
                "messages": [{"role": "user", "content": SECRET_PROMPT}],
                "stream": True,
                "thinking": {"type": "disabled"},
                "stream_options": {"include_usage": True},
            },
        )

    def test_missing_api_key_is_sanitized_and_makes_no_request(self) -> None:
        called = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(500)

        async def run() -> DeepSeekConfigError:
            provider = DeepSeekTextProvider(
                transport=httpx.MockTransport(handler),
                env={},
            )
            try:
                await provider.generate(SECRET_PROMPT, stream=False)
            except DeepSeekConfigError as exc:
                return exc
            finally:
                await provider.aclose()
            raise AssertionError("expected DeepSeekConfigError")

        exc = asyncio.run(run())
        self.assertIn("DEEPSEEK_API_KEY", str(exc))
        self._assert_error_sanitized(exc)
        self.assertIs(called, False)

    def test_http_failure_does_not_leak_key_prompt_or_body(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                429,
                headers={"content-type": "application/json"},
                content=(
                    '{"error":{"message":"SECRET_RESPONSE_BODY '
                    + FAKE_KEY
                    + " "
                    + SECRET_PROMPT
                    + '"}}'
                ).encode("utf-8"),
            )

        async def run() -> None:
            provider = _provider(handler)
            try:
                with self.assertRaises(DeepSeekHTTPError) as exc_info:
                    await provider.generate(SECRET_PROMPT, stream=False)
                exc = exc_info.exception
                self.assertEqual(exc.status_code, 429)
                self.assertEqual(exc.status, 429)
                self.assertIn("429", str(exc))
                self._assert_error_sanitized(exc)
                self.assertIsNotNone(provider.client)
                self.assertTrue(provider.client.is_closed)
            finally:
                await provider.aclose()

        asyncio.run(run())

    def test_malformed_json_error_is_sanitized(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=(
                    '{"choices": [ SECRET_RESPONSE_BODY '
                    + FAKE_KEY
                    + " "
                    + SECRET_PROMPT
                ).encode("utf-8"),
            )

        async def run() -> None:
            provider = _provider(handler)
            try:
                with self.assertRaises(DeepSeekResponseError) as exc_info:
                    await provider.generate(SECRET_PROMPT, stream=False)
                self._assert_error_sanitized(exc_info.exception)
                self.assertIsNotNone(provider.client)
                self.assertTrue(provider.client.is_closed)
            finally:
                await provider.aclose()

        asyncio.run(run())

    def test_rejects_malformed_non_streaming_responses(self) -> None:
        malformed_bodies = [
            b"not json",
            json.dumps({"choices": []}).encode(),
            json.dumps({"choices": [{"message": {"content": 123}}]}).encode(),
            json.dumps({"choices": [{"delta": {"content": "x"}}]}).encode(),
            json.dumps({"error": {"message": SECRET_PROMPT}}).encode(),
            json.dumps(
                {
                    "choices": [
                        {"message": {"role": "assistant", "content": "ok"}}
                    ],
                    "usage": {"total_tokens": "not-an-int"},
                }
            ).encode(),
        ]

        async def run() -> None:
            for body in malformed_bodies:
                async def handler(
                    request: httpx.Request, payload: bytes = body
                ) -> httpx.Response:
                    return httpx.Response(
                        200,
                        headers={"content-type": "application/json"},
                        content=payload,
                    )

                provider = _provider(handler)
                try:
                    with self.assertRaises(DeepSeekResponseError) as exc_info:
                        await provider.generate(SECRET_PROMPT, stream=False)
                    self._assert_error_sanitized(exc_info.exception)
                    self.assertIsNotNone(provider.client)
                    self.assertTrue(provider.client.is_closed)
                finally:
                    await provider.aclose()

        asyncio.run(run())

    def test_rejects_malformed_and_truncated_streams(self) -> None:
        cases = [
            (
                b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
                DeepSeekTruncatedStreamError,
            ),
            (
                b"data: {broken-json}\n\ndata: [DONE]\n\n",
                DeepSeekStreamError,
            ),
            (
                b'data: {"choices":[{"delta":{"content":123}}]}\n\ndata: [DONE]\n\n',
                DeepSeekStreamError,
            ),
            (
                b'data: {"choices":[]}\n\ndata: [DONE]\n\n',
                DeepSeekStreamError,
            ),
            (
                b"data: [DONE]\n\n",
                DeepSeekStreamError,
            ),
        ]

        async def run() -> None:
            for body, expected_error in cases:
                async def handler(
                    request: httpx.Request, payload: bytes = body
                ) -> httpx.Response:
                    return httpx.Response(
                        200,
                        headers={"content-type": "text/event-stream"},
                        content=payload,
                    )

                provider = _provider(handler)
                try:
                    with self.assertRaises(expected_error) as exc_info:
                        await provider.generate(SECRET_PROMPT, stream=True)
                    self._assert_error_sanitized(exc_info.exception)
                    self.assertIsNotNone(provider.client)
                    self.assertTrue(provider.client.is_closed)
                finally:
                    await provider.aclose()

        asyncio.run(run())

    def test_total_timeout_closes_stream_and_client(self) -> None:
        stream_holder: dict[str, _DelayedStream] = {}
        chunk = b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
        chunks = [chunk] * 6

        def handler(request: httpx.Request) -> httpx.Response:
            stream = _DelayedStream(chunks, delay=0.05)
            stream_holder["stream"] = stream
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=stream,
            )

        async def run() -> None:
            provider = _provider(handler)
            try:
                started_at = time.monotonic()
                with self.assertRaises(DeepSeekTimeoutError) as exc_info:
                    await provider.generate(
                        SECRET_PROMPT, stream=True, timeout=0.12
                    )
                elapsed = time.monotonic() - started_at
                self.assertLess(elapsed, 2.0)
                self.assertIn("timed out", str(exc_info.exception).lower())
                self._assert_error_sanitized(exc_info.exception)
                self.assertIs(stream_holder["stream"].closed, True)
                self.assertIsNotNone(provider.client)
                self.assertTrue(provider.client.is_closed)
            finally:
                await provider.aclose()

        asyncio.run(run())

    def test_cancellation_propagates_and_closes_connection(self) -> None:
        async def run() -> None:
            started = asyncio.Event()
            holder: dict[str, _BlockingStream] = {}
            first_chunk = (
                b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
            )

            def handler(request: httpx.Request) -> httpx.Response:
                stream = _BlockingStream(first_chunk, started)
                holder["stream"] = stream
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=stream,
                )

            provider = _provider(handler)
            task = asyncio.create_task(
                provider.generate(SECRET_PROMPT, stream=True, timeout=5.0)
            )
            try:
                await asyncio.wait_for(started.wait(), timeout=2.0)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertIs(holder["stream"].closed, True)
                self.assertIsNotNone(provider.client)
                self.assertTrue(provider.client.is_closed)
            finally:
                if not task.done():
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                await provider.aclose()

        asyncio.run(run())


class _DelayedStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes], delay: float) -> None:
        self._chunks = chunks
        self._delay = delay
        self.closed = False

    async def __aiter__(self):
        for chunk in self._chunks:
            await asyncio.sleep(self._delay)
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


class _BlockingStream(httpx.AsyncByteStream):
    def __init__(self, first_chunk: bytes, started: asyncio.Event) -> None:
        self._first_chunk = first_chunk
        self._started = started
        self.closed = False

    async def __aiter__(self):
        yield self._first_chunk
        self._started.set()
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


if __name__ == "__main__":
    unittest.main()
