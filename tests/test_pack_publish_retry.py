"""Deterministic tests for bounded Windows publish rename retries (FIX-01)."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import sys
import time
import unittest
import uuid
import zipfile
from contextlib import contextmanager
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
)

_TESTS_DIR = Path(__file__).resolve().parent
_BOOK_ID = "book-publish-retry"
_EDITION_ID = "edition-publish-retry"
_ASSET_PATH = "assets/audio.bin"

_REAL_OS_RENAME = os.rename
_REAL_SLEEP = time.sleep
_REAL_RENAME_MAX_ATTEMPTS = 10


def _bounded_real_rename(source, destination):
    """Run a real rename for end-to-end tests with bounded internal retries.

    The injected tests mock the installer's ``time.sleep``, so real transient
    Windows filesystem errors are absorbed here using the original ``sleep``
    function and never leak into the test's injected failure schedule.
    """
    delay = installer_module._PUBLISH_RENAME_INITIAL_DELAY
    for attempt in range(1, _REAL_RENAME_MAX_ATTEMPTS + 1):
        try:
            return _REAL_OS_RENAME(source, destination)
        except OSError as exc:
            if (
                attempt >= _REAL_RENAME_MAX_ATTEMPTS
                or getattr(exc, "winerror", None)
                not in installer_module._WINDOWS_TRANSIENT_RENAME_ERROR_CODES
            ):
                raise
            _REAL_SLEEP(delay)
            delay = min(
                delay * 2, installer_module._PUBLISH_RENAME_MAX_DELAY
            )


class _SimulatedWindowsOSError(OSError):
    def __init__(self, winerror, message="simulated Windows publish failure"):
        super().__init__(errno.EACCES, message)
        self.winerror = winerror


class PackPublishRetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = _TESTS_DIR / f"_tmp_pack_publish_retry_{uuid.uuid4().hex}"
        self.tmp.mkdir()
        self.addCleanup(self._cleanup, self.tmp)
        self.library = self.tmp / "library"
        self.installer = PackInstaller(
            self.library, disk_space_query=lambda _path: 10**12
        )

    @staticmethod
    def _cleanup(path):
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)

    @contextmanager
    def _mock_sleep(self):
        with mock.patch.object(installer_module.time, "sleep") as sleep:
            yield sleep

    def _make_pack(self, revision=1, data=None, filename=None):
        if data is None:
            data = f"payload-rev-{revision}".encode("utf-8")
        manifest = {
            "manifestVersion": 1,
            "bookId": _BOOK_ID,
            "editionId": _EDITION_ID,
            "packRevision": revision,
            "language": "zh-CN",
            "narrationId": "narration-1",
            "title": f"Publish retry pack {revision}",
            "rights": {
                "scope": "unit-test",
                "expiresAt": "2030-12-31T23:59:59Z",
                "reviewReference": "FIX-01",
            },
            "sources": [{"id": "source-1", "provenance": "unit-test"}],
            "assets": [
                {
                    "path": _ASSET_PATH,
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "durationMs": 1000,
                }
            ],
            "segments": [
                {
                    "segmentId": "segment-1",
                    "page": 1,
                    "chapterId": "chapter-1",
                    "text": "Publish retry narration.",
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
        zip_path = self.tmp / zip_name
        manifest_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True
        ).encode("utf-8")
        with zipfile.ZipFile(
            zip_path, "w", compression=zipfile.ZIP_STORED
        ) as archive:
            archive.writestr("manifest.json", manifest_bytes)
            archive.writestr(_ASSET_PATH, data)
        return zip_path, data

    def _staging_exists(self):
        return (self.library / ".staging").exists()

    def test_one_transient_failure_then_success(self):
        stage_dir = self.tmp / "stage"
        final_dir = self.tmp / "final"
        stage_dir.mkdir()
        calls = []

        def flaky_rename(source, destination):
            calls.append((source, destination))
            if len(calls) == 1:
                raise _SimulatedWindowsOSError(5, "Access is denied")

        with mock.patch.object(
            installer_module, "_is_windows_platform", return_value=True
        ):
            with mock.patch.object(
                installer_module.os, "rename", side_effect=flaky_rename
            ) as rename_mock:
                with self._mock_sleep() as sleep:
                    self.installer._rename_stage_dir(stage_dir, final_dir)

        self.assertEqual(rename_mock.call_count, 2)
        self.assertEqual(
            calls,
            [
                (stage_dir, final_dir),
                (stage_dir, final_dir),
            ],
        )
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(
            sleep.call_args_list[0],
            mock.call(installer_module._PUBLISH_RENAME_INITIAL_DELAY),
        )
        self.assertTrue(stage_dir.is_dir())
        self.assertFalse(final_dir.exists())

    def test_install_end_to_end_with_simulated_transient_failure(self):
        zip_path, data = self._make_pack(revision=1, data=b"retry-success")
        calls = []

        def flaky_rename(source, destination):
            calls.append((source, destination))
            if len(calls) == 1:
                raise _SimulatedWindowsOSError(5, "Access is denied")
            return _bounded_real_rename(source, destination)

        with mock.patch.object(
            installer_module, "_is_windows_platform", return_value=True
        ):
            with mock.patch.object(
                installer_module.os, "rename", side_effect=flaky_rename
            ):
                with self._mock_sleep():
                    installed = self.installer.install(zip_path)

        self.assertFalse(installed.reused_existing)
        self.assertEqual(installed.pack_revision, 1)
        self.assertEqual(
            (installed.root / _ASSET_PATH).read_bytes(), data
        )
        self.assertGreaterEqual(len(calls), 2)
        self.assertFalse(self._staging_exists())
        self.assertIsNotNone(
            self.installer.get_installed(
                _BOOK_ID, _EDITION_ID, 1, verify=True
            )
        )

    def test_consecutive_transient_failures_are_bounded(self):
        zip_path, _ = self._make_pack(revision=1)

        def always_fail(source, destination):
            raise _SimulatedWindowsOSError(32, "sharing violation")

        with mock.patch.object(
            installer_module, "_is_windows_platform", return_value=True
        ):
            with mock.patch.object(
                installer_module.os, "rename", side_effect=always_fail
            ) as rename_mock:
                with self._mock_sleep() as sleep:
                    with self.assertRaises(PackInstallError) as caught:
                        self.installer.install(zip_path)

        max_attempts = installer_module._PUBLISH_RENAME_MAX_ATTEMPTS
        self.assertGreater(max_attempts, 1)
        self.assertLessEqual(max_attempts, 10)
        self.assertEqual(rename_mock.call_count, max_attempts)
        self.assertEqual(sleep.call_count, max_attempts - 1)

        expected_delays = []
        delay = installer_module._PUBLISH_RENAME_INITIAL_DELAY
        for _ in range(max_attempts - 1):
            expected_delays.append(delay)
            delay = min(delay * 2, installer_module._PUBLISH_RENAME_MAX_DELAY)
        self.assertEqual(
            [call.args[0] for call in sleep.call_args_list],
            expected_delays,
        )
        self.assertTrue(all(0 < value <= 1 for value in expected_delays))
        self.assertIn("failed to publish pack atomically", str(caught.exception))
        self.assertIn("sharing violation", str(caught.exception))
        self.assertIsNone(
            self.installer.get_installed(_BOOK_ID, _EDITION_ID, 1)
        )
        self.assertFalse(self._staging_exists())

    def test_non_transient_errors_are_not_retried(self):
        zip_path, _ = self._make_pack(revision=1)
        cases = (
            (
                "windows-other-winerror",
                True,
                _SimulatedWindowsOSError(2, "file not found"),
            ),
            (
                "windows-disk-full",
                True,
                _SimulatedWindowsOSError(112, "disk full"),
            ),
            (
                "non-windows-access-denied",
                False,
                _SimulatedWindowsOSError(5, "access denied"),
            ),
            (
                "plain-windows-oserror",
                True,
                OSError(errno.EIO, "io failure"),
            ),
        )
        for label, windows, error in cases:
            with self.subTest(label=label):

                def fail(source, destination, _error=error):
                    raise _error

                with mock.patch.object(
                    installer_module, "_is_windows_platform", return_value=windows
                ):
                    with mock.patch.object(
                        installer_module.os, "rename", side_effect=fail
                    ) as rename_mock:
                        with self._mock_sleep() as sleep:
                            with self.assertRaises(PackInstallError) as caught:
                                self.installer.install(zip_path)
                self.assertEqual(rename_mock.call_count, 1)
                self.assertEqual(sleep.call_count, 0)
                self.assertIn(str(error), str(caught.exception))
                self.assertIsNone(
                    self.installer.get_installed(_BOOK_ID, _EDITION_ID, 1)
                )
                self.assertFalse(self._staging_exists())

        with mock.patch.object(
            installer_module, "_is_windows_platform", return_value=True
        ):
            with mock.patch.object(
                installer_module.os,
                "rename",
                side_effect=RuntimeError("unexpected rename error"),
            ) as rename_mock:
                with self._mock_sleep() as sleep:
                    with self.assertRaises(RuntimeError):
                        self.installer.install(zip_path)
        self.assertEqual(rename_mock.call_count, 1)
        self.assertEqual(sleep.call_count, 0)
        self.assertFalse(self._staging_exists())

    def test_existing_version_is_not_overwritten_or_retried(self):
        zip_one, data_one = self._make_pack(revision=1, data=b"original")
        first = self.installer.install(zip_one)
        marker = first.root / "existing.marker"
        marker.write_text("keep", encoding="utf-8")
        manifest_bytes = (first.root / "manifest.json").read_bytes()

        same_zip, _ = self._make_pack(
            revision=1, data=data_one, filename="same-content.zip"
        )
        with mock.patch.object(
            installer_module, "_is_windows_platform", return_value=True
        ):
            with mock.patch.object(
                installer_module.os, "rename"
            ) as rename_mock:
                with self._mock_sleep() as sleep:
                    reused = self.installer.install(same_zip)
        self.assertTrue(reused.reused_existing)
        self.assertEqual(rename_mock.call_count, 0)
        self.assertEqual(sleep.call_count, 0)

        conflicting_zip, _ = self._make_pack(
            revision=1, data=b"different", filename="conflict-content.zip"
        )
        with mock.patch.object(
            installer_module, "_is_windows_platform", return_value=True
        ):
            with mock.patch.object(
                installer_module.os, "rename"
            ) as rename_mock:
                with self._mock_sleep() as sleep:
                    with self.assertRaises(PackConflictError):
                        self.installer.install(conflicting_zip)
        self.assertEqual(rename_mock.call_count, 0)
        self.assertEqual(sleep.call_count, 0)
        self.assertEqual(
            (first.root / _ASSET_PATH).read_bytes(), data_one
        )
        self.assertEqual(
            (first.root / "manifest.json").read_bytes(), manifest_bytes
        )
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

        # If the destination appears while a transient rename is failing, do
        # not retry and do not overwrite the newly appeared directory.
        race_zip, _ = self._make_pack(revision=2, data=b"race")
        final_dir = self.installer._revision_dir(_BOOK_ID, _EDITION_ID, 2)
        race_marker = final_dir / "race.marker"
        calls = []

        def create_destination_then_fail(source, destination):
            calls.append((source, destination))
            destination.mkdir()
            race_marker.write_text("existing-race", encoding="utf-8")
            raise _SimulatedWindowsOSError(5, "Access is denied")

        with mock.patch.object(
            installer_module, "_is_windows_platform", return_value=True
        ):
            with mock.patch.object(
                installer_module.os,
                "rename",
                side_effect=create_destination_then_fail,
            ):
                with self._mock_sleep() as sleep:
                    with self.assertRaises(PackConflictError):
                        self.installer.install(race_zip)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleep.call_count, 0)
        self.assertTrue(final_dir.is_dir())
        self.assertEqual(
            race_marker.read_text(encoding="utf-8"), "existing-race"
        )
        self.assertFalse((final_dir / "manifest.json").exists())
        self.assertFalse((final_dir / _ASSET_PATH).exists())
        self.assertFalse(self._staging_exists())

    def test_failed_publish_cleans_this_staging_and_preserves_old_version(self):
        zip_one, data_one = self._make_pack(revision=1, data=b"old-version")
        old = self.installer.install(zip_one)
        old_asset = old.root / _ASSET_PATH
        old_marker = old.root / "old.marker"
        old_marker.write_text("old", encoding="utf-8")
        old_manifest = (old.root / "manifest.json").read_bytes()

        zip_two, data_two = self._make_pack(revision=2, data=b"new-version")

        def always_fail(source, destination):
            raise _SimulatedWindowsOSError(33, "lock violation")

        with mock.patch.object(
            installer_module, "_is_windows_platform", return_value=True
        ):
            with mock.patch.object(
                installer_module.os, "rename", side_effect=always_fail
            ) as rename_mock:
                with self._mock_sleep() as sleep:
                    with self.assertRaises(PackInstallError):
                        self.installer.install(zip_two)

        self.assertEqual(
            rename_mock.call_count,
            installer_module._PUBLISH_RENAME_MAX_ATTEMPTS,
        )
        self.assertEqual(
            sleep.call_count,
            installer_module._PUBLISH_RENAME_MAX_ATTEMPTS - 1,
        )
        self.assertFalse(self._staging_exists())
        self.assertEqual(
            [
                version.pack_revision
                for version in self.installer.list_versions(
                    _BOOK_ID, _EDITION_ID
                )
            ],
            [1],
        )
        self.assertIsNone(
            self.installer.get_installed(_BOOK_ID, _EDITION_ID, 2)
        )
        existing = self.installer.get_installed(
            _BOOK_ID, _EDITION_ID, 1, verify=True
        )
        self.assertIsNotNone(existing)
        self.assertEqual(old_asset.read_bytes(), data_one)
        self.assertEqual(old_marker.read_text(encoding="utf-8"), "old")
        self.assertEqual(
            (old.root / "manifest.json").read_bytes(), old_manifest
        )

        retried = self.installer.install(zip_two)
        self.assertFalse(retried.reused_existing)
        self.assertEqual(retried.pack_revision, 2)
        self.assertEqual(
            (retried.root / _ASSET_PATH).read_bytes(), data_two
        )
        self.assertEqual(
            [
                version.pack_revision
                for version in self.installer.list_versions(
                    _BOOK_ID, _EDITION_ID
                )
            ],
            [1, 2],
        )
        self.assertFalse(self._staging_exists())


if __name__ == "__main__":
    unittest.main()
