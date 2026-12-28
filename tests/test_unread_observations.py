from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest

from device.reader.sync.unread_observations import report_unread_observations


class UnreadObservationTests(unittest.TestCase):
    def test_only_current_profiles_and_pending_journal_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "journal.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE reading_event_journal(profile_id,acknowledged)")
                db.executemany("INSERT INTO reading_event_journal VALUES (?,?)",
                               [("one", 0), ("two", 1), ("revoked", 0)])
            access = NS(grants=lambda: [NS(binding=NS(profile_id=p)) for p in ("one", "two", "one")])
            calls = []
            client = NS(observe=lambda p, complete: calls.append((p, complete)))
            report_unread_observations(path, access, client)
            self.assertEqual(calls, [("one", False), ("two", True)])
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE reading_event_journal SET acknowledged=1 WHERE profile_id='one'")
            calls.clear()
            report_unread_observations(path, access, client)
            self.assertEqual(calls, [("one", True), ("two", True)])
