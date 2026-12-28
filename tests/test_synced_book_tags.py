import unittest
from unittest.mock import Mock

from contracts.book_tags import tag_digest
from device.reader.adapters.enroll_tag import read_once
from device.reader.session.card_registry import CardRegistry
from device.reader.sync.book_tags import SyncedBookTags
from device.reader.sync.replica import SyncReplica


class SyncedBookTagTests(unittest.TestCase):
    def test_expiry_and_local_identity_precedence(self):
        replica = SyncReplica(":memory:", scope="binding")
        self.addCleanup(replica.close)
        local = CardRegistry()
        local.register(bytes.fromhex("01020304"), "child", "child")
        values = [{"kind": "book_tag", "id": tag_digest(uid), "value": {
            "bookId": "book", "editionId": "edition", "packId": "pack", "expiresAtMs": 2000}}
            for uid in ("01020304", "05060708")]
        replica.apply({"version": 1, "scope": "binding", "mode": "snapshot", "fromCursor": None,
                       "nextCursor": "1", "changes": values})
        now = [1]
        registry = SyncedBookTags(local, replica, clock=lambda: now[0])
        self.assertEqual(registry.resolve(bytes.fromhex("01020304")).kind, "child")
        self.assertEqual(registry.resolve(bytes.fromhex("05060708")).pack_id, "pack")
        now[0] = 2
        self.assertIsNone(registry.resolve(bytes.fromhex("05060708")))

    def test_enrollment_closes_reader_on_success_and_failure(self):
        reader = Mock()
        reader.poll.return_value = b"1234"
        self.assertEqual(read_once(reader, 10, clock=lambda: 0), b"1234")
        reader.close.assert_called_once()
        reader.reset_mock()
        reader.poll.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            read_once(reader, 10, clock=lambda: 0)
        reader.close.assert_called_once()
