"""Post-reading family voice never captures on refusal and drops revoked work."""
from threading import Event
import unittest

from device.reader.sync.family_voice import FamilyVoiceSession, record_clip
from device.reader.session.voice_invitation import VoiceClip


class VoiceTests(unittest.TestCase):
    def test_consent_retry_revoke_and_switch(self):
        now = [0]
        owner = [("child", "session")]
        class Client:
            live = [{"id":"g1","purpose":"family_voice"}, {"id":"g2","purpose":"question_audio"}]
            fail = True
            sent = []
            def grants(self, profile): return list(self.live)
            def send(self, profile, gid, request, clip):
                if self.fail: raise OSError()
                self.sent.append((gid,request.action_id))
                return request.action_id
        client = Client()
        session = FamilyVoiceSession(client, lambda: owner[0], clock=lambda: now[0])
        captures = []
        def capture():
            captures.append(1)
            return VoiceClip(bytes(3200), 16000)
        self.assertEqual(session.offer("child","session","profile",lambda p: False,capture),0)
        self.assertEqual(captures,[])
        self.assertEqual(session.offer("child","session","profile",lambda p: p=="family_voice",capture),1)
        self.assertEqual(session.tick(),0)
        client.fail = False
        now[0] += 6
        client.live = []
        self.assertEqual(session.tick(),0)
        self.assertEqual(client.sent,[])
        client.live = [{"id":"g1","purpose":"family_voice"}]
        self.assertEqual(session.offer("child","session","profile",lambda p: True,capture),1)
        owner[0] = ("other","new")
        self.assertEqual(session.tick(),0)
        self.assertEqual(client.sent,[])
        owner[0] = ("child","session")
        self.assertEqual(session.offer("child","session","profile",lambda p: True,capture),1)
        self.assertEqual(session.tick(),1)
        self.assertEqual(len(client.sent),1)
        self.assertEqual(session.tick(),0)

    def test_bounded_capture_and_cancel(self):
        class Mic:
            def chunks(self, *, cancel):
                yield from ([b"\x00\x10"*1600]*8+[bytes(3200)]*10)
        clip = record_clip(Mic(), Event())
        self.assertIsInstance(clip, VoiceClip)
        self.assertLessEqual(len(clip.pcm), 320000)
        stop = Event()
        stop.set()
        self.assertIsNone(record_clip(Mic(), stop))
