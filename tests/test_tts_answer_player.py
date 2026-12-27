"""Approved-answer playback, invalidation and audio failure tests."""

from contextlib import closing
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from test_spoken_question import Reader, Recognizer, Microphone, endpoint
from test_reading_question_flow import KNOWLEDGE, make_binding
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import QuestionFlowStateError
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.dialogue.tts_answer_player import TtsAnswerPlayer, current_answer_guard
from device.reader.speech.sherpa_tts import PcmSpeech, SherpaTts


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.reader = Reader()
        self.tts = Mock()
        self.tts.synthesize.return_value = PcmSpeech(8000, b"\x01\x00" * 5000)
        self.output = Mock()
        self.factory = Mock(return_value=self.output)
        self.player = TtsAnswerPlayer(self.tts, is_current=current_answer_guard(self.reader),
                                      output_factory=self.factory)

    def ask(self, text):
        with closing(PendingQuestionStore(":memory:")) as store:
            return handle_spoken_question(self.reader, Recognizer(text), Microphone(),
                event_id="tts-test", pending_store=store, upload_binding=make_binding(),
                knowledge_entries=KNOWLEDGE, endpoint_factory=endpoint, play_answer=self.player)

    def test_answer_drains_before_resume(self):
        self.output.close.side_effect = lambda: self.assertTrue(self.reader.is_paused)
        result = self.ask("What color is the apple?")
        self.tts.synthesize.assert_called_once_with(result.flow.answer)
        self.factory.assert_called_once_with(sample_rate=8000, channels=1, device="plughw:CARD=Device,DEV=0")
        self.assertEqual(sum(len(call.args[0]) for call in self.output.write.call_args_list), 10000)
        self.output.close.assert_called_once()
        self.assertTrue(self.reader.is_playing)

    def test_pending_and_invalid_never_synthesize(self):
        self.ask("Where is the moon?")
        with self.assertRaises(ValueError):
            self.player(SimpleNamespace(is_answered=False, answer=None))
        self.tts.synthesize.assert_not_called()
        self.factory.assert_not_called()

    def test_switch_during_synthesis_prevents_output(self):
        def synthesize(text):
            self.reader._child_id = "other"
            return PcmSpeech(8000, b"\x01\x00")
        self.tts.synthesize.side_effect = synthesize
        with self.assertRaises(QuestionFlowStateError):
            self.ask("What color is the apple?")
        self.factory.assert_not_called()
        self.assertTrue(self.reader.is_paused)

    def test_switch_during_output_aborts_without_resuming_old_reader(self):
        self.output.write.side_effect = lambda pcm: setattr(self.reader, "_segment_id", "other")
        with self.assertRaises(QuestionFlowStateError):
            self.ask("What color is the apple?")
        self.output.abort.assert_called_once()
        self.output.close.assert_not_called()
        self.assertTrue(self.reader.is_paused)

    def test_output_failure_aborts_and_restores_body(self):
        self.output.write.side_effect = RuntimeError("audio failed")
        with self.assertRaisesRegex(RuntimeError, "audio failed"):
            self.ask("What color is the apple?")
        self.output.abort.assert_called_once()
        self.assertTrue(self.reader.is_playing)


@unittest.skipUnless(os.environ.get("BESIDE_TTS_ROOT"), "K1 AISHELL-3 deployment required")
class ModelIntegrationTests(unittest.TestCase):
    def test_real_model_answer_to_output(self):
        root = Path(os.environ["BESIDE_TTS_ROOT"])
        reader = Reader()
        output = Mock()
        with SherpaTts(root / "venv/bin/python", root / "vits-icefall-zh-aishell3") as tts:
            player = TtsAnswerPlayer(tts, is_current=current_answer_guard(reader),
                                     output_factory=Mock(return_value=output))
            with closing(PendingQuestionStore(":memory:")) as store:
                result = handle_spoken_question(reader, Recognizer("What color is the apple?"), Microphone(),
                    event_id="model-test", pending_store=store, upload_binding=make_binding(),
                    knowledge_entries=[{**KNOWLEDGE[0], "answer": "苹果是红色的。"}],
                    endpoint_factory=endpoint, play_answer=player)
        self.assertTrue(result.flow.is_answered)
        self.assertGreater(sum(len(call.args[0]) for call in output.write.call_args_list), 1000)
        output.close.assert_called_once()
        self.assertTrue(reader.is_playing)


if __name__ == "__main__":
    unittest.main()
