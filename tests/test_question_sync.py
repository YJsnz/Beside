"""Unit tests for device.reader.dialogue.question_sync.

These tests use only in-memory stores and injected transports/openers; they do
not perform any network access.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import sys
import unittest
import urllib.error

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue import question_sync
from device.reader.dialogue.question_sync import (
    AuthenticationError,
    ClientConfigurationError,
    HttpStatusError,
    InvalidTokenError,
    MAX_RESPONSE_BYTES,
    NetworkError,
    QuestionContext,
    QuestionSyncClient,
    QuestionSyncResult,
    RedirectError,
    ResponseTooLarge,
    ResponseValidationError,
    StorageError,
    TokenProviderError,
)
from device.reader.sync import https_client as https_client_module


SECRET_TOKEN = "tok-secret-123"
SECRET_QUESTION = "SECRET_QUESTION_TEXT_987"
OTHER_SECRET = "another-secret-value-456"


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._body = bytes(body)
        self.headers = dict(headers or {})
        self._position = 0
        self.closed = False
        self.read_calls = []

    def read(self, amount=-1):
        self.read_calls.append(amount)
        if amount is None or amount < 0:
            amount = len(self._body) - self._position
        end = min(self._position + amount, len(self._body))
        chunk = self._body[self._position : end]
        self._position = end
        return chunk

    def close(self):
        self.closed = True

    def getcode(self):
        return self.status


class QuestionSyncTestBase(unittest.TestCase):
    def setUp(self):
        self.store = PendingQuestionStore(":memory:")
        self.addCleanup(self.store.close)
        self.token_calls = 0

    def token_provider(self, token=SECRET_TOKEN):
        def provider():
            self.token_calls += 1
            return token

        return provider

    def enqueue(
        self,
        event_id="event-original-1",
        child_id="child-1",
        book_id="book-1",
        edition_id="edition-1",
        segment_id="segment-1",
        question=SECRET_QUESTION,
    ):
        return self.store.enqueue(
            event_id,
            child_id,
            book_id,
            edition_id,
            segment_id,
            question,
        )

    def context(self, **overrides):
        values = {
            "child_id": "child-1",
            "book_id": "book-1",
            "edition_id": "edition-1",
            "segment_id": "segment-1",
            "profile_id": "profile-1",
            "pack_id": "pack-1",
        }
        values.update(overrides)
        return QuestionContext(**values)

    def client(self, transport, token=None, timeout=15.0):
        return QuestionSyncClient(
            "https://sync.example.test",
            self.token_provider(SECRET_TOKEN if token is None else token),
            timeout=timeout,
            transport=transport,
            store=self.store,
        )


class SuccessTests(QuestionSyncTestBase):
    def test_family_delivery_is_preserved_on_upload(self):
        self.store.enqueue("evt", "child-1", "book-1", "edition-1", "segment-1", "question",
            upload_context={"profile_id": "profile-1", "pack_id": "pack-1", "family_delivery_id": "delivery"})
        sent = []
        def transport(method, url, headers, body, timeout):
            sent.append(json.loads(body))
            return FakeResponse(body=json.dumps({"question_id": "q", "created": True}))
        result = self.client(transport).sync_once("child-1", "book-1", "edition-1", "segment-1",
                                                  context_resolver=self.store.get_upload_context)
        self.assertEqual(result.confirmed, ["evt"])
        self.assertEqual(sent[0]["delivery_id"], "delivery")
        self.assertNotIn("assignment_id", sent[0])


    def test_success_confirms_and_sends_exact_wire_contract(self):
        event_id = "event-original-42"
        self.enqueue(event_id=event_id)
        captured = []

        def transport(method, url, headers, body, timeout):
            captured.append((method, url, dict(headers), body, timeout))
            return FakeResponse(
                200,
                json.dumps({"question_id": "question-42", "created": True}),
            )

        client = self.client(transport, timeout=7.5)
        result = client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            {event_id: self.context(assignment_id="assignment-7")},
        )

        self.assertIsInstance(result, QuestionSyncResult)
        self.assertEqual(len(captured), 1)
        method, url, headers, body, timeout = captured[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://sync.example.test/v1/questions")
        self.assertEqual(timeout, 7.5)
        self.assertEqual(headers["Authorization"], "Bearer " + SECRET_TOKEN)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Accept"], "application/json")
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(
            payload,
            {
                "source_event_id": event_id,
                "profile_id": "profile-1",
                "pack_id": "pack-1",
                "segment_id": "segment-1",
                "question_text": SECRET_QUESTION,
                "assignment_id": "assignment-7",
            },
        )
        self.assertEqual(result.confirmed, [event_id])
        self.assertEqual(result.preserved, [])
        self.assertEqual(result.confirmed_ids, [event_id])
        self.assertEqual(result.preserved_ids, [])
        self.assertEqual(result.question_ids, {event_id: "question-42"})
        self.assertTrue(result.created[event_id])
        self.assertEqual(result.outcomes[event_id], "confirmed")
        self.assertTrue(result.all_confirmed)
        self.assertTrue(self.store.get(event_id).is_confirmed)
        self.assertEqual(self.token_calls, 1)

    def test_optional_assignment_id_is_omitted_when_none_and_created_false_is_success(self):
        event_id = "event-dup-1"
        self.enqueue(event_id=event_id)
        bodies = []

        def transport(method, url, headers, body, timeout):
            bodies.append(json.loads(body.decode("utf-8")))
            return FakeResponse(
                200,
                json.dumps({"question_id": "question-existing", "created": False}),
            )

        client = self.client(transport)
        result = client.sync_once(
            child_id="child-1",
            book_id="book-1",
            edition_id="edition-1",
            segment_id="segment-1",
            contexts={event_id: self.context()},
        )

        self.assertEqual(len(bodies), 1)
        self.assertNotIn("assignment_id", bodies[0])
        self.assertEqual(bodies[0]["source_event_id"], event_id)
        self.assertEqual(result.confirmed, [event_id])
        self.assertEqual(result.preserved, [])
        self.assertEqual(result.question_ids[event_id], "question-existing")
        self.assertFalse(result.created[event_id])
        self.assertEqual(result.duplicate_ids, [event_id])
        self.assertEqual(result.outcomes[event_id], "duplicate")
        self.assertTrue(self.store.get(event_id).is_confirmed)

    def test_prefix_base_url_builds_question_endpoint(self):
        event_id = "event-prefix-1"
        self.enqueue(event_id=event_id)
        urls = []

        def transport(method, url, headers, body, timeout):
            urls.append(url)
            return FakeResponse(
                200, json.dumps({"question_id": "q-prefix", "created": True})
            )

        client = QuestionSyncClient(
            "https://api.example.test/reader/",
            self.token_provider(),
            transport=transport,
            store=self.store,
        )
        result = client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            {event_id: self.context()},
        )
        self.assertEqual(urls, ["https://api.example.test/reader/v1/questions"])
        self.assertEqual(result.confirmed, [event_id])

    def test_function_wrapper_works_with_client_or_construction_kwargs(self):
        event_id_1 = "event-func-1"
        event_id_2 = "event-func-2"
        self.enqueue(event_id=event_id_1)
        self.enqueue(event_id=event_id_2)

        def transport(method, url, headers, body, timeout):
            source_id = json.loads(body.decode("utf-8"))["source_event_id"]
            return FakeResponse(
                200,
                json.dumps({"question_id": "q-" + source_id, "created": True}),
            )

        client = self.client(transport)
        contexts = {
            event_id_1: self.context(),
            event_id_2: self.context(),
        }
        first = question_sync.sync_once(
            client, "child-1", "book-1", "edition-1", "segment-1", contexts
        )
        self.assertEqual(first.confirmed, [event_id_1, event_id_2])

        event_id_3 = "event-func-3"
        self.enqueue(event_id=event_id_3)
        second = question_sync.sync_once(
            self.store,
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            contexts={event_id_3: self.context()},
            base_url="https://sync.example.test",
            token_provider=self.token_provider(),
            transport=transport,
        )
        self.assertEqual(second.confirmed, [event_id_3])


class RetryAndFailureTests(QuestionSyncTestBase):
    def test_lost_response_retry_reuses_original_event_id_and_is_idempotent(self):
        event_id = "event-lost-response-77"
        self.enqueue(event_id=event_id)

        class FakeServer:
            def __init__(self):
                self.requests = []
                self.accepted = {}
                self.counter = 0
                self.fail_once = True

            def __call__(self, method, url, headers, body, timeout):
                payload = json.loads(body.decode("utf-8"))
                self.requests.append(
                    {
                        "method": method,
                        "url": url,
                        "headers": dict(headers),
                        "payload": payload,
                        "timeout": timeout,
                    }
                )
                source_id = payload["source_event_id"]
                if source_id not in self.accepted:
                    self.counter += 1
                    self.accepted[source_id] = f"server-question-{self.counter}"
                    created = True
                else:
                    created = False
                if self.fail_once:
                    self.fail_once = False
                    raise RuntimeError(
                        "connection reset " + SECRET_TOKEN + " " + SECRET_QUESTION
                    )
                return FakeResponse(
                    200,
                    json.dumps(
                        {
                            "question_id": self.accepted[source_id],
                            "created": created,
                        }
                    ),
                )

        server = FakeServer()
        client = self.client(server)
        contexts = {event_id: self.context()}

        with self.assertRaises(NetworkError) as caught:
            client.sync_once(
                "child-1", "book-1", "edition-1", "segment-1", contexts
            )
        self.assertEqual(len(server.requests), 1)  # no automatic retry
        self.assertNotIn(SECRET_TOKEN, str(caught.exception))
        self.assertNotIn(SECRET_QUESTION, str(caught.exception))
        self.assertTrue(self.store.get(event_id).is_pending)

        result = client.sync_once(
            "child-1", "book-1", "edition-1", "segment-1", contexts
        )
        self.assertEqual(len(server.requests), 2)
        first_payload = server.requests[0]["payload"]
        second_payload = server.requests[1]["payload"]
        self.assertEqual(first_payload["source_event_id"], event_id)
        self.assertEqual(second_payload["source_event_id"], event_id)
        self.assertEqual(first_payload, second_payload)
        self.assertEqual(result.confirmed, [event_id])
        self.assertEqual(result.question_ids[event_id], "server-question-1")
        self.assertFalse(result.created[event_id])
        self.assertTrue(self.store.get(event_id).is_confirmed)

    def test_http_error_statuses_preserve_queue_and_never_leak_secrets(self):
        event_id = "event-http-error"
        self.enqueue(event_id=event_id)
        cases = (
            (401, AuthenticationError),
            (404, HttpStatusError),
            (409, HttpStatusError),
            (503, HttpStatusError),
            (201, HttpStatusError),
        )
        for status, error_type in cases:
            with self.subTest(status=status):
                call_count = {"value": 0}

                def transport(method, url, headers, body, timeout, status=status):
                    call_count["value"] += 1
                    return FakeResponse(
                        status,
                        json.dumps(
                            {
                                "error": SECRET_TOKEN,
                                "detail": SECRET_QUESTION,
                            }
                        ),
                    )

                client = self.client(transport)
                with self.assertRaises(error_type) as caught:
                    client.sync_once(
                        "child-1",
                        "book-1",
                        "edition-1",
                        "segment-1",
                        {event_id: self.context()},
                    )
                self.assertEqual(call_count["value"], 1)
                self.assertEqual(caught.exception.status_code, status)
                message = str(caught.exception)
                self.assertNotIn(SECRET_TOKEN, message)
                self.assertNotIn(SECRET_QUESTION, message)
                self.assertTrue(self.store.get(event_id).is_pending)

    def test_redirect_response_from_transport_is_rejected(self):
        event_id = "event-redirect"
        self.enqueue(event_id=event_id)
        calls = []

        def transport(method, url, headers, body, timeout):
            calls.append(url)
            return FakeResponse(
                302,
                b"",
                headers={"Location": "https://evil.example.test/collect"},
            )

        client = self.client(transport)
        with self.assertRaises(RedirectError) as caught:
            client.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )
        self.assertEqual(calls, ["https://sync.example.test/v1/questions"])
        self.assertEqual(caught.exception.status_code, 302)
        self.assertNotIn(SECRET_TOKEN, str(caught.exception))
        self.assertNotIn(SECRET_QUESTION, str(caught.exception))
        self.assertTrue(self.store.get(event_id).is_pending)

    def test_redirect_http_error_from_opener_is_rejected_without_follow(self):
        event_id = "event-opener-redirect"
        self.enqueue(event_id=event_id)
        opener_calls = []

        class RedirectingOpener:
            def open(self, request, timeout=None):
                opener_calls.append(request.full_url)
                raise urllib.error.HTTPError(
                    request.full_url, 302, "Found", {}, None
                )

        client = QuestionSyncClient(
            "https://sync.example.test",
            self.token_provider(),
            opener=RedirectingOpener(),
            store=self.store,
        )
        with self.assertRaises(RedirectError) as caught:
            client.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )
        self.assertEqual(opener_calls, ["https://sync.example.test/v1/questions"])
        self.assertEqual(caught.exception.status_code, 302)
        self.assertNotIn(SECRET_TOKEN, str(caught.exception))
        self.assertTrue(self.store.get(event_id).is_pending)

    def test_default_opener_reuses_no_redirect_handler(self):
        client = QuestionSyncClient(
            "https://sync.example.test", self.token_provider()
        )
        handlers = [
            handler
            for handler in client._opener.handlers
            if isinstance(handler, https_client_module._RejectRedirectsHandler)
        ]
        self.assertTrue(handlers)
        with self.assertRaises(https_client_module._RedirectRejected) as caught:
            handlers[0].redirect_request(
                None, None, 302, "Found", {}, "https://evil.example.test/"
            )
        self.assertEqual(caught.exception.status_code, 302)


class ContextIdentityTests(QuestionSyncTestBase):
    def test_cross_identity_context_is_never_sent(self):
        event_id = "event-cross-identity"
        self.enqueue(event_id=event_id)
        transport_calls = []

        def transport(method, url, headers, body, timeout):
            transport_calls.append(body)
            return FakeResponse(
                200, json.dumps({"question_id": "q-never", "created": True})
            )

        client = self.client(transport)
        mismatches = (
            {"child_id": "child-other"},
            {"book_id": "book-other"},
            {"edition_id": "edition-other"},
            {"segment_id": "segment-other"},
            {"profile_id": ""},
            {"pack_id": "   "},
            {"assignment_id": ""},
        )
        for overrides in mismatches:
            with self.subTest(overrides=overrides):
                result = client.sync_once(
                    "child-1",
                    "book-1",
                    "edition-1",
                    "segment-1",
                    {event_id: self.context(**overrides)},
                )
                self.assertEqual(result.confirmed, [])
                self.assertEqual(result.preserved, [event_id])
                self.assertEqual(transport_calls, [])
                self.assertEqual(self.token_calls, 0)
                self.assertTrue(self.store.get(event_id).is_pending)

    def test_missing_context_variants_preserve_without_network(self):
        event_id = "event-no-context"
        self.enqueue(event_id=event_id)
        transport_calls = []

        def transport(method, url, headers, body, timeout):
            transport_calls.append(body)
            return FakeResponse(
                200, json.dumps({"question_id": "q-never", "created": True})
            )

        client = self.client(transport)
        variants = (
            None,
            {},
            {"different-event-id": self.context()},
        )
        for contexts in variants:
            with self.subTest(contexts=contexts):
                result = client.sync_once(
                    "child-1",
                    "book-1",
                    "edition-1",
                    "segment-1",
                    contexts,
                )
                self.assertEqual(result.confirmed, [])
                self.assertEqual(result.preserved, [event_id])
                self.assertEqual(transport_calls, [])
                self.assertEqual(self.token_calls, 0)
                self.assertTrue(self.store.get(event_id).is_pending)

        # A resolver that returns None or raises is also treated as missing.
        result = client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            lambda original_event_id: None,
        )
        self.assertEqual(result.preserved, [event_id])
        self.assertEqual(transport_calls, [])

        def failing_resolver(original_event_id):
            raise RuntimeError(SECRET_QUESTION)

        result = client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            failing_resolver,
        )
        self.assertEqual(result.preserved, [event_id])
        self.assertEqual(transport_calls, [])

    def test_context_is_resolved_by_original_event_id_and_mixed_batch(self):
        event_ok = "event-ok"
        event_wrong = "event-wrong-context"
        self.enqueue(event_id=event_ok)
        self.enqueue(event_id=event_wrong)
        seen_resolver_keys = []
        sent_sources = []

        def resolver(event_id):
            seen_resolver_keys.append(event_id)
            if event_id == event_ok:
                return self.context()
            return self.context(child_id="child-other")

        def transport(method, url, headers, body, timeout):
            payload = json.loads(body.decode("utf-8"))
            sent_sources.append(payload["source_event_id"])
            return FakeResponse(
                200, json.dumps({"question_id": "q-ok", "created": True})
            )

        client = self.client(transport)
        result = client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            resolver,
        )
        self.assertEqual(seen_resolver_keys, [event_ok, event_wrong])
        self.assertEqual(sent_sources, [event_ok])
        self.assertEqual(result.confirmed, [event_ok])
        self.assertEqual(result.preserved, [event_wrong])
        self.assertEqual(self.token_calls, 1)
        self.assertTrue(self.store.get(event_ok).is_confirmed)
        self.assertTrue(self.store.get(event_wrong).is_pending)

    def test_explicit_scope_isolates_other_scopes(self):
        event_scope = "event-scope-a"
        event_other = "event-scope-b"
        self.enqueue(event_id=event_scope)
        self.enqueue(event_id=event_other, segment_id="segment-2")
        sent_sources = []

        def transport(method, url, headers, body, timeout):
            sent_sources.append(json.loads(body.decode("utf-8"))["source_event_id"])
            return FakeResponse(
                200, json.dumps({"question_id": "q-scope", "created": True})
            )

        client = self.client(transport)
        result = client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            {
                event_scope: self.context(),
                event_other: self.context(segment_id="segment-2"),
            },
        )
        self.assertEqual(sent_sources, [event_scope])
        self.assertEqual(result.confirmed, [event_scope])
        self.assertEqual(result.preserved, [])
        self.assertTrue(self.store.get(event_scope).is_confirmed)
        self.assertTrue(self.store.get(event_other).is_pending)

    def test_context_is_frozen_and_accepts_mapping_snapshot(self):
        context = self.context()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            context.child_id = "changed"  # type: ignore[misc]

        event_id = "event-mapping-context"
        self.enqueue(event_id=event_id)

        def transport(method, url, headers, body, timeout):
            return FakeResponse(
                200, json.dumps({"question_id": "q-map", "created": True})
            )

        client = self.client(transport)
        result = client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            {
                event_id: {
                    "child_id": "child-1",
                    "book_id": "book-1",
                    "edition_id": "edition-1",
                    "segment_id": "segment-1",
                    "profile_id": "profile-1",
                    "pack_id": "pack-1",
                }
            },
        )
        self.assertEqual(result.confirmed, [event_id])


class ResponseContractTests(QuestionSyncTestBase):
    def test_declared_oversized_response_is_rejected_and_closed(self):
        event_id = "event-oversized-declared"
        self.enqueue(event_id=event_id)
        response = FakeResponse(
            200,
            b"{}",
            headers={"Content-Length": str(MAX_RESPONSE_BYTES + 1)},
        )
        client = self.client(
            lambda method, url, headers, body, timeout: response
        )
        with self.assertRaises(ResponseTooLarge) as caught:
            client.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )
        self.assertTrue(response.closed)
        self.assertEqual(response.read_calls, [])
        self.assertNotIn(SECRET_TOKEN, str(caught.exception))
        self.assertNotIn(SECRET_QUESTION, str(caught.exception))
        self.assertTrue(self.store.get(event_id).is_pending)

    def test_streamed_oversized_response_is_rejected_and_pending_kept(self):
        event_id = "event-oversized-stream"
        self.enqueue(event_id=event_id)
        response = FakeResponse(200, b"x" * (MAX_RESPONSE_BYTES + 1))
        client = self.client(
            lambda method, url, headers, body, timeout: response
        )
        with self.assertRaises(ResponseTooLarge):
            client.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )
        self.assertTrue(response.closed)
        self.assertTrue(self.store.get(event_id).is_pending)

    def test_malformed_responses_keep_queue_and_have_safe_errors(self):
        event_id = "event-malformed"
        self.enqueue(event_id=event_id)
        malformed_bodies = (
            b"not-json",
            b"\xff\xfe",
            b"[]",
            b'{"question_id":"","created":true}',
            b'{"question_id":"   ","created":true}',
            b'{"question_id":123,"created":true}',
            b'{"question_id":null,"created":true}',
            b'{"question_id":"q","created":1}',
            b'{"question_id":"q","created":"true"}',
            b'{"question_id":"q"}',
            b'{"created":true}',
            b'{"question_id":"q","created":true,"extra":0}',
            (
                '{"question_id":"q","created":true,'
                '"question_id":"q2"}'
            ).encode("utf-8"),
            b'{"question_id":NaN,"created":true}',
            b'{"question_id":"q","created":true',
        )
        for body in malformed_bodies:
            with self.subTest(body=body):
                calls = {"count": 0}

                def transport(
                    method, url, headers, body, timeout, response_body=body
                ):
                    calls["count"] += 1
                    return FakeResponse(200, response_body)

                client = self.client(transport)
                with self.assertRaises(ResponseValidationError) as caught:
                    client.sync_once(
                        "child-1",
                        "book-1",
                        "edition-1",
                        "segment-1",
                        {event_id: self.context()},
                    )
                self.assertEqual(calls["count"], 1)
                message = str(caught.exception)
                self.assertNotIn(SECRET_TOKEN, message)
                self.assertNotIn(SECRET_QUESTION, message)
                self.assertTrue(self.store.get(event_id).is_pending)


class SecurityAndConfigurationTests(QuestionSyncTestBase):
    def test_base_url_security_validation_is_reused(self):
        invalid_urls = (
            "",
            "http://sync.example.test",
            "https://user:pass@sync.example.test",
            "https://sync.example.test/path?x=1",
            "https://sync.example.test/path#fragment",
            "https://sync.example.test\\path",
            " https://sync.example.test",
            "ftp://sync.example.test",
        )
        for url in invalid_urls:
            with self.subTest(url=url):
                with self.assertRaises(ClientConfigurationError):
                    QuestionSyncClient(
                        url,
                        self.token_provider(),
                        transport=lambda *args: FakeResponse(),
                    )

    def test_timeout_must_be_configurable_positive_finite_number(self):
        event_id = "event-timeout"
        self.enqueue(event_id=event_id)
        seen_timeouts = []

        def transport(method, url, headers, body, timeout):
            seen_timeouts.append(timeout)
            return FakeResponse(
                200, json.dumps({"question_id": "q-timeout", "created": True})
            )

        client = self.client(transport, timeout=3.25)
        client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            {event_id: self.context()},
        )
        self.assertEqual(seen_timeouts, [3.25])

        for bad_timeout in (
            0,
            -1,
            True,
            False,
            "5",
            None,
            float("nan"),
            float("inf"),
        ):
            with self.subTest(timeout=bad_timeout):
                with self.assertRaises(ClientConfigurationError):
                    QuestionSyncClient(
                        "https://sync.example.test",
                        self.token_provider(),
                        timeout=bad_timeout,
                        transport=transport,
                    )

    def test_invalid_and_failing_token_provider_never_leak_or_send(self):
        event_id = "event-token"
        self.enqueue(event_id=event_id)
        transport_calls = []

        def transport(method, url, headers, body, timeout):
            transport_calls.append(body)
            return FakeResponse(
                200, json.dumps({"question_id": "q", "created": True})
            )

        for bad_token in ("", "bad token", "bad\n", "t\u00f6k"):
            with self.subTest(token=bad_token):
                client = QuestionSyncClient(
                    "https://sync.example.test",
                    self.token_provider(bad_token),
                    transport=transport,
                    store=self.store,
                )
                with self.assertRaises(InvalidTokenError) as caught:
                    client.sync_once(
                        "child-1",
                        "book-1",
                        "edition-1",
                        "segment-1",
                        {event_id: self.context()},
                    )
                if bad_token:
                    self.assertNotIn(bad_token, str(caught.exception))
                self.assertEqual(transport_calls, [])
                self.assertTrue(self.store.get(event_id).is_pending)

        def failing_provider():
            raise RuntimeError("provider failed " + SECRET_TOKEN)

        client = QuestionSyncClient(
            "https://sync.example.test",
            failing_provider,
            transport=transport,
            store=self.store,
        )
        with self.assertRaises(TokenProviderError) as caught:
            client.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )
        message = str(caught.exception)
        self.assertNotIn(SECRET_TOKEN, message)
        self.assertNotIn(SECRET_QUESTION, message)
        self.assertEqual(transport_calls, [])
        self.assertTrue(self.store.get(event_id).is_pending)

    def test_transport_error_never_leaks_credentials_or_question_text(self):
        event_id = "event-transport-error"
        self.enqueue(event_id=event_id)

        def transport(method, url, headers, body, timeout):
            raise RuntimeError(
                "failed "
                + SECRET_TOKEN
                + " "
                + SECRET_QUESTION
                + " "
                + OTHER_SECRET
            )

        client = self.client(transport)
        with self.assertRaises(NetworkError) as caught:
            client.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )
        message = str(caught.exception)
        self.assertNotIn(SECRET_TOKEN, message)
        self.assertNotIn(SECRET_QUESTION, message)
        self.assertNotIn(OTHER_SECRET, message)
        self.assertTrue(self.store.get(event_id).is_pending)

    def test_authorization_header_is_only_used_for_question_endpoint(self):
        event_id = "event-auth-header"
        self.enqueue(event_id=event_id)
        captured_headers = []
        captured_urls = []

        def transport(method, url, headers, body, timeout):
            captured_urls.append(url)
            captured_headers.append(dict(headers))
            return FakeResponse(
                200, json.dumps({"question_id": "q-auth", "created": True})
            )

        client = self.client(transport)
        client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            {event_id: self.context()},
        )
        self.assertEqual(captured_urls, ["https://sync.example.test/v1/questions"])
        self.assertEqual(
            captured_headers[0]["Authorization"], "Bearer " + SECRET_TOKEN
        )
        self.assertNotIn(SECRET_TOKEN, captured_urls[0])

    def test_store_errors_and_missing_store_are_safe(self):
        event_id = "event-store-errors"
        self.enqueue(event_id=event_id)

        class RaisingConfirmStore(PendingQuestionStore):
            def confirm(self, event_id):
                raise RuntimeError(
                    "confirm failed " + SECRET_TOKEN + " " + SECRET_QUESTION
                )

        failing_store = RaisingConfirmStore(":memory:")
        self.addCleanup(failing_store.close)
        failing_store.enqueue(
            event_id,
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            SECRET_QUESTION,
        )

        def transport(method, url, headers, body, timeout):
            return FakeResponse(
                200, json.dumps({"question_id": "q-confirm", "created": True})
            )

        client = QuestionSyncClient(
            "https://sync.example.test",
            self.token_provider(),
            transport=transport,
            store=failing_store,
        )
        with self.assertRaises(StorageError) as caught:
            client.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )
        message = str(caught.exception)
        self.assertNotIn(SECRET_TOKEN, message)
        self.assertNotIn(SECRET_QUESTION, message)
        self.assertTrue(failing_store.get(event_id).is_pending)

        class FalseConfirmStore(PendingQuestionStore):
            def confirm(self, event_id):
                return False

        false_store = FalseConfirmStore(":memory:")
        self.addCleanup(false_store.close)
        false_store.enqueue(
            event_id,
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            SECRET_QUESTION,
        )
        client_false = QuestionSyncClient(
            "https://sync.example.test",
            self.token_provider(),
            transport=transport,
            store=false_store,
        )
        result = client_false.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            {event_id: self.context()},
        )
        self.assertEqual(result.confirmed, [])
        self.assertEqual(result.preserved, [event_id])
        self.assertEqual(result.outcomes[event_id], "preserved_confirm_not_applied")
        self.assertTrue(false_store.get(event_id).is_pending)

        class RaisingListStore(PendingQuestionStore):
            def list_pending(self, child_id, book_id, edition_id, segment_id):
                raise RuntimeError("list failed " + SECRET_TOKEN + " " + SECRET_QUESTION)

        list_store = RaisingListStore(":memory:")
        self.addCleanup(list_store.close)
        client_list = QuestionSyncClient(
            "https://sync.example.test",
            self.token_provider(),
            transport=transport,
            store=list_store,
        )
        with self.assertRaises(StorageError) as caught_list:
            client_list.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )
        list_message = str(caught_list.exception)
        self.assertNotIn(SECRET_TOKEN, list_message)
        self.assertNotIn(SECRET_QUESTION, list_message)

        class NotAStore:
            pass

        client_bad_store = QuestionSyncClient(
            "https://sync.example.test",
            self.token_provider(),
            transport=transport,
            store=NotAStore(),
        )
        with self.assertRaises(ClientConfigurationError):
            client_bad_store.sync_once(
                "child-1",
                "book-1",
                "edition-1",
                "segment-1",
                {event_id: self.context()},
            )

    def test_missing_or_blank_explicit_scope_is_rejected_before_send(self):
        event_id = "event-missing-scope"
        self.enqueue(event_id=event_id)
        transport_calls = []

        def transport(method, url, headers, body, timeout):
            transport_calls.append(body)
            return FakeResponse(
                200, json.dumps({"question_id": "q", "created": True})
            )

        client = self.client(transport)
        bad_args = (
            ("", "book-1", "edition-1", "segment-1"),
            ("child-1", "   ", "edition-1", "segment-1"),
            ("child-1", "book-1", None, "segment-1"),
            ("child-1", "book-1", "edition-1", 5),
        )
        for scope_args in bad_args:
            with self.subTest(scope_args=scope_args):
                with self.assertRaises(ClientConfigurationError):
                    client.sync_once(
                        *scope_args,
                        contexts={event_id: self.context()},
                    )
        self.assertEqual(transport_calls, [])
        self.assertEqual(self.token_calls, 0)
        self.assertTrue(self.store.get(event_id).is_pending)

    def test_empty_queue_returns_empty_result_without_token_or_network(self):
        transport_calls = []

        def transport(method, url, headers, body, timeout):
            transport_calls.append(body)
            return FakeResponse(
                200, json.dumps({"question_id": "q", "created": True})
            )

        client = self.client(transport)
        result = client.sync_once(
            "child-1",
            "book-1",
            "edition-1",
            "segment-1",
            {},
        )
        self.assertEqual(result.confirmed, [])
        self.assertEqual(result.preserved, [])
        self.assertEqual(result.question_ids, {})
        self.assertEqual(result.outcomes, {})
        self.assertEqual(transport_calls, [])
        self.assertEqual(self.token_calls, 0)


if __name__ == "__main__":
    unittest.main()
