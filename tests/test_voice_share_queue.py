import unittest
from unittest.mock import Mock

from device.reader.session.sharing_consent import ShareRequest, SharingConsent
from device.reader.session.voice_invitation import VoiceClip, VoiceInvitation
from device.reader.sync.voice_queue import VoiceShareQueue


class VoiceQueueTests(unittest.TestCase):
    def setUp(self):
        self.granted = True
        self.identity = ("child", "session")
        self.gate = SharingConsent(lambda: self.identity, lambda r: self.granted)
        self.queue = VoiceShareQueue(self.gate)
        self.request = ShareRequest("child", "session", "action", "question_audio")
        self.clip = VoiceInvitation(self.gate).record(
            self.request, confirm_child=lambda r: True, capture=lambda: VoiceClip(b"\x01\x00", 16000))

    def test_lost_ack_retries_same_key_without_duplicate_delivery(self):
        self.assertTrue(self.queue.enqueue(self.request, self.clip))
        self.assertTrue(self.queue.enqueue(self.request, self.clip))
        received = {}
        calls = []

        def send(request, clip, *, idempotency_key):
            calls.append(idempotency_key)
            received.setdefault(idempotency_key, clip)
            if len(calls) == 1:
                raise TimeoutError("ack lost")
            return idempotency_key

        self.assertEqual(self.queue.flush_once(send), {"action": "retry"})
        self.assertEqual(self.queue.flush_once(send), {"action": "delivered"})
        self.assertEqual(self.queue.flush_once(send), {})
        self.assertEqual(calls, ["action", "action"])
        self.assertEqual(len(received), 1)
        self.assertFalse(self.queue.enqueue(self.request, self.clip))

    def test_revocation_or_identity_change_prevents_retry(self):
        for change in ("permission", "identity", "consent"):
            with self.subTest(change=change):
                self.setUp()
                self.queue.enqueue(self.request, self.clip)
                failed = Mock(side_effect=TimeoutError())
                self.queue.flush_once(failed)
                if change == "permission":
                    self.granted = False
                elif change == "identity":
                    self.identity = ("other", "session")
                else:
                    self.gate.revoke(self.request)
                send = Mock()
                self.assertEqual(self.queue.flush_once(send), {"action": "denied"})
                send.assert_not_called()

    def test_bad_ack_and_errors_discard_clip(self):
        self.queue.enqueue(self.request, self.clip)
        self.assertEqual(self.queue.flush_once(lambda *a, **k: "other"), {"action": "invalid_ack"})
        self.assertEqual(self.queue.flush_once(Mock()), {})
        self.assertFalse(self.gate.allowed(self.request))

    def test_capacity_conflict_and_clear(self):
        self.queue.enqueue(self.request, self.clip)
        with self.assertRaises(ValueError):
            self.queue.enqueue(self.request, VoiceClip(b"\x02\x00", 16000))
        self.queue.clear()
        self.assertFalse(self.gate.allowed(self.request))
        self.assertEqual(self.queue.flush_once(Mock()), {})
        with self.assertRaises(ValueError):
            self.queue.enqueue(ShareRequest("child", "session", "idea", "idea"), self.clip)
