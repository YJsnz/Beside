"""Unit tests for the bounded family delivery readiness acknowledgement client.

These tests never touch the network: every client is given an injected fake
transport (or a local fake opener/response).  Run with
``python -m unittest tests.test_delivery_ack`` from the repo root.
"""

from __future__ import annotations

import json
import math
import sys
import unittest
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from device.reader.library import delivery_ack, pack_client  # noqa: E402


TOKEN = "SUPER-SECRET-DEVICE-TOKEN-XYZ"
DELIVERY_ID = "delivery-1"
PROFILE_ID = "profile-1"
PACK_ID = "pack-1"


def valid_ack(delivery_id: str = DELIVERY_ID) -> Dict[str, Any]:
    return {"delivery_id": delivery_id, "status": "ready"}


def ack_bytes(
    delivery_id: str = DELIVERY_ID,
    status: Any = "ready",
) -> bytes:
    return json.dumps(
        {"delivery_id": delivery_id, "status": status},
        separators=(",", ":"),
    ).encode("utf-8")


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


class FakeResponse:
    """Small response-like object compatible with the client contract."""

    def __init__(
        self,
        body: bytes = b"",
        status: int = 200,
        headers: Optional[Dict[str, Any]] = None,
        read_error: Optional[BaseException] = None,
    ) -> None:
        self.status = status
        self.headers = dict(headers or {})
        self._body = body
        self._offset = 0
        self._read_error = read_error
        self.read_calls: List[Any] = []
        self.closed = False

    def read(self, amount: int = -1) -> bytes:
        self.read_calls.append(amount)
        if self._read_error is not None:
            raise self._read_error
        if amount is None or amount < 0:
            chunk = self._body[self._offset :]
            self._offset = len(self._body)
            return chunk
        chunk = self._body[self._offset : self._offset + amount]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeTransport:
    """Injectable transport recording every call."""

    def __init__(
        self,
        response: Any = None,
        error: Optional[BaseException] = None,
    ) -> None:
        self.response = response
        self.error = error
        self.calls: List[Dict[str, Any]] = []

    def __call__(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: bytes,
        timeout: float,
    ) -> Any:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        if self.error is not None:
            raise self.error
        return self.response


class TokenProvider:
    def __init__(self, token: Any = TOKEN, error: Optional[BaseException] = None):
        self.token = token
        self.error = error
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.token


def make_client(
    transport: Any,
    token_provider: Any = None,
    base_url: str = "https://api.example.test",
    timeout: float = 3.5,
    **kwargs: Any,
) -> delivery_ack.DeliveryAckClient:
    if token_provider is None:
        token_provider = TokenProvider()
    return delivery_ack.DeliveryAckClient(
        base_url,
        token_provider,
        timeout=timeout,
        transport=transport,
        **kwargs,
    )


class SuccessTests(unittest.TestCase):
    def test_success_sends_exact_post_and_returns_parsed_ack(self) -> None:
        response = FakeResponse(ack_bytes("deliv#1?x=1"))
        transport = FakeTransport(response)
        provider = TokenProvider()
        client = make_client(
            transport,
            provider,
            base_url="https://api.example.test/root/",
        )

        result = client.acknowledge_delivery(
            "deliv#1?x=1",
            "prof&1=2",
            "pack/1?x=1",
        )

        self.assertEqual(result, valid_ack("deliv#1?x=1"))
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(
            call["url"],
            "https://api.example.test/root/v1/family-plan-deliveries/"
            "deliv%231%3Fx%3D1/ack",
        )
        self.assertEqual(
            call["body"],
            b'{"profile_id":"prof&1=2","pack_id":"pack/1?x=1"}',
        )
        self.assertEqual(
            json.loads(call["body"].decode("utf-8")),
            {"profile_id": "prof&1=2", "pack_id": "pack/1?x=1"},
        )
        self.assertEqual(call["timeout"], 3.5)
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(call["headers"]["Accept"], "application/json")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertNotIn("assignment_id", call["url"])
        self.assertTrue(response.closed)

    def test_success_accepts_reordered_pretty_response_json(self) -> None:
        raw = (
            '{\n  "status": "ready",\n'
            '  "delivery_id": "delivery-1"\n}'
        ).encode("utf-8")
        response = FakeResponse(raw)
        transport = FakeTransport(response)
        client = make_client(transport)

        result = client.acknowledge_delivery(
            DELIVERY_ID, PROFILE_ID, PACK_ID
        )

        self.assertEqual(result, {"delivery_id": DELIVERY_ID, "status": "ready"})
        self.assertEqual(
            transport.calls[0]["url"],
            "https://api.example.test/v1/family-plan-deliveries/"
            "delivery-1/ack",
        )
        self.assertTrue(response.closed)

    def test_method_aliases_send_the_same_request(self) -> None:
        for method_name in (
            "acknowledge_delivery",
            "ack_delivery",
            "acknowledge",
            "ack",
        ):
            with self.subTest(method=method_name):
                response = FakeResponse(ack_bytes())
                transport = FakeTransport(response)
                provider = TokenProvider()
                client = make_client(transport, provider)

                result = getattr(client, method_name)(
                    DELIVERY_ID, PROFILE_ID, PACK_ID
                )

                self.assertEqual(result, valid_ack())
                self.assertEqual(provider.calls, 1)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(transport.calls[0]["method"], "POST")
                self.assertTrue(response.closed)

    def test_module_level_convenience_wrappers(self) -> None:
        for wrapper in (
            delivery_ack.acknowledge_delivery,
            delivery_ack.ack_delivery,
        ):
            with self.subTest(wrapper=wrapper.__name__):
                response = FakeResponse(ack_bytes())
                transport = FakeTransport(response)
                provider = TokenProvider()
                result = wrapper(
                    DELIVERY_ID,
                    PROFILE_ID,
                    PACK_ID,
                    base_url="https://api.example.test",
                    token_provider=provider,
                    transport=transport,
                    timeout=2.0,
                )
                self.assertEqual(result, valid_ack())
                self.assertEqual(provider.calls, 1)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(transport.calls[0]["timeout"], 2.0)
                self.assertTrue(response.closed)

    def test_urllib_request_shape_with_injected_opener(self) -> None:
        captured: List[Any] = []
        response = FakeResponse(ack_bytes())

        def opener(request: Any, timeout: float) -> Any:
            captured.append((request, timeout))
            return response

        client = delivery_ack.DeliveryAckClient(
            "https://api.example.test/prefix",
            TokenProvider(),
            timeout=2.0,
            opener=opener,
        )
        result = client.acknowledge_delivery(
            DELIVERY_ID, PROFILE_ID, PACK_ID
        )

        self.assertEqual(result, valid_ack())
        self.assertEqual(len(captured), 1)
        request, timeout = captured[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, (
            "https://api.example.test/prefix/v1/family-plan-deliveries/"
            "delivery-1/ack"
        ))
        self.assertEqual(
            request.data,
            b'{"profile_id":"profile-1","pack_id":"pack-1"}',
        )
        self.assertEqual(
            request.get_header("Authorization"), "Bearer " + TOKEN
        )
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assertEqual(
            request.get_header("Content-type"), "application/json"
        )
        self.assertEqual(timeout, 2.0)
        self.assertTrue(response.closed)


class InheritanceCompatibilityTests(unittest.TestCase):
    def test_ack_client_preserves_inherited_manifest_url_builder(self) -> None:
        client = make_client(FakeTransport(FakeResponse(ack_bytes())))
        self.assertEqual(
            client._build_url("pack-1", "profile-1", None),
            "https://api.example.test/v1/packs/pack-1/manifest"
            "?profile_id=profile-1",
        )
        self.assertEqual(
            client._build_ack_url(DELIVERY_ID),
            "https://api.example.test/v1/family-plan-deliveries/"
            "delivery-1/ack",
        )


class RequestValidationTests(unittest.TestCase):
    def test_invalid_identifiers_fail_before_token_or_transport(self) -> None:
        invalid_ids = [
            None,
            5,
            True,
            b"id-1",
            "",
            " ",
            "not valid",
            "line\nbreak",
            "tab\tchar",
            "caf\u00e9",
            "x" * (delivery_ack.MAX_ID_LENGTH + 1),
        ]
        for bad in invalid_ids:
            with self.subTest(bad=bad):
                transport = FakeTransport(FakeResponse(ack_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_ack.InvalidIdentifierError
                ):
                    client.acknowledge_delivery(bad, PROFILE_ID, PACK_ID)
                with self.assertRaises(
                    delivery_ack.InvalidIdentifierError
                ):
                    client.acknowledge_delivery(
                        DELIVERY_ID, bad, PACK_ID
                    )
                with self.assertRaises(
                    delivery_ack.InvalidIdentifierError
                ):
                    client.acknowledge_delivery(
                        DELIVERY_ID, PROFILE_ID, bad
                    )

                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])

    def test_unsafe_delivery_path_ids_are_rejected_without_request(self) -> None:
        unsafe_delivery_ids = [
            ".",
            "..",
            "/",
            "\\",
            "a/b",
            "a\\b",
            "../escape",
            "..\\escape",
            "delivery/../other",
            "\\server\\share",
        ]
        for bad in unsafe_delivery_ids:
            with self.subTest(bad=bad):
                transport = FakeTransport(FakeResponse(ack_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_ack.InvalidIdentifierError
                ):
                    client.acknowledge_delivery(bad, PROFILE_ID, PACK_ID)

                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])

    def test_max_length_identifiers_are_accepted(self) -> None:
        exact_id = "x" * delivery_ack.MAX_ID_LENGTH
        response = FakeResponse(ack_bytes(exact_id))
        transport = FakeTransport(response)
        client = make_client(transport)

        result = client.acknowledge_delivery(
            exact_id, exact_id, exact_id
        )

        self.assertEqual(result, valid_ack(exact_id))
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(response.closed)

    def test_module_level_wrapper_rejects_invalid_ids_before_request(self) -> None:
        transport = FakeTransport(FakeResponse(ack_bytes()))
        provider = TokenProvider()
        with self.assertRaises(delivery_ack.InvalidIdentifierError):
            delivery_ack.acknowledge_delivery(
                "../bad",
                PROFILE_ID,
                PACK_ID,
                base_url="https://api.example.test",
                token_provider=provider,
                transport=transport,
            )
        self.assertEqual(provider.calls, 0)
        self.assertEqual(transport.calls, [])

    def test_invalid_base_urls_are_rejected(self) -> None:
        invalid_urls = [
            None,
            123,
            "",
            "http://api.example.test",
            "ftp://api.example.test",
            "https://user:pass@api.example.test",
            "https://user@api.example.test",
            "https://api.example.test?x=1",
            "https://api.example.test#fragment",
            "https://api.example.test/path\\segment",
            "https://api.example.test/a b",
            "https://api.example.test/\n",
            "https:///path",
            "https://api.example.test:0",
            "https://api.example.test:99999",
            "https://api.example.test:notaport",
            "https://caf\u00e9.example.test",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                with self.assertRaises(
                    delivery_ack.ClientConfigurationError
                ):
                    delivery_ack.DeliveryAckClient(
                        url,
                        TokenProvider(),
                        transport=FakeTransport(),
                    )

    def test_valid_base_url_variants(self) -> None:
        for url in [
            "https://api.example.test",
            "https://api.example.test/",
            "https://api.example.test/prefix",
            "https://api.example.test:8443/prefix/",
            "HTTPS://api.example.test",
        ]:
            with self.subTest(url=url):
                response = FakeResponse(ack_bytes())
                client = delivery_ack.DeliveryAckClient(
                    url,
                    TokenProvider(),
                    transport=FakeTransport(response),
                )
                self.assertEqual(
                    client.acknowledge_delivery(
                        DELIVERY_ID, PROFILE_ID, PACK_ID
                    ),
                    valid_ack(),
                )
                self.assertTrue(response.closed)

    def test_invalid_timeout_and_limit_are_rejected(self) -> None:
        for timeout in [
            0,
            -1,
            math.nan,
            math.inf,
            -math.inf,
            True,
            "5",
            None,
        ]:
            with self.subTest(timeout=timeout):
                with self.assertRaises(
                    delivery_ack.ClientConfigurationError
                ):
                    delivery_ack.DeliveryAckClient(
                        "https://api.example.test",
                        TokenProvider(),
                        timeout=timeout,
                        transport=FakeTransport(),
                    )
        for value in [0, -1, True, 1.5, "10", None]:
            with self.subTest(max_response_bytes=value):
                with self.assertRaises(
                    delivery_ack.ClientConfigurationError
                ):
                    make_client(FakeTransport(), max_response_bytes=value)

    def test_invalid_injectables_configuration(self) -> None:
        with self.assertRaises(delivery_ack.ClientConfigurationError):
            delivery_ack.DeliveryAckClient(
                "https://api.example.test",
                "not-callable",
                transport=FakeTransport(),
            )
        with self.assertRaises(delivery_ack.ClientConfigurationError):
            delivery_ack.DeliveryAckClient(
                "https://api.example.test",
                TokenProvider(),
                transport="not-callable",
            )
        with self.assertRaises(delivery_ack.ClientConfigurationError):
            delivery_ack.DeliveryAckClient(
                "https://api.example.test",
                TokenProvider(),
                opener="not-an-opener",
            )
        with self.assertRaises(delivery_ack.ClientConfigurationError):
            delivery_ack.DeliveryAckClient(
                "https://api.example.test",
                TokenProvider(),
                opener=lambda request, timeout: None,
                transport=FakeTransport(),
            )


class HttpFailureTests(unittest.TestCase):
    def test_authentication_failures_are_sanitized_and_close_response(
        self,
    ) -> None:
        for status in (401, 403):
            with self.subTest(status=status):
                response = FakeResponse(
                    body=json_bytes({"error": "invalid credential " + TOKEN}),
                    status=status,
                )
                transport = FakeTransport(response)
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_ack.AuthenticationError
                ) as ctx:
                    client.acknowledge_delivery(
                        DELIVERY_ID, PROFILE_ID, PACK_ID
                    )

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertIsInstance(exc, delivery_ack.HttpStatusError)
                self.assertIsInstance(exc, pack_client.HttpStatusError)
                self.assertIsInstance(exc, delivery_ack.DeliveryAckError)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertNotIn(TOKEN, " ".join(map(str, exc.args)))
                self.assertIsNone(exc.__cause__)
                self.assertIsNone(exc.__context__)
                self.assertTrue(response.closed)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(provider.calls, 1)

    def test_other_http_statuses_raise_safe_status_error(self) -> None:
        for status in (400, 404, 409, 429, 500, 503):
            with self.subTest(status=status):
                response = FakeResponse(
                    body=json_bytes({"debug": TOKEN}),
                    status=status,
                )
                transport = FakeTransport(response)
                client = make_client(transport)

                with self.assertRaises(
                    delivery_ack.HttpStatusError
                ) as ctx:
                    client.acknowledge_delivery(
                        DELIVERY_ID, PROFILE_ID, PACK_ID
                    )

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertNotIsInstance(
                    exc, delivery_ack.AuthenticationError
                )
                self.assertNotIsInstance(exc, delivery_ack.RedirectError)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertTrue(response.closed)
                self.assertEqual(len(transport.calls), 1)

    def test_invalid_status_on_response_is_rejected(self) -> None:
        class NoStatusResponse(FakeResponse):
            def __init__(self) -> None:
                super().__init__(ack_bytes())
                del self.status

        response = NoStatusResponse()
        client = make_client(FakeTransport(response))
        with self.assertRaises(delivery_ack.ResponseValidationError):
            client.acknowledge_delivery(DELIVERY_ID, PROFILE_ID, PACK_ID)
        self.assertTrue(response.closed)

        for bad_status in (True, "200", None, 200.0):
            with self.subTest(status=bad_status):
                response = FakeResponse(ack_bytes(), status=bad_status)  # type: ignore[arg-type]
                client = make_client(FakeTransport(response))
                with self.assertRaises(
                    delivery_ack.ResponseValidationError
                ):
                    client.acknowledge_delivery(
                        DELIVERY_ID, PROFILE_ID, PACK_ID
                    )
                self.assertTrue(response.closed)


class ResponseValidationTests(unittest.TestCase):
    def _assert_invalid_response(
        self,
        body: bytes,
        delivery_id: str = DELIVERY_ID,
    ) -> delivery_ack.ResponseValidationError:
        response = FakeResponse(body=body)
        client = make_client(FakeTransport(response))
        with self.assertRaises(
            delivery_ack.ResponseValidationError
        ) as ctx:
            client.acknowledge_delivery(
                delivery_id, PROFILE_ID, PACK_ID
            )
        self.assertIsInstance(
            ctx.exception, pack_client.ResponseValidationError
        )
        self.assertIsInstance(ctx.exception, delivery_ack.ResponseError)
        self.assertTrue(response.closed)
        return ctx.exception

    def test_delivery_id_mismatch_is_rejected(self) -> None:
        self._assert_invalid_response(ack_bytes("other-delivery"))
        self._assert_invalid_response(ack_bytes("delivery-1 "))

        for bad_id in (None, 123, True, ["delivery-1"], {"id": "delivery-1"}):
            with self.subTest(bad_id=bad_id):
                self._assert_invalid_response(
                    json_bytes({"delivery_id": bad_id, "status": "ready"})
                )

    def test_non_ready_status_is_rejected(self) -> None:
        for bad_status in (
            "not-ready",
            "READY",
            "Ready",
            "ready ",
            "",
            "done",
            None,
            True,
            1,
            ["ready"],
        ):
            with self.subTest(status=bad_status):
                self._assert_invalid_response(
                    json_bytes(
                        {"delivery_id": DELIVERY_ID, "status": bad_status}
                    )
                )

    def test_unknown_and_missing_fields_are_rejected(self) -> None:
        bodies = [
            json_bytes(
                {
                    "delivery_id": DELIVERY_ID,
                    "status": "ready",
                    "extra": "value",
                }
            ),
            json_bytes(
                {
                    "delivery_id": DELIVERY_ID,
                    "status": "ready",
                    "pack_id": PACK_ID,
                }
            ),
            json_bytes({"delivery_id": DELIVERY_ID}),
            json_bytes({"status": "ready"}),
            json_bytes({}),
            json_bytes({"delivery_id": DELIVERY_ID, "status": "ready", "x": None}),
        ]
        for body in bodies:
            with self.subTest(body=body):
                self._assert_invalid_response(body)

    def test_duplicate_keys_are_rejected(self) -> None:
        bodies = [
            b'{"delivery_id":"delivery-1","delivery_id":"delivery-1",'
            b'"status":"ready"}',
            b'{"delivery_id":"delivery-1","status":"ready",'
            b'"status":"ready"}',
            b'{"delivery_id":"delivery-1","status":"ready",'
            b'"extra":{"a":1,"a":2}}',
        ]
        for body in bodies:
            with self.subTest(body=body):
                self._assert_invalid_response(body)

    def test_nonstandard_constants_and_non_finite_numbers_are_rejected(
        self,
    ) -> None:
        base = ack_bytes()
        for constant in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(constant=constant):
                body = base[:-1] + b',"extra":' + constant + b"}"
                self._assert_invalid_response(body)
        self._assert_invalid_response(
            b'{"delivery_id":1e999,"status":"ready"}'
        )
        self._assert_invalid_response(
            b'{"delivery_id":"delivery-1","status":1e999}'
        )

    def test_invalid_utf8_is_rejected(self) -> None:
        self._assert_invalid_response(b"\xff\xfe\x00not utf8")
        self._assert_invalid_response(b'{"delivery_id":"\xc3\x28"}')
        self._assert_invalid_response(
            b'{"delivery_id":"delivery-1","status":"ready\xff"}'
        )

    def test_malformed_json_and_trailing_data_are_rejected(self) -> None:
        base = ack_bytes()
        for body in (
            b"",
            b"not json",
            base + b" {}",
            b"{",
            b'{"delivery_id": "delivery-1"',
        ):
            with self.subTest(body=body):
                self._assert_invalid_response(body)

    def test_bom_is_rejected(self) -> None:
        self._assert_invalid_response(b"\xef\xbb\xbf" + ack_bytes())

    def test_non_object_roots_are_rejected(self) -> None:
        for body in (b"[]", b"null", b'"text"', b"1", b"true"):
            with self.subTest(body=body):
                self._assert_invalid_response(body)

    def test_response_errors_do_not_leak_body_or_set_context(self) -> None:
        bodies = [
            ('{"secret":"' + TOKEN + '", invalid').encode("utf-8"),
            b"\xff" + TOKEN.encode("utf-8"),
            json_bytes(
                {
                    "delivery_id": DELIVERY_ID,
                    "status": TOKEN,
                }
            ),
            json_bytes(
                {
                    "delivery_id": DELIVERY_ID,
                    "status": "ready",
                    "secret": TOKEN,
                }
            ),
        ]
        for body in bodies:
            with self.subTest(body=body):
                exc = self._assert_invalid_response(body)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertNotIn(TOKEN, " ".join(map(str, exc.args)))
                self.assertIsNone(exc.__cause__)
                self.assertIsNone(exc.__context__)


class ResponseSizeAndClosingTests(unittest.TestCase):
    def test_declared_content_length_over_limit_rejected_before_read(
        self,
    ) -> None:
        response = FakeResponse(
            body=ack_bytes(),
            headers={
                "Content-Length": str(
                    delivery_ack.MAX_RESPONSE_BYTES + 1
                )
            },
        )
        client = make_client(FakeTransport(response))

        with self.assertRaises(delivery_ack.ResponseTooLarge):
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )

        self.assertEqual(response.read_calls, [])
        self.assertTrue(response.closed)

    def test_streaming_body_over_limit_is_rejected_and_closed(self) -> None:
        body = b" " * (delivery_ack.MAX_RESPONSE_BYTES + 1)
        response = FakeResponse(body=body)
        client = make_client(FakeTransport(response))

        with self.assertRaises(delivery_ack.ResponseTooLarge):
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )

        self.assertTrue(response.closed)

    def test_custom_response_limit_boundary(self) -> None:
        raw = ack_bytes()
        over_response = FakeResponse(body=raw)
        over_client = make_client(
            FakeTransport(over_response),
            max_response_bytes=len(raw) - 1,
        )
        with self.assertRaises(delivery_ack.ResponseTooLarge):
            over_client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        self.assertTrue(over_response.closed)

        exact_response = FakeResponse(body=raw)
        exact_client = make_client(
            FakeTransport(exact_response),
            max_response_bytes=len(raw),
        )
        self.assertEqual(
            exact_client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            ),
            valid_ack(),
        )
        self.assertTrue(exact_response.closed)

    def test_response_is_closed_on_read_failure_and_missing_read(self) -> None:
        response = FakeResponse(
            body=ack_bytes(),
            read_error=RuntimeError("read exploded with " + TOKEN),
        )
        client = make_client(FakeTransport(response))

        with self.assertRaises(
            delivery_ack.ResponseValidationError
        ) as ctx:
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )

        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertTrue(response.closed)

        class NoReadResponse:
            status = 200
            headers: Dict[str, str] = {}

            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        no_read = NoReadResponse()
        client = make_client(FakeTransport(no_read))
        with self.assertRaises(delivery_ack.ResponseValidationError):
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        self.assertTrue(no_read.closed)

    def test_invalid_body_chunk_type_is_rejected_and_closed(self) -> None:
        class BadChunkResponse(FakeResponse):
            def read(self, amount: int = -1) -> Any:
                return 123

        response = BadChunkResponse(body=b"")
        client = make_client(FakeTransport(response))
        with self.assertRaises(delivery_ack.ResponseValidationError):
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        self.assertTrue(response.closed)

    def test_read_type_error_never_falls_back_to_unbounded_read(self) -> None:
        class TypeErrorResponse(FakeResponse):
            def read(self, *args: int) -> bytes:
                self.read_calls.append(args)
                if not args:
                    return ack_bytes()
                raise TypeError("read failed with " + TOKEN)

        response = TypeErrorResponse(body=ack_bytes())
        client = make_client(FakeTransport(response))

        with self.assertRaises(
            delivery_ack.ResponseValidationError
        ) as ctx:
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )

        exc = ctx.exception
        self.assertNotIn(TOKEN, str(exc))
        self.assertNotIn(TOKEN, repr(exc))
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        self.assertEqual(len(response.read_calls), 1)
        self.assertEqual(len(response.read_calls[0]), 1)
        self.assertIsInstance(response.read_calls[0][0], int)
        self.assertGreater(response.read_calls[0][0], 0)
        self.assertTrue(response.closed)

    def test_read_requiring_no_arguments_is_rejected_without_fallback(
        self,
    ) -> None:
        class NoArgOnlyResponse(FakeResponse):
            def read(self) -> bytes:  # type: ignore[override]
                self.read_calls.append(())
                return ack_bytes()

        response = NoArgOnlyResponse(body=ack_bytes())
        client = make_client(FakeTransport(response))

        with self.assertRaises(delivery_ack.ResponseValidationError):
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        self.assertEqual(response.read_calls, [])
        self.assertTrue(response.closed)


class RedirectAndNetworkTests(unittest.TestCase):
    def test_redirect_statuses_are_rejected_without_following(self) -> None:
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                response = FakeResponse(
                    body=(
                        b"redirecting to https://evil.example/?token="
                        + TOKEN.encode("utf-8")
                    ),
                    status=status,
                )
                transport = FakeTransport(response)
                client = make_client(transport)

                with self.assertRaises(
                    delivery_ack.RedirectError
                ) as ctx:
                    client.acknowledge_delivery(
                        DELIVERY_ID, PROFILE_ID, PACK_ID
                    )

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertIsInstance(exc, delivery_ack.HttpStatusError)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertIsNone(exc.__cause__)
                self.assertIsNone(exc.__context__)
                self.assertTrue(response.closed)
                self.assertEqual(len(transport.calls), 1)

    def test_default_opener_rejects_redirects(self) -> None:
        client = delivery_ack.DeliveryAckClient(
            "https://api.example.test",
            TokenProvider(),
        )
        handlers = getattr(client._opener, "handlers", [])
        self.assertTrue(
            any(
                isinstance(handler, pack_client._RejectRedirectsHandler)
                for handler in handlers
            )
        )
        handler = pack_client._RejectRedirectsHandler()
        with self.assertRaises(pack_client._RedirectRejected) as ctx:
            handler.redirect_request(
                None,
                None,
                302,
                "Found",
                {},
                "https://evil.example/steal",
            )
        self.assertEqual(ctx.exception.status_code, 302)

    def test_custom_opener_redirect_sentinel_is_mapped(self) -> None:
        def opener(request: Any, timeout: float) -> Any:
            raise pack_client._RedirectRejected(307)

        client = delivery_ack.DeliveryAckClient(
            "https://api.example.test",
            TokenProvider(),
            timeout=1.0,
            opener=opener,
        )
        with self.assertRaises(delivery_ack.RedirectError) as ctx:
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        self.assertEqual(ctx.exception.status_code, 307)

    def test_custom_opener_http_error_redirect_is_rejected(self) -> None:
        def opener(request: Any, timeout: float) -> Any:
            raise urllib.error.HTTPError(
                request.full_url,
                302,
                "Found",
                {},
                None,
            )

        client = delivery_ack.DeliveryAckClient(
            "https://api.example.test",
            TokenProvider(),
            timeout=1.0,
            opener=opener,
        )
        with self.assertRaises(delivery_ack.RedirectError) as ctx:
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        self.assertEqual(ctx.exception.status_code, 302)

    def test_network_failures_are_sanitized_without_retry_or_cause(
        self,
    ) -> None:
        errors = [
            RuntimeError("connect failed with token " + TOKEN),
            OSError("socket error " + TOKEN),
            urllib.error.URLError("dns failure " + TOKEN),
            ValueError("unexpected " + TOKEN),
            TimeoutError("timed out " + TOKEN),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                transport = FakeTransport(error=error)
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_ack.NetworkError
                ) as ctx:
                    client.acknowledge_delivery(
                        DELIVERY_ID, PROFILE_ID, PACK_ID
                    )

                exc = ctx.exception
                self.assertIsInstance(exc, delivery_ack.DeliveryAckError)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertNotIn(TOKEN, " ".join(map(str, exc.args)))
                self.assertIsNone(exc.__cause__)
                self.assertIsNone(exc.__context__)
                self.assertEqual(provider.calls, 1)
                self.assertEqual(len(transport.calls), 1)


class TokenAndCredentialTests(unittest.TestCase):
    def test_token_provider_exception_is_sanitized(self) -> None:
        provider = TokenProvider(
            error=RuntimeError("provider bug " + TOKEN)
        )
        transport = FakeTransport(FakeResponse(ack_bytes()))
        client = make_client(transport, provider)

        with self.assertRaises(
            delivery_ack.TokenProviderError
        ) as ctx:
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )

        exc = ctx.exception
        self.assertIsInstance(exc, delivery_ack.TokenError)
        self.assertNotIn(TOKEN, str(exc))
        self.assertNotIn(TOKEN, repr(exc))
        self.assertIsNone(exc.__cause__)
        self.assertIsNone(exc.__context__)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(transport.calls, [])

    def test_invalid_tokens_are_rejected_without_transport(self) -> None:
        invalid_tokens = [
            None,
            "",
            123,
            b"token",
            "token with space",
            "token\twith\ttab",
            "token\nnewline",
            "caf\u00e9-token",
            "x" * (pack_client.MAX_TOKEN_LENGTH + 1),
        ]
        for bad_token in invalid_tokens:
            with self.subTest(bad_token=bad_token):
                provider = TokenProvider(token=bad_token)
                transport = FakeTransport(FakeResponse(ack_bytes()))
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_ack.InvalidTokenError
                ) as ctx:
                    client.acknowledge_delivery(
                        DELIVERY_ID, PROFILE_ID, PACK_ID
                    )

                exc = ctx.exception
                if isinstance(bad_token, str) and bad_token:
                    self.assertNotIn(bad_token, str(exc))
                    self.assertNotIn(bad_token, repr(exc))
                self.assertEqual(provider.calls, 1)
                self.assertEqual(transport.calls, [])

    def test_credentials_never_appear_in_any_error(self) -> None:
        token = "credential-ABCDEF-0123456789"

        def make_error_client(
            transport: FakeTransport,
            provider: Any = None,
        ) -> Any:
            if provider is None:
                provider = TokenProvider(token=token)
            return make_client(transport, provider)

        cases: List[BaseException] = []

        for status in (401, 403, 500):
            response = FakeResponse(
                body=json_bytes({"secret": token}),
                status=status,
            )
            client = make_error_client(FakeTransport(response))
            with self.assertRaises(
                delivery_ack.DeliveryAckError
            ) as ctx:
                client.acknowledge_delivery(
                    DELIVERY_ID, PROFILE_ID, PACK_ID
                )
            cases.append(ctx.exception)
            self.assertTrue(response.closed)

        response = FakeResponse(
            body=b"https://evil.example/" + token.encode("utf-8"),
            status=302,
        )
        client = make_error_client(FakeTransport(response))
        with self.assertRaises(delivery_ack.DeliveryAckError) as ctx:
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        cases.append(ctx.exception)
        self.assertTrue(response.closed)

        client = make_error_client(
            FakeTransport(
                error=RuntimeError("transport saw " + token)
            )
        )
        with self.assertRaises(delivery_ack.DeliveryAckError) as ctx:
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        cases.append(ctx.exception)

        client = make_error_client(
            FakeTransport(FakeResponse(ack_bytes())),
            provider=TokenProvider(
                error=RuntimeError("token=" + token)
            ),
        )
        with self.assertRaises(delivery_ack.DeliveryAckError) as ctx:
            client.acknowledge_delivery(
                DELIVERY_ID, PROFILE_ID, PACK_ID
            )
        cases.append(ctx.exception)

        for body in (
            ('{"delivery_id":"' + token + '", broken').encode("utf-8"),
            b"\xff" + token.encode("utf-8"),
            json_bytes(
                {"delivery_id": DELIVERY_ID, "status": token}
            ),
            json_bytes(
                {
                    "delivery_id": token,
                    "status": "ready",
                }
            ),
            b'{"delivery_id":"delivery-1","status":"ready","pad":"'
            + token.encode("utf-8")
            + b'"}',
        ):
            response = FakeResponse(body=body)
            client = make_error_client(FakeTransport(response))
            with self.assertRaises(
                delivery_ack.DeliveryAckError
            ) as ctx:
                client.acknowledge_delivery(
                    DELIVERY_ID, PROFILE_ID, PACK_ID
                )
            cases.append(ctx.exception)
            self.assertTrue(response.closed)

        for exc in cases:
            self.assertNotIn(token, str(exc))
            self.assertNotIn(token, repr(exc))
            self.assertNotIn(token, " ".join(map(str, exc.args)))
            self.assertIsNone(exc.__cause__)
            self.assertIsNone(exc.__context__)


if __name__ == "__main__":
    unittest.main()
