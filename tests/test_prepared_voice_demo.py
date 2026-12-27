"""Exercise the approved-reference demo through the actual offline reader."""

from contextlib import closing
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import wave
import zipfile

from lab.voice.build_prepared_demo import (
    ANSWER, ANSWER_START_FRAME, BOOK_ID, EDITION_ID, REFERENCE, TEXT, VOICE_ID, build_demo,
)
from lab.voice.loop_check import approved_knowledge
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_answer_player import PreparedAnswerError
from device.reader.dialogue.prepared_pack import load_prepared_answers
from device.reader.dialogue.prepared_voice import DEFAULT_PREPARED_VOICE_ID, make_prepared_answer_player
from device.reader.dialogue.question_flow import QuestionFlowStateError, UploadBinding
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from device.reader.speech.endpoint import EndpointConfig, SpeechEndpoint


class DemoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.zip = build_demo(self.root / "demo.zip")
        self.pack = PackInstaller(self.root / "library").install(self.zip)

    def test_reference_and_continuous_excerpt(self):
        self.assertEqual(DEFAULT_PREPARED_VOICE_ID, VOICE_ID)
        with zipfile.ZipFile(self.zip) as archive:
            raw = archive.read("audio/body.wav")
            self.assertEqual(raw, (REFERENCE / "approved-storyteller.wav").read_bytes())
            self.assertEqual(self.pack.manifest["segments"][0]["text"], TEXT)
            with wave.open(io.BytesIO(raw), "rb") as source:
                source.setpos(ANSWER_START_FRAME)
                expected = source.readframes(source.getnframes())
            with wave.open(io.BytesIO(archive.read("audio/answers/answer-001.wav")), "rb") as answer:
                self.assertEqual((answer.getframerate(), answer.getnchannels()), (48000, 2))
                self.assertEqual(answer.readframes(answer.getnframes()), expected)
        with self.assertRaises(FileExistsError):
            build_demo(self.zip)

    def test_spoken_answer_pauses_and_resumes_real_reader(self):
        records = load_prepared_answers(self.pack, voice_id=VOICE_ID)
        self.assertEqual(records[0].text, ANSWER)
        body = lambda data: len(data)
        answer_output = Mock()
        answer_output.write.side_effect = lambda data: len(data)
        recognizer = Mock()
        recognizer.finish.return_value = "小船在哪里"
        microphone = Mock()
        microphone.chunks.return_value = (chunk for chunk in
            [b"\xe8\x03" * 320 * 3 + b"\x00\x00" * 320 * 4])
        endpoint = lambda: SpeechEndpoint(EndpointConfig(rms_threshold=300, preroll_ms=40,
            min_voice_ms=60, silence_ms=80, wait_ms=400, max_speech_ms=400))
        knowledge = [{"id": "boat-location", "segmentId": "seg-001",
                      "questions": ["小船在哪里"], "answer": ANSWER,
                      "quote": "小船在河面上轻轻摇"}]
        binding = UploadBinding("demo-child", BOOK_ID, EDITION_ID, 1, "demo-profile", "demo-pack")
        with closing(PendingQuestionStore(":memory:")) as pending:
            with OfflineReader(library_root=self.root / "library", book_id=BOOK_ID, edition_id=EDITION_ID,
                    pack_revision=1, child_id="demo-child", session_id="demo-session",
                    sqlite_path=self.root / "progress.sqlite3", sink=body) as reader:
                reader.step()
                before = reader.position_frames
                def write_answer(data):
                    self.assertTrue(reader.is_paused)
                    return len(data)
                answer_output.write.side_effect = write_answer
                player = make_prepared_answer_player(reader, output_factory=Mock(return_value=answer_output))
                result = reader.handle_spoken_question(recognizer, microphone, event_id="demo-question",
                    pending_store=pending, upload_binding=binding, knowledge_entries=knowledge,
                    endpoint_factory=endpoint, play_answer=player)
                self.assertTrue(result.flow.is_answered)
                self.assertTrue(reader.is_playing)
                self.assertEqual(reader.position_frames, before)
                answer_output.close.assert_called_once()
                reader.step()
                self.assertGreater(reader.position_frames, before)

    def test_factory_rejects_unselected_voice_and_changed_context(self):
        output = Mock()
        with OfflineReader(library_root=self.root / "library", book_id=BOOK_ID, edition_id=EDITION_ID,
                pack_revision=1, child_id="demo-child", session_id="demo-session",
                sqlite_path=self.root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
            with self.assertRaises(PreparedAnswerError):
                make_prepared_answer_player(reader, voice_id="other")
            player = make_prepared_answer_player(reader, output_factory=output)
            flow = SimpleNamespace(is_answered=True, answer=ANSWER, child_id="other-child",
                book_id=BOOK_ID, edition_id=EDITION_ID, pack_revision=1,
                session_id="demo-session", segment_id="seg-001")
            with self.assertRaises(QuestionFlowStateError):
                player(flow)
            output.assert_not_called()

    @unittest.skipUnless(os.environ.get("BESIDE_PREPARED_ALSA_NULL"), "K1 ALSA null check required")
    def test_factory_plays_through_alsa_null(self):
        with OfflineReader(library_root=self.root / "library", book_id=BOOK_ID, edition_id=EDITION_ID,
                pack_revision=1, child_id="demo-child", session_id="demo-session",
                sqlite_path=self.root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
            player = make_prepared_answer_player(reader, device="null")
            flow = SimpleNamespace(is_answered=True, answer=ANSWER, child_id="demo-child",
                book_id=BOOK_ID, edition_id=EDITION_ID, pack_revision=1,
                session_id="demo-session", segment_id="seg-001")
            player(flow)

    def test_observed_live_transcript_is_a_test_only_alias(self):
        binding = UploadBinding("demo-child", BOOK_ID, EDITION_ID, 1, "demo-profile", "demo-pack")
        with closing(PendingQuestionStore(":memory:")) as pending:
            with OfflineReader(library_root=self.root / "library", book_id=BOOK_ID, edition_id=EDITION_ID,
                    pack_revision=1, child_id="demo-child", session_id="demo-session",
                    sqlite_path=self.root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
                for i, question in enumerate(("小船在哪里", "老师说这种东西你知道吧小船在哪里")):
                    result = reader.handle_reading_question(event_id=f"alias-{i}", question=question,
                        pending_store=pending, upload_binding=binding, knowledge_entries=approved_knowledge())
                    self.assertTrue(result.is_answered)
                    self.assertEqual(result.answer, ANSWER)
                result = reader.handle_reading_question(event_id="unrelated", question="月亮在哪里",
                    pending_store=pending, upload_binding=binding, knowledge_entries=approved_knowledge())
                self.assertFalse(result.is_answered)
