"""Check the complete pre-existing story and exact answer audio mapping."""

import json
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import wave
import zipfile

from lab.voice.pond_story import BOOK_ID, EDITION_ID, SCRIPT, VOICE_ID, build_pond_story, pond_knowledge
from device.reader.dialogue.prepared_pack import load_prepared_answers
from device.reader.dialogue.prepared_voice import make_prepared_answer_player
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader


class PondStoryTests(unittest.TestCase):
    def test_all_pages_and_answers_use_existing_audio(self):
        script = json.loads(SCRIPT.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = build_pond_story(root / "pond.zip")
            pack = PackInstaller(root / "library").install(package)
            records = load_prepared_answers(pack, voice_id=VOICE_ID)
            self.assertEqual(len(records), 6)
            self.assertEqual([r.text for r in records if r.segment_id == "seg-003"],
                             [s["text"] for s in script["segments"]])
            with zipfile.ZipFile(package) as archive:
                for record in records:
                    original = SCRIPT.parent / "resources" / record.audio_path
                    self.assertEqual(archive.read(record.audio_path), original.read_bytes())
                for segment in script["segments"]:
                    knowledge = pond_knowledge(segment["segmentId"])[0]
                    self.assertEqual(knowledge["answer"], segment["text"])
                    self.assertIn(knowledge["quote"], segment["text"])

    def test_reader_reaches_the_story_ending(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            PackInstaller(root / "library").install(build_pond_story(root / "pond.zip"))
            with OfflineReader(library_root=root / "library", book_id=BOOK_ID, edition_id=EDITION_ID,
                    pack_revision=1, child_id="test-child", session_id="test-session",
                    sqlite_path=root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
                seen = []
                while True:
                    if not reader.is_playing:
                        if reader.is_finished and reader.go_next():
                            continue
                        break
                    if not seen or seen[-1] != reader.current_segment_id:
                        seen.append(reader.current_segment_id)
                    reader.step()
                self.assertEqual(seen, ["seg-001", "seg-002", "seg-003"])

    def test_spoken_alias_can_answer_a_previous_page(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            PackInstaller(root / "library").install(build_pond_story(root / "pond.zip"))
            with OfflineReader(library_root=root / "library", book_id=BOOK_ID, edition_id=EDITION_ID,
                    pack_revision=1, child_id="test-child", session_id="test-session",
                    sqlite_path=root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
                reader.go_next()
                reader.go_next()
                pending = PendingQuestionStore(":memory:")
                try:
                    for i, question in enumerate(("飘向哪里", "纸船票在哪里", "船飘向哪里", "传飘下哪里")):
                        result = reader.handle_reading_question(event_id=f"previous-page-{i}", question=question,
                            pending_store=pending, upload_binding=UploadBinding("test-child", BOOK_ID, EDITION_ID, 1,
                                "test-profile", "test-pack"), knowledge_entries=pond_knowledge("seg-003"))
                        self.assertTrue(result.is_answered)
                        self.assertEqual(result.answer, json.loads(SCRIPT.read_text(encoding="utf-8"))["segments"][1]["text"])
                        output = Mock()
                        make_prepared_answer_player(reader, voice_id=VOICE_ID,
                            output_factory=Mock(return_value=output))(result)
                        output.close.assert_called_once()
                        actual = b"".join(call.args[0] for call in output.write.call_args_list)
                        with wave.open(io.BytesIO((SCRIPT.parent / "resources/audio/seg-002.wav").read_bytes()), "rb") as wav:
                            self.assertEqual(actual, wav.readframes(wav.getnframes()))
                finally:
                    pending.close()

    def test_future_page_is_not_available_to_questions(self):
        self.assertEqual([entry["segmentId"] for entry in pond_knowledge("seg-001")], ["seg-001"])
        self.assertEqual([entry["segmentId"] for entry in pond_knowledge("seg-002")], ["seg-002", "seg-001"])
