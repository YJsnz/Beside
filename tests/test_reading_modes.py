"""Mode changes and question interruptions preserve the reading position."""

import unittest
from contextlib import closing
from pathlib import Path
import tempfile

from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import QuestionFlowStateError
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.session.reading_modes import ReadingModes
from test_spoken_question import Reader, Recognizer, Microphone, endpoint, make_binding
from test_reading_question_flow import KNOWLEDGE, OfflineReader, PackInstaller, build_pack_zip, make_pcm_and_wav, segment


class ModeReader(Reader):
    def __init__(self):
        super().__init__()
        self._manifest = {"bookId": "book-1", "editionId": "ed-1", "packRevision": 3,
            "segments": [{"segmentId": "seg-1", "text": "Apple is red."},
                         {"segmentId": "seg-2", "text": "The sky is blue."}]}
        self.is_finished = False
        self.steps = 0

    def step(self):
        if not self.is_playing or self.is_finished:
            return 0
        self.steps += 1
        self.is_finished = True
        self.is_playing = False
        return 20

    def go_next(self):
        if self._segment_id == "seg-2":
            return False
        self._segment_id = "seg-2"
        self.is_finished = False
        self.is_playing = True
        return True


class ModeTests(unittest.TestCase):
    def setUp(self):
        self.reader = ModeReader()
        self.cancelled = []
        self.now = 0
        self.modes = ReadingModes(self.reader, clock=lambda: self.now,
                                  cancel_capture=lambda: self.cancelled.append(True))

    def test_switch_at_boundary_discards_old_prompt(self):
        self.modes.set_mode("follow")
        self.modes.step()
        old = self.modes.prompt
        self.assertIsNotNone(old)
        self.modes.set_mode("listen")
        self.assertEqual(self.modes.submit_follow(old, "Apple is red"), "stale")
        self.assertEqual(self.modes.step(), 20)
        self.assertEqual(self.reader.current_segment_id, "seg-2")
        self.assertEqual(self.modes.step(), 0)
        self.assertTrue(self.modes.finished)
        self.assertEqual(len(self.cancelled), 2)

    def test_question_during_follow_wait_and_mode_change_invalidate(self):
        self.modes.set_mode("follow")
        self.modes.step()
        old = self.modes.prompt
        store = PendingQuestionStore(":memory:")
        self.addCleanup(store.close)
        def play(flow):
            self.assertTrue(self.modes.is_paused)
            self.now += 12
        result = handle_spoken_question(self.modes, Recognizer("What color is the apple?"), Microphone(),
            event_id="q1", pending_store=store, upload_binding=make_binding(), knowledge_entries=KNOWLEDGE,
            endpoint_factory=endpoint, play_answer=play)
        self.assertTrue(result.flow.is_answered)
        self.assertIsNot(old, self.modes.prompt)
        self.assertGreater(self.modes.prompt.deadline, self.now)
        self.assertEqual(self.modes.submit_follow(old, "Apple is red"), "stale")
        self.assertEqual(self.modes.submit_follow(self.modes.prompt, "Apple is red", confidence=0.9), "matched")

    def test_switch_during_answer_does_not_resume_old_turn(self):
        store = PendingQuestionStore(":memory:")
        self.addCleanup(store.close)
        with self.assertRaises(QuestionFlowStateError):
            handle_spoken_question(self.modes, Recognizer("What color is the apple?"), Microphone(),
                event_id="q2", pending_store=store, upload_binding=make_binding(), knowledge_entries=KNOWLEDGE,
                endpoint_factory=endpoint, play_answer=lambda flow: self.modes.set_mode("follow"))
        self.assertEqual(self.modes.mode, "follow")

    def test_real_reader_switch_preserves_source_coverage(self):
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
                modes = ReadingModes(reader, mode="follow")
                while modes.prompt is None:
                    self.assertGreater(modes.step(), 0)
                before = reader.coverage
                modes.set_mode("listen")
                self.assertEqual(reader.coverage, before)
                self.assertGreater(modes.step(), 0)
                self.assertEqual(reader.current_segment_id, "seg-2")
                self.assertIn("seg-1", reader.coverage)
