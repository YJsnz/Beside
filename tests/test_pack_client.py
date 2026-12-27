"""Unit tests for the bounded StoryPack manifest HTTPS client.

These tests never touch the network: every client is given an injected fake
transport (or, for redirect-handler checks, a local fake opener/response).
Run with ``python -m unittest tests.test_pack_client`` from the repo root.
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

from device.reader.library import pack_client  # noqa: E402


TOKEN = "SUPER-SECRET-TOKEN-XYZ"


def valid_manifest() -> Dict[str, Any]:
    return {
        "bookId": "book-1",
        "editionId": "edition-1",
        "packRevision": 3,
        "segments": [
            {"segmentId": "seg-1", "text": "Segment one", "asset": "audio/seg-1.mp3"},
            {"segmentId": "seg-2", "text": "Segment two", "asset": "audio/seg-2.mp3"},
        ],
        "assets": [
            {
                "path": "audio/seg-1.mp3",
                "size": 10,
                "sha256": "0" * 64,
            },
            {
                "path": "audio/seg-2.mp3",
                "size": 20,
                "sha256": "1" * 64,
            },
        ],
    }


def manifest_bytes(manifest: Optional[Dict[str, Any]] = None) -> bytes:
    if manifest is None:
        manifest = valid_manifest()
    return json.dumps(manifest, separators=(",", ":")).encode("utf-8")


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
) -> pack_client.PackManifestClient:
    if token_provider is None:
        token_provider = TokenProvider()
    return pack_client.PackManifestClient(
        base_url,
        token_provider,
        timeout=timeout,
        transport=transport,
        **kwargs,
    )


class SuccessTests(unittest.TestCase):
    def test_success_returns_parsed_manifest_and_sends_expected_request(self) -> None:
        response = FakeResponse(manifest_bytes())
        transport = FakeTransport(response)
        provider = TokenProvider()
        client = make_client(
            transport,
            provider,
            base_url="https://api.example.test/root/",
        )

        result = client.fetch_manifest(
            "pack/1?x=1",
            "prof&1=2",
            assignment_id="as#sign/1",
        )

        self.assertEqual(result, valid_manifest())
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(
            call["url"],
            "https://api.example.test/root/v1/packs/pack%2F1%3Fx%3D1/manifest"
            "?profile_id=prof%261%3D2&assignment_id=as%23sign%2F1",
        )
        self.assertEqual(call["body"], b"")
        self.assertEqual(call["timeout"], 3.5)
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(call["headers"]["Accept"], "application/json")
        self.assertTrue(response.closed)

    def test_assignment_id_is_optional(self) -> None:
        response = FakeResponse(manifest_bytes())
        transport = FakeTransport(response)
        client = make_client(transport)

        result = client.fetch_manifest("pack-1", "profile-1")

        self.assertEqual(result, valid_manifest())
        url = transport.calls[0]["url"]
        self.assertEqual(
            url,
            "https://api.example.test/v1/packs/pack-1/manifest"
            "?profile_id=profile-1",
        )
        self.assertNotIn("assignment_id", url)
        self.assertTrue(response.closed)

    def test_delivery_id_is_sent_without_assignment_id(self) -> None:
        response = FakeResponse(manifest_bytes())
        transport = FakeTransport(response)
        provider = TokenProvider()
        client = make_client(transport, provider)

        result = client.fetch_manifest(
            "pack-1", "profile-1", delivery_id="deliv#1&2=3"
        )

        self.assertEqual(result, valid_manifest())
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        url = transport.calls[0]["url"]
        self.assertEqual(
            url,
            "https://api.example.test/v1/packs/pack-1/manifest"
            "?profile_id=profile-1&delivery_id=deliv%231%262%3D3",
        )
        self.assertNotIn("assignment_id", url)
        self.assertTrue(response.closed)

    def test_explicit_none_ids_keep_free_reading_url(self) -> None:
        response = FakeResponse(manifest_bytes())
        transport = FakeTransport(response)
        client = make_client(transport)

        result = client.fetch_manifest(
            "pack-1",
            "profile-1",
            assignment_id=None,
            delivery_id=None,
        )

        self.assertEqual(result, valid_manifest())
        url = transport.calls[0]["url"]
        self.assertEqual(
            url,
            "https://api.example.test/v1/packs/pack-1/manifest"
            "?profile_id=profile-1",
        )
        self.assertNotIn("assignment_id", url)
        self.assertNotIn("delivery_id", url)
        self.assertTrue(response.closed)

    def test_fetch_manifest_bytes_supports_delivery_id(self) -> None:
        raw = manifest_bytes()
        response = FakeResponse(raw)
        transport = FakeTransport(response)
        client = make_client(transport)

        self.assertEqual(
            client.fetch_manifest_bytes(
                "pack-1", "profile-1", delivery_id="delivery-1"
            ),
            raw,
        )
        self.assertEqual(
            transport.calls[0]["url"],
            "https://api.example.test/v1/packs/pack-1/manifest"
            "?profile_id=profile-1&delivery_id=delivery-1",
        )
        self.assertNotIn("assignment_id", transport.calls[0]["url"])
        self.assertTrue(response.closed)

    def test_module_level_fetch_manifest_supports_delivery_id(self) -> None:
        response = FakeResponse(manifest_bytes())
        transport = FakeTransport(response)
        result = pack_client.fetch_manifest(
            "pack-1",
            "profile-1",
            delivery_id="delivery-1",
            base_url="https://api.example.test",
            token_provider=TokenProvider(),
            transport=transport,
        )
        self.assertEqual(result, valid_manifest())
        url = transport.calls[0]["url"]
        self.assertEqual(
            url,
            "https://api.example.test/v1/packs/pack-1/manifest"
            "?profile_id=profile-1&delivery_id=delivery-1",
        )
        self.assertNotIn("assignment_id", url)
        self.assertTrue(response.closed)

    def test_extra_manifest_fields_are_preserved(self) -> None:
        manifest = valid_manifest()
        manifest["title"] = "Extra metadata"
        manifest["segments"][0]["extra"] = {"nested": True}
        response = FakeResponse(manifest_bytes(manifest))
        client = make_client(FakeTransport(response))

        result = client.fetch_manifest("pack-1", "profile-1")

        self.assertEqual(result, manifest)
        self.assertEqual(result["title"], "Extra metadata")

    def test_matching_optional_pack_id_is_accepted(self) -> None:
        manifest = valid_manifest()
        manifest["packId"] = "pack-1"
        response = FakeResponse(manifest_bytes(manifest))
        client = make_client(FakeTransport(response))

        result = client.fetch_manifest("pack-1", "profile-1")

        self.assertEqual(result["packId"], "pack-1")

    def test_fetch_manifest_bytes_returns_raw_validated_bytes(self) -> None:
        raw = (
            b'{\n  "bookId": "book-1",\n  "editionId": "edition-1",\n'
            b'  "packRevision": 3,\n'
            b'  "segments": [{"segmentId": "seg-1", "text": "One"}],\n'
            b'  "assets": [{"path": "audio/seg-1.mp3", "size": 10, '
            b'"sha256": "'
            + b"0" * 64
            + b'"}]\n}'
        )
        response = FakeResponse(raw)
        client = make_client(FakeTransport(response))

        self.assertEqual(client.fetch_manifest_bytes("pack-1", "profile-1"), raw)
        self.assertTrue(response.closed)

    def test_fetch_manifest_bytes_still_validates_manifest(self) -> None:
        response = FakeResponse(b'{"bookId": "book-1"}')
        client = make_client(FakeTransport(response))

        with self.assertRaises(pack_client.ManifestValidationError):
            client.fetch_manifest_bytes("pack-1", "profile-1")
        self.assertTrue(response.closed)

    def test_module_level_fetch_manifest_convenience(self) -> None:
        response = FakeResponse(manifest_bytes())
        transport = FakeTransport(response)
        result = pack_client.fetch_manifest(
            "pack-1",
            "profile-1",
            base_url="https://api.example.test",
            token_provider=TokenProvider(),
            transport=transport,
        )
        self.assertEqual(result, valid_manifest())
        self.assertTrue(response.closed)


class RequestValidationTests(unittest.TestCase):
    def test_invalid_identifiers_fail_before_token_or_transport(self) -> None:
        invalid_ids = [
            None,
            5,
            True,
            b"pack-1",
            "",
            " ",
            "not valid",
            "line\nbreak",
            "tab\tchar",
            "caf\u00e9",
            "x" * (pack_client.MAX_ID_LENGTH + 1),
        ]
        for bad in invalid_ids:
            with self.subTest(bad=bad):
                transport = FakeTransport(FakeResponse(manifest_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(pack_client.InvalidIdentifierError):
                    client.fetch_manifest(bad, "profile-1")
                with self.assertRaises(pack_client.InvalidIdentifierError):
                    client.fetch_manifest("pack-1", bad)
                if bad is not None:
                    with self.assertRaises(pack_client.InvalidIdentifierError):
                        client.fetch_manifest(
                            "pack-1", "profile-1", assignment_id=bad
                        )

                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])
        # An empty assignment id is invalid rather than being treated as None.
        transport = FakeTransport(FakeResponse(manifest_bytes()))
        provider = TokenProvider()
        client = make_client(transport, provider)
        with self.assertRaises(pack_client.InvalidIdentifierError):
            client.fetch_manifest("pack-1", "profile-1", assignment_id="")
        self.assertEqual(provider.calls, 0)
        self.assertEqual(transport.calls, [])

    def test_assignment_id_none_is_valid(self) -> None:
        response = FakeResponse(manifest_bytes())
        transport = FakeTransport(response)
        provider = TokenProvider()
        client = make_client(transport, provider)

        result = client.fetch_manifest(
            "pack-1", "profile-1", assignment_id=None
        )

        self.assertEqual(result, valid_manifest())
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(
            transport.calls[0]["url"],
            "https://api.example.test/v1/packs/pack-1/manifest"
            "?profile_id=profile-1",
        )
        self.assertNotIn("assignment_id", transport.calls[0]["url"])
        self.assertTrue(response.closed)

    def test_invalid_delivery_ids_fail_before_token_or_transport(self) -> None:
        invalid_ids = [
            5,
            True,
            b"delivery-1",
            "",
            " ",
            "not valid",
            "line\nbreak",
            "tab\tchar",
            "caf\u00e9",
            "x" * (pack_client.MAX_ID_LENGTH + 1),
        ]
        for bad in invalid_ids:
            with self.subTest(bad=bad):
                transport = FakeTransport(FakeResponse(manifest_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(pack_client.InvalidIdentifierError):
                    client.fetch_manifest(
                        "pack-1", "profile-1", delivery_id=bad
                    )

                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])

    def test_mutually_exclusive_ids_fail_before_token_or_transport(
        self,
    ) -> None:
        for method_name in ("fetch_manifest", "fetch_manifest_bytes"):
            with self.subTest(method=method_name):
                transport = FakeTransport(FakeResponse(manifest_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(pack_client.RequestValidationError):
                    getattr(client, method_name)(
                        "pack-1",
                        "profile-1",
                        assignment_id="assignment-1",
                        delivery_id="delivery-1",
                    )

                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])

    def test_module_level_wrapper_rejects_both_ids_before_token_or_transport(
        self,
    ) -> None:
        transport = FakeTransport(FakeResponse(manifest_bytes()))
        provider = TokenProvider()
        with self.assertRaises(pack_client.RequestValidationError):
            pack_client.fetch_manifest(
                "pack-1",
                "profile-1",
                assignment_id="assignment-1",
                delivery_id="delivery-1",
                base_url="https://api.example.test",
                token_provider=provider,
                transport=transport,
            )
        self.assertEqual(provider.calls, 0)
        self.assertEqual(transport.calls, [])

    def test_dot_pack_ids_are_rejected_before_token_or_transport(self) -> None:
        for bad in (".", ".."):
            with self.subTest(bad=bad):
                transport = FakeTransport(FakeResponse(manifest_bytes()))
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(pack_client.InvalidIdentifierError):
                    client.fetch_manifest(bad, "profile-1")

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
                with self.assertRaises(pack_client.ClientConfigurationError):
                    pack_client.PackManifestClient(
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
                client = pack_client.PackManifestClient(
                    url,
                    TokenProvider(),
                    transport=FakeTransport(FakeResponse(manifest_bytes())),
                )
                self.assertEqual(client.fetch_manifest("p", "u"), valid_manifest())

    def test_invalid_timeout_is_rejected(self) -> None:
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
                with self.assertRaises(pack_client.ClientConfigurationError):
                    pack_client.PackManifestClient(
                        "https://api.example.test",
                        TokenProvider(),
                        timeout=timeout,
                        transport=FakeTransport(),
                    )

    def test_invalid_injectables_configuration(self) -> None:
        with self.assertRaises(pack_client.ClientConfigurationError):
            pack_client.PackManifestClient(
                "https://api.example.test",
                "not-callable",
                transport=FakeTransport(),
            )
        with self.assertRaises(pack_client.ClientConfigurationError):
            pack_client.PackManifestClient(
                "https://api.example.test",
                TokenProvider(),
                transport="not-callable",
            )
        with self.assertRaises(pack_client.ClientConfigurationError):
            pack_client.PackManifestClient(
                "https://api.example.test",
                TokenProvider(),
                opener="not-an-opener",
            )
        with self.assertRaises(pack_client.ClientConfigurationError):
            pack_client.PackManifestClient(
                "https://api.example.test",
                TokenProvider(),
                opener=lambda request, timeout: None,
                transport=FakeTransport(),
            )

    def test_invalid_max_response_bytes_is_rejected(self) -> None:
        for value in [0, -1, True, 1.5, "10", None]:
            with self.subTest(value=value):
                with self.assertRaises(pack_client.ClientConfigurationError):
                    make_client(FakeTransport(), max_response_bytes=value)


class HttpFailureTests(unittest.TestCase):
    def test_authentication_failures_are_sanitized_and_close_response(self) -> None:
        for status in (401, 403):
            with self.subTest(status=status):
                response = FakeResponse(
                    body=jsondumps_bytes(
                        {"error": "invalid credential " + TOKEN}
                    ),
                    status=status,
                )
                transport = FakeTransport(response)
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(pack_client.AuthenticationError) as ctx:
                    client.fetch_manifest("pack-1", "profile-1")

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertIsInstance(exc, pack_client.HttpStatusError)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertNotIn(TOKEN, " ".join(map(str, exc.args)))
                self.assertTrue(response.closed)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(provider.calls, 1)

    def test_other_http_statuses_raise_safe_status_error(self) -> None:
        for status in (400, 404, 429, 500, 503):
            with self.subTest(status=status):
                response = FakeResponse(
                    body=jsondumps_bytes({"debug": TOKEN}),
                    status=status,
                )
                client = make_client(FakeTransport(response))

                with self.assertRaises(pack_client.HttpStatusError) as ctx:
                    client.fetch_manifest("pack-1", "profile-1")

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertNotIsInstance(exc, pack_client.AuthenticationError)
                self.assertNotIsInstance(exc, pack_client.RedirectError)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertTrue(response.closed)

    def test_invalid_status_on_response_is_rejected(self) -> None:
        class NoStatusResponse(FakeResponse):
            def __init__(self) -> None:
                super().__init__(manifest_bytes())
                del self.status

        response = NoStatusResponse()
        client = make_client(FakeTransport(response))
        with self.assertRaises(pack_client.ResponseValidationError):
            client.fetch_manifest("pack-1", "profile-1")
        self.assertTrue(response.closed)


def jsondumps_bytes(value: Any) -> bytes:
    return json.dumps(value).encode("utf-8")


class NetworkAndRedirectTests(unittest.TestCase):
    def test_network_failures_are_sanitized_without_cause_leak(self) -> None:
        errors = [
            RuntimeError("connect failed with token " + TOKEN),
            OSError("socket error " + TOKEN),
            urllib.error.URLError("dns failure " + TOKEN),
            ValueError("unexpected " + TOKEN),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                transport = FakeTransport(error=error)
                provider = TokenProvider()
                client = make_client(transport, provider)

                with self.assertRaises(pack_client.NetworkError) as ctx:
                    client.fetch_manifest("pack-1", "profile-1")

                exc = ctx.exception
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertNotIn(TOKEN, " ".join(map(str, exc.args)))
                self.assertIsNone(exc.__cause__)
                self.assertIsNone(exc.__context__)
                self.assertEqual(provider.calls, 1)
                self.assertEqual(len(transport.calls), 1)

    def test_redirect_statuses_are_rejected_without_following(self) -> None:
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                response = FakeResponse(
                    body=b"redirecting to https://evil.example/?token=" + TOKEN.encode(),
                    status=status,
                )
                transport = FakeTransport(response)
                client = make_client(transport)

                with self.assertRaises(pack_client.RedirectError) as ctx:
                    client.fetch_manifest("pack-1", "profile-1")

                exc = ctx.exception
                self.assertEqual(exc.status_code, status)
                self.assertNotIn(TOKEN, str(exc))
                self.assertNotIn(TOKEN, repr(exc))
                self.assertTrue(response.closed)
                self.assertEqual(len(transport.calls), 1)

    def test_default_redirect_handler_refuses_to_follow(self) -> None:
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

    def test_custom_opener_redirect_sentinel_is_mapped_to_redirect_error(self) -> None:
        def opener(request: Any, timeout: float) -> Any:
            raise pack_client._RedirectRejected(307)

        client = pack_client.PackManifestClient(
            "https://api.example.test",
            TokenProvider(),
            timeout=1.0,
            opener=opener,
        )
        with self.assertRaises(pack_client.RedirectError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")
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

        client = pack_client.PackManifestClient(
            "https://api.example.test",
            TokenProvider(),
            timeout=1.0,
            opener=opener,
        )
        with self.assertRaises(pack_client.RedirectError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")
        self.assertEqual(ctx.exception.status_code, 302)


class ResponseSizeAndClosingTests(unittest.TestCase):
    def test_declared_content_length_over_limit_rejected_before_read(self) -> None:
        response = FakeResponse(
            body=manifest_bytes(),
            headers={"Content-Length": str(pack_client.MAX_RESPONSE_BYTES + 1)},
        )
        client = make_client(FakeTransport(response))

        with self.assertRaises(pack_client.ResponseTooLarge):
            client.fetch_manifest("pack-1", "profile-1")

        self.assertEqual(response.read_calls, [])
        self.assertTrue(response.closed)

    def test_streaming_body_over_limit_is_rejected_and_closed(self) -> None:
        body = b" " * (pack_client.MAX_RESPONSE_BYTES + 1)
        response = FakeResponse(body=body)
        client = make_client(FakeTransport(response))

        with self.assertRaises(pack_client.ResponseTooLarge):
            client.fetch_manifest("pack-1", "profile-1")

        self.assertTrue(response.closed)

    def test_custom_response_limit_boundary(self) -> None:
        raw = manifest_bytes()
        over_response = FakeResponse(body=raw)
        over_client = make_client(
            FakeTransport(over_response),
            max_response_bytes=len(raw) - 1,
        )
        with self.assertRaises(pack_client.ResponseTooLarge):
            over_client.fetch_manifest("pack-1", "profile-1")
        self.assertTrue(over_response.closed)

        exact_response = FakeResponse(body=raw)
        exact_client = make_client(
            FakeTransport(exact_response),
            max_response_bytes=len(raw),
        )
        self.assertEqual(
            exact_client.fetch_manifest("pack-1", "profile-1"),
            valid_manifest(),
        )
        self.assertTrue(exact_response.closed)

    def test_response_is_closed_on_read_failure_and_missing_read(self) -> None:
        response = FakeResponse(
            body=manifest_bytes(),
            read_error=RuntimeError("read exploded with " + TOKEN),
        )
        client = make_client(FakeTransport(response))

        with self.assertRaises(pack_client.ResponseValidationError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")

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
        with self.assertRaises(pack_client.ResponseValidationError):
            client.fetch_manifest("pack-1", "profile-1")
        self.assertTrue(no_read.closed)

    def test_invalid_body_chunk_type_is_rejected_and_closed(self) -> None:
        class BadChunkResponse(FakeResponse):
            def read(self, amount: int = -1) -> Any:
                return 123

        response = BadChunkResponse(body=b"")
        client = make_client(FakeTransport(response))
        with self.assertRaises(pack_client.ResponseValidationError):
            client.fetch_manifest("pack-1", "profile-1")
        self.assertTrue(response.closed)


class StrictJsonTests(unittest.TestCase):
    def _assert_invalid_json(self, body: bytes) -> None:
        response = FakeResponse(body=body)
        client = make_client(FakeTransport(response))
        with self.assertRaises(pack_client.ManifestValidationError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")
        self.assertIsInstance(ctx.exception, pack_client.ResponseValidationError)
        self.assertIsInstance(ctx.exception, pack_client.ResponseError)
        self.assertTrue(response.closed)

    def test_duplicate_keys_are_rejected_at_any_level(self) -> None:
        top_level = (
            b'{"bookId":"book-1","bookId":"book-2","editionId":"edition-1",'
            b'"packRevision":3,"segments":[],"assets":[]}'
        )
        self._assert_invalid_json(top_level)
        nested = (
            b'{"bookId":"book-1","editionId":"edition-1","packRevision":3,'
            b'"segments":[{"segmentId":"s1","segmentId":"s2"}],"assets":[]}'
        )
        self._assert_invalid_json(nested)

    def test_nonstandard_constants_are_rejected(self) -> None:
        base = manifest_bytes(valid_manifest())
        for constant in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(constant=constant):
                body = base[:-1] + b',"extra":' + constant + b"}"
                self._assert_invalid_json(body)

    def test_non_finite_numbers_are_rejected(self) -> None:
        manifest = valid_manifest()
        text = manifest_bytes(manifest).decode("utf-8")
        body = text.replace('"size":10', '"size":1e999').encode("utf-8")
        self._assert_invalid_json(body)

    def test_invalid_utf8_is_rejected(self) -> None:
        self._assert_invalid_json(b"\xff\xfe\x00not utf8")
        self._assert_invalid_json(b'{"bookId":"\xc3\x28"}')

    def test_malformed_json_and_trailing_data_are_rejected(self) -> None:
        base = manifest_bytes(valid_manifest())
        self._assert_invalid_json(b"")
        self._assert_invalid_json(b"not json")
        self._assert_invalid_json(base + b" {}")
        self._assert_invalid_json(b"{")
        self._assert_invalid_json(b'{"bookId": "book-1"')

    def test_bom_is_rejected(self) -> None:
        self._assert_invalid_json(b"\xef\xbb\xbf" + manifest_bytes(valid_manifest()))

    def test_non_object_roots_are_rejected(self) -> None:
        for body in (b"[]", b"null", b'"text"', b"1", b"true"):
            with self.subTest(body=body):
                self._assert_invalid_json(body)

    def test_invalid_json_error_does_not_leak_response_body(self) -> None:
        secret_body = ('{"secret": "' + TOKEN + '", invalid').encode("utf-8")
        response = FakeResponse(body=secret_body)
        client = make_client(FakeTransport(response))
        with self.assertRaises(pack_client.ManifestValidationError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertNotIn(TOKEN, repr(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)


class ManifestStructureTests(unittest.TestCase):
    def _assert_invalid(self, manifest: Any) -> None:
        response = FakeResponse(body=json.dumps(manifest).encode("utf-8"))
        client = make_client(FakeTransport(response))
        with self.assertRaises(pack_client.ManifestValidationError):
            client.fetch_manifest("pack-1", "profile-1")
        self.assertTrue(response.closed)

    def test_identity_field_validation(self) -> None:
        for field in ("bookId", "editionId"):
            for bad in ("", "   ", None, 5, True, ["x"]):
                with self.subTest(field=field, bad=bad):
                    manifest = valid_manifest()
                    manifest[field] = bad
                    self._assert_invalid(manifest)
            with self.subTest(field=field, missing=True):
                manifest = valid_manifest()
                del manifest[field]
                self._assert_invalid(manifest)

        for bad_revision in (0, -1, True, False, "1", 1.0, None):
            with self.subTest(bad_revision=bad_revision):
                manifest = valid_manifest()
                manifest["packRevision"] = bad_revision
                self._assert_invalid(manifest)
        manifest = valid_manifest()
        del manifest["packRevision"]
        self._assert_invalid(manifest)

    def test_mismatched_optional_pack_id_is_rejected(self) -> None:
        manifest = valid_manifest()
        manifest["packId"] = "different-pack"
        self._assert_invalid(manifest)
        manifest = valid_manifest()
        manifest["packId"] = ""
        self._assert_invalid(manifest)
        manifest = valid_manifest()
        manifest["pack_id"] = "different-pack"
        self._assert_invalid(manifest)

    def test_segments_basic_structure(self) -> None:
        manifest = valid_manifest()
        del manifest["segments"]
        self._assert_invalid(manifest)

        for bad_segments in ([], "not-a-list", None, {}, 5):
            with self.subTest(bad_segments=bad_segments):
                manifest = valid_manifest()
                manifest["segments"] = bad_segments
                self._assert_invalid(manifest)

        for bad_segment in (None, 5, "segment", [], {}):
            with self.subTest(bad_segment=bad_segment):
                manifest = valid_manifest()
                manifest["segments"] = [bad_segment]
                self._assert_invalid(manifest)

        for key, value in [
            ("segmentId", ""),
            ("segmentId", "   "),
            ("segmentId", None),
            ("segmentId", 5),
            ("segmentId", True),
            ("id", "s1"),
            ("segment_id", "s1"),
        ]:
            with self.subTest(missing_or_invalid_segment_id=key, value=value):
                manifest = valid_manifest()
                manifest["segments"] = [
                    {"text": "Visible text", key: value}
                ]
                self._assert_invalid(manifest)

        for bad_text in ("", "   ", None, 5, True, ["x"]):
            with self.subTest(bad_text=bad_text):
                manifest = valid_manifest()
                manifest["segments"] = [
                    {"segmentId": "seg-1", "text": bad_text}
                ]
                self._assert_invalid(manifest)

        manifest = valid_manifest()
        manifest["segments"] = [{"segmentId": "seg-1"}]
        self._assert_invalid(manifest)
        manifest = valid_manifest()
        manifest["segments"] = [{"segmentId": "seg-1", "title": "No text"}]
        self._assert_invalid(manifest)

        manifest = valid_manifest()
        manifest["segments"] = [
            {"segmentId": "dup", "text": "First"},
            {"segmentId": "dup", "text": "Second"},
        ]
        self._assert_invalid(manifest)

    def test_assets_basic_structure(self) -> None:
        manifest = valid_manifest()
        del manifest["assets"]
        self._assert_invalid(manifest)

        for bad_assets in ([], "not-a-list", None, {}, 5):
            with self.subTest(bad_assets=bad_assets):
                manifest = valid_manifest()
                manifest["assets"] = bad_assets
                self._assert_invalid(manifest)

        for bad_asset in (None, 5, "asset", []):
            with self.subTest(bad_asset=bad_asset):
                manifest = valid_manifest()
                manifest["assets"] = [bad_asset]
                self._assert_invalid(manifest)

        bad_assets = [
            {"size": 1, "sha256": "0" * 64},
            {"path": "", "size": 1, "sha256": "0" * 64},
            {"path": "   ", "size": 1, "sha256": "0" * 64},
            {"path": 5, "size": 1, "sha256": "0" * 64},
            {"path": "a", "size": -1, "sha256": "0" * 64},
            {"path": "a", "size": True, "sha256": "0" * 64},
            {"path": "a", "size": 1.5, "sha256": "0" * 64},
            {"path": "a", "size": "1", "sha256": "0" * 64},
            {"path": "a", "size": 1},
            {"path": "a", "sha256": "0" * 64},
            {"path": "a", "size": 1, "sha256": "A" * 64},
            {"path": "a", "size": 1, "sha256": "0" * 63},
            {"path": "a", "size": 1, "sha256": "g" * 64},
            {"path": "a", "size": 1, "sha256": 5},
        ]
        for bad_asset in bad_assets:
            with self.subTest(bad_asset=bad_asset):
                manifest = valid_manifest()
                manifest["assets"] = [bad_asset]
                self._assert_invalid(manifest)

        manifest = valid_manifest()
        manifest["assets"] = [
            {"path": "same", "size": 1, "sha256": "0" * 64},
            {"path": "same", "size": 2, "sha256": "1" * 64},
        ]
        self._assert_invalid(manifest)

    def test_unsafe_asset_paths_are_rejected(self) -> None:
        unsafe_paths = [
            "/absolute/path",
            "\\absolute\\path",
            "C:/drive/path",
            "C:\\drive\\path",
            "C:relative-stream",
            "//server/share/file",
            "\\\\server\\share\\file",
            "../escape",
            "..",
            ".",
            "audio/../escape",
            "audio/./file",
            "audio\\file",
            "audio//file",
            "audio/file/",
            " audio/file",
            "audio/file ",
            "audio/file\nname",
            "audio/file\x00name",
            "file:stream",
            "audio./file",
            "audio/.. /file",
        ]
        for bad_path in unsafe_paths:
            with self.subTest(bad_path=bad_path):
                manifest = valid_manifest()
                manifest["assets"] = [
                    {
                        "path": bad_path,
                        "size": 1,
                        "sha256": "0" * 64,
                    }
                ]
                self._assert_invalid(manifest)

    def test_asset_size_zero_and_extra_fields_are_allowed(self) -> None:
        manifest = valid_manifest()
        manifest["assets"] = [
            {
                "path": "empty.bin",
                "size": 0,
                "sha256": "a" * 64,
                "mediaType": "application/octet-stream",
            }
        ]
        manifest["segments"] = [
            {"segmentId": "s1", "text": "One", "title": "One"}
        ]
        response = FakeResponse(body=manifest_bytes(manifest))
        client = make_client(FakeTransport(response))

        self.assertEqual(
            client.fetch_manifest("pack-1", "profile-1"),
            manifest,
        )


class TokenAndCredentialTests(unittest.TestCase):
    def test_token_provider_exception_is_sanitized(self) -> None:
        provider = TokenProvider(error=RuntimeError("provider bug " + TOKEN))
        transport = FakeTransport(FakeResponse(manifest_bytes()))
        client = make_client(transport, provider)

        with self.assertRaises(pack_client.TokenProviderError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")

        exc = ctx.exception
        self.assertIsInstance(exc, pack_client.TokenError)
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
                transport = FakeTransport(FakeResponse(manifest_bytes()))
                client = make_client(transport, provider)

                with self.assertRaises(pack_client.InvalidTokenError) as ctx:
                    client.fetch_manifest("pack-1", "profile-1")

                exc = ctx.exception
                if isinstance(bad_token, str) and bad_token:
                    self.assertNotIn(bad_token, str(exc))
                    self.assertNotIn(bad_token, repr(exc))
                self.assertEqual(provider.calls, 1)
                self.assertEqual(transport.calls, [])

    def test_credentials_never_appear_in_any_error(self) -> None:
        token = "credential-ABCDEF-0123456789"

        def make_error_client(transport: FakeTransport, provider: Any = None) -> Any:
            if provider is None:
                provider = TokenProvider(token=token)
            return make_client(transport, provider)

        cases = []

        # Auth failure and generic HTTP failure.
        for status in (401, 500):
            response = FakeResponse(
                body=jsondumps_bytes({"secret": token}),
                status=status,
            )
            client = make_error_client(FakeTransport(response))
            with self.assertRaises(pack_client.PackClientError) as ctx:
                client.fetch_manifest("pack-1", "profile-1")
            cases.append(ctx.exception)
            self.assertTrue(response.closed)

        # Redirect.
        response = FakeResponse(
            body=b"https://evil.example/" + token.encode(),
            status=302,
        )
        client = make_error_client(FakeTransport(response))
        with self.assertRaises(pack_client.PackClientError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")
        cases.append(ctx.exception)
        self.assertTrue(response.closed)

        # Network failure whose original exception contains the token.
        client = make_error_client(
            FakeTransport(error=RuntimeError("transport saw " + token))
        )
        with self.assertRaises(pack_client.PackClientError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")
        cases.append(ctx.exception)

        # Token provider failure mentioning the token.
        client = make_error_client(
            FakeTransport(FakeResponse(manifest_bytes())),
            provider=TokenProvider(error=RuntimeError("token=" + token)),
        )
        with self.assertRaises(pack_client.PackClientError) as ctx:
            client.fetch_manifest("pack-1", "profile-1")
        cases.append(ctx.exception)

        # Malformed response body containing the token.
        for body in (
            ('{"bookId": "' + token + '", broken').encode("utf-8"),
            b"\xff" + token.encode("utf-8"),
            (
                b'{"bookId":"book-1","editionId":"","packRevision":3,'
                b'"segments":[],"assets":[],"pad":"' + token.encode("utf-8") + b'"}'
            ),
        ):
            response = FakeResponse(body=body)
            client = make_error_client(FakeTransport(response))
            with self.assertRaises(pack_client.PackClientError) as ctx:
                client.fetch_manifest("pack-1", "profile-1")
            cases.append(ctx.exception)
            self.assertTrue(response.closed)

        for exc in cases:
            self.assertNotIn(token, str(exc))
            self.assertNotIn(token, repr(exc))
            self.assertNotIn(token, " ".join(map(str, exc.args)))
            self.assertIsNone(exc.__cause__)


if __name__ == "__main__":
    unittest.main()
