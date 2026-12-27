"""Integration of spoken turns with evidence retrieval and pending storage."""

from contextlib import closing
from pathlib import Path
import struct
import tempfile
import unittest

from test_reading_question_flow import (
    FakeReader, KNOWLEDGE, OfflineReader, PackInstaller, build_pack_zip,
    make_binding, make_pcm_and_wav, segment,
)
from device.reader.dialogue.evidence import RetrievalStatus
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_answer_player import MissingPreparedAnswer
from device.reader.dialogue.question_flow import QuestionFlowStateError, UploadBindingMismatchError
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.speech.endpoint import EndpointConfig, SpeechEndpoint


def frames(value, count):
    return struct.pack("<h", value) * 320 * count


def endpoint():
    return SpeechEndpoint(EndpointConfig(rms_threshold=300, preroll_ms=40,
        min_voice_ms=60, silence_ms=80, wait_ms=400, max_speech_ms=400))


class Reader(FakeReader):
    is_question_active = False

    def __init__(self):
        super().__init__()
        self.is_playing, self.is_paused = True, False

    def pause(self):
        self.is_playing, self.is_paused = False, True

    def resume(self):
        self.is_playing, self.is_paused = True, False


class Recognizer:
    def __init__(self, text):
        self.text = text

    def start(self): pass
    def feed(self, pcm): return "candidate"
    def finish(self): return self.text
    def cancel(self): pass


class Microphone:
    def __init__(self, data=None, action=None):
        self.data = data if data is not None else frames(1000, 3) + frames(0, 4)
        self.action = action
        self.opened = False

    def chunks(self, *, cancel=None):
        self.opened = True
        if self.action:
            self.action()
        yield self.data


class SpokenQuestionTests(unittest.TestCase):
    def setUp(self):
        self.reader = Reader()
        self.store = PendingQuestionStore(":memory:")
        self.addCleanup(self.store.close)

    def ask(self, text, mic=None, **overrides):
        kwargs = dict(event_id="spoken-1", pending_store=self.store,
                      upload_binding=make_binding(), knowledge_entries=KNOWLEDGE,
                      endpoint_factory=endpoint)
        kwargs.update(overrides)
        return handle_spoken_question(self.reader, Recognizer(text), mic or Microphone(), **kwargs)

    def test_hit_and_pending_use_existing_flow(self):
        hit = self.ask("What color is the apple?")
        self.assertEqual(hit.flow.status, RetrievalStatus.ANSWERED)
        self.assertEqual(hit.flow.answer, "The apple is red.")
        miss = self.ask("Where is the moon?", event_id="spoken-2")
        self.assertEqual(miss.flow.status, RetrievalStatus.PENDING)
        self.assertEqual(self.store.get("spoken-2").child_id, "child-1")
        self.assertTrue(self.reader.is_playing)

    def test_no_speech_and_limit_never_enqueue(self):
        for data in (frames(0, 20), frames(1000, 20)):
            result = self.ask("Where is the moon?", Microphone(data))
            self.assertIsNone(result.flow)
            self.assertIsNone(self.store.get("spoken-1"))

    def test_changed_segment_or_child_rejects_late_result(self):
        for field, value in (("_segment_id", "seg-2"), ("_child_id", "child-2")):
            with self.subTest(field=field):
                self.reader = Reader()
                mic = Microphone(action=lambda: setattr(self.reader, field, value))
                with self.assertRaises(QuestionFlowStateError):
                    self.ask("Where is the moon?", mic)
                self.assertIsNone(self.store.get("spoken-1"))
                self.assertFalse(self.reader.is_playing)

    def test_invalid_binding_and_scheduled_question_do_not_open_mic(self):
        mic = Microphone()
        with self.assertRaises(UploadBindingMismatchError):
            self.ask("question", mic, upload_binding=make_binding(child_id="other"))
        self.reader.is_question_active = True
        with self.assertRaises(QuestionFlowStateError):
            self.ask("question", mic)
        self.assertFalse(mic.opened)

    def test_answer_playback_holds_body_until_drained(self):
        calls = []
        def play(flow):
            calls.append(flow.answer)
            self.assertTrue(self.reader.is_paused)
            self.assertFalse(self.reader.is_playing)
        result = self.ask("What color is the apple?", play_answer=play)
        self.assertEqual(result.playback_status, "played")
        self.assertEqual(calls, [result.flow.answer])
        self.assertTrue(self.reader.is_playing)
        self.ask("Where is the moon?", event_id="missing", play_answer=play)
        self.assertEqual(len(calls), 1)

    def test_missing_audio_resumes_without_claiming_playback(self):
        def missing(flow):
            self.assertTrue(self.reader.is_paused)
            raise MissingPreparedAnswer("no matching recording")
        result = self.ask("What color is the apple?", play_answer=missing)
        self.assertTrue(result.flow.is_answered)
        self.assertEqual(result.playback_status, "unavailable")
        self.assertTrue(self.reader.is_playing)

    def test_answer_failure_restores_and_switch_does_not_resume(self):
        def fail(flow):
            raise RuntimeError("audio failed")
        with self.assertRaisesRegex(RuntimeError, "audio failed"):
            self.ask("What color is the apple?", play_answer=fail)
        self.assertTrue(self.reader.is_playing)
        def switch(flow):
            self.reader._child_id = "other"
        with self.assertRaises(QuestionFlowStateError):
            self.ask("What color is the apple?", play_answer=switch)
        self.assertTrue(self.reader.is_paused)

    def test_originally_paused_remains_paused_after_answer(self):
        self.reader.pause()
        self.ask("What color is the apple?", play_answer=lambda flow: self.assertTrue(self.reader.is_paused))
        self.assertTrue(self.reader.is_paused)

    def test_async_playback_is_rejected_and_body_restored(self):
        async def play(flow):
            pass
        with self.assertRaisesRegex(TypeError, "synchronously"):
            self.ask("What color is the apple?", play_answer=play)
        self.assertTrue(self.reader.is_playing)

    def test_real_offline_reader_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "library"
            library.mkdir()
            _, wav = make_pcm_and_wav(frames=1000, rate=1000)
            pack = build_pack_zip(root, book_id="book-1", edition_id="ed-1", revision=3,
                assets=[("audio/book.wav", wav, 1000)], segments=[segment("seg-1",
                    asset="audio/book.wav", start_ms=0, end_ms=400,
                    text="Apple is red. Bananas are yellow.")])
            PackInstaller(library).install(pack)
            with closing(OfflineReader(library_root=library, book_id="book-1", edition_id="ed-1",
                pack_revision=3, child_id="child-1", session_id="session-1",
                sqlite_path=root / "progress.sqlite3", sink=lambda data: None)) as reader:
                self.assertTrue(reader.is_playing)
                result = reader.handle_spoken_question(Recognizer("What color is the apple?"), Microphone(),
                    event_id="real-reader", pending_store=self.store, upload_binding=make_binding(),
                    knowledge_entries=KNOWLEDGE, endpoint_factory=endpoint)
                self.assertEqual(result.flow.status, RetrievalStatus.ANSWERED)
                self.assertTrue(reader.is_playing)


if __name__ == "__main__":
    unittest.main()
