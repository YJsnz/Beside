"""Pending questions retain their original grant across revocation and retry."""

import json
import unittest

from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_sync import QuestionSyncClient
from device.reader.sync.authorized_questions import sync_authorized_questions
from device.reader.sync.reader_access import ReplicaReaderAccess
from device.reader.sync.replica import SyncReplica
from test_question_sync import FakeResponse


class AuthorizedQuestionTests(unittest.TestCase):
    def test_only_current_original_grants_are_uploaded(self):
        store = PendingQuestionStore(":memory:")
        replica = SyncReplica(":memory:", scope="device")
        self.addCleanup(store.close)
        self.addCleanup(replica.close)
        binding = {"child_id": "child", "book_id": "book", "edition_id": "edition",
                   "pack_revision": 1, "profile_id": "profile", "pack_id": "pack"}
        def grant(key, **source):
            return {"kind": "grant", "id": key, "value": {"binding": dict(binding, **source),
                    "expiresAtMs": 5000, "knowledge": []}}
        def apply(old, new, changes):
            replica.apply({"version": 1, "scope": "device", "mode": "delta", "fromCursor": old,
                           "nextCursor": new, "changes": changes})
        apply(None, "1", [grant("new"), grant("family", family_delivery_id="delivery")])
        for i in range(105):
            store.enqueue(f"old-{i}", "child", "book", "edition", "segment", "question",
                upload_context={"profile_id": "profile", "pack_id": "pack", "local_grant_id": "old"})
        store.enqueue("legacy", "child", "book", "edition", "segment", "question",
                      upload_context={"profile_id": "profile", "pack_id": "pack"})
        store.enqueue("valid", "child", "book", "edition", "segment", "question",
            upload_context={"profile_id": "profile", "pack_id": "pack", "local_grant_id": "family",
                            "family_delivery_id": "delivery"})
        store.enqueue("wrong-source", "child", "book", "edition", "segment", "question",
            upload_context={"profile_id": "profile", "pack_id": "pack", "local_grant_id": "family"})
        sent = []
        def transport(method, url, headers, body, timeout):
            sent.append(json.loads(body))
            return FakeResponse(body=json.dumps({"question_id": "q", "created": True}))
        client = QuestionSyncClient("https://example.invalid", lambda: "token", transport=transport)
        access = ReplicaReaderAccess(replica, clock=lambda: 1)
        self.assertEqual(sync_authorized_questions(store, access, client, limit=1), (1, 107))
        self.assertEqual([q["source_event_id"] for q in sent], ["valid"])
        self.assertEqual(sent[0]["delivery_id"], "delivery")
        apply("1", "2", [{"kind": "grant", "id": "family", "value": None}])
        self.assertEqual(sync_authorized_questions(store, access, client), (0, 107))
        self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
