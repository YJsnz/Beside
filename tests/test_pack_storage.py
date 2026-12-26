"""Storage-space protection tests for the StoryPack installer (R25-05)."""

import errno
import hashlib
import json
import shutil
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest import mock

from device.reader.library.installer import (
    PackConflictError,
    PackDiskFullError,
    PackInsufficientStorageError,
    PackInstallError,
    PackInstaller,
)

_BOOK_ID = "book-storage-r2505"
_EDITION_ID = "edition-storage-r2505"
_ASSET_PATH = "audio/chapter01.bin"


class PackStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = (
            Path(__file__).resolve().parent
            / f"_tmp_pack_storage_{uuid.uuid4().hex}"
        )
        self.temp_dir.mkdir(parents=False, exist_ok=False)
        self.addCleanup(self._cleanup_temp_dir)
        self.library = self.temp_dir / "library"

    def _cleanup_temp_dir(self):
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _build_pack(self, revision=1, asset_data=None, filename=None):
        if asset_data is None:
            asset_data = b"storypack-audio-" * 256
        manifest = {
            "manifestVersion": 1,
            "bookId": _BOOK_ID,
            "editionId": _EDITION_ID,
            "packRevision": revision,
            "language": "zh-CN",
            "narrationId": "narration-1",
            "title": "Storage protection test pack",
            "rights": {
                "scope": "unit-test",
                "expiresAt": "2030-12-31T23:59:59Z",
                "reviewReference": "R25-05",
            },
            "sources": [
                {"id": "source-1", "provenance": "unit-test-fixture"}
            ],
            "assets": [
                {
                    "path": _ASSET_PATH,
                    "size": len(asset_data),
                    "sha256": hashlib.sha256(asset_data).hexdigest(),
                    "durationMs": 1000,
                }
            ],
            "segments": [
                {
                    "segmentId": "segment-1",
                    "page": 1,
                    "chapterId": "chapter-1",
                    "text": "Storage protection",
                    "audio": {
                        "asset": _ASSET_PATH,
                        "startMs": 0,
                        "endMs": 1000,
                    },
                    "sourceId": "source-1",
                }
            ],
        }
        zip_name = filename or f"pack-r{revision}-{uuid.uuid4().hex}.zip"
        zip_path = self.temp_dir / zip_name
        manifest_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True
        ).encode("utf-8")
        with zipfile.ZipFile(
            zip_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.writestr("manifest.json", manifest_bytes)
            archive.writestr(_ASSET_PATH, asset_data)
        return zip_path, manifest, asset_data

    def _patch_enospc_on_asset_open(self, asset_name):
        original_open = Path.open

        class _FailingWriteFile:
            def __init__(self, handle):
                self._handle = handle

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                self._handle.close()
                return False

            def write(self, data):
                raise OSError(errno.ENOSPC, "No space left on device")

            def close(self):
                self._handle.close()

            def __getattr__(self, name):
                return getattr(self._handle, name)

        def patched_open(path_self, mode="r", *args, **kwargs):
            handle = original_open(path_self, mode, *args, **kwargs)
            if mode == "xb" and path_self.name == asset_name:
                return _FailingWriteFile(handle)
            return handle

        return mock.patch.object(Path, "open", new=patched_open)

    def test_precheck_insufficient_space_reports_clear_error_without_staging(
        self,
    ):
        self.library.mkdir()
        zip_path, _, asset_data = self._build_pack(revision=1)
        queried = []

        def query(path):
            queried.append(Path(path))
            return 0

        installer = PackInstaller(self.library, disk_space_query=query)
        with self.assertRaises(PackInsufficientStorageError) as caught:
            installer.install(zip_path)
        error = caught.exception
        self.assertIsInstance(error, PackInstallError)
        self.assertEqual(error.available_bytes, 0)
        self.assertIsInstance(error.required_bytes, int)
        self.assertGreater(error.required_bytes, len(asset_data))
        message = str(error)
        self.assertIn("insufficient", message.lower())
        self.assertIn("space", message.lower())
        self.assertIn(str(error.required_bytes), message)
        self.assertEqual(len(queried), 1)
        self.assertEqual(queried[0].resolve(), self.library.resolve())
        self.assertEqual(list(self.library.iterdir()), [])
        self.assertFalse((self.library / ".staging").exists())
        self.assertEqual(
            installer.list_versions(_BOOK_ID, _EDITION_ID), []
        )
        self.assertIsNone(
            installer.get_installed(_BOOK_ID, _EDITION_ID, 1)
        )

    def test_precheck_failure_preserves_old_versions_and_retry_after_space_freed(
        self,
    ):
        self.library.mkdir()
        free_bytes = 10**12

        def query(path):
            return free_bytes

        installer = PackInstaller(self.library, disk_space_query=query)
        zip1, _, data1 = self._build_pack(
            revision=1, asset_data=b"v1-" * 512
        )
        first = installer.install(zip1)
        self.assertFalse(first.reused_existing)
        self.assertEqual(first.pack_revision, 1)
        old_root = first.root
        old_asset = old_root.joinpath(*_ASSET_PATH.split("/"))
        old_marker = old_root / "in-use-task.marker"
        old_marker.write_text("active", encoding="utf-8")
        active_task = self.library / "active-task.json"
        active_task.write_text('{"task":"reading"}', encoding="utf-8")
        old_bytes = old_asset.read_bytes()
        self.assertEqual(old_bytes, data1)

        zip2, _, data2 = self._build_pack(
            revision=2, asset_data=b"v2-" * 1024
        )
        free_bytes = 0
        with self.assertRaises(PackInsufficientStorageError) as caught:
            installer.install(zip2)
        required = caught.exception.required_bytes
        self.assertIsInstance(required, int)
        self.assertGreater(required, len(data2))
        self.assertEqual(caught.exception.available_bytes, 0)
        self.assertEqual(
            [
                version.pack_revision
                for version in installer.list_versions(
                    _BOOK_ID, _EDITION_ID
                )
            ],
            [1],
        )
        self.assertEqual(old_asset.read_bytes(), old_bytes)
        self.assertEqual(old_marker.read_text(encoding="utf-8"), "active")
        self.assertEqual(
            active_task.read_text(encoding="utf-8"), '{"task":"reading"}'
        )
        self.assertIsNone(installer.get_installed(_BOOK_ID, _EDITION_ID, 2))
        self.assertFalse((self.library / ".staging").exists())

        free_bytes = required
        second = installer.install(zip2)
        self.assertFalse(second.reused_existing)
        self.assertEqual(second.pack_revision, 2)
        self.assertEqual(
            [
                version.pack_revision
                for version in installer.list_versions(
                    _BOOK_ID, _EDITION_ID
                )
            ],
            [1, 2],
        )
        old_versions = installer.available_old_versions(
            _BOOK_ID, _EDITION_ID, 2, verify=True
        )
        self.assertEqual(
            [version.pack_revision for version in old_versions], [1]
        )
        self.assertEqual(old_asset.read_bytes(), old_bytes)
        self.assertEqual(old_marker.read_text(encoding="utf-8"), "active")
        self.assertEqual(
            active_task.read_text(encoding="utf-8"), '{"task":"reading"}'
        )
        self.assertIsNotNone(
            installer.get_installed(_BOOK_ID, _EDITION_ID, 1, verify=True)
        )
        self.assertIsNotNone(
            installer.get_installed(_BOOK_ID, _EDITION_ID, 2, verify=True)
        )
        self.assertFalse((self.library / ".staging").exists())

    def test_runtime_write_enospc_is_converted_cleans_staging_and_retry_succeeds(
        self,
    ):
        self.library.mkdir()
        zip_path, _, _ = self._build_pack(revision=1)
        installer = PackInstaller(
            self.library, disk_space_query=lambda _path: 10**12
        )
        with self._patch_enospc_on_asset_open(Path(_ASSET_PATH).name):
            with self.assertRaises(PackDiskFullError) as caught:
                installer.install(zip_path)
        error = caught.exception
        self.assertIsInstance(error, PackInsufficientStorageError)
        self.assertIsInstance(error, PackInstallError)
        self.assertIn("space", str(error).lower())
        self.assertIsNone(installer.get_installed(_BOOK_ID, _EDITION_ID, 1))
        self.assertEqual(installer.list_versions(_BOOK_ID, _EDITION_ID), [])
        self.assertFalse((self.library / ".staging").exists())
        self.assertEqual(list(self.library.iterdir()), [])

        installed = installer.install(zip_path)
        self.assertFalse(installed.reused_existing)
        self.assertEqual(installed.pack_revision, 1)
        self.assertIsNotNone(
            installer.get_installed(_BOOK_ID, _EDITION_ID, 1, verify=True)
        )
        self.assertFalse((self.library / ".staging").exists())

    def test_runtime_enospc_preserves_old_version_and_retry(self):
        self.library.mkdir()
        installer = PackInstaller(
            self.library, disk_space_query=lambda _path: 10**12
        )
        zip1, _, data1 = self._build_pack(
            revision=1, asset_data=b"rev1-" * 400
        )
        rev1 = installer.install(zip1)
        rev1_asset = rev1.root.joinpath(*_ASSET_PATH.split("/"))
        rev1_marker = rev1.root / "in-use-task.marker"
        rev1_marker.write_text("task-open", encoding="utf-8")
        rev1_manifest_bytes = (rev1.root / "manifest.json").read_bytes()
        rev1_asset_bytes = rev1_asset.read_bytes()
        self.assertEqual(rev1_asset_bytes, data1)

        zip2, _, data2 = self._build_pack(
            revision=2, asset_data=b"rev2-" * 900
        )
        with self._patch_enospc_on_asset_open(Path(_ASSET_PATH).name):
            with self.assertRaises(PackDiskFullError):
                installer.install(zip2)

        self.assertEqual(
            [
                version.pack_revision
                for version in installer.list_versions(
                    _BOOK_ID, _EDITION_ID
                )
            ],
            [1],
        )
        self.assertIsNone(installer.get_installed(_BOOK_ID, _EDITION_ID, 2))
        self.assertIsNotNone(
            installer.get_installed(_BOOK_ID, _EDITION_ID, 1, verify=True)
        )
        self.assertEqual(rev1_asset.read_bytes(), rev1_asset_bytes)
        self.assertEqual(
            (rev1.root / "manifest.json").read_bytes(), rev1_manifest_bytes
        )
        self.assertEqual(rev1_marker.read_text(encoding="utf-8"), "task-open")
        self.assertFalse((self.library / ".staging").exists())

        rev2 = installer.install(zip2)
        self.assertFalse(rev2.reused_existing)
        self.assertEqual(rev2.pack_revision, 2)
        self.assertEqual(
            [
                version.pack_revision
                for version in installer.list_versions(
                    _BOOK_ID, _EDITION_ID
                )
            ],
            [1, 2],
        )
        self.assertEqual(
            [
                version.pack_revision
                for version in installer.available_old_versions(
                    _BOOK_ID, _EDITION_ID, 2, verify=True
                )
            ],
            [1],
        )
        self.assertEqual(rev1_asset.read_bytes(), rev1_asset_bytes)
        self.assertEqual(rev1_marker.read_text(encoding="utf-8"), "task-open")
        self.assertFalse((self.library / ".staging").exists())

    def test_idempotent_reinstall_needs_no_free_space_and_preserves_files(self):
        self.library.mkdir()
        installer = PackInstaller(
            self.library, disk_space_query=lambda _path: 10**12
        )
        zip_path, _, _ = self._build_pack(revision=1)
        first = installer.install(zip_path)
        marker = first.root / "in-use-task.marker"
        marker.write_text("keep", encoding="utf-8")
        manifest_path = first.root / "manifest.json"
        manifest_bytes = manifest_path.read_bytes()
        asset_path = first.root.joinpath(*_ASSET_PATH.split("/"))
        asset_bytes = asset_path.read_bytes()

        queried = []

        def zero_query(path):
            queried.append(path)
            return 0

        low_space_installer = PackInstaller(
            self.library, disk_space_query=zero_query
        )
        second = low_space_installer.install(zip_path)
        self.assertTrue(second.reused_existing)
        self.assertEqual(second.root, first.root)
        self.assertEqual(second.content_digest, first.content_digest)
        self.assertEqual(queried, [])
        self.assertEqual(
            [
                version.pack_revision
                for version in low_space_installer.list_versions(
                    _BOOK_ID, _EDITION_ID
                )
            ],
            [1],
        )
        self.assertFalse((self.library / ".staging").exists())
        self.assertEqual(manifest_path.read_bytes(), manifest_bytes)
        self.assertEqual(asset_path.read_bytes(), asset_bytes)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_conflicting_reinstall_is_rejected_without_touching_existing(self):
        self.library.mkdir()
        installer = PackInstaller(
            self.library, disk_space_query=lambda _path: 10**12
        )
        zip1, _, data1 = self._build_pack(
            revision=1, asset_data=b"original-" * 300
        )
        installed = installer.install(zip1)
        marker = installed.root / "in-use-task.marker"
        marker.write_text("still-here", encoding="utf-8")
        asset_path = installed.root.joinpath(*_ASSET_PATH.split("/"))
        original_bytes = asset_path.read_bytes()
        self.assertEqual(original_bytes, data1)
        manifest_bytes = (installed.root / "manifest.json").read_bytes()

        conflicting_zip, _, _ = self._build_pack(
            revision=1,
            asset_data=b"tampered-" * 300,
            filename="pack-conflict.zip",
        )
        with self.assertRaises(PackConflictError):
            installer.install(conflicting_zip)
        self.assertEqual(asset_path.read_bytes(), original_bytes)
        self.assertEqual(
            (installed.root / "manifest.json").read_bytes(), manifest_bytes
        )
        self.assertEqual(marker.read_text(encoding="utf-8"), "still-here")
        self.assertEqual(
            [
                version.pack_revision
                for version in installer.list_versions(
                    _BOOK_ID, _EDITION_ID
                )
            ],
            [1],
        )
        self.assertFalse((self.library / ".staging").exists())


if __name__ == "__main__":
    unittest.main()
