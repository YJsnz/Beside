"""Resident phrase synthesis and guarded streaming without audio hardware."""

import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from device.reader.dialogue.question_flow import QuestionFlowStateError
from device.reader.dialogue.tts_answer_player import TtsAnswerPlayer
from device.reader.speech.sherpa_tts import PcmSpeech, SherpaTts, split_spoken_text


class StreamingTests(unittest.TestCase):
    def test_phrases_preserve_text_and_bounds(self):
        text = "纸船轻轻地漂向荷叶旁边。" * 9
        parts = split_spoken_text(text)
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(0 < len(part) <= 40 for part in parts))
        tts = SherpaTts.__new__(SherpaTts)
        import threading
        tts._lock = threading.RLock()
        tts._begin_request = Mock(return_value=object())
        tts.sample_rate = 8000
        tts._chunk = Mock(return_value=PcmSpeech(8000, b"\x01\x00"))
        stream = tts.synthesize_chunks(text)
        next(stream)
        self.assertEqual(tts._chunk.call_count, 1)
        stream.close()
        with self.assertRaises(ValueError):
            next(tts.synthesize_chunks(text, speed=float("nan")))

    def test_first_output_precedes_next_synthesis_and_switch_stops(self):
        events = []
        active = [True]

        class Tts:
            def synthesize_chunks(self, text):
                for i in range(3):
                    events.append("synth" + str(i))
                    yield PcmSpeech(8000, b"\x01\x00")

        output = Mock()
        def write(data):
            events.append("write")
            active[0] = False
        output.write.side_effect = write
        player = TtsAnswerPlayer(Tts(), is_current=lambda flow: active[0], output_factory=lambda **kw: output)
        with self.assertRaises(QuestionFlowStateError):
            player(SimpleNamespace(is_answered=True, answer="答案。"))
        self.assertEqual(events, ["synth0", "write"])
        output.abort.assert_called_once()
        output.close.assert_not_called()

    def test_stream_drains_and_reports_timing(self):
        class Tts:
            def synthesize_chunks(self, text):
                yield PcmSpeech(8000, b"\x01\x00")
                yield PcmSpeech(8000, b"\x02\x00")
        output = Mock()
        player = TtsAnswerPlayer(Tts(), is_current=lambda flow: True, output_factory=lambda **kw: output)
        timing = player(SimpleNamespace(is_answered=True, answer="答案。"))
        self.assertEqual(output.write.call_count, 2)
        output.close.assert_called_once()
        self.assertLessEqual(timing.first_write_ms, timing.total_ms)

    def test_rate_change_aborts(self):
        class Tts:
            def synthesize_chunks(self, text):
                yield PcmSpeech(8000, b"\x01\x00")
                yield PcmSpeech(16000, b"\x02\x00")
        output = Mock()
        player = TtsAnswerPlayer(Tts(), is_current=lambda flow: True, output_factory=lambda **kw: output)
        with self.assertRaises(ValueError):
            player(SimpleNamespace(is_answered=True, answer="答案。"))
        output.abort.assert_called_once()


@unittest.skipUnless(os.environ.get("BESIDE_TTS_ROOT"), "K1 AISHELL-3 deployment required")
class ResidentModelTests(unittest.TestCase):
    def test_resident_stream_to_simulated_output(self):
        root = Path(os.environ["BESIDE_TTS_ROOT"])
        output = Mock()
        with SherpaTts(root / "venv/bin/python", root / "vits-icefall-zh-aishell3") as tts:
            player = TtsAnswerPlayer(tts, is_current=lambda flow: True, output_factory=lambda **kw: output)
            timing = player(SimpleNamespace(is_answered=True, answer="纸船漂向荷叶旁边。" * 6))
        self.assertGreater(sum(len(call.args[0]) for call in output.write.call_args_list), 1000)
        self.assertLessEqual(timing.first_write_ms, timing.total_ms)
        print(f"resident TTS simulated output: first={timing.first_write_ms}ms total={timing.total_ms}ms")
