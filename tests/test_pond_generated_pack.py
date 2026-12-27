"""Optional private-pack integration check; never requires audio hardware."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
import wave

from lab.voice.child_story import BOOK_ID, EDITION_ID, prepare_child_story
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_voice import DEFAULT_PREPARED_VOICE_ID, make_prepared_answer_player
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from test_spoken_question import Recognizer, Microphone, endpoint


@unittest.skipUnless(os.environ.get("BESIDE_PRIVATE_POND_PACK"), "private generated pack not supplied")
class GeneratedPondPackTests(unittest.TestCase):
    def test_complete_story_and_three_spoken_answers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pack = PackInstaller(root / "library").install(os.environ["BESIDE_PRIVATE_POND_PACK"])
            rate, channels, knowledge = prepare_child_story(pack)
            self.assertGreater(rate, 0)
            self.assertIn(channels, (1, 2))
            pending = PendingQuestionStore(":memory:")
            self.addCleanup(pending.close)
            binding = UploadBinding("test-child", BOOK_ID, EDITION_ID, 1, "test-profile", "test-pack")
            seen = []
            with OfflineReader(library_root=root / "library", book_id=BOOK_ID, edition_id=EDITION_ID,
                    pack_revision=1, child_id="test-child", session_id="test-session",
                    sqlite_path=root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
                for index in range(3):
                    segment = reader.current_segment_id
                    seen.append(segment)
                    reader.step()
                    position = reader.position_frames
                    entry = next(e for e in knowledge(segment) if e["segmentId"] == segment)
                    output = Mock()
                    player = make_prepared_answer_player(reader, voice_id=DEFAULT_PREPARED_VOICE_ID,
                                                         output_factory=Mock(return_value=output))
                    result = handle_spoken_question(reader, Recognizer(entry["questions"][0]), Microphone(),
                        event_id=f"question-{index}", pending_store=pending, upload_binding=binding,
                        knowledge_entries=knowledge(segment), endpoint_factory=endpoint, play_answer=player)
                    self.assertEqual(result.playback_status, "played")
                    self.assertEqual(reader.position_frames, position)
                    self.assertTrue(reader.is_playing)
                    self.assertTrue(output.write.called)
                    output.close.assert_called_once()
                    while reader.is_playing:
                        reader.step()
                    if index < 2:
                        self.assertTrue(reader.go_next())
                self.assertEqual(seen, ["seg-001", "seg-002", "seg-003"])
                self.assertTrue(reader.is_finished)


if __name__ == "__main__":
    unittest.main()
