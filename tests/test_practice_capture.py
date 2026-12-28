"""Practice capture uses live consent and stores only derived metrics."""
import io
import json
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace as NS
import unittest
import wave

from device.reader.sync.practice_capture import (PracticeCaptureClient, PracticeOutbox,
    capture_authorized_clip, transcript_summary)


class Microphone:
    def __init__(self):
        self.opened = 0

    def chunks(self, *, cancel):
        self.opened += 1
        yield from ([b"\x00\x10" * 1600] * 8 + [b"\0\0" * 1600] * 10)


class Client:
    def __init__(self):
        self.item = dict(id="consent", sessionId="session", segmentId="s1", maxSeconds=2,
                         packId="pack", assignmentId="assignment", text="纸船漂向荷叶。")
        self.revoked = False
        self.uploaded = []
        self.summaries = []
        self.fail = False

    def consents(self, profile):
        return [] if self.revoked else [self.item]

    def upload(self, *args):
        self.uploaded.append(args)

    def summary(self, *args):
        if self.fail:
            raise OSError()
        self.summaries.append(args)


def grant():
    return NS(grant_id="grant", segment_ids=("s1",),
              binding=NS(child_id="child", profile_id="profile", pack_id="pack", assignment_id="assignment"))


class PracticeCaptureTests(unittest.TestCase):
    def test_text_metrics_are_explicitly_uncertain(self):
        result = transcript_summary("纸船漂向荷叶。", "纸船漂向荷叶", 4000)
        self.assertEqual(result["completion"], 1)
        self.assertEqual(result["charactersPerMinute"], 90)
        self.assertEqual(result["uncertainRanges"], [[0, 6]])
        with self.assertRaises(ValueError):
            transcript_summary("纸船", "", 100)

    def test_consent_scope_revocation_and_bounded_capture(self):
        client, mic, cancel = Client(), Microphone(), Event()
        calls = []
        self.assertFalse(capture_authorized_clip(client, [grant()], "other", "consent", mic, calls.append, cancel))
        self.assertEqual(mic.opened, 0)
        self.assertTrue(capture_authorized_clip(client, [grant()], "child", "consent", mic, calls.append, cancel))
        self.assertEqual(len(client.uploaded), 1)
        self.assertLessEqual(len(client.uploaded[0][2]), 64000)
        client.uploaded.clear()
        def revoke(text):
            client.revoked = True
        self.assertFalse(capture_authorized_clip(client, [grant()], "child", "consent", mic, revoke, cancel))
        self.assertEqual(client.uploaded, [])

    def test_outbox_retries_and_rechecks_grant_without_transcript(self):
        with tempfile.TemporaryDirectory() as d:
            box = PracticeOutbox(Path(d) / "outbox.db", "scope")
            client = Client()
            try:
                self.assertTrue(box.add(grant(), "session", "s1", transcript_summary("纸船", "纸船", 1000)))
                self.assertFalse(box.add(grant(), "session", "other", {}))
                self.assertEqual(box.flush(NS(grants=lambda: []), client), 0)
                client.fail = True
                self.assertEqual(box.flush(NS(grants=lambda: [grant()]), client), 0)
                client.fail = False
                self.assertEqual(box.flush(NS(grants=lambda: [grant()]), client), 1)
                self.assertEqual(box.flush(NS(grants=lambda: [grant()]), client), 0)
                self.assertNotIn("纸船", str(box.db.execute("SELECT payload FROM practice_outbox").fetchone()))
            finally:
                box.close()

    def test_wav_upload_is_canonical_and_bounded(self):
        client = object.__new__(PracticeCaptureClient)
        captured = []
        def put(path, data, kind):
            captured.append((path, data, kind))
            return {"stored": True}
        client._put = put
        client.upload("profile", "consent", b"\x01\x00" * 16000, 1)
        with wave.open(io.BytesIO(captured[0][1])) as wav:
            self.assertEqual((wav.getnchannels(), wav.getframerate(), wav.getnframes()), (1, 16000, 16000))
        with self.assertRaises(ValueError):
            client.upload("profile", "consent", b"\0\0" * 16001, 1)
