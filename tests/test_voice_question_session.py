"""Voice turn lifecycle tests, with an optional real K1 Mini recognizer."""

import os
from pathlib import Path
import sys
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.session.question_interrupt import QuestionStatus
from device.reader.session.voice_question import VoiceQuestionSession
from device.reader.speech.zipformer_stream import ZipformerStream


class Reading:
    def __init__(self, events, playing=True):
        self.events = events
        self.is_playing = playing
        self.is_paused = not playing

    def pause(self):
        self.events.append("pause")
        self.is_playing, self.is_paused = False, True

    def resume(self):
        self.events.append("resume")
        self.is_playing, self.is_paused = True, False


class Recognizer:
    def __init__(self, events):
        self.events = events
        self.failure = None
        self.text = "问题"

    def call(self, operation):
        self.events.append(operation)
        if self.failure == operation:
            raise RuntimeError(operation)

    def start(self):
        self.call("start")

    def feed(self, pcm):
        self.call("feed")
        return "候选"

    def finish(self):
        self.call("finish")
        return self.text

    def cancel(self):
        self.call("cancel")


class VoiceQuestionTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.reading = Reading(self.events)
        self.recognizer = Recognizer(self.events)
        self.voice = VoiceQuestionSession(self.reading, self.recognizer)

    def test_pause_before_start_and_restore_after_final(self):
        turn = self.voice.begin().attempt_id
        self.assertEqual(self.voice.begin().attempt_id, turn)
        self.assertEqual(self.voice.feed(turn, b"ab"), "候选")
        result = self.voice.finish(turn)
        self.assertEqual((result.status, result.text), (QuestionStatus.ANSWER_READY, "问题"))
        self.assertEqual(self.events, ["pause", "start", "feed", "finish", "cancel", "resume"])
        self.assertEqual(self.voice.finish(turn).status, QuestionStatus.IGNORED)

    def test_paused_reading_stays_paused_and_empty_requires_repeat(self):
        voice = VoiceQuestionSession(Reading(self.events, playing=False), self.recognizer)
        self.recognizer.text = "  "
        result = voice.finish(voice.begin().attempt_id)
        self.assertEqual(result.status, QuestionStatus.REPEAT_REQUIRED)
        self.assertNotIn("resume", self.events)

    def test_cancel_and_stale_chunks_cannot_affect_new_turn(self):
        first = self.voice.begin().attempt_id
        self.assertEqual(self.voice.cancel(first).status, QuestionStatus.CANCELLED)
        second = self.voice.begin().attempt_id
        self.assertNotEqual(first, second)
        self.assertIsNone(self.voice.feed(first, b"ab"))
        self.assertEqual(self.voice.finish(first).status, QuestionStatus.IGNORED)
        self.assertEqual(self.voice.cancel(first).status, QuestionStatus.IGNORED)
        self.assertEqual(self.voice.feed(second, b"ab"), "候选")
        self.voice.cancel(second)

    def test_switch_and_exit_do_not_resume_old_reading(self):
        first = self.voice.begin().attempt_id
        other = Reading(self.events)
        self.assertEqual(self.voice.switch_book(other).status, QuestionStatus.CANCELLED)
        self.assertNotIn("resume", self.events)
        self.assertIsNone(self.voice.feed(first, b"ab"))
        second = self.voice.begin().attempt_id
        self.assertEqual(self.voice.exit_session().status, QuestionStatus.CANCELLED)
        self.assertEqual(self.voice.finish(second).status, QuestionStatus.IGNORED)
        self.assertNotIn("resume", self.events)

    def test_start_feed_and_finish_failures_restore_playback(self):
        for operation in ("start", "feed", "finish"):
            with self.subTest(operation=operation):
                self.events.clear()
                self.recognizer.failure = operation
                with self.assertRaisesRegex(RuntimeError, operation):
                    turn = self.voice.begin().attempt_id
                    if operation == "feed":
                        self.voice.feed(turn, b"ab")
                    elif operation == "finish":
                        self.voice.finish(turn)
                self.assertTrue(self.reading.is_playing)
                self.assertEqual(self.events[-1], "resume")

    def test_cancel_failure_still_restores_playback(self):
        turn = self.voice.begin().attempt_id
        self.recognizer.failure = "cancel"
        with self.assertRaisesRegex(RuntimeError, "cancel"):
            self.voice.cancel(turn)
        self.assertTrue(self.reading.is_playing)
        self.assertEqual(self.voice.finish(turn).status, QuestionStatus.IGNORED)


@unittest.skipUnless(os.environ.get("BESIDE_ZIPFORMER_ROOT"), "K1 Mini RKNN deployment required")
class VoiceQuestionHardwareTests(unittest.TestCase):
    def test_sample_with_reading_and_cancel(self):
        root = Path(os.environ["BESIDE_ZIPFORMER_ROOT"])
        with wave.open(str(root / "model/test.wav"), "rb") as wav:
            pcm = wav.readframes(wav.getnframes())
        events = []
        reading = Reading(events)
        with ZipformerStream(root) as recognizer:
            voice = VoiceQuestionSession(reading, recognizer)
            first = voice.begin().attempt_id
            voice.feed(first, pcm[:64000])
            voice.cancel(first)
            second = voice.begin().attempt_id
            self.assertIsNone(voice.feed(first, pcm[:3200]))
            for pos in range(0, len(pcm), 3200):
                voice.feed(second, pcm[pos:pos + 3200])
            result = voice.finish(second)
            self.assertEqual(result.status, QuestionStatus.ANSWER_READY)
            self.assertTrue(result.text)
        self.assertTrue(reading.is_playing)
        self.assertEqual(events, ["pause", "resume", "pause", "resume"])


if __name__ == "__main__":
    unittest.main()
