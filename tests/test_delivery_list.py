"""Unit tests for the bounded family-plan delivery list HTTPS client.

These tests never touch the network: every client is given an injected fake
transport (or a local fake opener/response).  Run with
``python -m unittest tests.test_delivery_list`` from the repo root.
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

from device.reader.library import delivery_list, pack_client  # noqa: E402


TOKEN = "SUPER-SECRET-DELIVERY-TOKEN-XYZ"
PROFILE_ID = "profile-1"
CURSOR_1 = "cursor_1"
CURSOR_2 = "cursor_2"


def page_payload(
    items: Optional[List[Dict[str, Any]]] = None,
    next_cursor: Any = None,
) -> Dict[str, Any]:
    if items is None:
        items = [
            {"delivery_id": "d-001", "pack_id": "pack-1"},
            {"delivery_id": "d-002", "pack_id": "pack-2"},
        ]
    return {"items": items, "next_cursor": next_cursor}


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def page_bytes(
    items: Optional[List[Dict[str, Any]]] = None,
    next_cursor: Any = None,
) -> bytes:
    return json_bytes(page_payload(items, next_cursor))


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
) -> delivery_list.DeliveryListClient:
    if token_provider is None:
        token_provider = TokenProvider()
    return delivery_list.DeliveryListClient(
        base_url,
        token_provider,
        timeout=timeout,
        transport=transport,
        **kwargs,
    )


class SuccessTests(unittest.TestCase):
    def test_success_sends_exact_get_and_returns_immutable_page(self) -> None:
        response = FakeResponse(page_bytes(next_cursor=CURSOR_2))
        transport = FakeTransport(response)
        provider = TokenProvider()
        client = make_client(
            transport,
            provider,
            base_url="https://api.example.test/root/",
        )

        result = client.list_deliveries("prof&1=2")

        self.assertEqual(result.next_cursor, CURSOR_2)
        self.assertIsInstance(result.items, tuple)
        self.assertEqual(len(result.items), 2)
        first = result.items[0]
        self.assertIsInstance(first, delivery_list.DeliveryItem)
        self.assertEqual(first.delivery_id, "d-001")
        self.assertEqual(first.pack_id, "pack-1")
        self.assertEqual(first[0], "d-001")
        self.assertEqual(first[1], "pack-1")
        self.assertEqual(first["delivery_id"], "d-001")
        self.assertEqual(first["pack_id"], "pack-1")
        self.assertEqual(result.items[1].delivery_id, "d-002")
        self.assertEqual(result.items[1].pack_id, "pack-2")
        self.assertEqual(result["next_cursor"], CURSOR_2)
        self.assertEqual(result[0], result.items)

        with self.assertRaises(AttributeError):
            result.next_cursor = "other"  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            result.items = ()  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            first.delivery_id = "other"  # type: ignore[misc]

        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(
            call["url"],
            "https://api.example.test/root/v1/family-plan-deliveries"
            "?profile_id=prof%261%3D2&limit=50",
        )
        self.assertEqual(call["body"], b"")
        self.assertEqual(call["timeout"], 3.5)
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(call["headers"]["Accept"], "application/json")
        self.assertTrue(response.closed)

    def test_custom_limit_and_cursor_are_safely_encoded(self) -> None:
        response = FakeResponse(page_bytes(next_cursor=None))
        transport = FakeTransport(response)
        provider = TokenProvider()
        client = make_client(transport, provider)

        result = client.list_deliveries(
            "profile-1",
            cursor="abc_-DEF123",
            limit=100,
        )

        self.assertEqual(result.next_cursor, None)
        self.assertEqual(result.items[0].delivery_id, "d-001")
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(
            transport.calls[0]["url"],
            "https://api.example.test/v1/family-plan-deliveries"
            "?profile_id=profile-1&cursor=abc_-DEF123&limit=100",
        )
        self.assertTrue(response.closed)

    def test_limit_boundaries_and_max_cursor_length_are_accepted(self) -> None:
        for limit in (1, 100):
            with self.subTest(limit=limit):
                items = [
                    {"delivery_id": f"d-{index:03d}", "pack_id": "pack-1"}
                    for index in range(limit)
                ]
                response = FakeResponse(page_bytes(items, None))
                transport = FakeTransport(response)
                client = make_client(transport)
                result = client.list_deliveries(
                    PROFILE_ID, limit=limit
                )
                self.assertEqual(len(result.items), limit)
                self.assertIn(f"&limit={limit}", transport.calls[0]["url"])
                self.assertTrue(response.closed)

        long_cursor = "x" * delivery_list.MAX_CURSOR_LENGTH
        response = FakeResponse(page_bytes([], None))
        transport = FakeTransport(response)
        client = make_client(transport)
        result = client.list_deliveries(PROFILE_ID, cursor=long_cursor)
        self.assertEqual(result.items, ())
        self.assertEqual(
            transport.calls[0]["url"],
            "https://api.example.test/v1/family-plan-deliveries"
            f"?profile_id=profile-1&cursor={long_cursor}&limit=50",
        )
        self.assertTrue(response.closed)

    def test_empty_page_and_pretty_reordered_json_are_accepted(self) -> None:
        raw = (
            '{\n  "next_cursor": null,\n  "items": [\n'
            '    {"pack_id": "pack-1", "delivery_id": "d-001"}\n'
            "  ]\n}"
        ).encode("utf-8")
        response = FakeResponse(raw)
        transport = FakeTransport(response)
        client = make_client(transport)

        result = client.list_deliveries(PROFILE_ID)

        self.assertIsNone(result.next_cursor)
        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].delivery_id, "d-001")
        self.assertEqual(result.items[0].pack_id, "pack-1")
        self.assertTrue(response.closed)

    def test_pagination_uses_next_cursor_once_per_call(self) -> None:
        first_response = FakeResponse(
            page_bytes(
                [{"delivery_id": "d-001", "pack_id": "pack-1"}],
                next_cursor=CURSOR_1,
            )
        )
        second_response = FakeResponse(
            page_bytes(
                [{"delivery_id": "d-002", "pack_id": "pack-2"}],
                next_cursor=None,
            )
        )
        responses = [first_response, second_response]
        calls: List[Dict[str, Any]] = []

        def transport(
            method: str,
            url: str,
            headers: Dict[str, str],
            body: bytes,
            timeout: float,
        ) -> Any:
            calls.append({"method": method, "url": url})
            return responses.pop(0)

        provider = TokenProvider()
        client = make_client(transport, provider)

        first_page = client.list_deliveries(PROFILE_ID, limit=1)
        self.assertEqual(first_page.next_cursor, CURSOR_1)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("cursor=", calls[0]["url"])

        second_page = client.list_deliveries(
            PROFILE_ID, cursor=first_page.next_cursor, limit=1
        )
        self.assertIsNone(second_page.next_cursor)
        self.assertEqual(second_page.items[0].delivery_id, "d-002")
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            calls[1]["url"],
            "https://api.example.test/v1/family-plan-deliveries"
            f"?profile_id={PROFILE_ID}&cursor={CURSOR_1}&limit=1",
        )
        self.assertEqual(provider.calls, 2)
        self.assertTrue(first_response.closed)
        self.assertTrue(second_response.closed)

    def test_method_and_module_aliases_send_the_same_request(self) -> None:
        for method_name in (
            "list_deliveries",
            "fetch_deliveries",
            "list_page",
            "fetch_page",
            "list_family_plan_deliveries",
        ):
            with self.subTest(method=method_name):
                response = FakeResponse(page_bytes())
                transport = FakeTransport(response)
                provider = TokenProvider()
                client = make_client(transport, provider)

                result = getattr(client, method_name)(PROFILE_ID)

                self.assertEqual(result.items[0].delivery_id, "d-001")
                self.assertEqual(provider.calls, 1)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(transport.calls[0]["method"], "GET")
                self.assertTrue(response.closed)

        for wrapper in (
            delivery_list.list_deliveries,
            delivery_list.fetch_deliveries,
            delivery_list.fetch_page,
            delivery_list.list_family_plan_deliveries,
        ):
            with self.subTest(wrapper=wrapper.__name__):
                response = FakeResponse(page_bytes())
                transport = FakeTransport(response)
                provider = TokenProvider()
                result = wrapper(
                    PROFILE_ID,
                    base_url="https://api.example.test",
                    token_provider=provider,
                    transport=transport,
                    timeout=2.0,
                )
                self.assertEqual(result.items[0].delivery_id, "d-001")
                self.assertEqual(provider.calls, 1)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(transport.calls[0]["timeout"], 2.0)
                self.assertTrue(response.closed)

    def test_urllib_request_shape_with_injected_opener(self) -> None:
        captured: List[Any] = []
        response = FakeResponse(page_bytes())

        def opener(request: Any, timeout: float) -> Any:
            captured.append((request, timeout))
            return response

        client = delivery_list.DeliveryListClient(
            "https://api.example.test/prefix",
            TokenProvider(),
            timeout=2.0,
            opener=opener,
        )
        result = client.list_deliveries(PROFILE_ID, cursor=CURSOR_1, limit=25)

        self.assertEqual(result.items[0].delivery_id, "d-001")
        self.assertEqual(len(captured), 1)
        request, timeout = captured[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(
            request.full_url,
            "https://api.example.test/prefix/v1/family-plan-deliveries"
            f"?profile_id={PROFILE_ID}&cursor={CURSOR_1}&limit=25",
        )
        self.assertIsNone(request.data)
        self.assertEqual(
            request.get_header("Authorization"), "Bearer " + TOKEN
        )
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assertEqual(timeout, 2.0)
        self.assertTrue(response.closed)


class RequestValidationTests(unittest.TestCase):
    def test_invalid_profile_ids_fail_before_token_or_transport(self) -> None:
        invalid_ids = [
            None,
            5,
            True,
            b"profile-1",
            "",
            " ",
            "not valid",
            "line\nbreak",
            "tab\tchar",
            "caf\u00e9",
            "x" * (delivery_list.MAX_ID_LENGTH + 1),
        ]
        for bad in invalid_ids:
            with self.subTest(bad=bad):
                transport = FakeTransport(FakeResponse(page_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_list.InvalidIdentifierError
                ):
                    client.list_deliveries(bad)

                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])

    def test_invalid_limits_fail_before_token_or_transport(self) -> None:
        invalid_limits = [
            0,
            -1,
            101,
            1000,
            True,
            False,
            1.5,
            50.0,
            "50",
            None,
            [],
            {},
        ]
        for bad in invalid_limits:
            with self.subTest(limit=bad):
                transport = FakeTransport(FakeResponse(page_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_list.InvalidLimitError
                ) as ctx:
                    client.list_deliveries(PROFILE_ID, limit=bad)  # type: ignore[arg-type]

                self.assertIsInstance(
                    ctx.exception, delivery_list.RequestValidationError
                )
                self.assertIsInstance(
                    ctx.exception, pack_client.RequestValidationError
                )
                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])

    def test_invalid_cursors_fail_before_token_or_transport(self) -> None:
        invalid_cursors = [
            "",
            "=",
            "a=",
            "abc=",
            "ab+c",
            "ab/c",
            "ab cd",
            "ab\ncd",
            "a.b",
            "caf\u00e9",
            "x" * (delivery_list.MAX_CURSOR_LENGTH + 1),
            5,
            True,
            b"abc",
            [],
            {},
        ]
        for bad in invalid_cursors:
            with self.subTest(cursor=bad):
                transport = FakeTransport(FakeResponse(page_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_list.InvalidCursorError
                ) as ctx:
                    client.list_deliveries(PROFILE_ID, cursor=bad)  # type: ignore[arg-type]

                self.assertIsInstance(
                    ctx.exception, delivery_list.RequestValidationError
                )
                self.assertIsInstance(
                    ctx.exception, pack_client.RequestValidationError
                )
                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])

    def test_module_level_wrapper_rejects_invalid_input_before_request(
        self,
    ) -> None:
        transport = FakeTransport(FakeResponse(page_bytes()))
        provider = TokenProvider()
        with self.assertRaises(delivery_list.InvalidCursorError):
            delivery_list.list_deliveries(
                PROFILE_ID,
                cursor="bad=",
                base_url="https://api.example.test",
                token_provider=provider,
                transport=transport,
            )
        with self.assertRaises(delivery_list.InvalidLimitError):
            delivery_list.list_deliveries(
                PROFILE_ID,
                limit=101,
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
                    delivery_list.ClientConfigurationError
                ):
                    delivery_list.DeliveryListClient(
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
                response = FakeResponse(page_bytes())
                client = delivery_list.DeliveryListClient(
                    url,
                    TokenProvider(),
                    transport=FakeTransport(response),
                )
                self.assertEqual(
                    client.list_deliveries(PROFILE_ID).items[0].delivery_id,
                    "d-001",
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
                    delivery_list.ClientConfigurationError
                ):
                    delivery_list.DeliveryListClient(
                        "https://api.example.test",
                        TokenProvider(),
                        timeout=timeout,
                        transport=FakeTransport(),
                    )
        for value in [0, -1, True, 1.5, "10", None]:
            with self.subTest(max_response_bytes=value):
                with self.assertRaises(
                    delivery_list.ClientConfigurationError
                ):
                    make_client(FakeTransport(), max_response_bytes=value)

    def test_invalid_injectables_configuration(self) -> None:
        with self.assertRaises(delivery_list.ClientConfigurationError):
            delivery_list.DeliveryListClient(
                "https://api.example.test",
                "not-callable",
                transport=FakeTransport(),
            )
        with self.assertRaises(delivery_list.ClientConfigurationError):
            delivery_list.DeliveryListClient(
                "https://api.example.test",
                TokenProvider(),
                transport="not-callable",
            )
        with self.assertRaises(delivery_list.ClientConfigurationError):
            delivery_list.DeliveryListClient(
                "https://api.example.test",
                TokenProvider(),
                opener="not-an-opener",
            )
        with self.assertRaises(delivery_list.ClientConfigurationError):
            delivery_list.DeliveryListClient(
                "https://api.example.test",
                TokenProvider(),
                opener=lambda request, timeout: None,
                transport=FakeTransport(),
            )


class ResponseValidationTests(unittest.TestCase):
    def _assert_invalid_response(
        self,
        body: bytes,
        *,
        cursor: Optional[str] = None,
        limit: int = delivery_list.DEFAULT_LIMIT,
    ) -> delivery_list.ResponseValidationError:
        response = FakeResponse(body=body)
        client = make_client(FakeTransport(response))
        with self.assertRaises(
            delivery_list.ResponseValidationError
        ) as ctx:
            client.list_deliveries(PROFILE_ID, cursor=cursor, limit=limit)
        self.assertIsInstance(
            ctx.exception, pack_client.ResponseValidationError
        )
        self.assertIsInstance(ctx.exception, delivery_list.ResponseError)
        self.assertIsInstance(ctx.exception, delivery_list.DeliveryListError)
        self.assertTrue(response.closed)
        return ctx.exception

    def test_duplicate_keys_are_rejected(self) -> None:
        bodies = [
            b'{"items":[],"items":[],"next_cursor":null}',
            b'{"items":[],"next_cursor":null,"next_cursor":null}',
            b'{"items":[{"delivery_id":"d-001","pack_id":"p-1",'
            b'"pack_id":"p-1"}],"next_cursor":null}',
            b'{"items":[{"delivery_id":"d-001","delivery_id":"d-001",'
            b'"pack_id":"p-1"}],"next_cursor":null}',
            b'{"items":[],"next_cursor":null,"extra":{"a":1,"a":2}}',
        ]
        for body in bodies:
            with self.subTest(body=body):
                self._assert_invalid_response(body)

    def test_unknown_and_missing_fields_are_rejected(self) -> None:
        bodies = [
            json_bytes({"items": [], "next_cursor": None, "extra": "value"}),
            b'{"items":[],"next_cursor":null,"x":null}',
            json_bytes({"items": []}),
            json_bytes({"next_cursor": None}),
            json_bytes({}),
            json_bytes(
                {
                    "items": [
                        {
                            "delivery_id": "d-001",
                            "pack_id": "p-1",
                            "extra": "value",
                        }
                    ],
                    "next_cursor": None,
                }
            ),
            json_bytes(
                {
                    "items": [{"delivery_id": "d-001"}],
                    "next_cursor": None,
                }
            ),
            json_bytes(
                {
                    "items": [{"pack_id": "p-1"}],
                    "next_cursor": None,
                }
            ),
            json_bytes({"items": [{}], "next_cursor": None}),
        ]
        for body in bodies:
            with self.subTest(body=body):
                self._assert_invalid_response(body)

    def test_non_object_roots_and_wrong_container_types_are_rejected(
        self,
    ) -> None:
        for body in (b"[]", b"null", b'"text"', b"1", b"true"):
            with self.subTest(body=body):
                self._assert_invalid_response(body)
        for bad_items in (None, {}, "items", 1, True):
            with self.subTest(items=bad_items):
                self._assert_invalid_response(
                    json_bytes({"items": bad_items, "next_cursor": None})
                )
        for bad_item in (None, "item", 1, True, []):
            with self.subTest(item=bad_item):
                self._assert_invalid_response(
                    json_bytes({"items": [bad_item], "next_cursor": None})
                )

    def test_invalid_ids_are_rejected(self) -> None:
        invalid_ids = [
            None,
            123,
            True,
            "",
            " ",
            "not valid",
            "line\nbreak",
            "tab\tchar",
            "caf\u00e9",
            "x" * (delivery_list.MAX_ID_LENGTH + 1),
        ]
        for bad in invalid_ids:
            with self.subTest(field="delivery_id", bad=bad):
                self._assert_invalid_response(
                    json_bytes(
                        {
                            "items": [
                                {"delivery_id": bad, "pack_id": "pack-1"}
                            ],
                            "next_cursor": None,
                        }
                    )
                )
            with self.subTest(field="pack_id", bad=bad):
                self._assert_invalid_response(
                    json_bytes(
                        {
                            "items": [
                                {"delivery_id": "d-001", "pack_id": bad}
                            ],
                            "next_cursor": None,
                        }
                    )
                )

    def test_malicious_path_ids_return_no_usable_page(self) -> None:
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
            with self.subTest(field="delivery_id", bad=bad):
                self._assert_invalid_response(
                    json_bytes(
                        {
                            "items": [
                                {"delivery_id": bad, "pack_id": "pack-1"}
                            ],
                            "next_cursor": None,
                        }
                    )
                )
        unsafe_pack_ids = [".", ".."]
        for bad in unsafe_pack_ids:
            with self.subTest(field="pack_id", bad=bad):
                self._assert_invalid_response(
                    json_bytes(
                        {
                            "items": [
                                {"delivery_id": "d-001", "pack_id": bad}
                            ],
                            "next_cursor": None,
                        }
                    )
                )

    def test_pack_id_matches_pack_client_path_rule(self) -> None:
        response = FakeResponse(
            page_bytes(
                [{"delivery_id": "d-001", "pack_id": "pack/1?x=1"}]
            )
        )
        client = make_client(FakeTransport(response))
        result = client.list_deliveries(PROFILE_ID)
        self.assertEqual(result.items[0].pack_id, "pack/1?x=1")
        self.assertTrue(response.closed)

    def test_duplicate_and_out_of_order_delivery_ids_are_rejected(
        self,
    ) -> None:
        duplicate_items = [
            {"delivery_id": "d-001", "pack_id": "pack-1"},
            {"delivery_id": "d-001", "pack_id": "pack-2"},
        ]
        non_adjacent_duplicate = [
            {"delivery_id": "d-001", "pack_id": "pack-1"},
            {"delivery_id": "d-002", "pack_id": "pack-2"},
            {"delivery_id": "d-001", "pack_id": "pack-3"},
        ]
        out_of_order = [
            {"delivery_id": "d-002", "pack_id": "pack-1"},
            {"delivery_id": "d-001", "pack_id": "pack-2"},
        ]
        ascii_order_case = [
            {"delivery_id": "d-a", "pack_id": "pack-1"},
            {"delivery_id": "d-A", "pack_id": "pack-2"},
        ]
        for items in (
            duplicate_items,
            non_adjacent_duplicate,
            out_of_order,
            ascii_order_case,
        ):
            with self.subTest(items=items):
                self._assert_invalid_response(
                    json_bytes({"items": items, "next_cursor": None})
                )

    def test_response_exceeding_limit_is_rejected(self) -> None:
        three_items = [
            {"delivery_id": f"d-{index:03d}", "pack_id": "pack-1"}
            for index in range(3)
        ]
        self._assert_invalid_response(
            page_bytes(three_items, None), limit=2
        )
        self._assert_invalid_response(
            page_bytes(three_items, None), limit=1
        )

    def test_invalid_next_cursor_is_rejected(self) -> None:
        for bad in (
            "",
            "=",
            "abc=",
            "ab+c",
            "ab/c",
            "ab cd",
            "a.b",
            "caf\u00e9",
            "x" * (delivery_list.MAX_CURSOR_LENGTH + 1),
            123,
            True,
            [],
            {},
        ):
            with self.subTest(next_cursor=bad):
                self._assert_invalid_response(
                    page_bytes([], bad)
                )

    def test_non_advancing_next_cursor_is_rejected(self) -> None:
        self._assert_invalid_response(
            page_bytes([], CURSOR_1),
            cursor=CURSOR_1,
        )
        self._assert_invalid_response(
            page_bytes(
                [{"delivery_id": "d-001", "pack_id": "pack-1"}],
                CURSOR_1,
            ),
            cursor=CURSOR_1,
        )
        # A different valid cursor advances and is accepted.
        response = FakeResponse(page_bytes([], CURSOR_2))
        transport = FakeTransport(response)
        client = make_client(transport)
        result = client.list_deliveries(PROFILE_ID, cursor=CURSOR_1)
        self.assertEqual(result.next_cursor, CURSOR_2)
        self.assertTrue(response.closed)

    def test_malformed_json_and_invalid_utf8_are_rejected(self) -> None:
        base = page_bytes()
        bodies = [
            b"",
            b"not json",
            base + b" {}",
            b"{",
            b'{"items": [',
            b"\xef\xbb\xbf" + base,
            b"\xff\xfe\x00not utf8",
            b'{"items":[{"delivery_id":"d-\xc3\x28","pack_id":"p"}],'
            b'"next_cursor":null}',
            b'{"items":[],"next_cursor":"\xff"}',
        ]
        for body in bodies:
            with self.subTest(body=body):
                self._assert_invalid_response(body)

    def test_nonstandard_constants_and_non_finite_numbers_are_rejected(
        self,
    ) -> None:
        base = b'{"items":[],"next_cursor":'
        for constant in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(constant=constant):
                self._assert_invalid_response(
                    base + constant + b"}"
                )
        self._assert_invalid_response(
            b'{"items":1e999,"next_cursor":null}'
        )
        self._assert_invalid_response(
            b'{"items":[],"next_cursor":1e999}'
        )

    def test_response_errors_do_not_leak_body_or_set_context(self) -> None:
        bodies = [
            ('{"secret":"' + TOKEN + '", invalid').encode("utf-8"),
            b"\xff" + TOKEN.encode("utf-8"),
            json_bytes(
                {
                    "items": [
                        {"delivery_id": TOKEN, "pack_id": "pack-1"},
                        {"delivery_id": TOKEN, "pack_id": "pack-2"},
                    ],
                    "next_cursor": None,
                }
            ),
            json_bytes(
                {
                    "items": [
                        {
                            "delivery_id": "bad id " + TOKEN,
                            "pack_id": "pack-1",
                        }
                    ],
                    "next_cursor": None,
                }
            ),
            json_bytes(
                {
                    "items": [],
                    "next_cursor": None,
                    "secret": TOKEN,
                }
            ),
            json_bytes({"items": [], "next_cursor": TOKEN + "="}),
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
            body=page_bytes(),
            headers={
                "Content-Length": str(
                    delivery_list.MAX_RESPONSE_BYTES + 1
                )
            },
        )
        client = make_client(FakeTransport(response))

        with self.assertRaises(delivery_list.ResponseTooLarge):
            client.list_deliveries(PROFILE_ID)

        self.assertEqual(response.read_calls, [])
        self.assertTrue(response.closed)

    def test_streaming_body_over_limit_is_rejected_and_closed(self) -> None:
        body = b" " * (delivery_list.MAX_RESPONSE_BYTES + 1)
        response = FakeResponse(body=body)
        client = make_client(FakeTransport(response))

        with self.assertRaises(delivery_list.ResponseTooLarge):
            client.list_deliveries(PROFILE_ID)

        self.assertTrue(response.closed)

    def test_custom_response_limit_boundary(self) -> None:
        raw = page_bytes()
        over_response = FakeResponse(body=raw)
        over_client = make_client(
            FakeTransport(over_response),
            max_response_bytes=len(raw) - 1,
        )
        with self.assertRaises(delivery_list.ResponseTooLarge):
            over_client.list_deliveries(PROFILE_ID)
        self.assertTrue(over_response.closed)

        exact_response = FakeResponse(body=raw)
        exact_client = make_client(
            FakeTransport(exact_response),
            max_response_bytes=len(raw),
        )
        result = exact_client.list_deliveries(PROFILE_ID)
        self.assertEqual(result.items[0].delivery_id, "d-001")
        self.assertTrue(exact_response.closed)

    def test_response_is_closed_on_read_failure_and_missing_read(self) -> None:
        response = FakeResponse(
            body=page_bytes(),
            read_error=RuntimeError("read exploded with " + TOKEN),
        )
        client = make_client(FakeTransport(response))

        with self.assertRaises(
            delivery_list.ResponseValidationError
        ) as ctx:
            client.list_deliveries(PROFILE_ID)

        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)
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
        with self.assertRaises(delivery_list.ResponseValidationError):
            client.list_deliveries(PROFILE_ID)
        self.assertTrue(no_read.closed)

    def test_invalid_body_chunk_type_is_rejected_and_closed(self) -> None:
        class BadChunkResponse(FakeResponse):
            def read(self, amount: int = -1) -> Any:
                return 123

        response = BadChunkResponse(body=b"")
        client = make_client(FakeTransport(response))
        with self.assertRaises(delivery_list.ResponseValidationError):
            client.list_deliveries(PROFILE_ID)
        self.assertTrue(response.closed)

    def test_read_amount_is_always_bounded_positive_integer(self) -> None:
        response = FakeResponse(body=page_bytes())
        client = make_client(FakeTransport(response))
        client.list_deliveries(PROFILE_ID)
        self.assertGreaterEqual(len(response.read_calls), 1)
        for amount in response.read_calls:
            self.assertIsInstance(amount, int)
            self.assertNotIsInstance(amount, bool)
            self.assertGreater(amount, 0)
            self.assertLessEqual(
                amount, delivery_list.MAX_RESPONSE_BYTES + 1
            )
        self.assertTrue(response.closed)

    def test_read_type_error_never_falls_back_to_unbounded_read(self) -> None:
        class TypeErrorResponse(FakeResponse):
            def read(self, *args: int) -> bytes:
                self.read_calls.append(args)
                if not args:
                    return page_bytes()
                raise TypeError("read failed with " + TOKEN)

        response = TypeErrorResponse(body=page_bytes())
        client = make_client(FakeTransport(response))

        with self.assertRaises(
            delivery_list.ResponseValidationError
        ) as ctx:
            client.list_deliveries(PROFILE_ID)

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
                return page_bytes()

        response = NoArgOnlyResponse(body=page_bytes())
        client = make_client(FakeTransport(response))

        with self.assertRaises(delivery_list.ResponseValidationError):
            client.list_deliveries(PROFILE_ID)
        self.assertEqual(response.read_calls, [])
        self.assertTrue(response.closed)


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
                    delivery_list.AuthenticationError
                ) as ctx:
                    client.list_deliveries(PROFILE_ID)

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertIsInstance(exc, delivery_list.HttpStatusError)
                self.assertIsInstance(exc, pack_client.HttpStatusError)
                self.assertIsInstance(exc, delivery_list.DeliveryListError)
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
                    delivery_list.HttpStatusError
                ) as ctx:
                    client.list_deliveries(PROFILE_ID)

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertNotIsInstance(
                    exc, delivery_list.AuthenticationError
                )
                self.assertNotIsInstance(
                    exc, delivery_list.RedirectError
                )
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertIsNone(exc.__cause__)
                self.assertIsNone(exc.__context__)
                self.assertTrue(response.closed)
                self.assertEqual(len(transport.calls), 1)

    def test_invalid_status_on_response_is_rejected(self) -> None:
        class NoStatusResponse(FakeResponse):
            def __init__(self) -> None:
                super().__init__(page_bytes())
                del self.status

        response = NoStatusResponse()
        client = make_client(FakeTransport(response))
        with self.assertRaises(delivery_list.ResponseValidationError):
            client.list_deliveries(PROFILE_ID)
        self.assertTrue(response.closed)

        for bad_status in (True, "200", None, 200.0):
            with self.subTest(status=bad_status):
                response = FakeResponse(
                    page_bytes(),
                    status=bad_status,  # type: ignore[arg-type]
                )
                client = make_client(FakeTransport(response))
                with self.assertRaises(
                    delivery_list.ResponseValidationError
                ):
                    client.list_deliveries(PROFILE_ID)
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
                    delivery_list.RedirectError
                ) as ctx:
                    client.list_deliveries(PROFILE_ID)

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertIsInstance(exc, delivery_list.HttpStatusError)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertIsNone(exc.__cause__)
                self.assertIsNone(exc.__context__)
                self.assertTrue(response.closed)
                self.assertEqual(len(transport.calls), 1)

    def test_default_opener_rejects_redirects(self) -> None:
        client = delivery_list.DeliveryListClient(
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

        client = delivery_list.DeliveryListClient(
            "https://api.example.test",
            TokenProvider(),
            timeout=1.0,
            opener=opener,
        )
        with self.assertRaises(delivery_list.RedirectError) as ctx:
            client.list_deliveries(PROFILE_ID)
        self.assertEqual(ctx.exception.status_code, 307)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

    def test_custom_opener_http_error_redirect_is_rejected(self) -> None:
        def opener(request: Any, timeout: float) -> Any:
            raise urllib.error.HTTPError(
                request.full_url,
                302,
                "Found",
                {},
                None,
            )

        client = delivery_list.DeliveryListClient(
            "https://api.example.test",
            TokenProvider(),
            timeout=1.0,
            opener=opener,
        )
        with self.assertRaises(delivery_list.RedirectError) as ctx:
            client.list_deliveries(PROFILE_ID)
        self.assertEqual(ctx.exception.status_code, 302)
        self.assertIsNone(ctx.exception.__cause__)
        self.assertIsNone(ctx.exception.__context__)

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
                    delivery_list.NetworkError
                ) as ctx:
                    client.list_deliveries(PROFILE_ID)

                exc = ctx.exception
                self.assertIsInstance(exc, delivery_list.DeliveryListError)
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
        transport = FakeTransport(FakeResponse(page_bytes()))
        client = make_client(transport, provider)

        with self.assertRaises(
            delivery_list.TokenProviderError
        ) as ctx:
            client.list_deliveries(PROFILE_ID)

        exc = ctx.exception
        self.assertIsInstance(exc, delivery_list.TokenError)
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
                transport = FakeTransport(FakeResponse(page_bytes()))
                client = make_client(transport, provider)

                with self.assertRaises(
                    delivery_list.InvalidTokenError
                ) as ctx:
                    client.list_deliveries(PROFILE_ID)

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
            with self.assertRaises(delivery_list.DeliveryListError) as ctx:
                client.list_deliveries(PROFILE_ID)
            cases.append(ctx.exception)
            self.assertTrue(response.closed)

        response = FakeResponse(
            body=b"https://evil.example/" + token.encode("utf-8"),
            status=302,
        )
        client = make_error_client(FakeTransport(response))
        with self.assertRaises(delivery_list.DeliveryListError) as ctx:
            client.list_deliveries(PROFILE_ID)
        cases.append(ctx.exception)
        self.assertTrue(response.closed)

        client = make_error_client(
            FakeTransport(
                error=RuntimeError("transport saw " + token)
            )
        )
        with self.assertRaises(delivery_list.DeliveryListError) as ctx:
            client.list_deliveries(PROFILE_ID)
        cases.append(ctx.exception)

        client = make_error_client(
            FakeTransport(FakeResponse(page_bytes())),
            provider=TokenProvider(
                error=RuntimeError("token=" + token)
            ),
        )
        with self.assertRaises(delivery_list.DeliveryListError) as ctx:
            client.list_deliveries(PROFILE_ID)
        cases.append(ctx.exception)

        for body in (
            ('{"secret":"' + token + '", broken').encode("utf-8"),
            b"\xff" + token.encode("utf-8"),
            json_bytes(
                {
                    "items": [
                        {"delivery_id": token, "pack_id": "pack-1"},
                        {"delivery_id": token, "pack_id": "pack-2"},
                    ],
                    "next_cursor": None,
                }
            ),
            json_bytes(
                {
                    "items": [
                        {
                            "delivery_id": "bad id " + token,
                            "pack_id": "pack-1",
                        }
                    ],
                    "next_cursor": None,
                }
            ),
            json_bytes(
                {
                    "items": [],
                    "next_cursor": None,
                    "pad": token,
                }
            ),
            json_bytes({"items": [], "next_cursor": token + "="}),
        ):
            response = FakeResponse(body=body)
            client = make_error_client(FakeTransport(response))
            with self.assertRaises(delivery_list.DeliveryListError) as ctx:
                client.list_deliveries(PROFILE_ID)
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
