"""R25-02 family plan delivery end-to-end acceptance tests.

The integration tests compose (without inheriting) the isolated PostgreSQL
fixture from :mod:`tests.test_family_delivery_list`, seed a trusted synthetic
StoryPack asset store, and drive the real device-side list/manifest/asset/ack
clients, preparer, installer, and ``DeliveryWorker`` against the real FastAPI
application through an in-process ``TestClient`` transport adapter.  All data
is synthetic and no external network is used.

A small transport-adapter test runs without PostgreSQL or FastAPI.  The
end-to-end tests skip cleanly when the test database or dependencies are not
available.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
SERVER_DIR = ROOT / "software" / "server"
for _path in (ROOT, TESTS_DIR, SERVER_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

try:
    from tests import test_family_delivery_list as delivery_list_fixture
except ImportError:  # pragma: no cover - depends on unittest import mode
    import test_family_delivery_list as delivery_list_fixture


BASE_URL = "https://family-delivery.test"
LIST_PATH = "/v1/family-plan-deliveries"
ASSET_SIZE = 70_000

E2E_AVAILABLE = False
TestClient = None
asset_download = None
delivery_ack = None
delivery_list = None
delivery_prepare = None
delivery_worker = None
installer_module = None
pack_client = None

if (
    getattr(delivery_list_fixture, "PSYCOPG_AVAILABLE", False)
    and getattr(delivery_list_fixture, "FASTAPI_AVAILABLE", False)
    and getattr(delivery_list_fixture, "SERVER_AVAILABLE", False)
    and getattr(delivery_list_fixture, "app_main", None) is not None
):
    try:
        from fastapi.testclient import TestClient  # noqa: E402

        from device.reader.library import (  # noqa: E402
            asset_download,
            delivery_ack,
            delivery_list,
            delivery_prepare,
            delivery_worker,
        )
        from device.reader.library import installer as installer_module  # noqa: E402
        from device.reader.library import pack_client  # noqa: E402

        E2E_AVAILABLE = True
    except ImportError:  # pragma: no cover - depends on test environment
        E2E_AVAILABLE = False


class _TestClientResponse:
    """Response adapter preserving status, headers, and streaming reads."""

    def __init__(self, response):
        self._response = response
        self.status = response.status_code
        self.status_code = response.status_code
        self.headers = response.headers
        self._iterator = iter(response.iter_bytes())
        self._buffer = bytearray()
        self._eof = False
        self.closed = False

    def read(self, amount=-1):
        if self.closed:
            return b""
        if amount is None or amount < 0:
            while not self._eof:
                try:
                    chunk = next(self._iterator)
                except StopIteration:
                    self._eof = True
                    break
                if chunk:
                    self._buffer.extend(chunk)
            data = bytes(self._buffer)
            self._buffer.clear()
            return data
        if isinstance(amount, bool) or not isinstance(amount, int):
            raise TypeError("amount must be an integer")
        if amount == 0:
            return b""
        while len(self._buffer) < amount and not self._eof:
            try:
                chunk = next(self._iterator)
            except StopIteration:
                self._eof = True
                break
            if chunk:
                self._buffer.extend(chunk)
        data = bytes(self._buffer[:amount])
        del self._buffer[:amount]
        return data

    def close(self):
        if self.closed:
            return
        self.closed = True
        closer = getattr(self._iterator, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass
        try:
            self._response.close()
        except Exception:
            pass

    def getcode(self):
        return self.status


class _TestClientTransport:
    """In-process transport bridging HTTPS clients to a FastAPI TestClient."""

    def __init__(self, client, expected_base_url=BASE_URL):
        self._client = client
        expected = urlsplit(expected_base_url)
        self._expected_scheme = expected.scheme
        self._expected_netloc = expected.netloc
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        parsed = urlsplit(url)
        if (
            parsed.scheme != self._expected_scheme
            or parsed.netloc != self._expected_netloc
        ):
            raise AssertionError(
                "synthetic transport refused non-test endpoint"
            )
        path = parsed.path
        if parsed.query:
            path = path + "?" + parsed.query
        record = {
            "method": method,
            "url": url,
            "path": parsed.path,
            "query": parsed.query,
            "headers": dict(headers),
            "body": body,
            "timeout": timeout,
        }
        self.calls.append(record)
        request_kwargs = {"headers": dict(headers)}
        if body is not None:
            request_kwargs["content"] = body
        response = self._client.request(method, path, **request_kwargs)
        record["response_status"] = response.status_code
        record["response_headers"] = dict(response.headers)
        return _TestClientResponse(response)


class _FakeRawResponse:
    def __init__(self, chunks, *, status=200, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self._chunks = list(chunks)
        self.closed = False

    def iter_bytes(self):
        return iter(self._chunks)

    def close(self):
        self.closed = True


class _RecordingClient:
    def __init__(self, response):
        self.response = response
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append({"method": method, "url": url, **kwargs})
        return self.response


class FamilyDeliveryTransportAdapterTests(unittest.TestCase):
    """Non-database tests for the in-process HTTP transport semantics."""

    def test_transport_preserves_request_and_streaming_response_contract(self):
        raw_response = _FakeRawResponse(
            [b"ab", b"cdef"],
            status=206,
            headers={
                "ETag": '"0123456789abcdef"',
                "Content-Range": "bytes 0-5/6",
                "Content-Length": "6",
            },
        )
        client = _RecordingClient(raw_response)
        transport = _TestClientTransport(client)
        url = (
            BASE_URL
            + "/v1/packs/pack%201/assets/deadbeef"
            + "?profile_id=profile-1&delivery_id=delivery-1"
        )
        request_headers = {
            "Authorization": "Bearer " + "A" * 43,
            "Accept": "application/octet-stream",
            "Accept-Encoding": "identity",
            "Range": "bytes=0-",
        }
        request_body = b'{"profile_id":"profile-1"}'

        response = transport(
            "POST", url, request_headers, request_body, 7.5
        )

        self.assertEqual(len(client.requests), 1)
        sent = client.requests[0]
        self.assertEqual(sent["method"], "POST")
        self.assertEqual(
            sent["url"],
            "/v1/packs/pack%201/assets/deadbeef"
            "?profile_id=profile-1&delivery_id=delivery-1",
        )
        self.assertEqual(sent["headers"], request_headers)
        self.assertEqual(sent["content"], request_body)
        self.assertEqual(transport.calls[0]["method"], "POST")
        self.assertEqual(
            transport.calls[0]["headers"], request_headers
        )
        self.assertEqual(transport.calls[0]["body"], request_body)
        self.assertEqual(transport.calls[0]["timeout"], 7.5)
        self.assertEqual(transport.calls[0]["response_status"], 206)

        self.assertEqual(response.status, 206)
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.getcode(), 206)
        self.assertEqual(response.headers["ETag"], '"0123456789abcdef"')
        self.assertEqual(
            response.headers["Content-Range"], "bytes 0-5/6"
        )
        self.assertEqual(response.read(0), b"")
        self.assertEqual(response.read(1), b"a")
        self.assertEqual(response.read(2), b"bc")
        self.assertEqual(response.read(100), b"def")
        self.assertEqual(response.read(1), b"")
        response.close()
        self.assertTrue(response.closed)
        self.assertTrue(raw_response.closed)
        response.close()
        self.assertTrue(raw_response.closed)

    def test_transport_rejects_non_test_endpoints(self):
        client = _RecordingClient(_FakeRawResponse([b""]))
        transport = _TestClientTransport(client)
        for url in (
            "http://family-delivery.test/v1/family-plan-deliveries",
            "https://other.example.test/v1/family-plan-deliveries",
        ):
            with self.subTest(url=url):
                with self.assertRaises(AssertionError):
                    transport("GET", url, {}, b"", 5.0)
        self.assertEqual(client.requests, [])


@unittest.skipUnless(
    E2E_AVAILABLE,
    "psycopg/FastAPI/server modules are not installed; skipping family "
    "delivery end-to-end tests",
)
class FamilyDeliveryEndToEndTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self._saved_asset_env = delivery_list_fixture._save_environ(
            ("BESIDE_ASSET_STORE",)
        )
        self.addCleanup(
            delivery_list_fixture._restore_environ, self._saved_asset_env
        )

        # Composition (not inheritance) avoids collecting the fixture's test
        # methods a second time.
        self.fixture = (
            delivery_list_fixture.FamilyDeliveryListIntegrationTests(
                "runTest"
            )
        )
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root_dir = Path(self.tempdir.name)
        self.store = self.root_dir / "trusted_asset_store"
        self.store.mkdir()
        os.environ["BESIDE_ASSET_STORE"] = str(self.store)

        self.test_client = TestClient(
            delivery_list_fixture.app_main.app,
            base_url=BASE_URL,
            follow_redirects=False,
        )
        self.test_client.__enter__()
        self.addCleanup(self._close_test_client, self.test_client)

    @staticmethod
    def _close_test_client(client):
        try:
            client.__exit__(None, None, None)
        except Exception:
            pass

    @staticmethod
    def _call_path(call):
        return urlsplit(call["url"]).path

    @staticmethod
    def _call_query(call):
        return parse_qs(
            urlsplit(call["url"]).query, keep_blank_values=True
        )

    def _new_transport(self):
        return _TestClientTransport(self.test_client)

    def _device_dirs(self, label):
        base = self.root_dir / f"{label}-{uuid.uuid4().hex}"
        cache_dir = base / "cache"
        library_root = base / "library"
        temp_dir = base / "tmp"
        for directory in (cache_dir, library_root, temp_dir):
            directory.mkdir(parents=True, exist_ok=True)
        return cache_dir, library_root, temp_dir

    @staticmethod
    def _synthetic_asset_data(size=ASSET_SIZE):
        seed = uuid.uuid4().hex.encode("ascii")
        block = b"storypack-family-delivery-e2e:" + seed + b"\x00\xff"
        return (block * ((size // len(block)) + 1))[:size]

    def _insert_asset_pack(
        self, *, visibility="family", family_id=None, data=None
    ):
        if data is None:
            data = self._synthetic_asset_data()
        digest = hashlib.sha256(data).hexdigest()
        (self.store / digest).write_bytes(data)
        manifest = {
            "manifestVersion": 1,
            "bookId": "book-" + uuid.uuid4().hex,
            "editionId": "edition-" + uuid.uuid4().hex,
            "packRevision": 1,
            "language": "en",
            "narrationId": "narrator-e2e",
            "title": "Synthetic Family Delivery E2E Pack",
            "rights": {
                "scope": "family-delivery-e2e",
                "expiresAt": "2099-12-31T23:59:59Z",
                "reviewReference": "r25-02-e2e-review",
            },
            "sources": [
                {
                    "id": "source-e2e",
                    "provenance": "synthetic-test-data",
                }
            ],
            "assets": [
                {
                    "path": "audio/e2e-asset.bin",
                    "size": len(data),
                    "sha256": digest,
                    "durationMs": 5000,
                }
            ],
            "segments": [
                {
                    "segmentId": "segment-e2e-1",
                    "page": 1,
                    "chapterId": "chapter-e2e-1",
                    "text": "Synthetic family delivery reading text.",
                    "audio": {
                        "asset": "audio/e2e-asset.bin",
                        "startMs": 0,
                        "endMs": 2500,
                    },
                    "sourceId": "source-e2e",
                }
            ],
        }
        pack_id, canonical = self.fixture._insert_pack(
            visibility=visibility,
            family_id=family_id,
            manifest=manifest,
        )
        return pack_id, digest, data, canonical, manifest

    def _make_worker(
        self, context, transport, *, page_limit=1, paths=None
    ):
        if paths is None:
            paths = self._device_dirs("worker")
        cache_dir, library_root, temp_dir = paths
        token = context["token"]

        def token_provider():
            return token

        list_client = delivery_list.DeliveryListClient(
            BASE_URL,
            token_provider,
            timeout=5.0,
            transport=transport,
        )
        manifest_client = pack_client.PackManifestClient(
            BASE_URL,
            token_provider,
            timeout=5.0,
            transport=transport,
        )
        asset_downloader = asset_download.AssetDownloader(
            BASE_URL,
            token_provider,
            timeout=5.0,
            transport=transport,
        )
        ack_client = delivery_ack.DeliveryAckClient(
            BASE_URL,
            token_provider,
            timeout=5.0,
            transport=transport,
        )
        installer = installer_module.PackInstaller(library_root)
        preparer = delivery_prepare.DeliveryPreparer(
            manifest_client,
            asset_downloader,
            installer,
            ack_client,
            cache_dir,
            temp_dir=temp_dir,
        )
        worker = delivery_worker.DeliveryWorker(
            list_client,
            preparer,
            context["profile_id"],
            installer=installer,
            page_limit=page_limit,
        )
        return SimpleNamespace(
            worker=worker,
            list_client=list_client,
            manifest_client=manifest_client,
            asset_downloader=asset_downloader,
            ack_client=ack_client,
            preparer=preparer,
            installer=installer,
            cache_dir=cache_dir,
            library_root=library_root,
            temp_dir=temp_dir,
        )

    def _delivery_rows(self, delivery_ids):
        return self.fixture.conn.execute(
            """
            SELECT id, status, updated_at, revision
              FROM family_plan_deliveries
             WHERE id = ANY(%s::text[])
             ORDER BY id COLLATE "C"
            """,
            (list(delivery_ids),),
        ).fetchall()

    def test_two_deliveries_same_pack_ack_independently_single_download_and_reuse(
        self,
    ):
        fixture = self.fixture
        context = fixture._setup_context()
        pack_id, digest, data, canonical, manifest = (
            self._insert_asset_pack(
                visibility="family", family_id=context["family_id"]
            )
        )
        delivery_one = "e2e-delivery-001"
        delivery_two = "e2e-delivery-002"
        plan_one, inserted_one = fixture._create_family_delivery(
            context, pack_id, delivery_id=delivery_one
        )
        plan_two, inserted_two = fixture._create_family_delivery(
            context, pack_id, delivery_id=delivery_two
        )
        self.assertNotEqual(plan_one, plan_two)
        self.assertEqual(inserted_one, delivery_one)
        self.assertEqual(inserted_two, delivery_two)

        transport = self._new_transport()
        parts = self._make_worker(context, transport)
        result = parts.worker.poll_once()

        self.assertTrue(result.ok)
        self.assertTrue(result.complete)
        self.assertFalse(result.stopped)
        self.assertIsNone(result.list_error)
        self.assertEqual(result.listed_count, 2)
        self.assertEqual(result.prepared_count, 2)
        self.assertEqual(result.reused_count, 0)
        self.assertEqual(result.failed_count, 0)
        self.assertEqual(result.failures, ())
        self.assertEqual(
            sorted(parts.worker.cached_delivery_ids),
            [delivery_one, delivery_two],
        )
        self.assertNotIn(context["token"], repr(result))

        # Both independent deliveries are ready and were acknowledged exactly
        # once each by their own POST request.
        rows = self._delivery_rows((delivery_one, delivery_two))
        self.assertEqual(
            [(row[0], row[1]) for row in rows],
            [(delivery_one, "ready"), (delivery_two, "ready")],
        )

        manifest_path = f"/v1/packs/{pack_id}/manifest"
        asset_path = f"/v1/packs/{pack_id}/assets/{digest}"
        list_calls = [
            call
            for call in transport.calls
            if self._call_path(call) == LIST_PATH
        ]
        manifest_calls = [
            call
            for call in transport.calls
            if self._call_path(call) == manifest_path
        ]
        asset_calls = [
            call
            for call in transport.calls
            if self._call_path(call) == asset_path
        ]
        ack_calls = [
            call
            for call in transport.calls
            if self._call_path(call).startswith(LIST_PATH + "/")
            and self._call_path(call).endswith("/ack")
        ]
        self.assertEqual(len(list_calls), 2)  # page_limit=1, two pages
        self.assertEqual(len(manifest_calls), 2)
        self.assertEqual(len(asset_calls), 1)
        self.assertEqual(len(ack_calls), 2)
        self.assertEqual(len(transport.calls), 7)

        for call in transport.calls:
            self.assertEqual(
                call["headers"].get("Authorization"),
                "Bearer " + context["token"],
            )
            self.assertEqual(call["response_status"], 200)

        for call in list_calls:
            self.assertEqual(call["method"], "GET")
            query = self._call_query(call)
            self.assertEqual(
                query.get("profile_id"), [context["profile_id"]]
            )
            self.assertEqual(query.get("limit"), ["1"])
        cursors = [
            self._call_query(call)["cursor"][0]
            for call in list_calls
            if "cursor" in self._call_query(call)
        ]
        self.assertEqual(len(cursors), 1)
        self.assertTrue(cursors[0])

        manifest_delivery_ids = []
        for call in manifest_calls:
            self.assertEqual(call["method"], "GET")
            query = self._call_query(call)
            self.assertEqual(
                query.get("profile_id"), [context["profile_id"]]
            )
            self.assertEqual(len(query.get("delivery_id", [])), 1)
            self.assertNotIn("assignment_id", query)
            manifest_delivery_ids.append(query["delivery_id"][0])
        self.assertEqual(
            sorted(manifest_delivery_ids), [delivery_one, delivery_two]
        )

        asset_call = asset_calls[0]
        self.assertEqual(asset_call["method"], "GET")
        asset_query = self._call_query(asset_call)
        self.assertEqual(
            asset_query.get("profile_id"), [context["profile_id"]]
        )
        self.assertEqual(
            asset_query.get("delivery_id"), [delivery_one]
        )
        self.assertNotIn("assignment_id", asset_query)
        self.assertNotIn("Range", asset_call["headers"])

        expected_ack_body = json.dumps(
            {
                "profile_id": context["profile_id"],
                "pack_id": pack_id,
            },
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")
        ack_delivery_ids = []
        for call in ack_calls:
            self.assertEqual(call["method"], "POST")
            self.assertEqual(call["body"], expected_ack_body)
            self.assertEqual(
                call["headers"].get("Content-Type"), "application/json"
            )
            self.assertEqual(
                json.loads(call["body"].decode("utf-8")),
                {
                    "profile_id": context["profile_id"],
                    "pack_id": pack_id,
                },
            )
            ack_delivery_ids.append(self._call_path(call).split("/")[-2])
        self.assertEqual(
            sorted(ack_delivery_ids), [delivery_one, delivery_two]
        )

        # The shared pack asset was downloaded once and is cached/installed.
        cache_file = parts.cache_dir / (digest + ".asset")
        self.assertTrue(cache_file.is_file())
        self.assertEqual(cache_file.read_bytes(), data)
        installed = parts.installer.get_installed(
            manifest["bookId"],
            manifest["editionId"],
            manifest["packRevision"],
            verify=True,
        )
        self.assertIsNotNone(installed)
        for delivery_id in (delivery_one, delivery_two):
            marker = parts.worker.success_cache[delivery_id]
            self.assertEqual(marker.pack_id, pack_id)
            self.assertEqual(marker.content_digest, installed.content_digest)
        self.assertEqual(
            parts.worker.success_cache[delivery_one].content_digest,
            parts.worker.success_cache[delivery_two].content_digest,
        )

        # A second poll lists both deliveries again and reuses both verified
        # markers without any new manifest, asset, install, or ACK work.
        before_second_poll = self._delivery_rows(
            (delivery_one, delivery_two)
        )
        before_call_count = len(transport.calls)
        second = parts.worker.poll_once()
        self.assertTrue(second.ok)
        self.assertTrue(second.complete)
        self.assertFalse(second.stopped)
        self.assertIsNone(second.list_error)
        self.assertEqual(second.listed_count, 2)
        self.assertEqual(second.prepared_count, 0)
        self.assertEqual(second.reused_count, 2)
        self.assertEqual(second.failed_count, 0)
        self.assertEqual(second.failures, ())
        self.assertEqual(second.cache_size, 2)

        second_calls = transport.calls[before_call_count:]
        self.assertEqual(len(second_calls), 2)
        for call in second_calls:
            self.assertEqual(call["method"], "GET")
            self.assertEqual(self._call_path(call), LIST_PATH)
            self.assertEqual(call["response_status"], 200)
            self.assertEqual(
                self._call_query(call).get("profile_id"),
                [context["profile_id"]],
            )
        self.assertEqual(
            len(
                [
                    call
                    for call in transport.calls
                    if self._call_path(call) == manifest_path
                ]
            ),
            2,
        )
        self.assertEqual(
            len(
                [
                    call
                    for call in transport.calls
                    if self._call_path(call) == asset_path
                ]
            ),
            1,
        )
        self.assertEqual(
            len(
                [
                    call
                    for call in transport.calls
                    if self._call_path(call).startswith(LIST_PATH + "/")
                    and self._call_path(call).endswith("/ack")
                ]
            ),
            2,
        )
        self.assertEqual(
            self._delivery_rows((delivery_one, delivery_two)),
            before_second_poll,
        )

    def test_cancelled_delivery_and_plan_cause_no_unauthorized_downloads(self):
        for mode in ("delivery_cancelled", "plan_cancelled"):
            with self.subTest(mode=mode):
                fixture = self.fixture
                context = fixture._setup_context()
                pack_id, digest, data, canonical, manifest = (
                    self._insert_asset_pack(
                        visibility="family",
                        family_id=context["family_id"],
                    )
                )
                delivery_id = f"e2e-cancel-{mode}-001"
                plan_id, _ = fixture._create_family_delivery(
                    context, pack_id, delivery_id=delivery_id
                )
                if mode == "delivery_cancelled":
                    fixture.conn.execute(
                        "UPDATE family_plan_deliveries SET status = "
                        "'cancelled' WHERE id = %s",
                        (delivery_id,),
                    )
                else:
                    fixture.conn.execute(
                        "UPDATE family_plans SET status = 'cancelled' "
                        "WHERE id = %s",
                        (plan_id,),
                    )

                transport = self._new_transport()
                parts = self._make_worker(context, transport)
                result = parts.worker.poll_once()

                self.assertTrue(result.ok)
                self.assertTrue(result.complete)
                self.assertIsNone(result.list_error)
                self.assertEqual(result.listed_count, 0)
                self.assertEqual(result.prepared_count, 0)
                self.assertEqual(result.reused_count, 0)
                self.assertEqual(result.failed_count, 0)
                self.assertEqual(result.failures, ())
                self.assertEqual(parts.worker.cached_delivery_ids, ())
                self.assertNotIn(context["token"], repr(result))

                # The worker only performed the discovery request; it made no
                # manifest, asset, install, or acknowledgement attempt.
                self.assertEqual(len(transport.calls), 1)
                list_call = transport.calls[0]
                self.assertEqual(list_call["method"], "GET")
                self.assertEqual(self._call_path(list_call), LIST_PATH)
                self.assertEqual(list_call["response_status"], 200)
                self.assertEqual(
                    list_call["headers"].get("Authorization"),
                    "Bearer " + context["token"],
                )
                self.assertFalse(
                    [
                        call
                        for call in transport.calls
                        if "/packs/" in self._call_path(call)
                        or self._call_path(call).endswith("/ack")
                    ]
                )
                self.assertEqual(list(parts.cache_dir.iterdir()), [])
                self.assertIsNone(
                    parts.installer.get_installed(
                        manifest["bookId"],
                        manifest["editionId"],
                        manifest["packRevision"],
                        verify=True,
                    )
                )

                if mode == "delivery_cancelled":
                    row = fixture.conn.execute(
                        "SELECT status FROM family_plan_deliveries "
                        "WHERE id = %s",
                        (delivery_id,),
                    ).fetchone()
                    self.assertEqual(row[0], "cancelled")
                else:
                    row = fixture.conn.execute(
                        """
                        SELECT p.status, d.status
                          FROM family_plans AS p
                          JOIN family_plan_deliveries AS d
                            ON d.family_plan_id = p.id
                         WHERE d.id = %s
                        """,
                        (delivery_id,),
                    ).fetchone()
                    self.assertEqual(row, ("cancelled", "queued"))

                # Even direct stale accesses are denied and never download the
                # asset into the cache.
                before_direct = len(transport.calls)
                with self.assertRaises(
                    pack_client.HttpStatusError
                ) as manifest_error:
                    parts.manifest_client.fetch_manifest_bytes(
                        pack_id,
                        context["profile_id"],
                        delivery_id=delivery_id,
                    )
                self.assertEqual(manifest_error.exception.status_code, 404)
                with self.assertRaises(
                    asset_download.AssetHttpStatusError
                ) as asset_error:
                    parts.asset_downloader.download_asset(
                        pack_id,
                        context["profile_id"],
                        None,
                        digest,
                        len(data),
                        parts.cache_dir,
                        delivery_id=delivery_id,
                    )
                self.assertEqual(asset_error.exception.status_code, 404)
                direct_calls = transport.calls[before_direct:]
                self.assertEqual(len(direct_calls), 2)
                for call in direct_calls:
                    self.assertEqual(call["method"], "GET")
                    self.assertEqual(call["response_status"], 404)
                    self.assertEqual(
                        call["headers"].get("Authorization"),
                        "Bearer " + context["token"],
                    )
                self.assertEqual(list(parts.cache_dir.iterdir()), [])
                self.assertIsNone(
                    parts.installer.get_installed(
                        manifest["bookId"],
                        manifest["editionId"],
                        manifest["packRevision"],
                        verify=True,
                    )
                )

    def test_revoked_credential_causes_no_unauthorized_downloads(self):
        fixture = self.fixture
        context = fixture._setup_context()
        pack_id, digest, data, canonical, manifest = self._insert_asset_pack(
            visibility="family", family_id=context["family_id"]
        )
        plan_id, delivery_id = fixture._create_family_delivery(
            context, pack_id, delivery_id="e2e-revoked-001"
        )
        self.assertIsNotNone(plan_id)
        fixture.conn.execute(
            "UPDATE device_credentials SET revoked_at = now() "
            "WHERE id = %s",
            (context["credential_id"],),
        )

        transport = self._new_transport()
        parts = self._make_worker(context, transport)
        result = parts.worker.poll_once()

        self.assertFalse(result.ok)
        self.assertFalse(result.complete)
        self.assertFalse(result.stopped)
        self.assertEqual(result.list_error, "authentication_error")
        self.assertEqual(result.listed_count, 0)
        self.assertEqual(result.prepared_count, 0)
        self.assertEqual(result.reused_count, 0)
        self.assertEqual(result.failed_count, 0)
        self.assertEqual(result.failures, ())
        self.assertEqual(parts.worker.cached_delivery_ids, ())
        self.assertNotIn(context["token"], repr(result))

        # Only the unauthorized list request ran; no manifest, asset, install,
        # or ACK request was attempted.
        self.assertEqual(len(transport.calls), 1)
        list_call = transport.calls[0]
        self.assertEqual(list_call["method"], "GET")
        self.assertEqual(self._call_path(list_call), LIST_PATH)
        self.assertEqual(list_call["response_status"], 401)
        self.assertEqual(
            list_call["headers"].get("Authorization"),
            "Bearer " + context["token"],
        )
        self.assertFalse(
            [
                call
                for call in transport.calls
                if "/packs/" in self._call_path(call)
                or self._call_path(call).endswith("/ack")
            ]
        )
        row = self._delivery_rows((delivery_id,))
        self.assertEqual(row[0][1], "queued")
        self.assertEqual(list(parts.cache_dir.iterdir()), [])
        self.assertIsNone(
            parts.installer.get_installed(
                manifest["bookId"],
                manifest["editionId"],
                manifest["packRevision"],
                verify=True,
            )
        )

        # Direct stale manifest and asset accesses are rejected with 401 and
        # no asset bytes are written to the cache.
        before_direct = len(transport.calls)
        with self.assertRaises(
            pack_client.AuthenticationError
        ) as manifest_error:
            parts.manifest_client.fetch_manifest_bytes(
                pack_id,
                context["profile_id"],
                delivery_id=delivery_id,
            )
        self.assertEqual(manifest_error.exception.status_code, 401)
        with self.assertRaises(
            asset_download.AssetAuthenticationError
        ) as asset_error:
            parts.asset_downloader.download_asset(
                pack_id,
                context["profile_id"],
                None,
                digest,
                len(data),
                parts.cache_dir,
                delivery_id=delivery_id,
            )
        self.assertEqual(asset_error.exception.status_code, 401)
        direct_calls = transport.calls[before_direct:]
        self.assertEqual(len(direct_calls), 2)
        for call in direct_calls:
            self.assertEqual(call["method"], "GET")
            self.assertEqual(call["response_status"], 401)
            self.assertEqual(
                call["headers"].get("Authorization"),
                "Bearer " + context["token"],
            )
        self.assertEqual(list(parts.cache_dir.iterdir()), [])
        self.assertIsNone(
            parts.installer.get_installed(
                manifest["bookId"],
                manifest["editionId"],
                manifest["packRevision"],
                verify=True,
            )
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
