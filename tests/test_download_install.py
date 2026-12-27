"""Tests for device.reader.library.download_install.

The tests use synthetic in-memory/temporary files only.  If the repository's
``content.storypack.validator.manifest`` module is unavailable, a small
compatible stub validator is installed in ``sys.modules`` so the real
``PackInstaller`` can still be exercised end-to-end without extra dependencies.
"""

import hashlib
import json
import os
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

from device.reader.library import download_install as di  # noqa: E402
from device.reader.library import installer as installer_module  # noqa: E402
from device.reader.library import pack_client as pack_client_module  # noqa: E402
from device.reader.library.installer import (  # noqa: E402
    MANIFEST_MEMBER,
    PackConflictError,
    PackInstallError,
    PackInstaller,
)


class _FailingInstaller:
    def __init__(self):
        self.seen_path = None
        self.existed_during_call = False

    def install(self, zip_path):
        self.seen_path = Path(zip_path)
        self.existed_during_call = self.seen_path.is_file()
        raise PackInstallError("simulated install failure")


class DownloadInstallTestCase(unittest.TestCase):
    def setUp(self):
        # Create the test root without an explicit restrictive mode so the
        # tests also work under restricted Windows tokens/AppContainer ACLs.
        base = Path(tempfile.gettempdir())
        self.root = base / ("dl03-test-" + uuid.uuid4().hex)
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
    def _cache_asset(self, data, *, write=True):
        digest = hashlib.sha256(data).hexdigest()
        if write:
            path = self.cache / (digest + ".asset")
            if not path.exists():
                path.write_bytes(data)
        return digest, len(data)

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

    def _manifest_bytes(self, obj, *, indent=None):
        return json.dumps(
            obj, ensure_ascii=False, indent=indent
        ).encode("utf-8")

    def _cache_snapshot(self):
        snapshot = {}
        for child in sorted(self.cache.iterdir()):
            if child.is_file() and not child.is_symlink():
                snapshot[child.name] = child.read_bytes()
            else:
                snapshot[child.name] = ("other", child.is_symlink())
        return snapshot

    def _library_snapshot(self):
        snapshot = {}
        for path in sorted(self.library.rglob("*")):
            relative = str(path.relative_to(self.library))
            if path.is_file():
                snapshot[relative] = ("file", path.read_bytes())
            elif path.is_dir():
                snapshot[relative] = ("dir", None)
            else:
                snapshot[relative] = ("other", None)
        return snapshot

    def _assert_temp_clean(self):
        self.assertEqual(list(self.temp_dir.iterdir()), [])

    # ------------------------------------------------------------------
    # Success and idempotence
    # ------------------------------------------------------------------
    def test_successful_install_preserves_raw_manifest_and_cache(self):
        data_a = b"synthetic audio bytes"
        data_b = b"synthetic cover bytes"
        digest_a, size_a = self._cache_asset(data_a)
        digest_b, size_b = self._cache_asset(data_b)
        obj = self._manifest_obj(
            [
                ("audio/track-1.bin", digest_a, size_a),
                ("images/cover.bin", digest_b, size_b),
            ]
        )
        # Include non-compact formatting/trailing newline to prove the exact
        # raw manifest bytes (not a re-serialization) are stored in the ZIP.
        raw = self._manifest_bytes(obj, indent=2) + b"\n"
        cache_before = self._cache_snapshot()

        result = di.install_downloaded_pack(
            raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
        )

        self.assertIsInstance(result, installer_module.InstalledPack)
        self.assertFalse(result.reused_existing)
        self.assertEqual(result.book_id, "book-1")
        self.assertEqual(result.edition_id, "edition-1")
        self.assertEqual(result.pack_revision, 1)
        self.assertEqual(result.manifest["manifestVersion"], 1)
        self.assertEqual(result.manifest["language"], "zh-CN")
        self.assertEqual(result.manifest["narrationId"], "narr-1")
        self.assertEqual(result.manifest["title"], "Pack revision 1")
        self.assertEqual(result.manifest["rights"]["scope"], "test-only")
        self.assertEqual(result.manifest["sources"][0]["id"], "source-1")
        self.assertEqual(
            result.manifest["segments"][0]["audio"]["asset"],
            "audio/track-1.bin",
        )
        self.assertNotIn("packId", result.manifest)
        self.assertEqual(
            (result.root / MANIFEST_MEMBER).read_bytes(), raw
        )
        self.assertEqual(
            (result.root / "audio" / "track-1.bin").read_bytes(), data_a
        )
        self.assertEqual(
            (result.root / "images" / "cover.bin").read_bytes(), data_b
        )
        self.assertEqual(self._cache_snapshot(), cache_before)
        self._assert_temp_clean()

    def test_duplicate_install_is_idempotent(self):
        data = b"duplicate install content"
        digest, size = self._cache_asset(data)
        obj = self._manifest_obj([("data/item.bin", digest, size)])
        raw = self._manifest_bytes(obj)
        cache_before = self._cache_snapshot()

        first = di.install_downloaded_pack(
            raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
        )
        second = di.install_downloaded_pack(
            raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
        )

        self.assertFalse(first.reused_existing)
        self.assertTrue(second.reused_existing)
        self.assertEqual(first.root, second.root)
        versions = self.installer.list_versions("book-1", "edition-1")
        self.assertEqual([version.pack_revision for version in versions], [1])
        self.assertEqual(self._cache_snapshot(), cache_before)
        self._assert_temp_clean()

    def test_same_digest_reused_for_multiple_paths(self):
        data = b"shared synthetic resource"
        digest, size = self._cache_asset(data)
        obj = self._manifest_obj(
            [
                ("shared/one.bin", digest, size),
                ("shared/nested/two.bin", digest, size),
            ]
        )
        raw = self._manifest_bytes(obj)
        cache_before = self._cache_snapshot()

        result = di.install_downloaded_pack(
            raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
        )

        self.assertEqual(
            (result.root / "shared" / "one.bin").read_bytes(), data
        )
        self.assertEqual(
            (result.root / "shared" / "nested" / "two.bin").read_bytes(), data
        )
        # Only one cache entry is needed for the reused digest.
        self.assertEqual(len(list(self.cache.iterdir())), 1)
        self.assertEqual(self._cache_snapshot(), cache_before)
        self._assert_temp_clean()

    def test_zero_length_asset_installs(self):
        digest, size = self._cache_asset(b"")
        raw = self._manifest_bytes(
            self._manifest_obj([("empty/zero.bin", digest, size)])
        )
        result = di.install_downloaded_pack(
            raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
        )
        self.assertEqual(
            (result.root / "empty" / "zero.bin").read_bytes(), b""
        )
        self._assert_temp_clean()

    def test_bridge_class_and_aliases_work(self):
        data = b"bridge wrapper data"
        digest, size = self._cache_asset(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("bridge/file.bin", digest, size)])
        )
        bridge = di.DownloadInstallBridge(
            self.installer, temp_dir=self.temp_dir
        )
        result = bridge.install(raw, "pack-1", self.cache)
        self.assertEqual(
            (result.root / "bridge" / "file.bin").read_bytes(), data
        )
        self.assertIs(di.install_pack_from_cache, di.install_downloaded_pack)
        self.assertIs(
            di.install_downloaded_storypack, di.install_downloaded_pack
        )
        self.assertIs(di.install_from_cache, di.install_downloaded_pack)

    # ------------------------------------------------------------------
    # Cache corruption, missing assets, conflicting digests
    # ------------------------------------------------------------------
    def test_missing_cache_asset_is_rejected(self):
        digest = hashlib.sha256(b"never written").hexdigest()
        raw = self._manifest_bytes(
            self._manifest_obj([("missing/file.bin", digest, 13)])
        )
        with self.assertRaises(di.CacheAssetMissingError):
            di.install_downloaded_pack(
                raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
            )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        self._assert_temp_clean()

    def test_wrong_cached_size_is_rejected(self):
        expected = b"expected four bytes... wait"
        wrong = b"too short"
        digest, size = self._cache_asset(expected)
        # Overwrite the correctly named file with a shorter corrupt one.
        (self.cache / (digest + ".asset")).write_bytes(wrong)
        raw = self._manifest_bytes(
            self._manifest_obj([("asset.bin", digest, size)])
        )
        with self.assertRaises(di.CacheIntegrityError):
            di.install_downloaded_pack(
                raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
            )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        self._assert_temp_clean()

    def test_wrong_cached_digest_with_same_size_is_rejected(self):
        expected = b"AAAA"
        corrupt = b"BBBB"
        digest = hashlib.sha256(expected).hexdigest()
        (self.cache / (digest + ".asset")).write_bytes(corrupt)
        raw = self._manifest_bytes(
            self._manifest_obj([("asset.bin", digest, len(expected))])
        )
        cache_before = self._cache_snapshot()
        with self.assertRaises(di.CacheIntegrityError):
            di.install_downloaded_pack(
                raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
            )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        # Damaged cache data is neither repaired nor deleted by the bridge.
        self.assertEqual(self._cache_snapshot(), cache_before)
        self._assert_temp_clean()

    def test_non_regular_cache_entry_is_rejected(self):
        digest = hashlib.sha256(b"directory entry").hexdigest()
        asset_path = self.cache / (digest + ".asset")
        asset_path.mkdir()
        raw = self._manifest_bytes(
            self._manifest_obj([("asset.bin", digest, 15)])
        )
        with self.assertRaises(di.CachePathError):
            di.install_downloaded_pack(
                raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
            )
        self._assert_temp_clean()

    def test_same_digest_different_sizes_is_rejected(self):
        data = b"same digest data"
        digest, size = self._cache_asset(data)
        obj = self._manifest_obj(
            [
                ("one.bin", digest, size),
                ("two.bin", digest, size + 1),
            ]
        )
        raw = self._manifest_bytes(obj)
        cache_before = self._cache_snapshot()
        with self.assertRaises(di.DownloadInstallError):
            di.install_downloaded_pack(
                raw, "pack-1", self.cache, self.installer, temp_dir=self.temp_dir
            )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        self.assertEqual(self._cache_snapshot(), cache_before)
        self._assert_temp_clean()

    # ------------------------------------------------------------------
    # Invalid manifests, paths, and input arguments
    # ------------------------------------------------------------------
    def test_invalid_manifest_bytes_are_rejected(self):
        digest, size = self._cache_asset(b"unused")
        valid_obj = self._manifest_obj([("asset.bin", digest, size)])
        valid_raw = self._manifest_bytes(valid_obj)
        duplicate_key = valid_raw.replace(
            b'"bookId": "book-1"',
            b'"bookId": "book-1", "bookId": "book-2"',
            1,
        )
        self.assertNotEqual(duplicate_key, valid_raw)
        nan_constant = valid_raw.replace(
            b'"packRevision": 1', b'"packRevision": NaN', 1
        )
        self.assertNotEqual(nan_constant, valid_raw)
        missing_segments = self._manifest_obj([("asset.bin", digest, size)])
        del missing_segments["segments"]
        missing_assets = self._manifest_obj([("asset.bin", digest, size)])
        del missing_assets["assets"]

        cases = {
            "not_json": b"{not valid json",
            "invalid_utf8": b"\xff\xfe\xfa",
            "duplicate_key": duplicate_key,
            "nan_constant": nan_constant,
            "missing_segments": self._manifest_bytes(missing_segments),
            "missing_assets": self._manifest_bytes(missing_assets),
        }
        for label, raw in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(di.ManifestError):
                    di.install_downloaded_pack(
                        raw,
                        "pack-1",
                        self.cache,
                        self.installer,
                        temp_dir=self.temp_dir,
                    )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        self._assert_temp_clean()

    def test_invalid_storypack_structure_is_rejected(self):
        data = b"structurally invalid manifest test"
        digest, size = self._cache_asset(data)
        cache_before = self._cache_snapshot()

        def make():
            return self._manifest_obj([("assets/audio.bin", digest, size)])

        cases = {}
        for field in (
            "manifestVersion",
            "language",
            "narrationId",
            "title",
            "rights",
            "sources",
        ):
            obj = make()
            del obj[field]
            cases[f"missing_{field}"] = obj
        obj = make()
        obj["manifestVersion"] = 2
        cases["unsupported_manifest_version"] = obj
        obj = make()
        obj["segments"] = [
            {"segmentId": "segment-1", "text": "Narration text."}
        ]
        cases["incomplete_segment"] = obj
        obj = make()
        del obj["segments"][0]["audio"]
        cases["segment_missing_audio"] = obj

        for label, obj in cases.items():
            with self.subTest(label=label):
                raw = self._manifest_bytes(obj)
                with self.assertRaises(di.ManifestStructureError) as context:
                    di.install_downloaded_pack(
                        raw,
                        "pack-1",
                        self.cache,
                        self.installer,
                        temp_dir=self.temp_dir,
                    )
                self.assertTrue(context.exception.errors)
                self.assertIsInstance(
                    context.exception, installer_module.PackValidationError
                )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        self.assertEqual(self._cache_snapshot(), cache_before)
        self._assert_temp_clean()

    def test_invalid_asset_paths_are_rejected(self):
        digest, size = self._cache_asset(b"path test")
        bad_paths = [
            "../escape.bin",
            "a/../../escape.bin",
            "/absolute.bin",
            "a\\backslash.bin",
            "a//empty.bin",
            "a/./dot.bin",
            "manifest.json",
            "Manifest.json",
            "CON",
            "bad<char",
            "trailing. ",
            "dir/file.",  # component ending in dot
        ]
        for bad_path in bad_paths:
            with self.subTest(path=bad_path):
                raw = self._manifest_bytes(
                    self._manifest_obj([(bad_path, digest, size)])
                )
                with self.assertRaises(di.DownloadInstallError):
                    di.install_downloaded_pack(
                        raw,
                        "pack-1",
                        self.cache,
                        self.installer,
                        temp_dir=self.temp_dir,
                    )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        self._assert_temp_clean()

    def test_case_colliding_and_prefix_conflicting_paths_are_rejected(self):
        digest, size = self._cache_asset(b"layout data")
        digest2, size2 = self._cache_asset(b"layout data two")
        cases = [
            [("a/file.bin", digest, size), ("A/FILE.bin", digest, size)],
            [("a", digest, size), ("a/b.bin", digest2, size2)],
            [("a/b", digest, size), ("a", digest2, size2)],
        ]
        for assets in cases:
            with self.subTest(assets=assets):
                raw = self._manifest_bytes(self._manifest_obj(assets))
                with self.assertRaises(di.DownloadInstallError):
                    di.install_downloaded_pack(
                        raw,
                        "pack-1",
                        self.cache,
                        self.installer,
                        temp_dir=self.temp_dir,
                    )
        self._assert_temp_clean()

    def test_input_argument_errors(self):
        digest, size = self._cache_asset(b"input data")
        valid_raw = self._manifest_bytes(
            self._manifest_obj([("asset.bin", digest, size)])
        )

        with self.assertRaises(di.InstallInputError):
            di.install_downloaded_pack(
                "not bytes", "pack-1", self.cache, self.installer
            )
        with self.assertRaises(di.InstallInputError):
            di.install_downloaded_pack(
                bytearray(valid_raw),
                "pack-1",
                self.cache,
                self.installer,
            )
        with self.assertRaises(di.InstallInputError):
            di.install_downloaded_pack(
                b"x" * (pack_client_module.MAX_MANIFEST_BYTES + 1),
                "pack-1",
                self.cache,
                self.installer,
            )
        with self.assertRaises(di.ManifestError):
            di.install_downloaded_pack(
                b"", "pack-1", self.cache, self.installer
            )
        for bad_pack_id in ("", ".", "..", 123, "has space"):
            with self.subTest(pack_id=bad_pack_id):
                with self.assertRaises(di.InstallInputError):
                    di.install_downloaded_pack(
                        valid_raw,
                        bad_pack_id,
                        self.cache,
                        self.installer,
                    )
        with self.assertRaises(di.InstallInputError):
            di.install_downloaded_pack(
                valid_raw, "pack-1", self.cache, None
            )
        with self.assertRaises(di.InstallInputError):
            di.install_downloaded_pack(
                valid_raw, "pack-1", self.cache, object()
            )
        with self.assertRaises(di.InstallInputError):
            di.DownloadInstallBridge(object())

        missing_cache = self.root / "missing-cache"
        with self.assertRaises(di.CachePathError):
            di.install_downloaded_pack(
                valid_raw,
                "pack-1",
                missing_cache,
                self.installer,
                temp_dir=self.temp_dir,
            )
        with self.assertRaises(di.CachePathError):
            di.install_downloaded_pack(
                valid_raw,
                "pack-1",
                self.cache / "contains..dots",
                self.installer,
                temp_dir=self.temp_dir,
            )
        with self.assertRaises(di.CachePathError):
            di.install_downloaded_pack(
                valid_raw,
                "pack-1",
                valid_raw,  # existing file, not a directory
                self.installer,
                temp_dir=self.temp_dir,
            )
        with self.assertRaises(di.TempFileError):
            di.install_downloaded_pack(
                valid_raw,
                "pack-1",
                self.cache,
                self.installer,
                temp_dir=self.root / "missing-temp",
            )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )

    # ------------------------------------------------------------------
    # Conflicts, preserving old versions, and failure cleanup
    # ------------------------------------------------------------------
    def test_same_version_with_different_content_conflicts(self):
        old_data = b"revision one original content"
        old_digest, old_size = self._cache_asset(old_data)
        old_raw = self._manifest_bytes(
            self._manifest_obj([("content.bin", old_digest, old_size)])
        )
        installed = di.install_downloaded_pack(
            old_raw,
            "pack-1",
            self.cache,
            self.installer,
            temp_dir=self.temp_dir,
        )
        library_before = self._library_snapshot()

        new_data = b"revision one different content"
        new_digest, new_size = self._cache_asset(new_data)
        cache_before = self._cache_snapshot()
        new_raw = self._manifest_bytes(
            self._manifest_obj([("content.bin", new_digest, new_size)])
        )
        with self.assertRaises(PackConflictError):
            di.install_downloaded_pack(
                new_raw,
                "pack-1",
                self.cache,
                self.installer,
                temp_dir=self.temp_dir,
            )

        current = self.installer.get_installed(
            "book-1", "edition-1", 1, verify=True
        )
        self.assertIsNotNone(current)
        self.assertEqual(current.root, installed.root)
        self.assertEqual(
            (current.root / "content.bin").read_bytes(), old_data
        )
        self.assertEqual(self._library_snapshot(), library_before)
        self.assertEqual(self._cache_snapshot(), cache_before)
        self._assert_temp_clean()

    def test_failure_keeps_previously_installed_version(self):
        old_data = b"old version must survive"
        old_digest, old_size = self._cache_asset(old_data)
        old_raw = self._manifest_bytes(
            self._manifest_obj([("old.bin", old_digest, old_size)], revision=1)
        )
        di.install_downloaded_pack(
            old_raw,
            "pack-1",
            self.cache,
            self.installer,
            temp_dir=self.temp_dir,
        )
        library_before = self._library_snapshot()

        # Revision 2 declares an asset that is missing from the cache.
        missing_digest = hashlib.sha256(b"missing new asset").hexdigest()
        new_raw = self._manifest_bytes(
            self._manifest_obj(
                [("new/missing.bin", missing_digest, 17)], revision=2
            )
        )
        with self.assertRaises(di.CacheAssetMissingError):
            di.install_downloaded_pack(
                new_raw,
                "pack-1",
                self.cache,
                self.installer,
                temp_dir=self.temp_dir,
            )

        versions = self.installer.list_versions("book-1", "edition-1")
        self.assertEqual([version.pack_revision for version in versions], [1])
        current = self.installer.get_installed(
            "book-1", "edition-1", 1, verify=True
        )
        self.assertIsNotNone(current)
        self.assertEqual((current.root / "old.bin").read_bytes(), old_data)
        self.assertEqual(self._library_snapshot(), library_before)
        self._assert_temp_clean()

    def test_temp_zip_is_cleaned_when_installer_fails(self):
        data = b"temp cleanup test"
        digest, size = self._cache_asset(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("cleanup/file.bin", digest, size)])
        )
        failing = _FailingInstaller()
        with self.assertRaises(PackInstallError):
            di.install_downloaded_pack(
                raw,
                "pack-1",
                self.cache,
                failing,
                temp_dir=self.temp_dir,
            )
        self.assertTrue(failing.existed_during_call)
        self.assertIsNotNone(failing.seen_path)
        self.assertFalse(failing.seen_path.exists())
        self._assert_temp_clean()

    # ------------------------------------------------------------------
    # Symbolic links (skipped when the platform forbids creating them)
    # ------------------------------------------------------------------
    def test_symlinked_cache_asset_is_rejected(self):
        data = b"symlink target content"
        digest, size = self._cache_asset(data, write=False)
        target = self.root / "outside-target.asset"
        target.write_bytes(data)
        link_path = self.cache / (digest + ".asset")
        try:
            os.symlink(target, link_path)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symbolic links are not permitted in this environment")

        raw = self._manifest_bytes(
            self._manifest_obj([("link.bin", digest, size)])
        )
        with self.assertRaises(di.CachePathError):
            di.install_downloaded_pack(
                raw,
                "pack-1",
                self.cache,
                self.installer,
                temp_dir=self.temp_dir,
            )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        self._assert_temp_clean()

    def test_symlinked_cache_directory_component_is_rejected(self):
        data = b"cache directory symlink data"
        digest, size = self._cache_asset(data)
        real_cache = self.root / "real-cache"
        real_cache.mkdir()
        link_cache = self.root / "linked-cache"
        try:
            os.symlink(real_cache, link_cache, target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symbolic links are not permitted in this environment")
        (real_cache / (digest + ".asset")).write_bytes(data)
        raw = self._manifest_bytes(
            self._manifest_obj([("symlink-dir.bin", digest, size)])
        )
        with self.assertRaises(di.CachePathError):
            di.install_downloaded_pack(
                raw,
                "pack-1",
                link_cache,
                self.installer,
                temp_dir=self.temp_dir,
            )
        self.assertEqual(
            self.installer.list_versions("book-1", "edition-1"), []
        )
        self._assert_temp_clean()


if __name__ == "__main__":
    unittest.main()
