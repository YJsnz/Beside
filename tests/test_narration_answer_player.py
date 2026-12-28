from contextlib import closing
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from content.storypack.compiler.build_prepared_pack import build_prepared_pack
from device.reader.dialogue.narration_answer_player import NarrationAnswerPlayer
from device.reader.dialogue.prepared_answer_player import MissingPreparedAnswer, PreparedAnswerError
from device.reader.dialogue.prepared_voice import make_hybrid_answer_player
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import UploadBinding, QuestionFlowStateError, handle_reading_question
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from lab.voice.prepare_full_story import prepare


class NarrationAnswerTests(unittest.TestCase):
    def test_prior_sentence_uses_body_audio_for_dynamic_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = prepare(root / "plan", rights_scope="internal test", expires_at="2035-12-31T23:59:59Z", mode="follow")
            resources = root / "audio"
            records = json.loads((plan / "recording-list.json").read_text(encoding="utf-8"))
            for index, item in enumerate(records, 1):
                path = resources / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                with wave.open(str(path), "wb") as wav:
                    wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    wav.writeframes(index.to_bytes(2, "little") * 1600)
            voice = "approved-storyteller-reference-v1"
            archive = root / "story.zip"
            build_prepared_pack(plan / "story.json", plan / "answers.json", resources, archive,
                                voice_id=voice, review_reference="synthetic-test")
            pack = PackInstaller(root / "library").install(archive)
            with OfflineReader(library_root=root / "library", book_id=pack.book_id, edition_id=pack.edition_id,
                    pack_revision=1, child_id="child", session_id="session", sqlite_path=root / "progress.db",
                    sink=lambda pcm: None, chunk_frames=1000) as reader:
                while reader.current_segment_id != "pond-2-s1":
                    if reader.is_finished:
                        self.assertTrue(reader.go_next())
                    else:
                        self.assertGreater(reader.step(), 0)
                knowledge = json.loads((plan / "knowledge.json").read_text(encoding="utf-8"))
                binding = UploadBinding("child", pack.book_id, pack.edition_id, 1, "profile", "pack")
                with closing(PendingQuestionStore(":memory:")) as store:
                    flow = handle_reading_question(reader, event_id="question", question=knowledge[0]["questions"][0],
                        pending_store=store, upload_binding=binding, knowledge_entries=knowledge)
                self.assertEqual(flow.matches[0].segment_id, "pond-1-s1")
                output = Mock()
                factory = Mock(return_value=output)
                with patch("device.reader.dialogue.prepared_voice.load_prepared_answers", return_value=()):
                    make_hybrid_answer_player(reader, output_factory=factory)(flow)
                from device.reader.dialogue.answer_cue import answer_cue_pcm
                self.assertEqual(b"".join(call.args[0] for call in output.write.call_args_list),
                                 answer_cue_pcm() + b"\x01\x00" * 1600)
                self.assertEqual(output.close.call_count, 2)

    def test_unseen_wrong_voice_and_guard_fail_closed(self):
        reader = SimpleNamespace(manifest={"narrationId": "voice", "segments": [
            {"segmentId": "future", "text": "答案。"}]}, coverage={}, segment_wavs={})
        flow = SimpleNamespace(is_answered=True, answer="答案。", segment_id="current", book_id="book",
            edition_id="edition", matches=[SimpleNamespace(segment_id="future", book_id="book",
                                                            edition_id="edition", answer="答案。")])
        factory = Mock()
        player = NarrationAnswerPlayer(reader, voice_id="voice", is_current=lambda _: True, output_factory=factory)
        with self.assertRaises(MissingPreparedAnswer):
            player(flow)
        with self.assertRaises(PreparedAnswerError):
            NarrationAnswerPlayer(reader, voice_id="other", is_current=lambda _: True)(flow)
        with self.assertRaises(QuestionFlowStateError):
            NarrationAnswerPlayer(reader, voice_id="voice", is_current=lambda _: False)(flow)
        factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
