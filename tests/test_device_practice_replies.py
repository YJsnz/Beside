import io
import sqlite3
import tempfile
import unittest
import wave
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from device.reader.sync.practice_replies import IdlePracticeReplies, decode_clip


class Immediate:
    def submit(self, fn, *args):
        f = Future()
        try:
            f.set_result(fn(*args))
        except Exception as exc:
            f.set_exception(exc)
        return f

    def shutdown(self, **kwargs):
        pass


class PracticeReplyDeviceTests(unittest.TestCase):
    def test_clip_validation_and_receipt_recovery(self):
        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\0\0" * 160)
        self.assertEqual(len(decode_clip(out.getvalue())), 320)
        for invalid in (b"bad", out.getvalue()[:-1]):
            with self.assertRaises(ValueError):
                decode_clip(invalid)
        grants = [SimpleNamespace(binding=SimpleNamespace(child_id="child", profile_id="profile"))]
        access = SimpleNamespace(grants=lambda: grants)
        class Client:
            def __init__(self):
                self.acks = []
            def prepare(self, profile, excluded):
                return None if "reply" in excluded else ("reply", b"pcm")
            def acknowledge(self, profile, rid, outcome):
                self.acks.append((profile, rid, outcome))
                return True
        client, played = Client(), []
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "receipts.sqlite3"
            worker = IdlePracticeReplies(path, "scope", access, client, played.append, executor=Immediate())
            worker.tick("child", idle=True)
            self.assertEqual(worker.tick("child", idle=True), 1)
            self.assertEqual(played, [b"pcm"])
            worker.tick("child", idle=True)
            worker.tick("child", idle=True)
            self.assertEqual(client.acks, [("profile", "reply", "played")])
            worker.close()
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("INSERT INTO replies(scope,profile,id,outcome) VALUES ('scope','profile','crash','started')")
            worker = IdlePracticeReplies(path, "scope", access, client, played.append, executor=Immediate())
            worker.tick("child", idle=True)
            worker.tick("child", idle=True)
            self.assertIn(("profile", "crash", "interrupted"), client.acks)
            self.assertEqual(played, [b"pcm"])
            worker.close()

    def test_child_switch_discards_prepared_audio(self):
        grants = [SimpleNamespace(binding=SimpleNamespace(child_id="child", profile_id="profile"))]
        access = SimpleNamespace(grants=lambda: grants)
        client = SimpleNamespace(prepare=lambda *_: ("reply", b"pcm"), acknowledge=lambda *_: True)
        played = []
        with tempfile.TemporaryDirectory() as temp:
            worker = IdlePracticeReplies(Path(temp) / "r.sqlite3", "scope", access, client, played.append,
                                         executor=Immediate())
            worker.tick("child", idle=True)
            grants.clear()
            self.assertEqual(worker.tick("other", idle=True), 0)
            self.assertEqual(played, [])
            worker.close()
