"""Unit tests for the DEV-10 bounded HTTPS reading-event sync client.

The tests use only the standard library and fake transports/openers.  No real
network access or external services are involved.
"""

from __future__ import annotations

import io
import json
import sys
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.sync import https_client as https_client_module
from device.reader.sync.https_client import (
    AuthenticationError,
    BatchLimitError,
    ClientConfigurationError,
    HttpStatusError,
    InvalidTokenError,
    MAX_BATCH_SIZE,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    NetworkError,
    ReadingHttpsClient,
    RedirectError,
    RequestTooLarge,
    RequestValidationError,
    ResponseTooLarge,
    ResponseValidationError,
    StorageError,
    TokenProviderError,
)
from device.reader.sync.reading_journal import ReadingJournal

SECRET_TOKEN = "super-secret-bearer-token-123"
ENDPOINT_URL = "https://sync.example.test/v1/events/batches"
BASE_URL = "https://sync.example.test"


class FakeResponse:
    """Minimal urllib-like response with bounded-read instrumentation."""

    def __init__(
        self,
        body: bytes | str = b"",
        *,
        status: int = 200,
        headers: dict | None = None,
        content_length: int | None = None,
        max_chunk: int | None = None,
        read_error: Exception | None = None,
    ) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._body = body
        self.status = status
        self.headers = {} if headers is None else dict(headers)
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)
        self._max_chunk = max_chunk
        self._read_error = read_error
        self._position = 0
        self.read_calls = 0
        self.read_requests: list[int] = []
        self.bytes_served = 0
        self.closed = False

    def read(self, amount: int = -1) -> bytes:
        self.read_calls += 1
        self.read_requests.append(amount)
        if self._read_error is not None:
            raise self._read_error
        if amount is None or amount < 0:
            amount = len(self._body) - self._position
        if self._max_chunk is not None:
            amount = min(amount, self._max_chunk)
        chunk = self._body[self._position : self._position + amount]
        self._position += len(chunk)
        self.bytes_served += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeTransport:
    """Callable transport with the documented 5-argument signature."""

    def __init__(self, *responses) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        if not self._responses:
            raise AssertionError("unexpected extra transport request")
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class FakeOpener:
    """urllib-style opener object with open(request, timeout=...)."""

    def __init__(self, *responses) -> None:
        self._responses = list(responses)
        self.requests = []
        self.timeouts = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        self.timeouts.append(timeout)
        if not self._responses:
            raise AssertionError("unexpected extra opener request")
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class FakeJournal:
    """Lightweight journal fake for testing client-side request bounds."""

    def __init__(self, events, *, honor_limit: bool = False) -> None:
        self._events = [
            dict(event) if isinstance(event, dict) else event
            for event in events
        ]
        self.honor_limit = honor_limit
        self.pending_calls: list[int] = []
        self.ack_calls: list[str] = []
        self.ack_result = True

    def pending(self, limit=100):
        self.pending_calls.append(limit)
        events = (
            self._events[:limit] if self.honor_limit else list(self._events)
        )
        return [
            dict(event) if isinstance(event, dict) else event
            for event in events
        ]

    def acknowledge(self, event_id):
        self.ack_calls.append(event_id)
        if self.ack_result is not False:
            self._events = [
                event
                for event in self._events
                if event.get("event_id") != event_id
            ]
        return self.ack_result


class DummyProvider:
    def __init__(self, token=SECRET_TOKEN) -> None:
        self.token = token
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.token


def make_journal(count: int, prefix: str = "evt") -> ReadingJournal:
    """Create a real in-memory journal with ``count`` pending events."""
    if count < 1:
        raise ValueError("count must be positive")
    counter = iter(range(1, count + 1))
    clock_counter = iter(range(count))
    base_time = datetime(2025, 1, 1, tzinfo=timezone.utc)
    journal = ReadingJournal(
        ":memory:",
        id_factory=lambda: f"{prefix}-{next(counter)}",
        clock=lambda: base_time + timedelta(seconds=next(clock_counter)),
    )
    journal.started("profile-1", "session-1", "pack-1")
    for _ in range(count - 1):
        journal.question("session-1")
    return journal


def results_bytes(pairs) -> bytes:
    return json.dumps(
        {
            "results": [
                {"event_id": event_id, "status": status}
                for event_id, status in pairs
            ]
        },
        separators=(",", ":"),
    ).encode("utf-8")


def make_client(transport, **kwargs) -> ReadingHttpsClient:
    provider = kwargs.pop("token_provider", DummyProvider())
    timeout = kwargs.pop("timeout", 3.5)
    base_url = kwargs.pop("base_url", BASE_URL)
    return ReadingHttpsClient(
        base_url,
        provider,
        timeout,
        transport=transport,
        **kwargs,
    )


class ConfigurationValidationTests(unittest.TestCase):
    def test_valid_base_urls_build_expected_endpoint(self):
        cases = [
            ("https://sync.example.test", "https://sync.example.test/v1/events/batches"),
            ("https://sync.example.test/", "https://sync.example.test/v1/events/batches"),
            ("https://sync.example.test/api", "https://sync.example.test/api/v1/events/batches"),
            ("https://sync.example.test/api/", "https://sync.example.test/api/v1/events/batches"),
            ("https://sync.example.test:443", "https://sync.example.test:443/v1/events/batches"),
            ("HTTPS://sync.example.test", "https://sync.example.test/v1/events/batches"),
            ("https://[::1]:8443", "https://[::1]:8443/v1/events/batches"),
        ]
        for base_url, expected in cases:
            with self.subTest(base_url=base_url):
                client = ReadingHttpsClient(
                    base_url, DummyProvider(), 1.0, transport=FakeTransport()
                )
                self.assertEqual(client.endpoint_url, expected)

    def test_invalid_base_urls_are_rejected(self):
        invalid_urls = [
            None,
            123,
            "",
            "http://sync.example.test",
            "ftp://sync.example.test",
            "https://",
            "https://user:password@sync.example.test",
            "https://user@sync.example.test",
            "https://@sync.example.test",
            "https://sync.example.test/?query=1",
            "https://sync.example.test/#fragment",
            "https://sync.example.test/?",
            "https://sync.example.test/#",
            "https://sync.example.test/path?x=1",
            "https://sync.example.test/path#x",
            "https://sync.example.test:badport",
            "https://sync.example.test:99999",
            "https://sync.example.test\\evil",
            " https://sync.example.test",
            "https://sync.example.test ",
            "https://sync.example.test\nX-Injected: 1",
            "/relative/path",
        ]
        for base_url in invalid_urls:
            with self.subTest(base_url=base_url):
                with self.assertRaises(ClientConfigurationError):
                    ReadingHttpsClient(
                        base_url, DummyProvider(), 1.0, transport=FakeTransport()
                    )

    def test_timeout_must_be_positive_and_finite(self):
        invalid_timeouts = [0, -1, -0.5, True, False, float("nan"), float("inf"), "5", None]
        for timeout in invalid_timeouts:
            with self.subTest(timeout=timeout):
                with self.assertRaises(ClientConfigurationError):
                    ReadingHttpsClient(
                        BASE_URL, DummyProvider(), timeout, transport=FakeTransport()
                    )
        for timeout in (1, 0.25, 10):
            client = ReadingHttpsClient(
                BASE_URL, DummyProvider(), timeout, transport=FakeTransport()
            )
            self.assertEqual(client.timeout, float(timeout))

    def test_injectables_and_provider_are_validated(self):
        with self.assertRaises(ClientConfigurationError):
            ReadingHttpsClient(BASE_URL, None, 1.0, transport=FakeTransport())
        with self.assertRaises(ClientConfigurationError):
            ReadingHttpsClient(BASE_URL, "not-callable", 1.0, transport=FakeTransport())
        with self.assertRaises(ClientConfigurationError):
            ReadingHttpsClient(
                BASE_URL,
                DummyProvider(),
                1.0,
                opener=FakeOpener(),
                transport=FakeTransport(),
            )
        with self.assertRaises(ClientConfigurationError):
            ReadingHttpsClient(BASE_URL, DummyProvider(), 1.0, transport=123)
        with self.assertRaises(ClientConfigurationError):
            ReadingHttpsClient(BASE_URL, DummyProvider(), 1.0, opener=object())


class SyncContractTests(unittest.TestCase):
    def test_success_request_and_acknowledgements(self):
        journal = make_journal(3)
        expected_events = journal.pending()
        response = FakeResponse(
            results_bytes(
                [
                    ("evt-1", "accepted"),
                    ("evt-2", "duplicate"),
                    ("evt-3", "accepted"),
                ]
            )
        )
        transport = FakeTransport(response)
        provider = DummyProvider()
        client = make_client(transport, token_provider=provider, timeout=7.25)

        result = client.sync_once(journal)

        self.assertEqual(
            result.outcomes,
            {"evt-1": "accepted", "evt-2": "duplicate", "evt-3": "accepted"},
        )
        self.assertEqual(result.acknowledged, ["evt-1", "evt-2", "evt-3"])
        self.assertEqual(result.preserved, [])
        self.assertTrue(result.all_acknowledged)
        self.assertEqual(result.results, [
            {"event_id": "evt-1", "status": "accepted"},
            {"event_id": "evt-2", "status": "duplicate"},
            {"event_id": "evt-3", "status": "accepted"},
        ])
        self.assertEqual(journal.pending(), [])
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(response.closed)

        call = transport.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], ENDPOINT_URL)
        self.assertEqual(call["timeout"], 7.25)
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {SECRET_TOKEN}")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["headers"]["Accept"], "application/json")
        self.assertEqual(json.loads(call["body"].decode("utf-8")), {"events": expected_events})

    def test_base_url_path_prefix_is_preserved(self):
        journal = make_journal(1)
        transport = FakeTransport(FakeResponse(results_bytes([("evt-1", "accepted")])))
        client = make_client(
            transport, base_url="https://sync.example.test/service/prefix/"
        )
        client.sync_once(journal)
        self.assertEqual(
            transport.calls[0]["url"],
            "https://sync.example.test/service/prefix/v1/events/batches",
        )

    def test_partial_failures_preserve_other_events(self):
        journal = make_journal(6)
        statuses = [
            ("evt-1", "accepted"),
            ("evt-2", "duplicate"),
            ("evt-3", "retry"),
            ("evt-4", "forbidden"),
            ("evt-5", "invalid"),
            ("evt-6", "conflict"),
        ]
        transport = FakeTransport(FakeResponse(results_bytes(statuses)))
        client = make_client(transport)

        result = client.sync_once(journal)

        expected_outcomes = dict(statuses)
        self.assertEqual(result.outcomes, expected_outcomes)
        self.assertEqual(result.acknowledged, ["evt-1", "evt-2"])
        self.assertEqual(
            result.preserved, ["evt-3", "evt-4", "evt-5", "evt-6"]
        )
        self.assertFalse(result.all_acknowledged)
        self.assertEqual(
            [event["event_id"] for event in journal.pending()],
            ["evt-3", "evt-4", "evt-5", "evt-6"],
        )
        self.assertEqual(len(transport.calls), 1)

        # A later sync sends only the preserved events.
        transport2 = FakeTransport(
            FakeResponse(
                results_bytes(
                    [
                        ("evt-3", "accepted"),
                        ("evt-4", "accepted"),
                        ("evt-5", "accepted"),
                        ("evt-6", "accepted"),
                    ]
                )
            )
        )
        client2 = make_client(transport2)
        result2 = client2.sync_once(journal)
        self.assertEqual(result2.acknowledged, ["evt-3", "evt-4", "evt-5", "evt-6"])
        self.assertEqual(
            [event["event_id"] for event in json.loads(transport2.calls[0]["body"])["events"]],
            ["evt-3", "evt-4", "evt-5", "evt-6"],
        )
        self.assertEqual(journal.pending(), [])

    def test_response_results_may_be_reordered(self):
        journal = make_journal(2)
        transport = FakeTransport(
            FakeResponse(
                results_bytes(
                    [("evt-2", "duplicate"), ("evt-1", "accepted")]
                )
            )
        )
        result = make_client(transport).sync_once(journal)
        self.assertEqual(
            list(result.outcomes.items()),
            [("evt-1", "accepted"), ("evt-2", "duplicate")],
        )
        self.assertEqual(result.acknowledged, ["evt-1", "evt-2"])
        self.assertEqual(journal.pending(), [])

    def test_fake_journal_ack_false_preserves_event(self):
        event = {"event_id": "evt-1", "seq": 1}
        journal = FakeJournal([event])
        journal.ack_result = False
        transport = FakeTransport(
            FakeResponse(results_bytes([("evt-1", "accepted")]))
        )
        result = make_client(transport).sync_once(journal)
        self.assertEqual(result.outcomes, {"evt-1": "accepted"})
        self.assertEqual(result.acknowledged, [])
        self.assertEqual(result.preserved, ["evt-1"])
        self.assertEqual(journal.ack_calls, ["evt-1"])

    def test_chunked_response_body_is_read_to_completion(self):
        journal = make_journal(1)
        response = FakeResponse(
            results_bytes([("evt-1", "accepted")]), max_chunk=3
        )
        transport = FakeTransport(response)
        result = make_client(transport).sync_once(journal)
        self.assertEqual(result.acknowledged, ["evt-1"])
        self.assertGreater(response.read_calls, 1)
        self.assertTrue(response.closed)

    def test_opener_injection_works_and_rejects_redirects(self):
        journal = make_journal(1)
        response = FakeResponse(results_bytes([("evt-1", "accepted")]))
        opener = FakeOpener(response)
        client = ReadingHttpsClient(
            BASE_URL, DummyProvider(), 4.0, opener=opener
        )
        result = client.sync_once(journal)
        self.assertEqual(result.acknowledged, ["evt-1"])
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(opener.timeouts, [4.0])
        request = opener.requests[0]
        self.assertEqual(request.full_url, ENDPOINT_URL)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.get_header("Authorization"), f"Bearer {SECRET_TOKEN}"
        )
        self.assertTrue(response.closed)

        journal2 = make_journal(1, prefix="redir")
        redirect = FakeResponse(status=302, headers={"Location": "https://evil.test/"})
        opener2 = FakeOpener(redirect)
        client2 = ReadingHttpsClient(
            BASE_URL, DummyProvider(), 4.0, opener=opener2
        )
        with self.assertRaises(RedirectError) as ctx:
            client2.sync_once(journal2)
        self.assertEqual(ctx.exception.status_code, 302)
        self.assertEqual(len(opener2.requests), 1)
        self.assertEqual(len(journal2.pending()), 1)
        self.assertTrue(redirect.closed)

    def test_default_redirect_handler_refuses_followup_request(self):
        handler = https_client_module._RejectRedirectsHandler()
        with self.assertRaises(https_client_module._RedirectRejected) as ctx:
            handler.redirect_request(
                None,
                None,
                302,
                "Found",
                {"Location": "https://evil.test/"},
                "https://evil.test/",
            )
        self.assertEqual(ctx.exception.status_code, 302)


class EmptyQueueTests(unittest.TestCase):
    def test_empty_queue_makes_no_network_or_token_call(self):
        journal = ReadingJournal(":memory:")

        def failing_provider():
            raise AssertionError("token provider must not be called")

        def failing_transport(*args, **kwargs):
            raise AssertionError("transport must not be called")

        client = ReadingHttpsClient(
            BASE_URL, failing_provider, 1.0, transport=failing_transport
        )
        result = client.sync_once(journal)
        self.assertEqual(result.outcomes, {})
        self.assertEqual(result.acknowledged, [])
        self.assertEqual(result.preserved, [])
        self.assertTrue(result.all_acknowledged)

    def test_all_acknowledged_queue_is_empty_on_next_call(self):
        journal = make_journal(1)
        response = FakeResponse(results_bytes([("evt-1", "accepted")]))
        transport = FakeTransport(response)
        client = make_client(transport)
        client.sync_once(journal)
        self.assertEqual(journal.pending(), [])

        provider_calls = []

        def provider():
            provider_calls.append(1)
            return SECRET_TOKEN

        transport2 = FakeTransport()
        client2 = ReadingHttpsClient(
            BASE_URL, provider, 1.0, transport=transport2
        )
        result = client2.sync_once(journal)
        self.assertEqual(result.outcomes, {})
        self.assertEqual(provider_calls, [])
        self.assertEqual(transport2.calls, [])


class ResponseValidationTests(unittest.TestCase):
    def _assert_invalid_response(self, body, case_name):
        journal = make_journal(2)
        before = journal.pending()
        response = FakeResponse(body)
        transport = FakeTransport(response)
        client = make_client(transport)
        with self.subTest(case=case_name):
            with self.assertRaises(ResponseValidationError):
                client.sync_once(journal)
            self.assertEqual(journal.pending(), before)
            self.assertEqual(len(transport.calls), 1)
            self.assertTrue(response.closed)
            self.assertEqual(
                [event["event_id"] for event in journal.pending()],
                ["evt-1", "evt-2"],
            )

    def test_malformed_and_mismatched_responses_do_not_acknowledge(self):
        cases = [
            ("not json", b"not json"),
            ("invalid utf8", b"\xff\xfe\xfd"),
            ("top-level list", b"[]"),
            ("missing results", b"{}"),
            ("results not list", b'{"results": {}}'),
            ("extra top-level key", b'{"results": [], "extra": []}'),
            ("empty results", b'{"results": []}'),
            (
                "missing result",
                results_bytes([("evt-1", "accepted")]),
            ),
            (
                "duplicate response id",
                results_bytes([("evt-1", "accepted"), ("evt-1", "duplicate")]),
            ),
            (
                "unknown response id mixed with accepted",
                results_bytes([("evt-1", "accepted"), ("evt-x", "accepted")]),
            ),
            (
                "unknown status",
                results_bytes([("evt-1", "accepted"), ("evt-2", "ok")]),
            ),
            (
                "non-string status",
                json.dumps(
                    {
                        "results": [
                            {"event_id": "evt-1", "status": "accepted"},
                            {"event_id": "evt-2", "status": 1},
                        ]
                    }
                ).encode("utf-8"),
            ),
            (
                "missing status field",
                json.dumps(
                    {
                        "results": [
                            {"event_id": "evt-1", "status": "accepted"},
                            {"event_id": "evt-2"},
                        ]
                    }
                ).encode("utf-8"),
            ),
            (
                "extra result field",
                json.dumps(
                    {
                        "results": [
                            {"event_id": "evt-1", "status": "accepted"},
                            {
                                "event_id": "evt-2",
                                "status": "accepted",
                                "extra": True,
                            },
                        ]
                    }
                ).encode("utf-8"),
            ),
            (
                "non-object result",
                b'{"results": [{"event_id":"evt-1","status":"accepted"}, 1]}',
            ),
            (
                "duplicate JSON key in result",
                b'{"results": [{"event_id":"evt-1","event_id":"evt-1",'
                b'"status":"accepted"},'
                b'{"event_id":"evt-2","status":"accepted"}]}',
            ),
            (
                "duplicate top-level JSON key",
                b'{"results":[{"event_id":"evt-1","status":"accepted"}],'
                b'"results":[{"event_id":"evt-2","status":"accepted"}]}',
            ),
            (
                "non-standard JSON constant",
                b'{"results":[{"event_id":"evt-1","status":"accepted"},'
                b'{"event_id":"evt-2","status":NaN}]}',
            ),
        ]
        for name, body in cases:
            self._assert_invalid_response(body, name)

    def test_invalid_response_with_accepted_status_does_not_ack(self):
        journal = make_journal(3)
        before = journal.pending()
        # Two accepted results plus an unknown id: the batch is invalid and
        # even the individually valid accepted ids must not be acknowledged.
        body = results_bytes(
            [
                ("evt-1", "accepted"),
                ("evt-2", "duplicate"),
                ("evt-unknown", "accepted"),
            ]
        )
        response = FakeResponse(body)
        transport = FakeTransport(response)
        with self.assertRaises(ResponseValidationError):
            make_client(transport).sync_once(journal)
        self.assertEqual(journal.pending(), before)
        self.assertTrue(response.closed)


class ErrorHandlingTests(unittest.TestCase):
    def test_401_and_403_are_safe_authentication_errors(self):
        for status in (401, 403):
            with self.subTest(status=status):
                journal = make_journal(1)
                before = journal.pending()
                response = FakeResponse(
                    json.dumps({"detail": f"echo {SECRET_TOKEN}"}).encode(),
                    status=status,
                )
                transport = FakeTransport(response)
                client = make_client(transport)
                with self.assertRaises(AuthenticationError) as ctx:
                    client.sync_once(journal)
                error = ctx.exception
                self.assertEqual(error.status_code, status)
                self.assertNotIn(SECRET_TOKEN, str(error))
                self.assertNotIn(SECRET_TOKEN, repr(error))
                self.assertNotIn("echo", str(error))
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(journal.pending(), before)
                self.assertTrue(response.closed)
                self.assertEqual(response.read_calls, 0)

    def test_other_http_statuses_are_safe_and_not_retried(self):
        for status in (400, 413, 500, 503, 201, 204):
            with self.subTest(status=status):
                journal = make_journal(1)
                before = journal.pending()
                response = FakeResponse(
                    f"raw body {SECRET_TOKEN}".encode(), status=status
                )
                transport = FakeTransport(response)
                client = make_client(transport)
                with self.assertRaises(HttpStatusError) as ctx:
                    client.sync_once(journal)
                error = ctx.exception
                self.assertEqual(error.status_code, status)
                self.assertNotIsInstance(error, AuthenticationError)
                self.assertNotIn(SECRET_TOKEN, str(error))
                self.assertNotIn("raw body", str(error))
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(journal.pending(), before)
                self.assertTrue(response.closed)
                self.assertEqual(response.read_calls, 0)

    def test_redirect_statuses_are_rejected_without_followup(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                journal = make_journal(1)
                before = journal.pending()
                response = FakeResponse(
                    b"",
                    status=status,
                    headers={"Location": "https://evil.test/steal"},
                )
                transport = FakeTransport(response)
                client = make_client(transport)
                with self.assertRaises(RedirectError) as ctx:
                    client.sync_once(journal)
                self.assertEqual(ctx.exception.status_code, status)
                self.assertNotIn(SECRET_TOKEN, str(ctx.exception))
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(journal.pending(), before)
                self.assertTrue(response.closed)
                self.assertEqual(response.read_calls, 0)

    def test_http_error_raised_by_opener_is_mapped_safely(self):
        journal = make_journal(1)
        url = ENDPOINT_URL
        http_error = urllib.error.HTTPError(
            url,
            302,
            f"redirect {SECRET_TOKEN}",
            {"Location": "https://evil.test/"},
            io.BytesIO(b"raw"),
        )
        opener = FakeOpener(http_error)
        client = ReadingHttpsClient(BASE_URL, DummyProvider(), 1.0, opener=opener)
        with self.assertRaises(RedirectError) as ctx:
            client.sync_once(journal)
        self.assertEqual(ctx.exception.status_code, 302)
        self.assertNotIn(SECRET_TOKEN, str(ctx.exception))
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(len(journal.pending()), 1)

        auth_error = urllib.error.HTTPError(
            url, 401, f"unauthorized {SECRET_TOKEN}", {}, io.BytesIO(b"raw")
        )
        opener2 = FakeOpener(auth_error)
        client2 = ReadingHttpsClient(BASE_URL, DummyProvider(), 1.0, opener=opener2)
        with self.assertRaises(AuthenticationError) as ctx2:
            client2.sync_once(journal)
        self.assertEqual(ctx2.exception.status_code, 401)
        self.assertNotIn(SECRET_TOKEN, str(ctx2.exception))
        self.assertEqual(len(opener2.requests), 1)

    def test_network_failure_is_safe_and_not_retried(self):
        journal = make_journal(2)
        before = journal.pending()
        transport = FakeTransport(
            RuntimeError(f"connection failed with token {SECRET_TOKEN}")
        )
        client = make_client(transport)
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(NetworkError) as ctx:
                client.sync_once(journal)
        error = ctx.exception
        self.assertNotIn(SECRET_TOKEN, str(error))
        self.assertNotIn("connection failed", str(error))
        self.assertNotIn(SECRET_TOKEN, stdout.getvalue() + stderr.getvalue())
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(journal.pending(), before)

    def test_opener_urlerror_is_safe_network_error(self):
        journal = make_journal(1)
        opener = FakeOpener(
            urllib.error.URLError(f"dns failure {SECRET_TOKEN}")
        )
        client = ReadingHttpsClient(BASE_URL, DummyProvider(), 1.0, opener=opener)
        with self.assertRaises(NetworkError) as ctx:
            client.sync_once(journal)
        self.assertNotIn(SECRET_TOKEN, str(ctx.exception))
        self.assertNotIn("dns failure", str(ctx.exception))
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(len(journal.pending()), 1)

    def test_token_provider_failure_is_safe_and_makes_no_request(self):
        journal = make_journal(1)
        before = journal.pending()

        def failing_provider():
            raise ValueError(f"provider exploded: {SECRET_TOKEN}")

        calls = []

        class CountingProvider:
            def __call__(self):
                calls.append(1)
                return failing_provider()

        transport = FakeTransport(FakeResponse())
        client = ReadingHttpsClient(
            BASE_URL, CountingProvider(), 1.0, transport=transport
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(TokenProviderError) as ctx:
                client.sync_once(journal)
        error = ctx.exception
        self.assertNotIn(SECRET_TOKEN, str(error))
        self.assertNotIn("exploded", str(error))
        self.assertNotIn(SECRET_TOKEN, stdout.getvalue() + stderr.getvalue())
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertEqual(calls, [1])
        self.assertEqual(transport.calls, [])
        self.assertEqual(journal.pending(), before)

    def test_invalid_tokens_are_rejected_without_leaking(self):
        invalid_tokens = [
            None,
            "",
            " ",
            f"{SECRET_TOKEN} with space",
            f"{SECRET_TOKEN}\nX-Injected: yes",
            f"{SECRET_TOKEN}\r\nX-Injected: yes",
            f" {SECRET_TOKEN}",
            f"{SECRET_TOKEN} ",
            f"{SECRET_TOKEN}\x00",
            f"{SECRET_TOKEN}\u00fc",
            123,
            b"bytes",
        ]
        for token in invalid_tokens:
            with self.subTest(token=token):
                journal = make_journal(1)
                before = journal.pending()
                provider = DummyProvider(token)
                transport = FakeTransport(FakeResponse())
                client = ReadingHttpsClient(
                    BASE_URL, provider, 1.0, transport=transport
                )
                with self.assertRaises(InvalidTokenError) as ctx:
                    client.sync_once(journal)
                self.assertNotIn(SECRET_TOKEN, str(ctx.exception))
                self.assertNotIn(SECRET_TOKEN, repr(ctx.exception))
                self.assertEqual(provider.calls, 1)
                self.assertEqual(transport.calls, [])
                self.assertEqual(journal.pending(), before)

    def test_journal_failures_are_wrapped_safely(self):
        class BrokenPendingJournal:
            def pending(self, limit=100):
                raise RuntimeError(f"disk error {SECRET_TOKEN}")

            def acknowledge(self, event_id):
                return True

        transport = FakeTransport()
        client = make_client(transport)
        with self.assertRaises(StorageError) as ctx:
            client.sync_once(BrokenPendingJournal())
        self.assertNotIn(SECRET_TOKEN, str(ctx.exception))
        self.assertNotIn("disk error", str(ctx.exception))
        self.assertIsNone(ctx.exception.__context__)
        self.assertEqual(transport.calls, [])

        class BrokenAckJournal(FakeJournal):
            def acknowledge(self, event_id):
                raise RuntimeError(f"ack failure {SECRET_TOKEN}")

        journal = BrokenAckJournal([{"event_id": "evt-1", "seq": 1}])
        transport2 = FakeTransport(
            FakeResponse(results_bytes([("evt-1", "accepted")]))
        )
        with self.assertRaises(StorageError) as ctx2:
            make_client(transport2).sync_once(journal)
        self.assertNotIn(SECRET_TOKEN, str(ctx2.exception))
        self.assertNotIn("ack failure", str(ctx2.exception))
        self.assertIsNone(ctx2.exception.__context__)


class BoundTests(unittest.TestCase):
    def test_more_than_100_events_rejected_before_network(self):
        events = [
            {"event_id": f"evt-{index}", "seq": index}
            for index in range(1, MAX_BATCH_SIZE + 2)
        ]
        journal = FakeJournal(events)
        provider_calls = []

        def provider():
            provider_calls.append(1)
            return SECRET_TOKEN

        transport = FakeTransport()
        client = ReadingHttpsClient(
            BASE_URL, provider, 1.0, transport=transport
        )
        with self.assertRaises(BatchLimitError):
            client.sync_once(journal)
        self.assertEqual(journal.pending_calls, [MAX_BATCH_SIZE])
        self.assertEqual(provider_calls, [])
        self.assertEqual(transport.calls, [])
        self.assertEqual(journal.ack_calls, [])

    def test_request_body_over_256kib_rejected_before_network(self):
        event = {
            "event_id": "evt-1",
            "payload": {"blob": "x" * MAX_REQUEST_BYTES},
        }
        journal = FakeJournal([event])
        provider_calls = []

        def provider():
            provider_calls.append(1)
            return SECRET_TOKEN

        transport = FakeTransport()
        client = ReadingHttpsClient(
            BASE_URL, provider, 1.0, transport=transport
        )
        with self.assertRaises(RequestTooLarge):
            client.sync_once(journal)
        self.assertEqual(provider_calls, [])
        self.assertEqual(transport.calls, [])
        self.assertEqual(journal.ack_calls, [])

    def test_pending_is_requested_with_100_event_limit(self):
        events = [
            {"event_id": f"evt-{index}", "seq": index}
            for index in range(1, 103)
        ]
        journal = FakeJournal(events, honor_limit=True)
        body_events = events[:MAX_BATCH_SIZE]
        response = FakeResponse(
            results_bytes(
                (event["event_id"], "accepted") for event in body_events
            )
        )
        transport = FakeTransport(response)
        client = make_client(transport)
        result = client.sync_once(journal)
        self.assertEqual(journal.pending_calls, [MAX_BATCH_SIZE])
        sent = json.loads(transport.calls[0]["body"].decode("utf-8"))["events"]
        self.assertEqual(len(sent), MAX_BATCH_SIZE)
        self.assertEqual(sent, body_events)
        self.assertEqual(len(result.acknowledged), MAX_BATCH_SIZE)
        self.assertEqual(
            [event["event_id"] for event in journal.pending()],
            ["evt-101", "evt-102"],
        )

    def test_response_content_length_over_bound_rejected_without_read(self):
        journal = make_journal(1)
        response = FakeResponse(
            b"{}",
            content_length=MAX_RESPONSE_BYTES + 1,
        )
        transport = FakeTransport(response)
        with self.assertRaises(ResponseTooLarge):
            make_client(transport).sync_once(journal)
        self.assertEqual(response.read_calls, 0)
        self.assertTrue(response.closed)
        self.assertEqual(len(journal.pending()), 1)
        self.assertEqual(len(transport.calls), 1)

    def test_response_stream_over_bound_is_bounded_and_rejected(self):
        journal = make_journal(1)
        before = journal.pending()
        body = b"x" * (MAX_RESPONSE_BYTES + 10)
        response = FakeResponse(body)
        transport = FakeTransport(response)
        with self.assertRaises(ResponseTooLarge):
            make_client(transport).sync_once(journal)
        self.assertTrue(response.closed)
        self.assertEqual(journal.pending(), before)
        self.assertEqual(len(transport.calls), 1)
        self.assertLessEqual(response.bytes_served, MAX_RESPONSE_BYTES + 1)
        self.assertTrue(all(0 < amount <= 65536 for amount in response.read_requests))

    def test_response_read_error_is_safe(self):
        journal = make_journal(1)
        before = journal.pending()
        response = FakeResponse(
            b"",
            read_error=RuntimeError(f"stream broke {SECRET_TOKEN}"),
        )
        transport = FakeTransport(response)
        with self.assertRaises(ResponseValidationError) as ctx:
            make_client(transport).sync_once(journal)
        self.assertNotIn(SECRET_TOKEN, str(ctx.exception))
        self.assertNotIn("stream broke", str(ctx.exception))
        self.assertIsNone(ctx.exception.__context__)
        self.assertTrue(response.closed)
        self.assertEqual(journal.pending(), before)

    def test_invalid_pending_events_rejected_before_network(self):
        cases = [
            ([{"seq": 1}], "missing event_id"),
            ([{"event_id": ""}], "empty event_id"),
            ([{"event_id": "has space"}], "space event_id"),
            ([{"event_id": "evt-1"}, {"event_id": "evt-1"}], "duplicate id"),
            ([{"event_id": "evt-1", "value": float("nan")}], "nan payload"),
            (["not-a-dict"], "non-dict event"),
        ]
        for events, name in cases:
            with self.subTest(case=name):
                journal = FakeJournal(events)
                provider_calls = []

                def provider():
                    provider_calls.append(1)
                    return SECRET_TOKEN

                transport = FakeTransport()
                client = ReadingHttpsClient(
                    BASE_URL, provider, 1.0, transport=transport
                )
                with self.assertRaises(RequestValidationError):
                    client.sync_once(journal)
                self.assertEqual(provider_calls, [])
                self.assertEqual(transport.calls, [])
                self.assertEqual(journal.ack_calls, [])

    def test_journal_without_required_methods_is_rejected(self):
        client = make_client(FakeTransport())
        with self.assertRaises(ClientConfigurationError):
            client.sync_once(object())


if __name__ == "__main__":
    unittest.main()
