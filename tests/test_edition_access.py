from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from device.reader.planner.edition_access import EditionAccess, EditionScope
from device.reader.sync.replica import SyncReplica
from test_sync_replica import page, change
from device.reader.storage.progress import ProgressStore
from test_progress_store import make_checkpoint, make_event


class EditionAccessTests(unittest.TestCase):
    def test_explicit_grants_revocation_expiry_and_distinct_checkpoints(self):
        basic = EditionScope("child", "book", "ed", 1, "basic")
        detail = EditionScope("child", "book", "ed", 1, "detail")
        with closing(SyncReplica(":memory:", scope="binding-1")) as replica:
            now = [10]
            access = EditionAccess(replica, clock=lambda: now[0])
            self.assertFalse(access.allowed(basic))
            replica.apply(page(None, "c1", [change("permission", basic.key,
                {"scope": basic.key, "enabled": True, "expiresAt": 20})]))
            self.assertEqual(access.require(basic), basic)
            self.assertNotEqual(basic.key, detail.key)
            catalog = {"basic": ("ed", 1), "detail": ("ed-detail", 1)}
            self.assertEqual(access.select("child", "book", "basic", catalog), basic)
            with self.assertRaises(ValueError):
                access.select("child", "book", "basic", {"basic": ("ed", 1), "detail": ("ed", 1)})
            with self.assertRaises(PermissionError):
                access.require(detail)
            now[0] = 20
            self.assertFalse(access.allowed(basic))
            now[0] = 11
            replica.apply(page("c1", "c2", [change("permission", basic.key, None)]))
            self.assertFalse(access.allowed(basic))

    def test_distinct_editions_keep_separate_checkpoints(self):
        with tempfile.TemporaryDirectory() as directory:
            with closing(ProgressStore(Path(directory) / "progress.sqlite3")) as store:
                store.save(make_checkpoint(edition_id="basic"), make_event())
                store.save(make_checkpoint(edition_id="detail", session_id="session-2", offset_ms=200),
                           make_event(event_id="event-2", session_id="session-2"))
                self.assertEqual(store.get_checkpoint("child-1", "book-1", "basic")["offset_ms"], 1000)
                self.assertEqual(store.get_checkpoint("child-1", "book-1", "detail")["offset_ms"], 200)

    def test_running_reader_stops_after_revocation(self):
        scope = EditionScope("child", "book", "ed", 1, "basic")
        with closing(SyncReplica(":memory:", scope="binding-1")) as replica:
            replica.apply(page(None, "c1", [change("permission", scope.key,
                {"scope": scope.key, "enabled": True, "expiresAt": 100})]))
            access = EditionAccess(replica, clock=lambda: 10)
            reader = Mock(is_playing=True)
            guarded = access.open_reader(scope, lambda **kwargs: reader)
            guarded.step()
            replica.apply(page("c1", "c2", [change("permission", scope.key, None)]))
            with self.assertRaises(PermissionError):
                guarded.step()
            reader.pause.assert_called_once()
            self.assertEqual(reader.step.call_count, 1)
