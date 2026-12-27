"""Prepared-answer matching, integrity and output lifecycle tests."""

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import wave

from device.reader.dialogue.prepared_answer_player import PreparedAnswer, PreparedAnswerError, PreparedAnswerPlayer
from device.reader.dialogue.question_flow import QuestionFlowStateError


class PreparedPlayerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        audio = self.root / "answer.wav"
        with wave.open(str(audio), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00" * 8000)
        self.record = PreparedAnswer("book", "edition", 1, "seg", "苹果是红色的。", "voice",
                                     "answer.wav", hashlib.sha256(audio.read_bytes()).hexdigest())
        self.flow = SimpleNamespace(is_answered=True, book_id="book", edition_id="edition",
                                    pack_revision=1, segment_id="seg", answer="苹果是红色的。")
        self.output = Mock()
        self.factory = Mock(return_value=self.output)

    def player(self, records=None, guard=lambda flow: True):
        return PreparedAnswerPlayer(self.root, records if records is not None else [self.record],
                                    voice_id="voice", is_current=guard, output_factory=self.factory)

    def test_exact_match_and_drain(self):
        self.player()(self.flow)
        self.factory.assert_called_once_with(sample_rate=16000, channels=1, device="plughw:CARD=Device,DEV=0")
        self.assertEqual(sum(len(call.args[0]) for call in self.output.write.call_args_list), 16000)
        self.output.close.assert_called_once()

    def test_wrong_scope_never_opens_output(self):
        for field, value in (("book_id", "other"), ("edition_id", "other"), ("pack_revision", 2),
                             ("segment_id", "other"), ("answer", "苹果是绿色的。"), ("is_answered", False)):
            with self.subTest(field=field):
                flow = SimpleNamespace(**vars(self.flow))
                setattr(flow, field, value)
                with self.assertRaises(PreparedAnswerError):
                    self.player()(flow)
        self.factory.assert_not_called()

    def test_invalid_records_and_digest(self):
        for record in (replace(self.record, audio_path="../answer.wav"), replace(self.record, voice_id="other"),
                       replace(self.record, sha256="bad"), replace(self.record, pack_revision=True)):
            with self.assertRaises(ValueError):
                self.player([record])
        with self.assertRaises(ValueError):
            self.player([self.record, self.record])
        (self.root / "answer.wav").write_bytes(b"modified")
        with self.assertRaises(PreparedAnswerError):
            self.player()(self.flow)
        self.factory.assert_not_called()

    def test_context_change_aborts(self):
        guard = Mock(side_effect=[True, True, True, False])
        with self.assertRaises(QuestionFlowStateError):
            self.player(guard=guard)(self.flow)
        self.output.abort.assert_called_once()
        self.output.close.assert_not_called()

    def test_output_failure_aborts(self):
        self.output.write.side_effect = OSError("failed")
        with self.assertRaises(OSError):
            self.player()(self.flow)
        self.output.abort.assert_called_once()


@unittest.skipUnless(os.environ.get("BESIDE_PREPARED_REFERENCE"), "K1 ALSA null check required")
class AlsaPreparedTests(unittest.TestCase):
    def test_reference_through_alsa_null(self):
        root = Path(os.environ["BESIDE_PREPARED_REFERENCE"])
        manifest = json.loads((root / "approved-storyteller.json").read_text(encoding="utf-8"))
        record = PreparedAnswer("test-book", "test-edition", 1, "test-segment", manifest["text"],
                                manifest["id"], manifest["audio"], manifest["sha256"])
        flow = SimpleNamespace(is_answered=True, book_id="test-book", edition_id="test-edition",
                               pack_revision=1, segment_id="test-segment", answer=manifest["text"])
        PreparedAnswerPlayer(root, [record], voice_id=manifest["id"], is_current=lambda _: True,
                             device="null")(flow)


if __name__ == "__main__":
    unittest.main()
