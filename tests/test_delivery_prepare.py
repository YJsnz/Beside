"""Tests for device.reader.library.delivery_prepare.

The tests use synthetic manifests, temporary local directories, injectable
fake clients, and the real download/install bridge and ``PackInstaller`` where
possible.  If the repository's ``content.storypack.validator.manifest`` module
is unavailable, the same small compatible stub validator used by
``tests/test_download_install.py`` is installed in ``sys.modules``.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = ROOT / "device" / "reader" / "library"
for _path in (str(ROOT), str(LIB_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _ensure_validator_module():
    """Use the repository validator if present, otherwise install a stub."""
    try:
        import content.storypack.validator.manifest as real_validator

        if hasattr(real_validator, "validate_manifest") and hasattr(
            real_validator, "ManifestValidationError"
        ):
            return
    except Exception:
        pass

    for key in list(sys.modules):
        if key.startswith("content.storypack.validator.manifest"):
            del sys.modules[key]

    sha_re = re.compile(r"[0-9a-f]{64}")

    class ManifestValidationError(Exception):
        def __init__(self, message="invalid StoryPack manifest", errors=None):
            self.errors = list(errors or ())
            if self.errors:
                details = "\n".join(f"- {error}" for error in self.errors)
                message = f"{message}:\n{details}"
            super().__init__(message)

    def _safe_path(path):
        if not isinstance(path, str) or not path or path != path.strip():
            return False
        if path.startswith("/") or "\\" in path or ":" in path:
            return False
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
            return False
        for part in path.split("/"):
            if part in ("", ".", ".."):
                return False
            if part != part.strip() or part.endswith("."):
                return False
        return True

    def _nonblank_str(value):
        return isinstance(value, str) and value.strip() != ""

    def _int_value(value):
        return isinstance(value, int) and not isinstance(value, bool)

    def validate_manifest(manifest, root=None, verify_files=False):
        errors = []
        if not isinstance(manifest, dict):
            raise ManifestValidationError(
                "invalid StoryPack manifest", ["manifest must be an object"]
            )

        allowed_fields = {
            "manifestVersion",
            "bookId",
            "editionId",
            "packRevision",
            "language",
            "narrationId",
            "title",
            "rights",
            "sources",
            "assets",
            "segments",
        }
        for key in manifest:
            if key not in allowed_fields:
                errors.append(f"manifest contains unsupported field {key!r}")

        version = manifest.get("manifestVersion")
        if not _int_value(version) or version != 1:
            errors.append("manifest manifestVersion must be 1")
        for key in (
            "bookId",
            "editionId",
            "language",
            "narrationId",
            "title",
        ):
            if not _nonblank_str(manifest.get(key)):
                errors.append(f"manifest has an invalid {key}")
        revision = manifest.get("packRevision")
        if not _int_value(revision) or revision < 1:
            errors.append("manifest has an invalid packRevision")

        rights = manifest.get("rights")
        if not isinstance(rights, dict):
            errors.append("manifest rights must be an object")
        else:
            for key in ("scope", "expiresAt", "reviewReference"):
                if not _nonblank_str(rights.get(key)):
                    errors.append(f"manifest rights has an invalid {key}")

        sources = manifest.get("sources")
        source_ids = set()
        if not isinstance(sources, list) or not sources:
            errors.append("manifest sources must be a non-empty list")
        else:
            for index, source in enumerate(sources):
                if not isinstance(source, dict):
                    errors.append(f"source {index} must be an object")
                    continue
                source_id = source.get("id")
                if not _nonblank_str(source_id):
                    errors.append(f"source {index} has an invalid id")
                elif source_id in source_ids:
                    errors.append("duplicate source id")
                else:
                    source_ids.add(source_id)
                if not _nonblank_str(source.get("provenance")):
                    errors.append(f"source {index} has an invalid provenance")

        assets = manifest.get("assets")
        asset_paths = set()
        asset_durations = {}
        if not isinstance(assets, list) or not assets:
            errors.append("manifest assets must be a non-empty list")
        else:
            seen_paths = set()
            for index, asset in enumerate(assets):
                if not isinstance(asset, dict):
                    errors.append(f"asset {index} must be an object")
                    continue
                path = asset.get("path")
                size = asset.get("size")
                digest = asset.get("sha256")
                if not _safe_path(path):
                    errors.append(f"asset {index} has an unsafe path")
                elif path in seen_paths:
                    errors.append("duplicate asset path")
                else:
                    seen_paths.add(path)
                    asset_paths.add(path)
                if not _int_value(size) or size < 0:
                    errors.append(f"asset {index} has an invalid size")
                if not isinstance(digest, str) or sha_re.fullmatch(digest) is None:
                    errors.append(f"asset {index} has an invalid sha256")
                if "durationMs" in asset:
                    duration = asset.get("durationMs")
                    if not _int_value(duration) or duration < 0:
                        errors.append(f"asset {index} has an invalid durationMs")
                    elif isinstance(path, str):
                        asset_durations[path] = duration

        segments = manifest.get("segments")
        if not isinstance(segments, list) or not segments:
            errors.append("manifest segments must be a non-empty list")
        else:
            seen_segments = set()
            for index, segment in enumerate(segments):
                if not isinstance(segment, dict):
                    errors.append(f"segment {index} must be an object")
                    continue
                segment_id = segment.get("segmentId")
                text = segment.get("text")
                page = segment.get("page")
                chapter_id = segment.get("chapterId")
                source_id = segment.get("sourceId")
                audio = segment.get("audio")
                if not _nonblank_str(segment_id):
                    errors.append(f"segment {index} has an invalid segmentId")
                elif segment_id in seen_segments:
                    errors.append("duplicate segment id")
                else:
                    seen_segments.add(segment_id)
                if not _nonblank_str(text):
                    errors.append(f"segment {index} has an invalid text")
                if not _int_value(page) or page < 1:
                    errors.append(f"segment {index} has an invalid page")
                if not _nonblank_str(chapter_id):
                    errors.append(f"segment {index} has an invalid chapterId")
                if not _nonblank_str(source_id):
                    errors.append(f"segment {index} has an invalid sourceId")
                elif source_id not in source_ids:
                    errors.append(f"segment {index} references an unknown sourceId")
                if not isinstance(audio, dict):
                    errors.append(f"segment {index} must have an audio object")
                else:
                    audio_asset = audio.get("asset")
                    start = audio.get("startMs")
                    end = audio.get("endMs")
                    if not isinstance(audio_asset, str) or audio_asset not in asset_paths:
                        errors.append(
                            f"segment {index} audio references an undeclared asset"
                        )
                    if not _int_value(start) or start < 0:
                        errors.append(f"segment {index} has an invalid audio.startMs")
                    if not _int_value(end) or end <= 0:
                        errors.append(f"segment {index} has an invalid audio.endMs")
                    if (
                        _int_value(start)
                        and _int_value(end)
                        and start >= 0
                        and end > start
                    ):
                        duration = asset_durations.get(audio_asset)
                        if duration is not None and end > duration:
                            errors.append(
                                f"segment {index} audio.endMs exceeds asset durationMs"
                            )

        if not errors and root is not None and verify_files:
            root_path = Path(root)
            for asset in assets:
                relative = asset["path"]
                file_path = root_path.joinpath(*relative.split("/"))
                try:
                    if not file_path.is_file():
                        raise FileNotFoundError(relative)
                    data = file_path.read_bytes()
                except OSError:
                    errors.append(f"missing asset file {relative!r}")
                    continue
                if len(data) != asset["size"]:
                    errors.append(f"asset {relative!r} has wrong size")
                if hashlib.sha256(data).hexdigest() != asset["sha256"]:
                    errors.append(f"asset {relative!r} has wrong sha256")

        if errors:
            raise ManifestValidationError("invalid StoryPack manifest", errors)
        return manifest

    content = types.ModuleType("content")
    content.__path__ = []
    storypack = types.ModuleType("content.storypack")
    storypack.__path__ = []
    validator = types.ModuleType("content.storypack.validator")
    validator.__path__ = []
    manifest_module = types.ModuleType("content.storypack.validator.manifest")
    manifest_module.ManifestValidationError = ManifestValidationError
    manifest_module.validate_manifest = validate_manifest

    content.storypack = storypack
    storypack.validator = validator
    validator.manifest = manifest_module

    sys.modules["content"] = content
    sys.modules["content.storypack"] = storypack
    sys.modules["content.storypack.validator"] = validator
    sys.modules["content.storypack.validator.manifest"] = manifest_module


_ensure_validator_module()

from device.reader.library import delivery_prepare as dp  # noqa: E402
from device.reader.library import download_install as di  # noqa: E402
from device.reader.library import pack_client as pc  # noqa: E402
from device.reader.library.asset_download import (  # noqa: E402
    AssetAuthenticationError,
    AssetDownloader,
    AssetIntegrityError,
)
from device.reader.library.installer import (  # noqa: E402
    PackInstallError,
    PackInstaller,
)


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


class FakeManifestClient:
    def __init__(self, raw, events=None, exception=None, callback=None):
        self.raw = raw
        self.events = events
        self.exception = exception
        self.callback = callback
        self.calls = []

    def fetch_manifest_bytes(
        self,
        pack_id,
        profile_id,
        assignment_id=None,
        *,
        delivery_id=None,
    ):
        self.calls.append((pack_id, profile_id, assignment_id, delivery_id))
        if self.events is not None:
            self.events.append(("manifest", delivery_id))
        if self.exception is not None:
            raise self.exception
        if self.callback is not None:
            return self.callback(delivery_id)
        return self.raw


class FakeDownloader:
    def __init__(
        self,
        assets_by_digest,
        events=None,
        *,
        write_cache=True,
        exception=None,
    ):
        self.assets_by_digest = dict(assets_by_digest)
        self.events = events
        self.write_cache = write_cache
        self.exception = exception
        self.calls = []

    def download_asset(
        self,
        pack_id,
        profile_id,
        assignment_id,
        sha256,
        size,
        cache_dir,
        *,
        delivery_id=None,
    ):
        self.calls.append(
            {
                "pack_id": pack_id,
                "profile_id": profile_id,
                "assignment_id": assignment_id,
                "sha256": sha256,
                "size": size,
                "cache_dir": cache_dir,
                "delivery_id": delivery_id,
            }
        )
        if self.events is not None:
            self.events.append(("download", sha256, delivery_id))
        if self.exception is not None:
            raise self.exception
        data = self.assets_by_digest[sha256]
        if len(data) != size:
            raise AssertionError("synthetic asset size mismatch")
        cache_root = Path(cache_dir)
        if self.write_cache:
            cache_root.mkdir(parents=True, exist_ok=True)
            target = cache_root / (sha256 + ".asset")
            if not target.exists():
                target.write_bytes(data)
        return cache_root / (sha256 + ".asset")


class FakeAckClient:
    def __init__(self, events=None, failures=None):
        self.events = events
        self.failures = list(failures or [])
        self.calls = []

    def acknowledge_delivery(self, delivery_id, profile_id, pack_id):
        self.calls.append((delivery_id, profile_id, pack_id))
        if self.events is not None:
            self.events.append(("ack", delivery_id))
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        return {"delivery_id": delivery_id, "status": "ready"}


class OrderTrackingInstaller:
    def __init__(self, real_installer, events=None):
        self.real_installer = real_installer
        self.events = events
        self.calls = []

    def install(self, zip_path):
        self.calls.append(Path(zip_path))
        if self.events is not None:
            self.events.append(("install",))
        return self.real_installer.install(zip_path)


class FailingInstaller:
    def __init__(self):
        self.calls = []
        self.existed_during_call = False

    def install(self, zip_path):
        path = Path(zip_path)
        self.calls.append(path)
        self.existed_during_call = path.is_file()
        raise PackInstallError("simulated install failure")


class FakeAssetResponse:
    def __init__(self, status, body=b"", headers=None, chunks=None):
        self.status = status
        self.headers = dict(headers or {})
        if chunks is None:
            chunks = [body] if body else []
        self._chunks = list(chunks)
        self._buffer = bytearray()
        self.closed = False

    def read(self, amount):
        while not self._buffer and self._chunks:
            item = self._chunks.pop(0)
            if isinstance(item, BaseException):
                raise item
            self._buffer.extend(item)
        if not self._buffer:
            return b""
        chunk = bytes(self._buffer[:amount])
        del self._buffer[:amount]
        return chunk

    def close(self):
        self.closed = True


class AssetTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, method, url, headers, body, timeout):
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers),
                "body": body,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError("unexpected asset network request")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class DeliveryPrepareTestCase(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.gettempdir())
        self.root = base / ("dp05-test-" + uuid.uuid4().hex)
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.library = self.root / "library"
        self.library.mkdir()
        self.temp_dir = self.root / "temp"
        self.temp_dir.mkdir()
        self.installer = PackInstaller(self.library)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _manifest_obj(
        self,
        assets,
        *,
        book_id="book-1",
        edition_id="edition-1",
        revision=1,
        title=None,
        segments=None,
    ):
        asset_entries = [
            {
                "path": path,
                "size": size,
                "sha256": digest,
                "durationMs": 5000,
            }
            for path, digest, size in assets
        ]
        if segments is None:
            audio_path = assets[0][0]
            segments = [
                {
                    "segmentId": "segment-1",
                    "page": 1,
                    "chapterId": "chapter-1",
                    "text": "Synthetic narration text.",
                    "audio": {
                        "asset": audio_path,
                        "startMs": 0,
                        "endMs": 1000,
                    },
                    "sourceId": "source-1",
                }
            ]
        return {
            "manifestVersion": 1,
            "bookId": book_id,
            "editionId": edition_id,
            "packRevision": revision,
            "language": "zh-CN",
            "narrationId": "narr-1",
            "title": title or f"Pack revision {revision}",
            "rights": {
                "scope": "test-only",
                "expiresAt": "2030-12-31T23:59:59Z",
                "reviewReference": "review-1",
            },
            "sources": [
                {"id": "source-1", "provenance": "local-test"},
            ],
            "assets": asset_entries,
            "segments": segments,
        }

    def _manifest_bytes(self, obj):
        return json.dumps(obj, ensure_ascii=False).encode("utf-8")

    def _asset_200(self, data):
        digest = _sha256(data)
        return FakeAssetResponse(
            200,
            body=data,
            headers={
                "ETag": '"' + digest + '"',
                "Content-Length": str(len(data)),
            },
        )

    def _temp_clean(self):
        self.assertEqual(list(self.temp_dir.iterdir()), [])

    # ------------------------------------------------------------------
    # Success, order, deduplication, and result shape
    # ------------------------------------------------------------------
    def test_successful_prepare_call_order_and_result(self):
        data_a = b"synthetic audio bytes"
        data_b = b"synthetic image bytes"
        digest_a, size_a = _sha256(data_a), len(data_a)
        digest_b, size_b = _sha256(data_b), len(data_b)
        manifest = self._manifest_obj(
            [
                ("audio/a.bin", digest_a, size_a),
                ("images/b.bin", digest_b, size_b),
            ]
        )
        raw = self._manifest_bytes(manifest)
        events = []
        manifest_client = FakeManifestClient(raw, events=events)
        downloader = FakeDownloader(
            {digest_a: data_a, digest_b: data_b}, events=events
        )
        tracking_installer = OrderTrackingInstaller(
            self.installer, events=events
        )
        ack_client = FakeAckClient(events=events)

        result = dp.prepare_delivery(
            "delivery-1",
            "profile-1",
            "pack-1",
            manifest_client,
            downloader,
            tracking_installer,
            ack_client,
            self.cache,
            temp_dir=self.temp_dir,
        )

        self.assertEqual(result.delivery_id, "delivery-1")
        self.assertEqual(result.profile_id, "profile-1")
        self.assertEqual(result.pack_id, "pack-1")
        self.assertIs(result.installed, result.install_result)
        self.assertIs(result.installed, result.installed_pack)
        self.assertIs(result.acknowledgement, result.ack_result)
        self.assertIs(result.acknowledgement, result.ack)
        self.assertFalse(result.installed.reused_existing)
        self.assertEqual(
            result.acknowledgement,
            {"delivery_id": "delivery-1", "status": "ready"},
        )
        self.assertEqual(
            (result.installed.root / "audio" / "a.bin").read_bytes(), data_a
        )
        self.assertEqual(
            (result.installed.root / "images" / "b.bin").read_bytes(), data_b
        )

        self.assertEqual(
            manifest_client.calls,
            [("pack-1", "profile-1", None, "delivery-1")],
        )
        self.assertEqual(len(downloader.calls), 2)
        self.assertEqual(
            [call["sha256"] for call in downloader.calls],
            [digest_a, digest_b],
        )
        for call in downloader.calls:
            self.assertEqual(call["pack_id"], "pack-1")
            self.assertEqual(call["profile_id"], "profile-1")
            self.assertIsNone(call["assignment_id"])
            self.assertEqual(call["delivery_id"], "delivery-1")
            self.assertEqual(call["cache_dir"], self.cache)
        self.assertEqual(ack_client.calls, [("delivery-1", "profile-1", "pack-1")])
        self.assertEqual(
            events,
            [
                ("manifest", "delivery-1"),
                ("download", digest_a, "delivery-1"),
                ("download", digest_b, "delivery-1"),
                ("install",),
                ("ack", "delivery-1"),
            ],
        )
        self._temp_clean()

    def test_duplicate_digest_downloaded_once_and_installed_for_each_path(self):
        data = b"shared synthetic resource"
        digest, size = _sha256(data), len(data)
        manifest = self._manifest_obj(
            [
                ("shared/one.bin", digest, size),
                ("shared/nested/two.bin", digest, size),
            ]
        )
        raw = self._manifest_bytes(manifest)
        manifest_client = FakeManifestClient(raw)
        downloader = FakeDownloader({digest: data})
        ack_client = FakeAckClient()

        result = dp.prepare_delivery(
            "delivery-1",
            "profile-1",
            "pack-1",
            manifest_client,
            downloader,
            self.installer,
            ack_client,
            self.cache,
            temp_dir=self.temp_dir,
        )

        self.assertEqual(len(downloader.calls), 1)
        self.assertEqual(downloader.calls[0]["sha256"], digest)
        self.assertEqual(
            (result.installed.root / "shared" / "one.bin").read_bytes(), data
        )
        self.assertEqual(
            (result.installed.root / "shared" / "nested" / "two.bin").read_bytes(),
            data,
        )
        self.assertEqual(len(list(self.cache.iterdir())), 1)
        self.assertEqual(len(ack_client.calls), 1)

    # ------------------------------------------------------------------
    # Multiple deliveries, reuse, and per-delivery acknowledgement
    # ------------------------------------------------------------------
    def test_multiple_deliveries_reuse_cache_and_install_but_ack_each(self):
        data = b"reused delivery asset"
        digest, size = _sha256(data), len(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("assets/audio.bin", digest, size)])
        )
        events = []
        manifest_client = FakeManifestClient(raw, events=events)
        transport = AssetTransport([self._asset_200(data)])
        asset_downloader = AssetDownloader(
            "https://device.example",
            lambda: "device-token",
            transport=transport,
        )
        tracking_installer = OrderTrackingInstaller(
            self.installer, events=events
        )
        ack_client = FakeAckClient(events=events)

        first = dp.prepare_delivery(
            "delivery-1",
            "profile-1",
            "pack-1",
            manifest_client,
            asset_downloader,
            tracking_installer,
            ack_client,
            self.cache,
            temp_dir=self.temp_dir,
        )
        second = dp.prepare_delivery(
            "delivery-2",
            "profile-1",
            "pack-1",
            manifest_client,
            asset_downloader,
            tracking_installer,
            ack_client,
            self.cache,
            temp_dir=self.temp_dir,
        )

        self.assertFalse(first.installed.reused_existing)
        self.assertTrue(second.installed.reused_existing)
        self.assertEqual(first.installed.root, second.installed.root)
        self.assertEqual(
            manifest_client.calls,
            [
                ("pack-1", "profile-1", None, "delivery-1"),
                ("pack-1", "profile-1", None, "delivery-2"),
            ],
        )
        # The second delivery reuses the verified .asset without a request.
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(
            ack_client.calls,
            [
                ("delivery-1", "profile-1", "pack-1"),
                ("delivery-2", "profile-1", "pack-1"),
            ],
        )
        self.assertEqual(
            events,
            [
                ("manifest", "delivery-1"),
                ("install",),
                ("ack", "delivery-1"),
                ("manifest", "delivery-2"),
                ("install",),
                ("ack", "delivery-2"),
            ],
        )
        self.assertEqual(
            [version.pack_revision
             for version in self.installer.list_versions("book-1", "edition-1")],
            [1],
        )
        self.assertEqual(
            sorted(path.name for path in self.cache.iterdir()),
            [digest + ".asset"],
        )
        self._temp_clean()

    # ------------------------------------------------------------------
    # Authentication failures
    # ------------------------------------------------------------------
    def test_manifest_permission_denied_stops_before_assets(self):
        digest = _sha256(b"unused")
        raw = self._manifest_bytes(
            self._manifest_obj([("assets/audio.bin", digest, 6)])
        )
        manifest_client = FakeManifestClient(
            raw, exception=pc.AuthenticationError(401)
        )
        downloader = FakeDownloader({digest: b"unused"})
        tracking_installer = OrderTrackingInstaller(self.installer)
        ack_client = FakeAckClient()

        with self.assertRaises(pc.AuthenticationError):
            dp.prepare_delivery(
                "delivery-1",
                "profile-1",
                "pack-1",
                manifest_client,
                downloader,
                tracking_installer,
                ack_client,
                self.cache,
                temp_dir=self.temp_dir,
            )

        self.assertEqual(downloader.calls, [])
        self.assertEqual(tracking_installer.calls, [])
        self.assertEqual(ack_client.calls, [])
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self._temp_clean()

    def test_asset_permission_denied_stops_before_install_and_ack(self):
        data = b"asset permission denied"
        digest, size = _sha256(data), len(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("assets/audio.bin", digest, size)])
        )
        manifest_client = FakeManifestClient(raw)
        transport = AssetTransport([FakeAssetResponse(403)])
        asset_downloader = AssetDownloader(
            "https://device.example",
            lambda: "device-token",
            transport=transport,
        )
        tracking_installer = OrderTrackingInstaller(self.installer)
        ack_client = FakeAckClient()

        with self.assertRaises(AssetAuthenticationError):
            dp.prepare_delivery(
                "delivery-1",
                "profile-1",
                "pack-1",
                manifest_client,
                asset_downloader,
                tracking_installer,
                ack_client,
                self.cache,
                temp_dir=self.temp_dir,
            )

        self.assertEqual(tracking_installer.calls, [])
        self.assertEqual(ack_client.calls, [])
        self.assertEqual(list(self.cache.iterdir()), [])
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self._temp_clean()

    # ------------------------------------------------------------------
    # Download interruption, resume, and corruption
    # ------------------------------------------------------------------
    def test_download_interruption_keeps_partial_and_next_call_resumes(self):
        data = b"resumable payload bytes"
        digest, size = _sha256(data), len(data)
        prefix = data[:7]
        suffix = data[7:]
        raw = self._manifest_bytes(
            self._manifest_obj([("assets/audio.bin", digest, size)])
        )
        manifest_client = FakeManifestClient(raw)
        interrupted = FakeAssetResponse(
            200,
            headers={
                "ETag": '"' + digest + '"',
                "Content-Length": str(size),
            },
            chunks=[prefix, OSError("simulated connection drop")],
        )
        resumed = FakeAssetResponse(
            206,
            body=suffix,
            headers={
                "ETag": '"' + digest + '"',
                "Content-Range": f"bytes {len(prefix)}-{size - 1}/{size}",
                "Content-Length": str(len(suffix)),
            },
        )
        transport = AssetTransport([interrupted, resumed])
        asset_downloader = AssetDownloader(
            "https://device.example",
            lambda: "device-token",
            transport=transport,
        )
        tracking_installer = OrderTrackingInstaller(self.installer)
        ack_client = FakeAckClient()

        with self.assertRaises(pc.NetworkError):
            dp.prepare_delivery(
                "delivery-1",
                "profile-1",
                "pack-1",
                manifest_client,
                asset_downloader,
                tracking_installer,
                ack_client,
                self.cache,
                temp_dir=self.temp_dir,
            )

        part_path = self.cache / (digest + ".part")
        asset_path = self.cache / (digest + ".asset")
        self.assertTrue(part_path.is_file())
        self.assertEqual(part_path.read_bytes(), prefix)
        self.assertFalse(asset_path.exists())
        self.assertEqual(tracking_installer.calls, [])
        self.assertEqual(ack_client.calls, [])
        self._temp_clean()

        result = dp.prepare_delivery(
            "delivery-1",
            "profile-1",
            "pack-1",
            manifest_client,
            asset_downloader,
            tracking_installer,
            ack_client,
            self.cache,
            temp_dir=self.temp_dir,
        )

        self.assertEqual(
            (result.installed.root / "assets" / "audio.bin").read_bytes(),
            data,
        )
        self.assertEqual(len(transport.requests), 2)
        self.assertNotIn("Range", transport.requests[0]["headers"])
        self.assertEqual(
            transport.requests[1]["headers"]["Range"],
            f"bytes={len(prefix)}-",
        )
        self.assertFalse(part_path.exists())
        self.assertTrue(asset_path.is_file())
        self.assertEqual(len(ack_client.calls), 1)
        self.assertEqual(len(manifest_client.calls), 2)
        self._temp_clean()

    def test_corrupted_download_is_rejected_without_ack(self):
        data = b"expected good bytes"
        corrupt = b"X" * len(data)
        digest, size = _sha256(data), len(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("assets/audio.bin", digest, size)])
        )
        manifest_client = FakeManifestClient(raw)
        transport = AssetTransport(
            [
                FakeAssetResponse(
                    200,
                    body=corrupt,
                    headers={
                        "ETag": '"' + digest + '"',
                        "Content-Length": str(size),
                    },
                )
            ]
        )
        asset_downloader = AssetDownloader(
            "https://device.example",
            lambda: "device-token",
            transport=transport,
        )
        tracking_installer = OrderTrackingInstaller(self.installer)
        ack_client = FakeAckClient()

        with self.assertRaises(AssetIntegrityError):
            dp.prepare_delivery(
                "delivery-1",
                "profile-1",
                "pack-1",
                manifest_client,
                asset_downloader,
                tracking_installer,
                ack_client,
                self.cache,
                temp_dir=self.temp_dir,
            )

        self.assertEqual(tracking_installer.calls, [])
        self.assertEqual(ack_client.calls, [])
        self.assertFalse((self.cache / (digest + ".asset")).exists())
        self.assertFalse((self.cache / (digest + ".part")).exists())
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self._temp_clean()

    def test_corrupted_cached_asset_is_rejected_by_bridge_and_preserved(self):
        expected = b"expected cached content"
        corrupt = b"corrupt cached content!"
        assert len(expected) == len(corrupt)
        digest, size = _sha256(expected), len(expected)
        (self.cache / (digest + ".asset")).write_bytes(corrupt)
        raw = self._manifest_bytes(
            self._manifest_obj([("assets/audio.bin", digest, size)])
        )
        manifest_client = FakeManifestClient(raw)
        # Deliberately pretend the downloader skipped checking the cache so the
        # real bridge cache verification is exercised.
        downloader = FakeDownloader({digest: expected}, write_cache=False)
        tracking_installer = OrderTrackingInstaller(self.installer)
        ack_client = FakeAckClient()

        with self.assertRaises(di.CacheIntegrityError):
            dp.prepare_delivery(
                "delivery-1",
                "profile-1",
                "pack-1",
                manifest_client,
                downloader,
                tracking_installer,
                ack_client,
                self.cache,
                temp_dir=self.temp_dir,
            )

        self.assertEqual(tracking_installer.calls, [])
        self.assertEqual(ack_client.calls, [])
        self.assertEqual(
            (self.cache / (digest + ".asset")).read_bytes(), corrupt
        )
        self._temp_clean()

    # ------------------------------------------------------------------
    # Install failure preservation
    # ------------------------------------------------------------------
    def test_install_failure_preserves_old_version_and_cache_without_ack(self):
        old_data = b"old version must survive"
        old_digest, old_size = _sha256(old_data), len(old_data)
        old_raw = self._manifest_bytes(
            self._manifest_obj(
                [("old.bin", old_digest, old_size)], revision=1
            )
        )
        dp.prepare_delivery(
            "delivery-old",
            "profile-1",
            "pack-1",
            FakeManifestClient(old_raw),
            FakeDownloader({old_digest: old_data}),
            self.installer,
            FakeAckClient(),
            self.cache,
            temp_dir=self.temp_dir,
        )
        old_installed = self.installer.get_installed(
            "book-1", "edition-1", 1, verify=True
        )
        self.assertIsNotNone(old_installed)

        new_data = b"new version content"
        new_digest, new_size = _sha256(new_data), len(new_data)
        new_raw = self._manifest_bytes(
            self._manifest_obj(
                [("new.bin", new_digest, new_size)], revision=2
            )
        )
        failing_installer = FailingInstaller()
        ack_client = FakeAckClient()
        manifest_client = FakeManifestClient(new_raw)
        downloader = FakeDownloader(
            {old_digest: old_data, new_digest: new_data}
        )

        with self.assertRaises(PackInstallError):
            dp.prepare_delivery(
                "delivery-new",
                "profile-1",
                "pack-1",
                manifest_client,
                downloader,
                failing_installer,
                ack_client,
                self.cache,
                temp_dir=self.temp_dir,
            )

        self.assertTrue(failing_installer.existed_during_call)
        self.assertEqual(len(failing_installer.calls), 1)
        self.assertEqual(ack_client.calls, [])
        self.assertEqual(
            [version.pack_revision
             for version in self.installer.list_versions("book-1", "edition-1")],
            [1],
        )
        current = self.installer.get_installed(
            "book-1", "edition-1", 1, verify=True
        )
        self.assertIsNotNone(current)
        self.assertEqual((current.root / "old.bin").read_bytes(), old_data)
        self.assertIsNone(self.installer.get_installed("book-1", "edition-1", 2))
        self.assertTrue((self.cache / (old_digest + ".asset")).is_file())
        self.assertTrue((self.cache / (new_digest + ".asset")).is_file())
        self._temp_clean()

    # ------------------------------------------------------------------
    # Lost acknowledgement and retry
    # ------------------------------------------------------------------
    def test_lost_ack_keeps_install_and_retry_reauthorizes_reuses_and_acks(self):
        data = b"ack retry asset content"
        digest, size = _sha256(data), len(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("assets/audio.bin", digest, size)])
        )
        manifest_client = FakeManifestClient(raw)
        transport = AssetTransport([self._asset_200(data)])
        asset_downloader = AssetDownloader(
            "https://device.example",
            lambda: "device-token",
            transport=transport,
        )
        tracking_installer = OrderTrackingInstaller(self.installer)
        ack_client = FakeAckClient(failures=[pc.NetworkError("ack lost")])

        with self.assertRaises(pc.NetworkError):
            dp.prepare_delivery(
                "delivery-1",
                "profile-1",
                "pack-1",
                manifest_client,
                asset_downloader,
                tracking_installer,
                ack_client,
                self.cache,
                temp_dir=self.temp_dir,
            )

        installed = self.installer.get_installed(
            "book-1", "edition-1", 1, verify=True
        )
        self.assertIsNotNone(installed)
        self.assertEqual((installed.root / "assets" / "audio.bin").read_bytes(), data)
        self.assertTrue((self.cache / (digest + ".asset")).is_file())
        self.assertEqual(len(manifest_client.calls), 1)
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(len(ack_client.calls), 1)
        self._temp_clean()

        retried = dp.prepare_delivery(
            "delivery-1",
            "profile-1",
            "pack-1",
            manifest_client,
            asset_downloader,
            tracking_installer,
            ack_client,
            self.cache,
            temp_dir=self.temp_dir,
        )

        self.assertTrue(retried.installed.reused_existing)
        self.assertEqual(
            retried.acknowledgement,
            {"delivery_id": "delivery-1", "status": "ready"},
        )
        # Every call re-authorizes the manifest, even with a local install.
        self.assertEqual(len(manifest_client.calls), 2)
        # Verified cache asset is reused without another asset request.
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(len(ack_client.calls), 2)
        self.assertEqual(
            [version.pack_revision
             for version in self.installer.list_versions("book-1", "edition-1")],
            [1],
        )
        self._temp_clean()

    # ------------------------------------------------------------------
    # Invalid inputs and invalid manifests
    # ------------------------------------------------------------------
    def test_invalid_identifiers_are_rejected_before_any_call(self):
        data = b"valid data"
        digest, size = _sha256(data), len(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("asset.bin", digest, size)])
        )
        cases = [
            ("", "profile-1", "pack-1"),
            ("..", "profile-1", "pack-1"),
            ("delivery/1", "profile-1", "pack-1"),
            ("delivery\\1", "profile-1", "pack-1"),
            ("delivery-1", "", "pack-1"),
            ("delivery-1", "has space", "pack-1"),
            ("delivery-1", "profile-1", ""),
            ("delivery-1", "profile-1", ".."),
            ("delivery-1", "profile-1", 123),
        ]
        for delivery_id, profile_id, pack_id in cases:
            with self.subTest(
                delivery_id=delivery_id,
                profile_id=profile_id,
                pack_id=pack_id,
            ):
                manifest_client = FakeManifestClient(raw)
                downloader = FakeDownloader({digest: data})
                tracking_installer = OrderTrackingInstaller(self.installer)
                ack_client = FakeAckClient()
                with self.assertRaises(dp.InvalidDeliveryIdentifierError):
                    dp.prepare_delivery(
                        delivery_id,
                        profile_id,
                        pack_id,
                        manifest_client,
                        downloader,
                        tracking_installer,
                        ack_client,
                        self.cache,
                        temp_dir=self.temp_dir,
                    )
                self.assertEqual(manifest_client.calls, [])
                self.assertEqual(downloader.calls, [])
                self.assertEqual(tracking_installer.calls, [])
                self.assertEqual(ack_client.calls, [])
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])

    def test_invalid_dependencies_and_temp_dir_rejected_before_manifest(self):
        data = b"dep data"
        digest, size = _sha256(data), len(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("asset.bin", digest, size)])
        )
        manifest_client = FakeManifestClient(raw)
        downloader = FakeDownloader({digest: data})
        ack_client = FakeAckClient()
        base_args = (
            "delivery-1",
            "profile-1",
            "pack-1",
        )
        invalid_cases = [
            (None, downloader, self.installer, ack_client),
            (manifest_client, object(), self.installer, ack_client),
            (manifest_client, downloader, object(), ack_client),
            (manifest_client, downloader, self.installer, object()),
        ]
        for manifest_arg, downloader_arg, installer_arg, ack_arg in invalid_cases:
            with self.subTest(
                manifest=type(manifest_arg).__name__,
                downloader=type(downloader_arg).__name__,
                installer=type(installer_arg).__name__,
                ack=type(ack_arg).__name__,
            ):
                with self.assertRaises(dp.DeliveryInputError):
                    dp.prepare_delivery(
                        *base_args,
                        manifest_arg,
                        downloader_arg,
                        installer_arg,
                        ack_arg,
                        self.cache,
                        temp_dir=self.temp_dir,
                    )
        self.assertEqual(manifest_client.calls, [])
        self.assertEqual(downloader.calls, [])
        self.assertEqual(ack_client.calls, [])

        with self.assertRaises(di.TempFileError):
            dp.prepare_delivery(
                *base_args,
                manifest_client,
                downloader,
                self.installer,
                ack_client,
                self.cache,
                temp_dir=self.root / "missing-temp",
            )
        self.assertEqual(manifest_client.calls, [])
        self.assertEqual(downloader.calls, [])
        self.assertEqual(ack_client.calls, [])

    def test_invalid_manifests_rejected_before_any_asset_request(self):
        data = b"manifest validation data"
        digest, size = _sha256(data), len(data)
        assets = {digest: data}

        bad_path = self._manifest_obj([("../evil.bin", digest, size)])
        bad_windows_path = self._manifest_obj([("bad<char.bin", digest, size)])
        missing_segments = self._manifest_obj([("asset.bin", digest, size)])
        del missing_segments["segments"]
        conflicting = self._manifest_obj(
            [
                ("one.bin", digest, size),
                ("two.bin", digest, size + 1),
            ]
        )
        cases = [
            ("not_json", b"{not valid json", di.ManifestError),
            ("traversal", self._manifest_bytes(bad_path), di.ManifestError),
            (
                "unsafe_layout",
                self._manifest_bytes(bad_windows_path),
                di.ManifestStructureError,
            ),
            (
                "missing_segments",
                self._manifest_bytes(missing_segments),
                di.ManifestError,
            ),
            (
                "conflicting_sizes",
                self._manifest_bytes(conflicting),
                di.ConflictingDigestSizeError,
            ),
            ("not_bytes", "not bytes", di.InstallInputError),
        ]

        for label, raw, expected_error in cases:
            with self.subTest(label=label):
                manifest_client = FakeManifestClient(raw)
                downloader = FakeDownloader(assets)
                tracking_installer = OrderTrackingInstaller(self.installer)
                ack_client = FakeAckClient()
                with self.assertRaises(expected_error):
                    dp.prepare_delivery(
                        "delivery-1",
                        "profile-1",
                        "pack-1",
                        manifest_client,
                        downloader,
                        tracking_installer,
                        ack_client,
                        self.cache,
                        temp_dir=self.temp_dir,
                    )
                self.assertEqual(len(manifest_client.calls), 1)
                self.assertEqual(downloader.calls, [])
                self.assertEqual(tracking_installer.calls, [])
                self.assertEqual(ack_client.calls, [])

        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self.assertEqual(list(self.cache.iterdir()), [])
        self._temp_clean()

    # ------------------------------------------------------------------
    # Reusable wrapper
    # ------------------------------------------------------------------
    def test_delivery_preparer_wrapper(self):
        data = b"wrapper data"
        digest, size = _sha256(data), len(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("asset.bin", digest, size)])
        )
        preparer = dp.DeliveryPreparer(
            FakeManifestClient(raw),
            FakeDownloader({digest: data}),
            self.installer,
            FakeAckClient(),
            self.cache,
            temp_dir=self.temp_dir,
        )
        result = preparer.prepare("delivery-1", "profile-1", "pack-1")
        self.assertFalse(result.installed.reused_existing)
        self.assertEqual(
            (result.installed.root / "asset.bin").read_bytes(), data
        )
        self.assertEqual(result.acknowledgement["status"], "ready")
        self._temp_clean()


if __name__ == "__main__":
    unittest.main()
