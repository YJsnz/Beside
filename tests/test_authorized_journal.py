"""Verify revocation, reissuance and retry of reading uploads."""

import json
import time
import unittest

from device.reader.sync.authorized_journal import AuthorizedJournalView
from device.reader.sync.https_client import ReadingHttpsClient
from device.reader.sync.reader_access import ReplicaReaderAccess
from device.reader.sync.reading_journal import ReadingJournal
from device.reader.sync.replica import SyncReplica
from test_question_sync import FakeResponse


class AuthorizedJournalTests(unittest.TestCase):
    def setUp(self):
        self.journal = ReadingJournal(":memory:")
        self.replica = SyncReplica(":memory:", scope="device")
        self.addCleanup(self.journal.close)
        self.addCleanup(self.replica.close)
        self.access = ReplicaReaderAccess(self.replica)

    def grant(self, grant_id, child, profile, pack):
        return {"kind": "grant", "id": grant_id, "value": {"binding": {
            "child_id": child, "book_id": "book-" + pack, "edition_id": "edition",
            "pack_revision": 1, "profile_id": profile, "pack_id": pack},
            "expiresAtMs": int(time.time() * 1000) + 60000, "knowledge": []}}

    def snapshot(self, changes, cursor):
        self.replica.apply({"version": 1, "scope": "device", "mode": "snapshot",
            "fromCursor": self.replica.cursor, "nextCursor": cursor, "changes": changes})

    def test_revoked_and_reissued_grants_do_not_resurrect_old_sessions(self):
        self.journal.started("profile-a", "old", "pack-a", local_grant_id="grant-a")
        self.journal.question("old")
        self.journal.started("profile-b", "good", "pack-b", local_grant_id="grant-b")
        self.journal.question("good")
        self.journal.started("profile-b", "legacy", "pack-b")
        self.journal.acknowledge(self.journal.pending()[2]["event_id"])
        self.snapshot([self.grant("grant-a-new", "child-a", "profile-a", "pack-a"),
                       self.grant("grant-b", "child-b", "profile-b", "pack-b")], "1")
        view = AuthorizedJournalView(self.journal, self.access)
        self.assertEqual([e["session_id"] for e in view.pending()], ["good"])
        sent = []
        def transport(method, url, headers, body, timeout):
            events = json.loads(body)["events"]
            sent.extend(events)
            return FakeResponse(200, json.dumps({"results": [
                {"event_id": e["event_id"], "status": "duplicate"} for e in events]}).encode())
        client = ReadingHttpsClient("https://example.invalid", lambda: "token", transport=transport)
        self.assertEqual(len(client.sync_once(view).acknowledged), 1)
        self.assertEqual([e["session_id"] for e in sent], ["good"])
        self.assertEqual(view.pending(), [])
        self.assertEqual(len(self.journal.pending()), 3)

    def test_scan_skips_more_than_one_page_of_revoked_events(self):
        for i in range(105):
            self.journal.started("old-profile", f"old-{i}", "old-pack", local_grant_id="old-grant")
        self.journal.started("profile", "good", "pack", local_grant_id="grant")
        self.snapshot([self.grant("grant", "child", "profile", "pack")], "1")
        self.assertEqual([e["session_id"] for e in AuthorizedJournalView(self.journal, self.access).pending()], ["good"])
        self.snapshot([], "2")
        self.assertEqual(AuthorizedJournalView(self.journal, self.access).pending(), [])

    def test_family_and_class_origins_never_fall_back_to_free(self):
        self.journal.started("profile", "free", "pack", local_grant_id="free-grant")
        self.journal.started("profile", "family", "pack", family_delivery_id="delivery",
                             local_grant_id="family-grant")
        self.journal.started("profile", "class", "pack", assignment_id="assignment",
                             local_grant_id="class-grant")
        self.journal.question("family")
        def scoped(grant_id, **source):
            item = self.grant(grant_id, "child", "profile", "pack")
            item["value"]["binding"].update(source)
            return item
        self.snapshot([scoped("free-grant"), scoped("family-grant", family_delivery_id="delivery"),
                       scoped("class-grant", assignment_id="assignment")], "1")
        view = AuthorizedJournalView(self.journal, self.access)
        self.assertEqual([e["session_id"] for e in view.pending()], ["free", "family", "class", "family"])
        self.snapshot([scoped("free-grant"), scoped("family-grant", family_delivery_id="other"),
                       scoped("class-grant", assignment_id="other")], "2")
        self.assertEqual([e["session_id"] for e in view.pending()], ["free"])


if __name__ == "__main__":
    unittest.main()
