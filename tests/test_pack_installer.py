"""Tests for the offline StoryPack installer (R25-04).

Temporary directories are created with a plain ``mkdir`` below ``tests`` and
removed explicitly, avoiding ``tempfile.TemporaryDirectory`` on Windows.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import unittest
import uuid
import warnings
import zipfile
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from device.reader.library import installer as installer_module  # noqa: E402
from device.reader.library.installer import (  # noqa: E402
    PackConflictError,
    PackInstallError,
    PackInstaller,
    PackValidationError,
)

_TESTS_DIR = Path(__file__).resolve().parent


class PackInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _TESTS_DIR / f"tmp_{uuid.uuid4().hex}"
        self.tmp.mkdir()
        self.addCleanup(self._cleanup, self.tmp)
        self.library = self.tmp / "library"
        self.installer = PackInstaller(self.library)

    @staticmethod
    def _cleanup(path):
        if path.exists():
            shutil.rmtree(path)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _make_manifest(
        revision=1,
        data=b"audio-v1",
        book_id="book-1",
        edition_id="edition-1",
        asset_path="assets/audio.bin",
        title=None,
    ):
        manifest = {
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
            "assets": [
                {
                    "path": asset_path,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "durationMs": 5000,
                }
            ],
            "segments": [
                {
                    "segmentId": "segment-1",
                    "page": 1,
                    "chapterId": "chapter-1",
                    "text": "Narration text.",
                    "audio": {
                        "asset": asset_path,
                        "startMs": 0,
                        "endMs": 1000,
                    },
                    "sourceId": "source-1",
                }
            ],
        }
        return manifest

    @staticmethod
    def _build_zip(
        path,
        manifest,
        assets,
        *,
        manifest_bytes=None,
        extra_entries=(),
        duplicate_entries=(),
    ):
        if manifest_bytes is None:
            manifest_bytes = json.dumps(
                manifest, ensure_ascii=False, sort_keys=True
            ).encode("utf-8")
        entries = [("manifest.json", manifest_bytes)]
        entries.extend(assets.items())
        entries.extend(extra_entries)
        entries.extend(duplicate_entries)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
                for name, data in entries:
                    info = zipfile.ZipInfo(name)
                    info.compress_type = zipfile.ZIP_STORED
                    archive.writestr(info, data)
        return path

    def _valid_zip(
        self,
        filename="pack.zip",
        *,
        revision=1,
        data=b"audio-v1",
        book_id="book-1",
        edition_id="edition-1",
        asset_path="assets/audio.bin",
        **build_kwargs,
    ):
        manifest = self._make_manifest(
            revision=revision,
            data=data,
            book_id=book_id,
            edition_id=edition_id,
            asset_path=asset_path,
        )
        path = self.tmp / filename
        self._build_zip(
            path,
            manifest,
            {asset_path: data},
            **build_kwargs,
        )
        return path, manifest, data

    def _staging_exists(self):
        return (self.library / ".staging").exists()

    # ------------------------------------------------------------------
    # Basic install, query, and isolation
    # ------------------------------------------------------------------
    def test_install_query_versions_and_old_versions(self):
        zip1, _, data1 = self._valid_zip("v1.zip", revision=1, data=b"v1-data")
        installed1 = self.installer.install(zip1)
        self.assertFalse(installed1.reused_existing)
        self.assertEqual(installed1.book_id, "book-1")
        self.assertEqual(installed1.edition_id, "edition-1")
        self.assertEqual(installed1.pack_revision, 1)
        self.assertEqual(
            (installed1.root / "assets" / "audio.bin").read_bytes(), data1
        )
        self.assertFalse(self._staging_exists())

        zip2, _, data2 = self._valid_zip("v2.zip", revision=2, data=b"v2-data")
        installed2 = self.installer.install(zip2)
        self.assertEqual(installed2.pack_revision, 2)
        self.assertNotEqual(installed1.root, installed2.root)
        self.assertEqual(
            (installed2.root / "assets" / "audio.bin").read_bytes(), data2
        )

        versions = self.installer.list_versions("book-1", "edition-1")
        self.assertEqual([item.pack_revision for item in versions], [1, 2])
        verified = self.installer.list_versions(
            "book-1", "edition-1", verify=True
        )
        self.assertEqual([item.pack_revision for item in verified], [1, 2])

        old_versions = self.installer.available_old_versions(
            "book-1", "edition-1"
        )
        self.assertEqual([item.pack_revision for item in old_versions], [1])
        old_before_three = self.installer.available_old_versions(
            "book-1", "edition-1", current_revision=3
        )
        self.assertEqual(
            [item.pack_revision for item in old_before_three], [1, 2]
        )
        self.assertEqual(
            self.installer.available_old_versions(
                "book-1", "edition-1", current_revision=1
            ),
            [],
        )
        self.assertEqual(
            self.installer.available_old_versions("missing", "edition-1"), []
        )
        self.assertIsNone(self.installer.get_installed("book-1", "edition-1", 9))
        loaded = self.installer.get_installed("book-1", "edition-1", 2, verify=True)
        self.assertEqual(loaded.content_digest, installed2.content_digest)

    def test_identity_isolation_by_book_and_edition(self):
        zip_a, _, data_a = self._valid_zip(
            "a.zip", book_id="book-A", edition_id="edition-A", data=b"aaa"
        )
        zip_b, _, data_b = self._valid_zip(
            "b.zip", book_id="book-A", edition_id="edition-B", data=b"bbb"
        )
        zip_c, _, data_c = self._valid_zip(
            "c.zip", book_id="book-B", edition_id="edition-A", data=b"ccc"
        )

        installed_a = self.installer.install(zip_a)
        installed_b = self.installer.install(zip_b)
        installed_c = self.installer.install(zip_c)

        self.assertEqual(len({installed_a.root, installed_b.root, installed_c.root}), 3)
        for installed, expected in (
            (installed_a, data_a),
            (installed_b, data_b),
            (installed_c, data_c),
        ):
            self.assertEqual(
                (installed.root / "assets" / "audio.bin").read_bytes(), expected
            )
        self.assertEqual(
            [
                item.pack_revision
                for item in self.installer.list_versions("book-A", "edition-A")
            ],
            [1],
        )
        self.assertEqual(
            [
                item.pack_revision
                for item in self.installer.list_versions("book-A", "edition-B")
            ],
            [1],
        )
        self.assertEqual(
            [
                item.pack_revision
                for item in self.installer.list_versions("book-B", "edition-A")
            ],
            [1],
        )

    def test_idempotent_same_version_and_content(self):
        zip1, _, data = self._valid_zip("same-1.zip", revision=1, data=b"same")
        first = self.installer.install(zip1)
        self.assertFalse(first.reused_existing)

        zip2, _, _ = self._valid_zip("same-2.zip", revision=1, data=data)
        second = self.installer.install(zip2)
        self.assertTrue(second.reused_existing)
        self.assertEqual(second.root, first.root)
        self.assertEqual(second.content_digest, first.content_digest)
        self.assertEqual(
            (second.root / "assets" / "audio.bin").read_bytes(), data
        )
        self.assertEqual(
            len(self.installer.list_versions("book-1", "edition-1")), 1
        )
        self.assertFalse(self._staging_exists())

    # ------------------------------------------------------------------
    # Conflicts
    # ------------------------------------------------------------------
    def test_same_version_different_content_conflicts_and_preserves_existing(self):
        zip1, _, original = self._valid_zip(
            "conflict-1.zip", revision=1, data=b"original"
        )
        first = self.installer.install(zip1)

        zip2, _, _ = self._valid_zip(
            "conflict-2.zip", revision=1, data=b"different"
        )
        with self.assertRaises(PackConflictError):
            self.installer.install(zip2)

        loaded = self.installer.get_installed("book-1", "edition-1", 1, verify=True)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.content_digest, first.content_digest)
        self.assertEqual(
            (loaded.root / "assets" / "audio.bin").read_bytes(), original
        )
        self.assertEqual(
            [
                item.pack_revision
                for item in self.installer.list_versions("book-1", "edition-1")
            ],
            [1],
        )
        self.assertFalse(self._staging_exists())

    # ------------------------------------------------------------------
    # Corruption / malformed input
    # ------------------------------------------------------------------
    def test_corrupt_assets_and_archives_rejected(self):
        # SHA mismatch: same declared size, different bytes in the archive.
        manifest = self._make_manifest(revision=1, data=b"good")
        sha_mismatch = self.tmp / "sha-mismatch.zip"
        self._build_zip(
            sha_mismatch,
            manifest,
            {"assets/audio.bin": b"evil"},
        )
        with self.assertRaises(PackValidationError):
            self.installer.install(sha_mismatch)
        self.assertIsNone(self.installer.get_installed("book-1", "edition-1", 1))
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self.assertFalse(self._staging_exists())

        # Size mismatch: truncated asset in the archive.
        size_mismatch = self.tmp / "size-mismatch.zip"
        self._build_zip(
            size_mismatch,
            manifest,
            {"assets/audio.bin": b"go"},
        )
        with self.assertRaises(PackValidationError):
            self.installer.install(size_mismatch)
        self.assertIsNone(self.installer.get_installed("book-1", "edition-1", 1))
        self.assertFalse(self._staging_exists())

        # Not a ZIP archive at all.
        not_zip = self.tmp / "not-a.zip"
        not_zip.write_bytes(b"this is not a zip archive")
        with self.assertRaises(PackValidationError):
            self.installer.install(not_zip)

        # Truncated ZIP archive.
        good_zip, _, _ = self._valid_zip("truncated-source.zip", revision=1)
        truncated = self.tmp / "truncated.zip"
        truncated.write_bytes(good_zip.read_bytes()[:-25])
        with self.assertRaises(PackValidationError):
            self.installer.install(truncated)
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self.assertFalse(self._staging_exists())

    def test_invalid_manifest_uses_validator_and_rejects_duplicate_json_keys(self):
        manifest = self._make_manifest(revision=1, data=b"data")
        manifest["manifestVersion"] = 2
        bad_version = self.tmp / "bad-version.zip"
        self._build_zip(
            bad_version, manifest, {"assets/audio.bin": b"data"}
        )
        with self.assertRaises(PackValidationError) as context:
            self.installer.install(bad_version)
        self.assertTrue(context.exception.errors)
        self.assertIn(
            "manifestVersion",
            "\n".join(context.exception.errors),
        )

        duplicate_key_json = (
            '{"manifestVersion":1,"manifestVersion":1,'
            '"bookId":"book-1","editionId":"edition-1","packRevision":1}'
        ).encode("utf-8")
        duplicate_keys = self.tmp / "duplicate-keys.zip"
        self._build_zip(
            duplicate_keys,
            {},
            {"assets/audio.bin": b"data"},
            manifest_bytes=duplicate_key_json,
        )
        with self.assertRaises(PackValidationError):
            self.installer.install(duplicate_keys)
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])

    def test_missing_and_extra_resources_rejected(self):
        manifest = self._make_manifest(revision=1, data=b"data")
        asset_path = "assets/audio.bin"

        missing = self.tmp / "missing.zip"
        self._build_zip(missing, manifest, {})
        with self.assertRaises(PackValidationError) as missing_context:
            self.installer.install(missing)
        self.assertIn("missing", str(missing_context.exception).lower())

        extra = self.tmp / "extra.zip"
        self._build_zip(
            extra,
            manifest,
            {asset_path: b"data"},
            extra_entries=[("assets/extra.bin", b"extra")],
        )
        with self.assertRaises(PackValidationError) as extra_context:
            self.installer.install(extra)
        self.assertIn("extra", str(extra_context.exception).lower())

        extra_dir = self.tmp / "extra-dir.zip"
        self._build_zip(
            extra_dir,
            manifest,
            {asset_path: b"data"},
            extra_entries=[("unused/", b"")],
        )
        with self.assertRaises(PackValidationError):
            self.installer.install(extra_dir)

        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self.assertFalse(self._staging_exists())

    # ------------------------------------------------------------------
    # Path attacks and duplicate members
    # ------------------------------------------------------------------
    def test_zip_member_path_attacks_rejected_before_extraction(self):
        malicious_names = [
            "../evil.txt",
            "assets/../../evil.txt",
            "/abs_evil.txt",
            "C:/evil.txt",
            "assets\\..\\evil.txt",
        ]
        for index, malicious in enumerate(malicious_names):
            with self.subTest(malicious=malicious):
                manifest = self._make_manifest(
                    revision=index + 1, data=b"safe-data"
                )
                attack_zip = self.tmp / f"attack_{index}.zip"
                self._build_zip(
                    attack_zip,
                    manifest,
                    {"assets/audio.bin": b"safe-data"},
                    extra_entries=[(malicious, b"escaped")],
                )
                with self.assertRaises(PackValidationError):
                    self.installer.install(attack_zip)

        escaped_candidates = list(self.tmp.rglob("*evil*"))
        escaped_candidates += list(self.tmp.rglob("abs_evil*"))
        self.assertEqual(escaped_candidates, [])
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self.assertFalse(self._staging_exists())

    def test_manifest_asset_path_traversal_rejected(self):
        manifest = self._make_manifest(revision=1, data=b"safe-data")
        manifest["assets"][0]["path"] = "../evil.bin"
        manifest["segments"][0]["audio"]["asset"] = "../evil.bin"
        traversal_zip = self.tmp / "manifest-traversal.zip"
        self._build_zip(
            traversal_zip,
            manifest,
            {"assets/audio.bin": b"safe-data"},
        )
        with self.assertRaises(PackValidationError) as context:
            self.installer.install(traversal_zip)
        self.assertIn("unsafe", "\n".join(context.exception.errors).lower())
        self.assertEqual(list(self.tmp.rglob("*evil*")), [])
        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])

    def test_duplicate_zip_members_rejected(self):
        manifest = self._make_manifest(revision=1, data=b"first")
        duplicate_zip = self.tmp / "duplicate-members.zip"
        self._build_zip(
            duplicate_zip,
            manifest,
            {"assets/audio.bin": b"first"},
            duplicate_entries=[("assets/audio.bin", b"second")],
        )
        with self.assertRaises(PackValidationError) as context:
            self.installer.install(duplicate_zip)
        self.assertIn("duplicate", str(context.exception).lower())

        # Case-colliding members cannot coexist on a Windows filesystem.
        case_manifest = self._make_manifest(revision=1, data=b"first")
        case_zip = self.tmp / "case-duplicate.zip"
        self._build_zip(
            case_zip,
            case_manifest,
            {"assets/audio.bin": b"first"},
            extra_entries=[("ASSETS/AUDIO.BIN", b"other")],
        )
        with self.assertRaises(PackValidationError):
            self.installer.install(case_zip)

        self.assertEqual(self.installer.list_versions("book-1", "edition-1"), [])
        self.assertFalse(self._staging_exists())

    # ------------------------------------------------------------------
    # Failure cleanup and retry
    # ------------------------------------------------------------------
    def test_failed_publish_cleans_staging_preserves_existing_and_retries(self):
        zip1, _, data1 = self._valid_zip("publish-v1.zip", revision=1, data=b"v1")
        self.installer.install(zip1)
        zip2, _, data2 = self._valid_zip("publish-v2.zip", revision=2, data=b"v2")

        with mock.patch.object(
            installer_module.os, "rename", side_effect=OSError("simulated publish failure")
        ):
            with self.assertRaises(PackInstallError):
                self.installer.install(zip2)

        self.assertIsNone(self.installer.get_installed("book-1", "edition-1", 2))
        self.assertEqual(
            [
                item.pack_revision
                for item in self.installer.list_versions("book-1", "edition-1")
            ],
            [1],
        )
        self.assertFalse(self._staging_exists())
        existing = self.installer.get_installed("book-1", "edition-1", 1, verify=True)
        self.assertIsNotNone(existing)
        self.assertEqual(
            (existing.root / "assets" / "audio.bin").read_bytes(), data1
        )

        retried = self.installer.install(zip2)
        self.assertFalse(retried.reused_existing)
        self.assertEqual(
            [
                item.pack_revision
                for item in self.installer.list_versions("book-1", "edition-1")
            ],
            [1, 2],
        )
        self.assertEqual(
            (retried.root / "assets" / "audio.bin").read_bytes(), data2
        )
        self.assertFalse(self._staging_exists())

    def test_corrupt_upgrade_failure_cleanup_and_retry(self):
        zip1, _, data1 = self._valid_zip("upgrade-v1.zip", revision=1, data=b"v1")
        self.installer.install(zip1)

        good_manifest = self._make_manifest(revision=2, data=b"v2-good")
        corrupt_zip = self.tmp / "upgrade-v2-corrupt.zip"
        self._build_zip(
            corrupt_zip,
            good_manifest,
            {"assets/audio.bin": b"v2-evil"},
        )
        with self.assertRaises(PackValidationError):
            self.installer.install(corrupt_zip)

        self.assertIsNone(self.installer.get_installed("book-1", "edition-1", 2))
        self.assertFalse(self._staging_exists())
        self.assertEqual(
            self.installer.available_old_versions("book-1", "edition-1"),
            [],
        )
        existing = self.installer.get_installed("book-1", "edition-1", 1, verify=True)
        self.assertIsNotNone(existing)
        self.assertEqual(
            (existing.root / "assets" / "audio.bin").read_bytes(), data1
        )

        fixed_zip, _, data2 = self._valid_zip(
            "upgrade-v2-fixed.zip", revision=2, data=b"v2-good"
        )
        installed = self.installer.install(fixed_zip)
        self.assertEqual(installed.pack_revision, 2)
        self.assertEqual(
            (installed.root / "assets" / "audio.bin").read_bytes(), data2
        )
        old_versions = self.installer.available_old_versions(
            "book-1", "edition-1", current_revision=3
        )
        self.assertEqual(
            [item.pack_revision for item in old_versions], [1, 2]
        )
        self.assertFalse(self._staging_exists())


if __name__ == "__main__":
    unittest.main()
