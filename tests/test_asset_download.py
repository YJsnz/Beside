"""Unit tests for the authorized StoryPack asset downloader.

The tests use only the standard library and an injectable in-memory transport;
no real network, Git, SSH, or user data is touched.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from urllib.parse import quote

_LIBRARY_DIR = (
    Path(__file__).resolve().parents[1] / "device" / "reader" / "library"
)
if str(_LIBRARY_DIR) not in sys.path:
    sys.path.insert(0, str(_LIBRARY_DIR))

import asset_download as ad  # noqa: E402
import pack_client as pc  # noqa: E402

BASE_URL = "https://cdn.example.test"
PACK_ID = "pack-1"
PROFILE_ID = "profile-1"
ASSIGNMENT_ID = "assignment-1"
TOKEN = "secret-bearer-token-123"
PAYLOAD = b"authorized storypack asset payload\n" * 64
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
SIZE = len(PAYLOAD)
EMPTY_DIGEST = hashlib.sha256(b"").hexdigest()


def expected_url(
    pack_id: str = PACK_ID,
    profile_id: str = PROFILE_ID,
    assignment_id: str | None = ASSIGNMENT_ID,
    digest: str = DIGEST,
    delivery_id: str | None = None,
) -> str:
    query = f"?profile_id={quote(profile_id, safe='')}"
    if assignment_id is not None:
        query += f"&assignment_id={quote(assignment_id, safe='')}"
    if delivery_id is not None:
        query += f"&delivery_id={quote(delivery_id, safe='')}"
    return (
        f"{BASE_URL}/v1/packs/{quote(pack_id, safe='')}"
        f"/assets/{digest}"
        f"{query}"
    )


def headers_200(payload: bytes = PAYLOAD, digest: str = DIGEST) -> dict:
    return {
        "ETag": f'"{digest}"',
        "Content-Length": str(len(payload)),
    }


def headers_206(
    payload: bytes, digest: str, offset: int, total_size: int
) -> dict:
    return {
        "ETag": f'"{digest}"',
        "Content-Length": str(len(payload)),
        "Content-Range": f"bytes {offset}-{total_size - 1}/{total_size}",
    }


class FakeResponse:
    """Small response-like object with a bounded read() and close()."""

    def __init__(
        self,
        status=200,
        body: bytes = b"",
        headers: dict | None = None,
        *,
        fail_after: int | None = None,
        fail_message: str = "secret-network-detail",
        read_returns_none: bool = False,
    ) -> None:
        self.status = status
        self.headers = dict(headers or {})
        self._body = body
        self._index = 0
        self._served = 0
        self.fail_after = fail_after
        self.fail_message = fail_message
        self.read_returns_none = read_returns_none
        self.closed = False
        self.read_calls = 0

    def read(self, amount=-1):
        if self.closed:
            raise AssertionError("read() called after close()")
        self.read_calls += 1
        if self.read_returns_none:
            return None
        if self.fail_after is not None and self._served >= self.fail_after:
            raise RuntimeError(self.fail_message)
        remaining_in_body = len(self._body) - self._index
        take = remaining_in_body if amount is None or amount < 0 else min(amount, remaining_in_body)
        if self.fail_after is not None:
            room = self.fail_after - self._served
            if room <= 0:
                raise RuntimeError(self.fail_message)
            take = min(take, room)
        chunk = self._body[self._index : self._index + take]
        self._index += len(chunk)
        self._served += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


class RecordingTransport:
    def __init__(self, responder=None, responses=None, error: Exception | None = None):
        self.calls = []
        if responder is None and responses is not None:
            queue = list(responses)

            def responder(n, method, url, headers, body, timeout):
                item = queue.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

        self.responder = responder
        self.error = error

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
        if self.error is not None:
            raise self.error
        if self.responder is None:
            raise AssertionError("unexpected network request")
        return self.responder(
            len(self.calls), method, url, headers, body, timeout
        )


class TokenProvider:
    def __init__(self, token=TOKEN, error: Exception | None = None):
        self.token = token
        self.error = error
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.token


def make_downloader(transport, token_provider=None, timeout=2.5):
    if token_provider is None:
        token_provider = TokenProvider()
    return ad.AssetDownloader(
        BASE_URL,
        token_provider,
        timeout=timeout,
        transport=transport,
    )


class AssetDownloaderTestCase(unittest.TestCase):
    def setUp(self):
        # Use default-mode directories rather than tempfile.mkdtemp: on newer
        # Windows Python builds an explicit 0o700 mkdir mode can produce a
        # protected directory ACL that sandboxed test runners cannot use.
        test_name = "asset-download-test-" + uuid.uuid4().hex
        candidates = [
            Path(tempfile.gettempdir()),
            Path(__file__).resolve().parents[1],
        ]
        last_error = None
        self.cache = None
        for base in candidates:
            candidate = base / test_name
            try:
                os.makedirs(candidate)
            except OSError as exc:
                last_error = exc
                continue
            self.cache = candidate
            break
        if self.cache is None:
            raise RuntimeError(f"could not create test directory: {last_error!r}")
        self.addCleanup(self._remove_test_directory)

    def _remove_test_directory(self):
        if self.cache is not None and self.cache.exists():
            shutil.rmtree(self.cache)

    def part_path(self, digest=DIGEST):
        return self.cache / (digest + ".part")

    def asset_path(self, digest=DIGEST):
        return self.cache / (digest + ".asset")

    def response_200(self, payload=PAYLOAD, digest=DIGEST, **kwargs):
        return FakeResponse(200, payload, headers_200(payload, digest), **kwargs)

    def assert_no_assets(self, digest=DIGEST):
        self.assertFalse(self.asset_path(digest).exists())
        self.assertFalse(self.part_path(digest).exists())

    # ------------------------------------------------------------------
    # Normal transfer and cache reuse
    # ------------------------------------------------------------------
    def test_full_download_200_validates_contract_and_headers(self):
        response = self.response_200()
        transport = RecordingTransport(responses=[response])
        token_provider = TokenProvider()
        downloader = make_downloader(transport, token_provider)

        result = downloader.download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )

        self.assertEqual(result, self.asset_path())
        self.assertEqual(self.asset_path().read_bytes(), PAYLOAD)
        self.assertFalse(self.part_path().exists())
        self.assertEqual(token_provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], expected_url())
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn("Range", call["headers"])
        self.assertEqual(call["body"], b"")
        self.assertEqual(call["timeout"], 2.5)
        self.assertTrue(response.closed)

    def test_lowercase_headers_are_accepted_case_insensitively(self):
        headers = {
            "etag": f'"{DIGEST}"',
            "content-length": str(SIZE),
        }
        response = FakeResponse(200, PAYLOAD, headers)
        transport = RecordingTransport(responses=[response])
        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )
        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertTrue(response.closed)

    def test_verified_complete_asset_is_reused_without_request_or_token(self):
        self.asset_path().write_bytes(PAYLOAD)
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        token_provider = TokenProvider(error=RuntimeError("token must not be used"))
        downloader = make_downloader(transport, token_provider)

        result = downloader.download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )

        self.assertEqual(result, self.asset_path())
        self.assertEqual(self.asset_path().read_bytes(), PAYLOAD)
        self.assertEqual(transport.calls, [])
        self.assertEqual(token_provider.calls, 0)

    def test_corrupted_complete_asset_is_cleaned_and_redownloaded(self):
        corrupted = b"X" + PAYLOAD[1:]
        self.asset_path().write_bytes(corrupted)
        response = self.response_200()
        transport = RecordingTransport(responses=[response])

        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )

        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertEqual(len(transport.calls), 1)
        self.assertFalse(self.part_path().exists())
        self.assertTrue(response.closed)

    def test_identifiers_are_percent_encoded_in_url(self):
        pack_id = "pack/1?x"
        profile_id = "prof/1?x=1"
        assignment_id = "assign#1&2"
        response = self.response_200()
        transport = RecordingTransport(responses=[response])
        make_downloader(transport).download_asset(
            pack_id, profile_id, assignment_id, DIGEST, SIZE, self.cache
        )
        self.assertEqual(
            transport.calls[0]["url"],
            expected_url(pack_id, profile_id, assignment_id),
        )

    def test_module_level_convenience_wrapper(self):
        response = self.response_200()
        transport = RecordingTransport(responses=[response])
        result = ad.download_asset(
            PACK_ID,
            PROFILE_ID,
            ASSIGNMENT_ID,
            DIGEST,
            SIZE,
            self.cache,
            base_url=BASE_URL,
            token_provider=TokenProvider(),
            timeout=1.0,
            transport=transport,
        )
        self.assertEqual(result, self.asset_path())
        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertEqual(len(transport.calls), 1)

    def test_free_reading_requires_explicit_source_selection(self):
        transport = RecordingTransport(responses=[self.response_200()])
        downloader = make_downloader(transport, TokenProvider())
        with self.assertRaises(ad.AssetIdentifierError):
            downloader.download_asset(PACK_ID, PROFILE_ID, None, DIGEST, SIZE, self.cache)
        with self.assertRaises(ad.AssetIdentifierError):
            downloader.download_asset(PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE,
                                      self.cache, free_reading=True)
        self.assertEqual(len(transport.calls), 0)
        downloader.download_asset(PACK_ID, PROFILE_ID, None, DIGEST, SIZE, self.cache, free_reading=True)
        self.assertEqual(transport.calls[0]["url"], expected_url(assignment_id=None))

    def test_family_delivery_download_uses_delivery_id_without_assignment_id(
        self,
    ):
        response = self.response_200()
        transport = RecordingTransport(responses=[response])
        token_provider = TokenProvider()
        downloader = make_downloader(transport, token_provider)

        result = downloader.download_asset(
            PACK_ID,
            PROFILE_ID,
            None,
            DIGEST,
            SIZE,
            self.cache,
            delivery_id="delivery-1",
        )

        self.assertEqual(result, self.asset_path())
        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertEqual(token_provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(
            call["url"],
            expected_url(assignment_id=None, delivery_id="delivery-1"),
        )
        self.assertIn("delivery_id=delivery-1", call["url"])
        self.assertNotIn("assignment_id", call["url"])
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn("Range", call["headers"])
        self.assertTrue(response.closed)

    def test_empty_assignment_string_with_delivery_id_is_rejected(self):
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        provider = TokenProvider()

        with self.assertRaises(ad.AssetIdentifierError):
            make_downloader(transport, provider).download_asset(
                PACK_ID,
                PROFILE_ID,
                "",
                DIGEST,
                SIZE,
                self.cache,
                delivery_id="delivery-1",
            )

        self.assertEqual(provider.calls, 0)
        self.assertEqual(transport.calls, [])
        self.assert_no_assets()

    def test_delivery_identifier_is_percent_encoded_in_url(self):
        pack_id = "pack/1?x"
        profile_id = "prof/1?x=1"
        delivery_id = "deliver#1&2"
        response = self.response_200()
        transport = RecordingTransport(responses=[response])

        make_downloader(transport).download_asset(
            pack_id,
            profile_id,
            None,
            DIGEST,
            SIZE,
            self.cache,
            delivery_id=delivery_id,
        )

        url = transport.calls[0]["url"]
        self.assertEqual(
            url,
            expected_url(pack_id, profile_id, None, DIGEST, delivery_id),
        )
        self.assertIn("delivery_id=deliver%231%262", url)
        self.assertNotIn("assignment_id", url)

    def test_family_delivery_resumes_bounded_partial_with_delivery_id(self):
        offset = 37
        prefix = PAYLOAD[:offset]
        self.part_path().write_bytes(prefix)
        suffix = PAYLOAD[offset:]
        response = FakeResponse(
            206,
            suffix,
            headers_206(suffix, DIGEST, offset, SIZE),
        )
        transport = RecordingTransport(responses=[response])

        result = make_downloader(transport).download_asset(
            PACK_ID,
            PROFILE_ID,
            None,
            DIGEST,
            SIZE,
            self.cache,
            delivery_id="delivery-1",
        )

        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertFalse(self.part_path().exists())
        call = transport.calls[0]
        self.assertEqual(call["headers"]["Range"], f"bytes={offset}-")
        self.assertEqual(
            call["url"],
            expected_url(assignment_id=None, delivery_id="delivery-1"),
        )
        self.assertNotIn("assignment_id", call["url"])
        self.assertTrue(response.closed)

    def test_class_call_with_explicit_none_delivery_id_keeps_assignment_url(
        self,
    ):
        response = self.response_200()
        transport = RecordingTransport(responses=[response])

        result = make_downloader(transport).download_asset(
            PACK_ID,
            PROFILE_ID,
            ASSIGNMENT_ID,
            DIGEST,
            SIZE,
            self.cache,
            delivery_id=None,
        )

        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertEqual(transport.calls[0]["url"], expected_url())

    def test_module_level_convenience_wrapper_supports_delivery_id(self):
        response = self.response_200()
        transport = RecordingTransport(responses=[response])

        result = ad.download_asset(
            PACK_ID,
            PROFILE_ID,
            None,
            DIGEST,
            SIZE,
            self.cache,
            delivery_id="delivery-1",
            base_url=BASE_URL,
            token_provider=TokenProvider(),
            timeout=1.0,
            transport=transport,
        )

        self.assertEqual(result, self.asset_path())
        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertEqual(
            transport.calls[0]["url"],
            expected_url(assignment_id=None, delivery_id="delivery-1"),
        )
        self.assertNotIn("assignment_id", transport.calls[0]["url"])

    # ------------------------------------------------------------------
    # Resume and server-ignores-Range behaviour
    # ------------------------------------------------------------------
    def test_resume_from_bounded_partial_206_appends_after_validation(self):
        offset = 37
        prefix = PAYLOAD[:offset]
        self.part_path().write_bytes(prefix)
        suffix = PAYLOAD[offset:]
        response = FakeResponse(
            206,
            suffix,
            headers_206(suffix, DIGEST, offset, SIZE),
        )
        transport = RecordingTransport(responses=[response])

        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )

        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertFalse(self.part_path().exists())
        call = transport.calls[0]
        self.assertEqual(call["headers"]["Range"], f"bytes={offset}-")
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(call["url"], expected_url())
        self.assertTrue(response.closed)

    def test_server_ignores_range_with_200_rewrites_safely_from_head(self):
        stale_prefix = b"stale partial data that must be replaced"
        self.part_path().write_bytes(stale_prefix)
        response = self.response_200()
        transport = RecordingTransport(responses=[response])

        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )

        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertFalse(self.part_path().exists())
        self.assertIn("Range", transport.calls[0]["headers"])
        self.assertEqual(
            transport.calls[0]["headers"]["Range"],
            f"bytes={len(stale_prefix)}-",
        )
        self.assertTrue(response.closed)

    def test_no_range_header_when_no_partial_exists(self):
        response = self.response_200()
        transport = RecordingTransport(responses=[response])
        make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )
        self.assertNotIn("Range", transport.calls[0]["headers"])

    # ------------------------------------------------------------------
    # Illegal responses and body bounds
    # ------------------------------------------------------------------
    def test_early_eof_preserves_bounded_partial_and_raises_length_error(self):
        body = PAYLOAD[:-1]
        response = FakeResponse(
            200, body, {"ETag": f'"{DIGEST}"', "Content-Length": str(SIZE)}
        )
        transport = RecordingTransport(responses=[response])

        with self.assertRaises(ad.AssetLengthError) as caught:
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )

        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertFalse(self.asset_path().exists())
        self.assertEqual(self.part_path().read_bytes(), body)
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(response.closed)

    def test_early_eof_partial_is_actually_resumed_with_strict_206(self):
        first_body = PAYLOAD[:-1]
        first_response = FakeResponse(
            200,
            first_body,
            {"ETag": f'"{DIGEST}"', "Content-Length": str(SIZE)},
        )
        first_transport = RecordingTransport(responses=[first_response])

        with self.assertRaises(ad.AssetLengthError):
            make_downloader(first_transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )

        offset = len(first_body)
        self.assertEqual(self.part_path().read_bytes(), PAYLOAD[:offset])
        self.assertFalse(self.asset_path().exists())

        suffix = PAYLOAD[offset:]
        second_response = FakeResponse(
            206,
            suffix,
            headers_206(suffix, DIGEST, offset, SIZE),
        )
        second_transport = RecordingTransport(responses=[second_response])
        result = make_downloader(second_transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )

        self.assertEqual(result, self.asset_path())
        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertFalse(self.part_path().exists())
        self.assertEqual(len(second_transport.calls), 1)
        call = second_transport.calls[0]
        self.assertEqual(call["headers"]["Range"], f"bytes={offset}-")
        self.assertEqual(call["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(call["url"], expected_url())
        self.assertTrue(second_response.closed)

    def test_overlong_response_is_bounded_and_cleans_partial(self):
        response = FakeResponse(
            200,
            PAYLOAD + b"one-byte-too-many",
            {"ETag": f'"{DIGEST}"', "Content-Length": str(SIZE)},
        )
        transport = RecordingTransport(responses=[response])

        with self.assertRaises(ad.AssetResponseError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )

        self.assert_no_assets()
        self.assertTrue(response.closed)

    def test_overlong_206_response_cleans_corrupted_partial(self):
        offset = 10
        prefix = PAYLOAD[:offset]
        self.part_path().write_bytes(prefix)
        suffix = PAYLOAD[offset:]
        # Content-Length claims the correct remaining length, but the body has
        # one extra byte that must be rejected while bounding the read.
        response = FakeResponse(
            206,
            suffix + b"!",
            headers_206(suffix, DIGEST, offset, SIZE),
        )
        transport = RecordingTransport(responses=[response])

        with self.assertRaises(ad.AssetResponseError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )

        self.assert_no_assets()
        self.assertTrue(response.closed)

    def test_wrong_final_digest_cleans_partial_and_does_not_create_asset(self):
        altered = b"Z" + PAYLOAD[1:]
        self.assertEqual(len(altered), SIZE)
        response = FakeResponse(
            200,
            altered,
            {"ETag": f'"{DIGEST}"', "Content-Length": str(SIZE)},
        )
        transport = RecordingTransport(responses=[response])

        with self.assertRaises(ad.AssetIntegrityError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )

        self.assert_no_assets()
        self.assertTrue(response.closed)

    def test_invalid_etag_is_rejected_and_existing_partial_is_preserved(self):
        offset = 10
        prefix = PAYLOAD[:offset]
        self.part_path().write_bytes(prefix)
        wrong_digest = hashlib.sha256(b"other").hexdigest()
        suffix = PAYLOAD[offset:]
        response = FakeResponse(
            206,
            suffix,
            {
                "ETag": f'"{wrong_digest}"',
                "Content-Length": str(len(suffix)),
                "Content-Range": f"bytes {offset}-{SIZE - 1}/{SIZE}",
            },
        )
        transport = RecordingTransport(responses=[response])

        with self.assertRaises(ad.AssetResponseError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )

        self.assertEqual(self.part_path().read_bytes(), prefix)
        self.assertFalse(self.asset_path().exists())
        self.assertTrue(response.closed)

    def test_missing_and_malformed_length_and_etag_are_rejected(self):
        cases = [
            {"Content-Length": str(SIZE)},  # missing ETag
            {"ETag": f'"{DIGEST}"'},  # missing Content-Length
            {"ETag": f'"{DIGEST}"', "Content-Length": "not-a-number"},
            {"ETag": f'"{DIGEST}"', "Content-Length": "-1"},
            {"ETag": f'"{DIGEST}"', "Content-Length": str(SIZE + 1)},
            {"ETag": f'"{DIGEST}"', "Content-Length": str(SIZE - 1)},
            {"ETag": f"W/\"{DIGEST}\"", "Content-Length": str(SIZE)},
        ]
        for headers in cases:
            with self.subTest(headers=headers):
                response = FakeResponse(200, PAYLOAD, headers)
                transport = RecordingTransport(responses=[response])
                with self.assertRaises(ad.AssetResponseError):
                    make_downloader(transport).download_asset(
                        PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
                    )
                self.assert_no_assets()
                self.assertTrue(response.closed)

    def test_bad_content_ranges_are_rejected_before_append(self):
        offset = 10
        prefix = PAYLOAD[:offset]
        suffix = PAYLOAD[offset:]
        bad_ranges = [
            None,
            f"bytes {offset}-{SIZE - 2}/{SIZE}",
            f"bytes {offset + 1}-{SIZE - 1}/{SIZE}",
            f"bytes {offset}-{SIZE - 1}/{SIZE + 1}",
            f"bytes {offset}-{SIZE - 1}/*",
            f"bytes 0{offset}-{SIZE - 1}/{SIZE}",
            f"items {offset}-{SIZE - 1}/{SIZE}",
        ]
        for bad_range in bad_ranges:
            with self.subTest(content_range=bad_range):
                self.part_path().write_bytes(prefix)
                headers = {
                    "ETag": f'"{DIGEST}"',
                    "Content-Length": str(len(suffix)),
                }
                if bad_range is not None:
                    headers["Content-Range"] = bad_range
                response = FakeResponse(206, suffix, headers)
                transport = RecordingTransport(responses=[response])
                with self.assertRaises(ad.AssetResponseError):
                    make_downloader(transport).download_asset(
                        PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
                    )
                self.assertEqual(self.part_path().read_bytes(), prefix)
                self.assertFalse(self.asset_path().exists())
                self.assertTrue(response.closed)

    def test_206_without_range_request_is_rejected(self):
        response = FakeResponse(
            206,
            PAYLOAD,
            headers_206(PAYLOAD, DIGEST, 0, SIZE),
        )
        transport = RecordingTransport(responses=[response])
        with self.assertRaises(ad.AssetResponseError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertNotIn("Range", transport.calls[0]["headers"])
        self.assert_no_assets()
        self.assertTrue(response.closed)

    def test_206_wrong_content_length_is_rejected_and_partial_preserved(self):
        offset = 10
        prefix = PAYLOAD[:offset]
        self.part_path().write_bytes(prefix)
        suffix = PAYLOAD[offset:]
        headers = headers_206(suffix, DIGEST, offset, SIZE)
        headers["Content-Length"] = str(len(suffix) + 1)
        response = FakeResponse(206, suffix, headers)
        transport = RecordingTransport(responses=[response])
        with self.assertRaises(ad.AssetResponseError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertEqual(self.part_path().read_bytes(), prefix)
        self.assertFalse(self.asset_path().exists())

    def test_invalid_body_chunk_type_cleans_partial(self):
        response = FakeResponse(200, PAYLOAD, headers_200())
        response.read = lambda amount=-1: 12345  # invalid body type
        transport = RecordingTransport(responses=[response])
        with self.assertRaises(ad.AssetResponseError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assert_no_assets()

    def test_read_type_error_never_falls_back_to_unbounded_read_and_is_sanitized(
        self,
    ):
        response = self.response_200()
        secret = "secret-read-error-detail-" + TOKEN
        unbounded_calls = []

        def read_without_size_support(amount=None):
            if amount is None or amount < 0:
                unbounded_calls.append(amount)
                return PAYLOAD
            raise TypeError(secret)

        response.read = read_without_size_support
        transport = RecordingTransport(responses=[response])

        with self.assertRaises(ad.NetworkError) as caught:
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )

        self.assertEqual(unbounded_calls, [])
        message = str(caught.exception)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn("secret-read-error-detail", message)
        self.assertNotIn("secret", message)
        self.assertEqual(len(transport.calls), 1)
        self.assertFalse(self.asset_path().exists())
        self.assertTrue(response.closed)

    # ------------------------------------------------------------------
    # Corrupted or out-of-bounds local partial files
    # ------------------------------------------------------------------
    def test_oversized_partial_is_bounded_cleaned_and_restarted(self):
        self.part_path().write_bytes(PAYLOAD + b"too much partial data")
        response = self.response_200()
        transport = RecordingTransport(responses=[response])
        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )
        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertNotIn("Range", transport.calls[0]["headers"])
        self.assertFalse(self.part_path().exists())

    def test_full_length_corrupted_partial_is_rejected_and_cleaned(self):
        corrupted = b"Y" * SIZE
        self.part_path().write_bytes(corrupted)
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used for full corrupt partial")
            )
        )
        with self.assertRaises(ad.AssetIntegrityError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assert_no_assets()
        self.assertEqual(transport.calls, [])

    def test_full_length_valid_partial_is_promoted_without_request(self):
        self.part_path().write_bytes(PAYLOAD)
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )
        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertFalse(self.part_path().exists())
        self.assertEqual(transport.calls, [])

    # ------------------------------------------------------------------
    # Interruption, retry policy, auth, redirects, and sanitized errors
    # ------------------------------------------------------------------
    def test_interrupted_read_preserves_bounded_partial_and_resumes(self):
        fail_after = 70
        first_response = self.response_200(
            fail_after=fail_after,
            fail_message="secret-detail " + TOKEN,
        )
        transport = RecordingTransport(responses=[first_response])
        downloader = make_downloader(transport)

        with self.assertRaises(ad.NetworkError) as caught:
            downloader.download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )

        message = str(caught.exception)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn("secret-detail", message)
        self.assertTrue(first_response.closed)
        self.assertFalse(self.asset_path().exists())
        self.assertTrue(self.part_path().exists())
        self.assertEqual(self.part_path().read_bytes(), PAYLOAD[:fail_after])
        self.assertEqual(len(transport.calls), 1)

        # The next explicit call resumes from the preserved bounded prefix.
        offset = fail_after
        suffix = PAYLOAD[offset:]
        second_response = FakeResponse(
            206,
            suffix,
            headers_206(suffix, DIGEST, offset, SIZE),
        )
        resume_transport = RecordingTransport(responses=[second_response])
        result = make_downloader(resume_transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
        )
        self.assertEqual(result.read_bytes(), PAYLOAD)
        self.assertEqual(
            resume_transport.calls[0]["headers"]["Range"],
            f"bytes={offset}-",
        )
        self.assertFalse(self.part_path().exists())

    def test_auth_rejection_is_sanitized_and_response_closed(self):
        for status in (401, 403):
            with self.subTest(status=status):
                response = FakeResponse(status, b"secret body " + TOKEN.encode())
                transport = RecordingTransport(responses=[response])
                with self.assertRaises(ad.AssetAuthenticationError) as caught:
                    make_downloader(transport).download_asset(
                        PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
                    )
                self.assertIsInstance(caught.exception, pc.AuthenticationError)
                self.assertIsInstance(caught.exception, ad.AuthenticationError)
                message = str(caught.exception)
                self.assertNotIn(TOKEN, message)
                self.assertNotIn("secret body", message)
                self.assertIn(str(status), message)
                self.assertTrue(response.closed)
                self.assertEqual(len(transport.calls), 1)
                self.assert_no_assets()

    def test_redirect_response_is_rejected_without_following(self):
        response = FakeResponse(
            302,
            b"redirect body",
            {"Location": "https://evil.example.test/asset"},
        )
        transport = RecordingTransport(responses=[response])
        with self.assertRaises(ad.AssetRedirectError) as caught:
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertIsInstance(caught.exception, pc.RedirectError)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn("redirect body", str(caught.exception))
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(response.closed)
        self.assert_no_assets()

    def test_error_status_is_sanitized_and_not_retried(self):
        response = FakeResponse(503, b"server body " + TOKEN.encode())
        transport = RecordingTransport(responses=[response])
        with self.assertRaises(ad.AssetHttpStatusError) as caught:
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertIsInstance(caught.exception, pc.HttpStatusError)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn("server body", str(caught.exception))
        self.assertEqual(len(transport.calls), 1)
        self.assertTrue(response.closed)

    def test_transport_failure_is_sanitized_and_not_retried(self):
        transport = RecordingTransport(
            error=RuntimeError("network exploded with " + TOKEN)
        )
        with self.assertRaises(ad.NetworkError) as caught:
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        message = str(caught.exception)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn("exploded", message)
        self.assertEqual(len(transport.calls), 1)
        self.assert_no_assets()

    def test_token_provider_failure_and_invalid_token_are_sanitized(self):
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        provider = TokenProvider(error=RuntimeError("secret provider failure " + TOKEN))
        with self.assertRaises(ad.TokenProviderError) as caught:
            make_downloader(transport, provider).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertEqual(provider.calls, 1)
        self.assertEqual(transport.calls, [])

        for bad_token in ("", "bad token", "line\nbreak", "x" * 9000):
            with self.subTest(token=bad_token):
                provider = TokenProvider(token=bad_token)
                with self.assertRaises(ad.InvalidTokenError):
                    make_downloader(transport, provider).download_asset(
                        PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
                    )
                self.assertEqual(transport.calls, [])

    def test_missing_status_response_is_rejected_safely(self):
        response = FakeResponse(status=None, body=PAYLOAD, headers=headers_200())
        transport = RecordingTransport(responses=[response])
        with self.assertRaises(ad.AssetResponseError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertTrue(response.closed)
        self.assert_no_assets()

    # ------------------------------------------------------------------
    # Zero-length assets
    # ------------------------------------------------------------------
    def test_zero_length_asset_downloads_empty_200_without_range(self):
        response = FakeResponse(200, b"", headers_200(b"", EMPTY_DIGEST))
        transport = RecordingTransport(responses=[response])
        provider = TokenProvider()
        downloader = make_downloader(transport, provider)

        result = downloader.download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, EMPTY_DIGEST, 0, self.cache
        )

        self.assertEqual(result, self.asset_path(EMPTY_DIGEST))
        self.assertEqual(result.read_bytes(), b"")
        self.assertFalse(self.part_path(EMPTY_DIGEST).exists())
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(
            transport.calls[0]["headers"]["Authorization"], "Bearer " + TOKEN
        )
        self.assertNotIn("Range", transport.calls[0]["headers"])
        self.assertEqual(
            transport.calls[0]["url"],
            expected_url(digest=EMPTY_DIGEST),
        )
        self.assertTrue(response.closed)

    def test_zero_length_asset_with_wrong_digest_is_rejected(self):
        wrong_digest = hashlib.sha256(b"nonempty").hexdigest()
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        with self.assertRaises(ad.AssetIntegrityError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, wrong_digest, 0, self.cache
            )
        self.assert_no_assets(wrong_digest)
        self.assertEqual(transport.calls, [])

    def test_zero_length_asset_invalid_response_is_rejected(self):
        cases = [
            ({"ETag": f'"{EMPTY_DIGEST}"', "Content-Length": "1"}, b"x"),
            ({"ETag": f'"{EMPTY_DIGEST}"'}, b""),
            ({"Content-Length": "0"}, b""),
            (
                {
                    "ETag": f'"{hashlib.sha256(b"other").hexdigest()}"',
                    "Content-Length": "0",
                },
                b"",
            ),
        ]
        for headers, body in cases:
            with self.subTest(headers=headers):
                response = FakeResponse(200, body, headers)
                transport = RecordingTransport(responses=[response])
                with self.assertRaises(ad.AssetResponseError):
                    make_downloader(transport).download_asset(
                        PACK_ID,
                        PROFILE_ID,
                        ASSIGNMENT_ID,
                        EMPTY_DIGEST,
                        0,
                        self.cache,
                    )
                self.assert_no_assets(EMPTY_DIGEST)
                self.assertTrue(response.closed)

    def test_verified_zero_length_asset_is_reused(self):
        self.asset_path(EMPTY_DIGEST).write_bytes(b"")
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, EMPTY_DIGEST, 0, self.cache
        )
        self.assertEqual(result.read_bytes(), b"")
        self.assertEqual(transport.calls, [])

    def test_corrupted_zero_length_asset_is_replaced(self):
        self.asset_path(EMPTY_DIGEST).write_bytes(b"not empty")
        response = FakeResponse(200, b"", headers_200(b"", EMPTY_DIGEST))
        transport = RecordingTransport(responses=[response])
        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, EMPTY_DIGEST, 0, self.cache
        )
        self.assertEqual(result.read_bytes(), b"")
        self.assertEqual(len(transport.calls), 1)
        self.assertFalse(self.part_path(EMPTY_DIGEST).exists())

    # ------------------------------------------------------------------
    # Symbolic links, cache path safety, and input validation
    # ------------------------------------------------------------------
    def _make_symlink(self, target: Path, link: Path) -> None:
        try:
            os.symlink(str(target), str(link), target_is_directory=target.is_dir())
        except (OSError, NotImplementedError, AttributeError) as exc:
            self.skipTest(f"symbolic links are not available: {exc}")

    def test_symlink_cache_directory_is_rejected(self):
        real_dir = self.cache / "real_cache"
        real_dir.mkdir()
        link_dir = self.cache / "link_cache"
        self._make_symlink(real_dir, link_dir)
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        with self.assertRaises(ad.CachePathError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, link_dir
            )
        self.assertEqual(transport.calls, [])
        self.assertEqual(list(real_dir.iterdir()), [])

    def test_intermediate_symlink_cache_component_is_rejected(self):
        real_dir = self.cache / "real_cache"
        real_dir.mkdir()
        link_dir = self.cache / "link_cache"
        self._make_symlink(real_dir, link_dir)
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        with self.assertRaises(ad.CachePathError):
            make_downloader(transport).download_asset(
                PACK_ID,
                PROFILE_ID,
                ASSIGNMENT_ID,
                DIGEST,
                SIZE,
                link_dir / "nested",
            )
        self.assertEqual(transport.calls, [])
        self.assertFalse((real_dir / "nested").exists())

    def test_symlink_partial_asset_is_rejected_without_following(self):
        outside = self.cache / "outside.bin"
        outside.write_bytes(b"do not touch")
        link = self.part_path()
        self._make_symlink(outside, link)
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        with self.assertRaises(ad.CachePathError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertEqual(outside.read_bytes(), b"do not touch")
        self.assertTrue(os.path.islink(link))
        self.assertFalse(self.asset_path().exists())
        self.assertEqual(transport.calls, [])

    def test_symlink_completed_asset_is_rejected_without_following(self):
        outside = self.cache / "outside.bin"
        outside.write_bytes(PAYLOAD)
        link = self.asset_path()
        self._make_symlink(outside, link)
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        with self.assertRaises(ad.CachePathError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertEqual(outside.read_bytes(), PAYLOAD)
        self.assertTrue(os.path.islink(link))
        self.assertEqual(transport.calls, [])

    def test_non_regular_partial_path_is_rejected(self):
        self.part_path().mkdir()
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        with self.assertRaises(ad.CachePathError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache
            )
        self.assertEqual(transport.calls, [])

    def test_invalid_inputs_are_rejected_before_any_request(self):
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        downloader = make_downloader(transport)
        invalid_calls = [
            ("..", PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache),
            ("pack id", PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, self.cache),
            (PACK_ID, "", ASSIGNMENT_ID, DIGEST, SIZE, self.cache),
            (PACK_ID, PROFILE_ID, None, DIGEST, SIZE, self.cache),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST.upper(), SIZE, self.cache),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, "../" + DIGEST, SIZE, self.cache),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, "abc", SIZE, self.cache),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, -1, self.cache),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, True, self.cache),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, "5", self.cache),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, 1.5, self.cache),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, b"bytes-path"),
            (PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, ""),
            (
                PACK_ID,
                PROFILE_ID,
                ASSIGNMENT_ID,
                DIGEST,
                SIZE,
                str(self.cache / "a" / ".."),
            ),
        ]
        for args in invalid_calls:
            with self.subTest(args=args):
                with self.assertRaises((ad.AssetRequestError, ad.CachePathError, ValueError, pc.PackClientError)):
                    downloader.download_asset(*args)
        self.assertEqual(transport.calls, [])

    def test_missing_assignment_and_delivery_is_still_rejected(self):
        for empty_assignment in (None, ""):
            with self.subTest(assignment_id=empty_assignment):
                transport = RecordingTransport(
                    responder=lambda *args: (_ for _ in ()).throw(
                        AssertionError("network must not be used")
                    )
                )
                provider = TokenProvider()
                with self.assertRaises(ad.AssetIdentifierError):
                    make_downloader(transport, provider).download_asset(
                        PACK_ID,
                        PROFILE_ID,
                        empty_assignment,
                        DIGEST,
                        SIZE,
                        self.cache,
                    )
                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])
                self.assert_no_assets()

    def test_invalid_delivery_ids_fail_before_token_or_request(self):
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
            "x" * (pc.MAX_ID_LENGTH + 1),
        ]
        for bad in invalid_ids:
            with self.subTest(bad=bad):
                transport = RecordingTransport(
                    responder=lambda *args: (_ for _ in ()).throw(
                        AssertionError("network must not be used")
                    )
                )
                provider = TokenProvider()
                with self.assertRaises(ad.AssetIdentifierError):
                    make_downloader(transport, provider).download_asset(
                        PACK_ID,
                        PROFILE_ID,
                        None,
                        DIGEST,
                        SIZE,
                        self.cache,
                        delivery_id=bad,
                    )
                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])
                self.assert_no_assets()

    def test_mutually_exclusive_ids_fail_before_token_or_request(self):
        cases = [
            (ASSIGNMENT_ID, "delivery-1"),
            ("", "delivery-1"),
            (ASSIGNMENT_ID, ""),
            ("", ""),
        ]
        for assignment_id, delivery_id in cases:
            with self.subTest(
                assignment_id=assignment_id, delivery_id=delivery_id
            ):
                transport = RecordingTransport(
                    responder=lambda *args: (_ for _ in ()).throw(
                        AssertionError("network must not be used")
                    )
                )
                provider = TokenProvider()
                downloader = make_downloader(transport, provider)

                with self.assertRaises(ad.AssetDownloadError) as caught:
                    downloader.download_asset(
                        PACK_ID,
                        PROFILE_ID,
                        assignment_id,
                        DIGEST,
                        SIZE,
                        self.cache,
                        delivery_id=delivery_id,
                    )

                self.assertIsInstance(caught.exception, ad.AssetRequestError)
                self.assertIsInstance(caught.exception, ad.AssetIdentifierError)
                self.assertIsInstance(caught.exception, pc.RequestValidationError)
                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])
                self.assert_no_assets()

    def test_module_level_wrapper_rejects_both_ids_before_request(self):
        for assignment_id in (ASSIGNMENT_ID, ""):
            with self.subTest(assignment_id=assignment_id):
                transport = RecordingTransport(
                    responder=lambda *args: (_ for _ in ()).throw(
                        AssertionError("network must not be used")
                    )
                )
                provider = TokenProvider()

                with self.assertRaises(ad.AssetDownloadError):
                    ad.download_asset(
                        PACK_ID,
                        PROFILE_ID,
                        assignment_id,
                        DIGEST,
                        SIZE,
                        self.cache,
                        delivery_id="delivery-1",
                        base_url=BASE_URL,
                        token_provider=provider,
                        transport=transport,
                    )

                self.assertEqual(provider.calls, 0)
                self.assertEqual(transport.calls, [])
                self.assert_no_assets()

    def test_cache_dir_that_is_a_file_is_rejected(self):
        file_path = self.cache / "not_a_directory"
        file_path.write_bytes(b"x")
        transport = RecordingTransport(
            responder=lambda *args: (_ for _ in ()).throw(
                AssertionError("network must not be used")
            )
        )
        with self.assertRaises(ad.CachePathError):
            make_downloader(transport).download_asset(
                PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, file_path
            )
        self.assertEqual(transport.calls, [])

    def test_missing_cache_directory_is_created_safely(self):
        nested = self.cache / "new_cache" / "nested"
        response = self.response_200()
        transport = RecordingTransport(responses=[response])
        result = make_downloader(transport).download_asset(
            PACK_ID, PROFILE_ID, ASSIGNMENT_ID, DIGEST, SIZE, nested
        )
        self.assertTrue(nested.is_dir())
        self.assertEqual(result.parent, nested)
        self.assertEqual(result.read_bytes(), PAYLOAD)

    def test_configuration_errors(self):
        transport = RecordingTransport()
        config_calls = [
            lambda: ad.AssetDownloader("http://example.test", TokenProvider()),
            lambda: ad.AssetDownloader(
                "https://user@example.test", TokenProvider(), transport=transport
            ),
            lambda: ad.AssetDownloader(BASE_URL, None, transport=transport),
            lambda: ad.AssetDownloader(
                BASE_URL, TokenProvider(), timeout=0, transport=transport
            ),
            lambda: ad.AssetDownloader(
                BASE_URL, TokenProvider(), timeout=float("nan"), transport=transport
            ),
            lambda: ad.AssetDownloader(
                BASE_URL, TokenProvider(), timeout=True, transport=transport
            ),
            lambda: ad.AssetDownloader(BASE_URL, TokenProvider(), transport="nope"),
            lambda: ad.AssetDownloader(
                BASE_URL,
                TokenProvider(),
                opener=object(),
                transport=transport,
            ),
        ]
        for make in config_calls:
            with self.subTest(make=make):
                with self.assertRaises(ad.ClientConfigurationError):
                    make()
        self.assertEqual(transport.calls, [])


if __name__ == "__main__":
    unittest.main()
