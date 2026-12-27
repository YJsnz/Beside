from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from device.reader.sync.reading_journal import ReadingJournal
from device.reader.sync.replica import CursorConflict, SyncReplica


def page(previous, cursor, changes, mode="delta"):
    return {"version": 1, "scope": "binding-1", "mode": mode, "fromCursor": previous,
            "nextCursor": cursor, "changes": changes}


def change(kind, id, value): return {"kind": kind, "id": id, "value": value}


class ReplicaTests(unittest.TestCase):
    def test_revoke_snapshot_and_preserve_unconfirmed_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "device.sqlite3"
            with closing(SyncReplica(path, scope="binding-1")) as replica, closing(ReadingJournal(path)) as journal:
                journal.started("profile", "session", "pack")
                pending = journal.pending()
                replica.apply(page(None, "c1", [change("grant", "g", {"pack": "p"})], "snapshot"))
                replica.apply(page("c1", "c2", [change("grant", "g", None), change("plan", "p", {"rev": 1})]))
                self.assertIsNone(replica.get("grant", "g"))
                replica.apply(page("c2", "c3", [change("pack", "new", {"rev": 2})], "snapshot"))
                self.assertIsNone(replica.get("plan", "p"))
                self.assertEqual(journal.pending(), pending)
                self.assertEqual(replica.cursor, "c3")
            with closing(SyncReplica(path, scope="binding-1")) as reopened:
                self.assertEqual(reopened.get("pack", "new"), {"rev": 2})
            with self.assertRaises(ValueError):
                SyncReplica(path, scope="another-binding")

    def test_failure_rolls_back_items_and_cursor(self):
        with closing(SyncReplica(":memory:", scope="binding-1")) as replica:
            replica.apply(page(None, "c1", [change("grant", "g", {"ok": True})]))
            replica.db.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON replica_items WHEN NEW.item_id='bad' "
                               "BEGIN SELECT RAISE(ABORT, 'failure'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                replica.apply(page("c1", "c2", [change("grant", "g", None), change("plan", "bad", {})]))
            self.assertEqual(replica.cursor, "c1")
            self.assertEqual(replica.get("grant", "g"), {"ok": True})
            with self.assertRaises(CursorConflict):
                replica.apply(page(None, "old", []))
            with self.assertRaises(ValueError):
                replica.apply(page("c1", "c2", [change("grant", "g", None)] * 2))
            self.assertEqual(replica.cursor, "c1")
