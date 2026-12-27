"""Sentence-follow waits, retries and rejects stale recognition."""

import unittest
from contextlib import closing
from pathlib import Path
import tempfile

from device.reader.session.sentence_follow import SentenceFollow
from test_reading_question_flow import FakeReader, OfflineReader, PackInstaller, build_pack_zip, make_pcm_and_wav, segment


class FollowReader(FakeReader):
    def __init__(self):
        super().__init__()
        self._manifest = {"segments": [{"segmentId": "seg-1", "text": "纸船漂向荷叶。"},
                                       {"segmentId": "seg-2", "text": "小禾捞起纸船。"}]}
        self._segment_id = "seg-1"
        self.is_finished = False
        self.calls = 0

    def step(self):
        self.calls += 1
        self.is_finished = True
        return 20

    def go_next(self):
        if self._segment_id == "seg-2":
            return False
        self._segment_id = "seg-2"
        self.is_finished = False
        return True


class FollowTests(unittest.TestCase):
    def setUp(self):
        self.reader = FollowReader()
        self.now = 0
        self.follow = SentenceFollow(self.reader, timeout=5, clock=lambda: self.now)

    def test_wait_retry_match_and_skip(self):
        self.assertEqual(self.follow.step(), 20)
        first = self.follow.prompt
        self.assertEqual(self.follow.step(), 0)
        self.assertEqual(self.follow.submit(first, "不记得"), "retry")
        self.assertEqual(self.follow.submit(first, "纸船漂向荷叶", confidence=0.9), "matched")
        self.assertEqual(self.follow.submit(first, "纸船漂向荷叶"), "stale")
        self.assertEqual(self.follow.step(), 20)
        self.assertTrue(self.follow.skip(self.follow.prompt))
        self.assertEqual(self.follow.step(), 0)
        self.assertTrue(self.follow.finished)
        self.assertEqual(self.reader.calls, 2)

    def test_timeout_and_identity_switch(self):
        self.follow.step()
        first = self.follow.prompt
        self.now = 5
        self.assertTrue(self.follow.poll())
        self.assertEqual(self.follow.submit(first, "纸船漂向荷叶"), "stale")
        self.follow.step()
        second = self.follow.prompt
        self.reader.switch_child()
        self.assertEqual(self.follow.submit(second, "小禾捞起纸船"), "stale")
        self.assertTrue(self.follow.finished)

    def test_reject_unaligned_audio(self):
        self.reader._manifest["segments"][0]["text"] = "纸船来了。小禾笑了。"
        with self.assertRaises(ValueError):
            SentenceFollow(self.reader)

    def test_real_offline_reader_boundaries_do_not_count_waiting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "library"
            library.mkdir()
            _, wav = make_pcm_and_wav(frames=1000, rate=1000)
            pack = build_pack_zip(root, book_id="book-1", edition_id="ed-1", revision=3,
                assets=[("audio/book.wav", wav, 1000)], segments=[
                    segment("seg-1", asset="audio/book.wav", start_ms=0, end_ms=400, text="纸船来了。"),
                    segment("seg-2", asset="audio/book.wav", start_ms=400, end_ms=800, text="小禾笑了。")])
            PackInstaller(library).install(pack)
            with closing(OfflineReader(library_root=library, book_id="book-1", edition_id="ed-1",
                    pack_revision=3, child_id="child-1", session_id="session-1",
                    sqlite_path=root / "progress.sqlite3", sink=lambda data: None)) as reader:
                follow = SentenceFollow(reader)
                while follow.prompt is None:
                    self.assertGreater(follow.step(), 0)
                before = reader.coverage
                self.assertEqual(follow.step(), 0)
                self.assertEqual(reader.coverage, before)
                self.assertEqual(follow.submit(follow.prompt, "纸船来了", confidence=0.9), "matched")
                while follow.prompt is None:
                    self.assertGreater(follow.step(), 0)
                self.assertTrue(follow.skip(follow.prompt))
                self.assertEqual(follow.step(), 0)
                self.assertTrue(follow.finished)
