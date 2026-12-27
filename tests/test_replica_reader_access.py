from pathlib import Path
import tempfile
import unittest

from device.reader.runtime import BookAccess
from device.reader.sync.replica import SyncReplica
from device.reader.sync.reader_access import ReplicaReaderAccess
import test_reader_runtime
from test_spoken_question import Microphone, Recognizer, endpoint


def grant(expiry=2000, **changes):
    binding = dict(child_id="child", book_id="book", edition_id="edition", pack_revision=1,
                   profile_id="profile", pack_id="pack")
    binding.update(changes)
    return {"binding": binding, "expiresAtMs": expiry, "knowledge": []}


def page(previous, cursor, changes):
    return {"version": 1, "scope": "device", "mode": "delta", "fromCursor": previous,
            "nextCursor": cursor, "changes": [{"kind": "grant", "id": key, "value": value}
                                                for key, value in changes]}


class ReplicaAccessTests(unittest.TestCase):
    def test_external_revocation_expiry_and_local_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "replica.sqlite"
            reader = SyncReplica(path, scope="device")
            writer = SyncReplica(path, scope="device")
            try:
                now = [1.0]
                access = ReplicaReaderAccess(reader, clock=lambda: now[0])
                self.assertFalse(access.authorize_child("child"))
                writer.apply(page(None, "1", [("g", grant())]))
                self.assertTrue(access.authorize_child("child"))
                self.assertEqual(access.resolve_access("child", "book").binding.pack_id, "pack")
                now[0] = 2
                self.assertIsNone(access.resolve_access("child", "book"))
                now[0] = 1
                writer.apply(page("1", "2", [("g", None)]))
                self.assertFalse(access.authorize_child("child"))
                reader.apply(page("2", "3", [("g", grant())]))
                self.assertTrue(access.authorize_child("child"))
            finally:
                reader.close()
                writer.close()

    def test_invalid_or_ambiguous_grants_fail_closed(self):
        replica = SyncReplica(":memory:", scope="device")
        try:
            access = ReplicaReaderAccess(replica, clock=lambda: 1)
            replica.apply(page(None, "1", [("a", grant()), ("b", grant())]))
            self.assertFalse(access.authorize_child("child"))
            replica.apply(page("1", "2", [("b", None), ("a", {"binding": {}})]))
            self.assertIsNone(access.resolve_access("child", "book"))
        finally:
            replica.close()

    def test_changed_knowledge_during_capture_cannot_play_old_answer(self):
        fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        runtime = fixture.runtime
        runtime.scan(fixture.uids[0])
        runtime.step()
        binding = runtime.access.binding

        class ChangedRecognizer(Recognizer):
            def finish(self):
                runtime.resolve_access = lambda *_: BookAccess(binding, ())
                return super().finish()

        answers = []
        with self.assertRaisesRegex(RuntimeError, "reading session changed"):
            runtime.ask(ChangedRecognizer(fixture.sample["entries"][0]["questions"][0]), Microphone(),
                        event_id="changed", endpoint_factory=endpoint, play_answer=answers.append)
        self.assertEqual(answers, [])


if __name__ == "__main__":
    unittest.main()
