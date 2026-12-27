import unittest
from unittest.mock import Mock

from device.reader.session.anonymous_replay import AnonymousReplay, ReplayGrant, ReplayScope


class AnonymousReplayTests(unittest.TestCase):
    def setUp(self):
        self.scope = ReplayScope("child", "book", "ed", "seg", "replay")
        self.grant = ReplayGrant(self.scope, "audio", "ordinary", 20)
        self.current = Mock(return_value=self.grant)
        self.load = Mock(return_value=("ordinary", [b"\x01\x00", b"\x02\x00"]))
        self.replay = AnonymousReplay(ordinary_voice_id="ordinary", current_grant=self.current,
                                      load_audio=self.load, clock=lambda: 10)

    def test_skip_never_requests_or_plays(self):
        write = Mock()
        self.assertEqual(self.replay.offer(self.scope, accepted=False, write=write), "skipped")
        self.current.assert_not_called()
        write.assert_not_called()

    def test_online_scope_and_voice_are_required(self):
        write = Mock()
        self.current.side_effect = OSError("offline")
        self.assertEqual(self.replay.offer(self.scope, accepted=True, write=write), "unavailable")
        self.current.side_effect = None
        self.load.return_value = ("personalized", [b"\x00\x00"])
        self.assertEqual(self.replay.offer(self.scope, accepted=True, write=write), "unavailable")
        self.current.return_value = ReplayGrant(self.scope, "audio", "ordinary", 10)
        self.assertEqual(self.replay.offer(self.scope, accepted=True, write=write), "unavailable")
        write.assert_not_called()

    def test_revocation_during_play_stops_remaining_audio(self):
        self.current.side_effect = [self.grant, self.grant, None]
        write = Mock()
        self.assertEqual(self.replay.offer(self.scope, accepted=True, write=write), "interrupted")
        write.assert_called_once_with(b"\x01\x00")

    def test_valid_replay(self):
        write = Mock()
        self.assertEqual(self.replay.offer(self.scope, accepted=True, write=write), "played")
        self.assertEqual(write.call_count, 2)
