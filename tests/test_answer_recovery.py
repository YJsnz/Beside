"""Synthesis failures restore the current reader without hiding device errors."""

from contextlib import closing
import unittest
from unittest.mock import Mock

from test_spoken_question import Reader, Recognizer, Microphone, endpoint
from test_reading_question_flow import KNOWLEDGE, make_binding
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import QuestionFlowStateError
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.dialogue.tts_answer_player import TtsAnswerPlayer, current_answer_guard
from device.reader.speech.sherpa_tts import PcmSpeech, TtsError


class FailingSynthesis:
    def __init__(self, first_chunk=False, action=None):
        self.first_chunk = first_chunk
        self.action = action

    def synthesize_chunks(self, text):
        if self.first_chunk:
            yield PcmSpeech(8000, b"\x01\x00" * 100)
        if self.action:
            self.action()
        raise TtsError("TTS response timed out")


class AnswerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.reader = Reader()
        self.output = Mock()
        self.factory = Mock(return_value=self.output)

    def ask(self, tts):
        player = TtsAnswerPlayer(tts, is_current=current_answer_guard(self.reader),
                                 output_factory=self.factory)
        with closing(PendingQuestionStore(":memory:")) as store:
            return handle_spoken_question(
                self.reader, Recognizer("What color is the apple?"), Microphone(),
                event_id="recovery", pending_store=store, upload_binding=make_binding(),
                knowledge_entries=KNOWLEDGE, endpoint_factory=endpoint, play_answer=player)

    def test_timeout_before_audio_resumes_as_unavailable(self):
        result = self.ask(FailingSynthesis())
        self.assertTrue(result.flow.is_answered)
        self.assertEqual(result.playback_status, "unavailable")
        self.factory.assert_not_called()
        self.assertTrue(self.reader.is_playing)

    def test_timeout_after_write_resumes_as_interrupted(self):
        result = self.ask(FailingSynthesis(first_chunk=True))
        self.assertEqual(result.playback_status, "interrupted")
        self.output.write.assert_called_once()
        self.output.abort.assert_called_once()
        self.output.close.assert_not_called()
        self.assertTrue(self.reader.is_playing)

    def test_permission_and_device_errors_propagate(self):
        for error in (PermissionError("permission denied"), OSError("device failed")):
            with self.subTest(error=error):
                self.output.write.side_effect = error
                with self.assertRaises(type(error)):
                    self.ask(FailingSynthesis(first_chunk=True))
                self.assertTrue(self.reader.is_playing)
        self.assertEqual(self.output.abort.call_count, 2)

    def test_changed_reader_during_timeout_is_not_resumed(self):
        def change_reader():
            self.reader._child_id = "other"

        with self.assertRaises(QuestionFlowStateError):
            self.ask(FailingSynthesis(action=change_reader))
        self.assertTrue(self.reader.is_paused)


if __name__ == "__main__":
    unittest.main()
