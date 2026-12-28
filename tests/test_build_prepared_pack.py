"""Validate packaging using explicitly synthetic test fixtures, never voice claims."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock
import zipfile

from content.storypack.compiler.build_prepared_pack import build_prepared_pack
from content.storypack.compiler.build_sample import BuildError
from device.reader.dialogue.prepared_pack import load_prepared_answers
from device.reader.dialogue.prepared_voice import make_prepared_answer_player
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from lab.voice.child_story import prepare_child_story

ROOT = Path(__file__).resolve().parents[1]
PLANS = ROOT / "lab/voice/plans"
FIXTURES = ROOT / "content/storypack/compiler/resources/audio"


class BuildPreparedPackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.resources = self.root / "resources"
        audio = self.resources / "audio"
        (audio / "answers").mkdir(parents=True)
        self.script = json.loads((PLANS / "pond-child-story.json").read_text(encoding="utf-8"))
        self.plan = json.loads((PLANS / "pond-child-answers.json").read_text(encoding="utf-8"))
        # Existing sample WAVs are structural fixtures only, with a distinct test voice ID.
        self.script["narrationId"] = self.plan["voiceId"] = "test-voice"
        for number in range(1, 4):
            source = FIXTURES / f"seg-{number:03}.wav"
            shutil.copyfile(source, audio / source.name)
            shutil.copyfile(source, audio / "answers" / f"answer-{number:03}.wav")
        self.script_path = self.root / "story.json"
        self.plan_path = self.root / "answers.json"
        self.output = self.root / "pack.zip"

    def build(self, output=None, **options):
        self.script_path.write_text(json.dumps(self.script, ensure_ascii=False), encoding="utf-8")
        self.plan_path.write_text(json.dumps(self.plan, ensure_ascii=False), encoding="utf-8")
        args = {"voice_id": "test-voice", "review_reference": "test-review"}
        args.update(options)
        build_prepared_pack(self.script_path, self.plan_path, self.resources,
                            output or self.output, **args)

    def test_deterministic_install_and_load(self):
        self.build()
        second = self.root / "second.zip"
        self.build(second)
        self.assertEqual(self.output.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(self.output) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["rights"]["reviewReference"], "test-review")
            self.assertEqual(len(manifest["segments"]), 3)
        pack = PackInstaller(self.root / "library").install(self.output)
        answers = load_prepared_answers(pack, voice_id="test-voice")
        self.assertEqual([a.segment_id for a in answers],
                         ["seg-001", "seg-002", "seg-003", "seg-002", "seg-003", "seg-003"])
        self.assertEqual(answers[3].text, self.plan["entries"][1]["text"])
        rate, channels, knowledge = prepare_child_story(pack, self.plan_path, "test-voice")
        self.assertEqual((rate, channels), (22050, 1))
        self.assertEqual([e["segmentId"] for e in knowledge("seg-001")], ["seg-001"])
        self.assertEqual(len(knowledge("seg-003")), 3)
        with self.assertRaises(ValueError):
            prepare_child_story(pack, self.plan_path, "other-voice")

    def test_identity_and_review_required(self):
        for options in ({"voice_id": "other"}, {"review_reference": " "}):
            with self.subTest(options=options), self.assertRaises(BuildError):
                self.build(**options)
        self.plan["packRevision"] = True
        with self.assertRaises(BuildError):
            self.build()
        self.assertFalse(self.output.exists())

    def test_previous_page_question_plays_matching_recording(self):
        self.build()
        pack = PackInstaller(self.root / "library").install(self.output)
        _, _, knowledge = prepare_child_story(pack, self.plan_path, "test-voice")
        with OfflineReader(library_root=self.root / "library", book_id=pack.book_id,
                edition_id=pack.edition_id, pack_revision=1, child_id="test-child", session_id="test-session",
                sqlite_path=self.root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
            reader.go_next()
            reader.go_next()
            pending = PendingQuestionStore(":memory:")
            try:
                result = reader.handle_reading_question(event_id="test-question", question="纸船漂向哪里",
                    pending_store=pending, upload_binding=UploadBinding("test-child", pack.book_id, pack.edition_id,
                        1, "test-profile", "test-pack"), knowledge_entries=knowledge("seg-003"))
                self.assertTrue(result.is_answered)
                self.assertEqual(result.answer, self.plan["entries"][1]["text"])
                output = Mock()
                make_prepared_answer_player(reader, voice_id="test-voice", output_factory=Mock(return_value=output))(result)
                output.write.assert_called()
                output.close.assert_called_once()
            finally:
                pending.close()

    def test_confirmed_live_transcript_plays_matching_recording(self):
        self.build()
        pack = PackInstaller(self.root / "library").install(self.output)
        _, _, knowledge = prepare_child_story(pack, self.plan_path, "test-voice")
        with OfflineReader(library_root=self.root / "library", book_id=pack.book_id,
                edition_id=pack.edition_id, pack_revision=1, child_id="test-child", session_id="test-session",
                sqlite_path=self.root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
            early = PendingQuestionStore(":memory:")
            try:
                result = reader.handle_reading_question(event_id="early", question="纸船票向哪里",
                    pending_store=early, upload_binding=UploadBinding("test-child", pack.book_id, pack.edition_id,
                        1, "test-profile", "test-pack"), knowledge_entries=knowledge("seg-001"), spoken=True)
                self.assertFalse(result.is_answered)
            finally:
                early.close()
            for _ in range(2):
                while reader.is_playing:
                    reader.step()
                self.assertTrue(reader.go_next())
            pending = PendingQuestionStore(":memory:")
            try:
                for i, question in enumerate(("小船票上哪里", "只船挑向哪里", "纸船票向哪里")):
                    result = reader.handle_reading_question(event_id=f"live-transcript-{i}", question=question,
                        pending_store=pending, upload_binding=UploadBinding("test-child", pack.book_id, pack.edition_id,
                            1, "test-profile", "test-pack"), knowledge_entries=knowledge("seg-003"), spoken=True)
                    self.assertTrue(result.is_answered)
                    self.assertEqual(result.answer, self.plan["entries"][1]["text"])
                    output = Mock()
                    make_prepared_answer_player(reader, voice_id="test-voice", output_factory=Mock(return_value=output))(result)
                    output.write.assert_called()
            finally:
                pending.close()

    def test_invalid_entries_rejected(self):
        original = json.dumps(self.plan)
        for field, value in (("segmentId", "missing"), ("quote", "没有这句话"),
                             ("audio", "../escape.wav"), ("audio", "seg-001.wav"),
                             ("questions", ["", "问题"]), ("text", " ")):
            self.plan = json.loads(original)
            self.plan["entries"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(BuildError):
                self.build()
            self.assertFalse(self.output.exists())
        self.plan = json.loads(original)
        self.plan["entries"].append(self.plan["entries"][0].copy())
        with self.assertRaises(BuildError):
            self.build()

    def test_missing_and_corrupt_audio_rejected(self):
        path = self.resources / "audio/answers/answer-001.wav"
        path.unlink()
        with self.assertRaises(BuildError):
            self.build()
        path.write_bytes(b"not a WAV")
        with self.assertRaises(BuildError):
            self.build()
        self.assertFalse(self.output.exists())

    def test_existing_output_preserved(self):
        self.output.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            self.build()
        self.assertEqual(self.output.read_bytes(), b"existing")


if __name__ == "__main__":
    unittest.main()
