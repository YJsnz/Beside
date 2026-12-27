from types import SimpleNamespace
import unittest

from device.reader.planner.voice_access import VoiceAccess, VoiceFallbackReader, VoiceScope
from device.reader.sync.replica import SyncReplica
from test_sync_replica import page, change


class Reader:
    def __init__(self, voice, edition):
        self.child_id, self.book_id, self.edition_id, self.pack_revision = "child", "book", edition, 1
        self.installed_pack = SimpleNamespace(manifest={"narrationId": voice})
        self.segment_ids = ("a", "b")
        self.current_segment_id = "a"
        self.awaiting_choice = self.is_exited = self.closed = False
        self.steps = 0

    def step(self):
        self.steps += 1
        return 1

    def finish(self):
        self.is_exited = True

    def close(self):
        self.closed = True

    def start_over(self):
        self.current_segment_id = "a"

    def go_next(self):
        if self.current_segment_id == "a":
            self.current_segment_id = "b"
            return True
        return False


class VoiceAccessTests(unittest.TestCase):
    def setUp(self):
        self.replica = SyncReplica(":memory:", scope="binding-1")
        self.scope = VoiceScope("child", "book", "custom-ed", 1, "personal")
        self.online = True
        self.access = VoiceAccess(self.replica, lambda: self.online, clock=lambda: 10)
        self.replica.apply(page(None, "c1", [change("permission", self.scope.key,
            {"scope": self.scope.key, "enabled": True, "expiresAt": 20})]))

    def tearDown(self):
        self.replica.close()

    def test_revocation_switches_at_same_segment_without_more_custom_output(self):
        custom = Reader("personal", "custom-ed")
        ordinary = Reader("ordinary", "base-ed")
        reader = VoiceFallbackReader(self.access, self.scope, custom_factory=lambda: custom,
                                     ordinary_factory=lambda: ordinary)
        custom.current_segment_id = "b"
        reader.step()
        self.replica.apply(page("c1", "c2", [change("permission", self.scope.key, None)]))
        reader.step()
        self.assertTrue(custom.closed)
        self.assertEqual(custom.steps, 1)
        self.assertEqual(ordinary.current_segment_id, "b")
        self.assertEqual(ordinary.steps, 1)
        reader.close()

    def test_offline_and_expired_grants_use_only_ordinary(self):
        self.online = False
        self.assertFalse(self.access.allowed(self.scope))
        ordinary = Reader("ordinary", "base-ed")
        reader = VoiceFallbackReader(self.access, self.scope,
            custom_factory=lambda: self.fail("custom must not open"), ordinary_factory=lambda: ordinary)
        reader.step()
        reader.close()
        self.online = True
        self.access.clock = lambda: 20
        self.assertFalse(self.access.allowed(self.scope))

    def test_wrong_voice_is_rejected(self):
        wrong = Reader("other", "custom-ed")
        with self.assertRaises(ValueError):
            VoiceFallbackReader(self.access, self.scope, custom_factory=lambda: wrong,
                                ordinary_factory=lambda: Reader("ordinary", "base-ed"))
        self.assertTrue(wrong.closed)
