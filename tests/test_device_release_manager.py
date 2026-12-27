import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from device.reader.storage.progress import ProgressStore
from device.reader.sync.reading_journal import ReadingJournal
from ops.device.release_manager import ReleaseError, ReleaseManager
from test_progress_store import make_checkpoint, make_event


class ReleaseManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.manager = ReleaseManager(self.root / "deploy")
        self.data = self.root / "data.sqlite3"
        for name, code in (("v1", 0), ("broken", 7), ("v2", 0)):
            release = self.manager.root / "releases" / name
            release.mkdir(parents=True)
            program = f"import sys\nprint('health')\nsys.exit({code})\n".encode()
            (release / "reader.py").write_bytes(program)
            (release / "release.json").write_text(json.dumps({"release": name,
                "files": {"reader.py": hashlib.sha256(program).hexdigest()}}), encoding="utf-8")
        store = ProgressStore(self.data)
        store.save(make_checkpoint(), make_event())
        store.close()
        journal = ReadingJournal(self.data)
        journal.started("profile", "session", "pack")
        self.pending = journal.pending()
        journal.close()

    def tearDown(self):
        self.tmp.cleanup()

    def health(self, directory):
        return subprocess.run([sys.executable, "-B", str(directory / "reader.py")],
                              capture_output=True, timeout=10).returncode == 0

    def assert_data_preserved(self):
        store = ProgressStore(self.data)
        try:
            self.assertIsNotNone(store.get_checkpoint("child-1", "book-1", "edition-1"))
        finally:
            store.close()
        journal = ReadingJournal(self.data)
        try:
            self.assertEqual(journal.pending(), self.pending)
        finally:
            journal.close()

    def test_failed_upgrade_successful_upgrade_and_rollback(self):
        self.assertTrue(self.manager.activate("v1", self.health))
        with self.assertRaises(ReleaseError):
            self.manager.activate("broken", self.health)
        self.assertEqual(self.manager.current, "v1")
        self.assert_data_preserved()
        self.assertTrue(self.manager.activate("v2", self.health))
        self.assertTrue(self.manager.activate("v1", self.health))
        self.assertEqual(self.manager.current, "v1")
        self.assert_data_preserved()

    def test_interruption_recovery_and_corrupt_release(self):
        self.manager.activate("v1", self.health)
        def interrupted(directory):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.manager.activate("v2", interrupted)
        self.assertEqual(self.manager.current, "v2")
        with self.assertRaises(ReleaseError):
            self.manager.activate("v1", self.health)
        self.assertTrue(ReleaseManager(self.manager.root).recover())
        self.assertEqual(self.manager.current, "v1")
        self.assert_data_preserved()
        (self.manager.root / "releases/v2/reader.py").write_text("corrupted", encoding="utf-8")
        with self.assertRaises(ReleaseError):
            self.manager.activate("v2", self.health)
        self.assertEqual(self.manager.current, "v1")
