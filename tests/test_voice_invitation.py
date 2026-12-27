import unittest
from unittest.mock import Mock

from device.reader.session.sharing_consent import ShareRequest, SharingConsent
from device.reader.session.voice_invitation import VoiceClip, VoiceInvitation


class InvitationTests(unittest.TestCase):
    def test_no_capture_without_both_permissions(self):
        granted = [True]
        gate = SharingConsent(lambda: ("child", "session"), lambda r: granted[0])
        flow = VoiceInvitation(gate)
        request = ShareRequest("child", "session", "voice", "family_voice")
        capture = Mock(return_value=VoiceClip(b"\x00\x00", 16000))
        self.assertIsNone(flow.record(request, confirm_child=lambda r: False, capture=capture))
        capture.assert_not_called()
        request = ShareRequest("child", "session", "voice-2", "family_voice")
        def revoke(r):
            granted[0] = False
            return True
        self.assertIsNone(flow.record(request, confirm_child=revoke, capture=capture))
        capture.assert_not_called()

    def test_capture_rechecked_after_recording(self):
        granted = [True]
        gate = SharingConsent(lambda: ("child", "session"), lambda r: granted[0])
        flow = VoiceInvitation(gate)
        request = ShareRequest("child", "session", "voice", "question_audio")
        def capture():
            granted[0] = False
            return VoiceClip(b"\x00\x00", 16000)
        self.assertIsNone(flow.record(request, confirm_child=lambda r: True, capture=capture))
        with self.assertRaises(ValueError):
            VoiceClip(b"\x00", 16000)
