"""Recorded-first playback with explicitly matched local synthesis."""

import hashlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from test_spoken_question import Reader
from device.reader.dialogue.prepared_answer_player import PreparedAnswer, PreparedAnswerError
from device.reader.dialogue.prepared_voice import make_hybrid_answer_player
from device.reader.dialogue.question_flow import QuestionFlowStateError
from device.reader.speech.sherpa_tts import PcmSpeech
from device.reader.speech.sherpa_tts import SherpaTts


class HybridPlayerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        with wave.open(str(root / "answer.wav"), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00" * 400)
        digest = hashlib.sha256((root / "answer.wav").read_bytes()).hexdigest()
        self.record = PreparedAnswer("book-1", "ed-1", 3, "seg-1", "原来的答案。", "voice", "answer.wav", digest)
        self.reader = Reader()
        self.reader.installed_pack = SimpleNamespace(root=root, manifest={"narrationId": "voice",
            "assets": [{"path": "prepared-answers.json"}]})
        self.flow = SimpleNamespace(is_answered=True, child_id="child-1", book_id="book-1", edition_id="ed-1",
            pack_revision=3, session_id="session-1", segment_id="seg-1", answer="原来的答案。")
        self.tts = Mock(spec=["synthesize"])
        self.tts.synthesize.return_value = PcmSpeech(16000, b"\x02\x00" * 400)
        self.output = Mock()
        self.factory = Mock(return_value=self.output)

    def player(self):
        with patch("device.reader.dialogue.prepared_voice.load_prepared_answers", return_value=(self.record,)):
            return make_hybrid_answer_player(self.reader, voice_id="voice", tts=self.tts,
                tts_voice_id="voice", output_factory=self.factory)

    def test_recording_first_and_missing_uses_synthesis(self):
        player = self.player()
        player(self.flow)
        self.tts.synthesize.assert_not_called()
        self.flow.answer = "新的答案。"
        player(self.flow)
        self.tts.synthesize.assert_called_once_with("新的答案。")
        self.assertEqual(self.output.close.call_count, 4)

    def test_invalid_voice_and_damaged_record_never_fall_back(self):
        with self.assertRaises(PreparedAnswerError):
            make_hybrid_answer_player(self.reader, voice_id="voice", tts=self.tts, tts_voice_id="other")
        player = self.player()
        (self.reader.installed_pack.root / "answer.wav").write_bytes(b"bad")
        with self.assertRaises(PreparedAnswerError):
            player(self.flow)
        self.tts.synthesize.assert_not_called()

    def test_synthesis_without_index_and_changed_session(self):
        self.reader.installed_pack.manifest["assets"] = []
        player = make_hybrid_answer_player(self.reader, voice_id="voice", tts=self.tts,
            tts_voice_id="voice", output_factory=self.factory)
        self.reader._child_id = "other"
        with self.assertRaises(QuestionFlowStateError):
            player(self.flow)
        self.tts.synthesize.assert_not_called()
        self.factory.assert_not_called()

    def test_stream_cue_waits_for_nonempty_audio_and_drains_once(self):
        events = []

        class Stream:
            def synthesize_chunks(self, text):
                events.append("empty")
                yield PcmSpeech(16000, b"")
                events.append("ready")
                yield PcmSpeech(16000, b"\x01\x00")
                events.append("next")
                yield PcmSpeech(16000, b"\x02\x00")

        class Output:
            def __init__(self, **kwargs):
                events.append("open")
            def write(self, pcm):
                events.append("cue" if len(pcm) > 2 else pcm)
            def close(self):
                events.append("drain")
            def abort(self):
                events.append("abort")

        self.reader.installed_pack.manifest["assets"] = []
        self.flow.answer = "新的答案。"
        player = make_hybrid_answer_player(self.reader, voice_id="voice", tts=Stream(),
            tts_voice_id="voice", output_factory=Output)
        player(self.flow)
        self.assertEqual(events, ["empty", "ready", "open", "cue", "drain", "open",
                                  b"\x01\x00", "next", b"\x02\x00", "drain"])

    def test_empty_stream_and_missing_audio_never_cue(self):
        from device.reader.speech.sherpa_tts import TtsError

        class Empty:
            def synthesize_chunks(self, text):
                yield PcmSpeech(16000, b"")

        self.reader.installed_pack.manifest["assets"] = []
        player = make_hybrid_answer_player(self.reader, voice_id="voice", tts=Empty(),
            tts_voice_id="voice", output_factory=self.factory)
        with self.assertRaises(TtsError) as error:
            player(self.flow)
        self.assertFalse(error.exception.started)
        self.factory.assert_not_called()
        from device.reader.dialogue.prepared_answer_player import MissingPreparedAnswer
        player = make_hybrid_answer_player(self.reader, voice_id="voice", output_factory=self.factory)
        with self.assertRaises(MissingPreparedAnswer):
            player(self.flow)
        self.factory.assert_not_called()

    def test_session_change_after_cue_never_opens_answer(self):
        events = []

        class Output:
            def __init__(self, **kwargs):
                events.append("open")
            def write(self, pcm):
                events.append("cue")
                self_reader._child_id = "other"
            def close(self):
                events.append("drain")
            def abort(self):
                events.append("abort")

        self_reader = self.reader
        with patch("device.reader.dialogue.prepared_voice.load_prepared_answers", return_value=(self.record,)):
            player = make_hybrid_answer_player(self.reader, voice_id="voice", output_factory=Output)
        with self.assertRaises(QuestionFlowStateError):
            player(self.flow)
        self.assertEqual(events, ["open", "cue", "drain"])

    @unittest.skipUnless(os.environ.get("BESIDE_TTS_ROOT"), "local TTS model required")
    def test_local_model_with_simulated_output(self):
        root = Path(os.environ["BESIDE_TTS_ROOT"])
        self.reader.installed_pack.manifest["assets"] = []
        self.reader.installed_pack.manifest["narrationId"] = "aishell3-test"
        self.flow.answer = "荷叶挡住了纸船，纸船停了下来。"
        with SherpaTts(root / "venv/bin/python", root / "vits-icefall-zh-aishell3") as tts:
            player = make_hybrid_answer_player(self.reader, voice_id="aishell3-test", tts=tts,
                tts_voice_id="aishell3-test", output_factory=self.factory)
            timing = player(self.flow)
        print(f"local synthesis first write {timing.first_write_ms} ms, total {timing.total_ms} ms")
        self.assertGreater(timing.first_write_ms, 0)
        self.assertGreater(sum(len(call.args[0]) for call in self.output.write.call_args_list), 1000)
        self.assertEqual(self.output.close.call_count, 2)
