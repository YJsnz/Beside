"""Capture lifecycle and Linux pipe tests. No microphone is opened by default."""

from contextlib import closing
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.adapters.alsa_input import AlsaCaptureError, CaptureCancelled, CaptureTimeout
from device.reader.adapters.alsa_stream import AlsaStreamingInput
from device.reader.session.question_interrupt import QuestionStatus
from device.reader.session.voice_capture import listen_for_question
from device.reader.session.voice_question import VoiceQuestionSession
from device.reader.speech.endpoint import EndpointConfig, EndpointState, SpeechEndpoint


def pcm(value, frames):
    return struct.pack("<h", value) * 320 * frames


class Reading:
    def __init__(self, events):
        self.events = events
        self.is_playing, self.is_paused = True, False

    def pause(self):
        self.events.append("pause")
        self.is_playing, self.is_paused = False, True

    def resume(self):
        self.events.append("resume")
        self.is_playing, self.is_paused = True, False


class Recognizer:
    def __init__(self, events, fail=False):
        self.events, self.fail = events, fail

    def start(self):
        self.events.append("start")

    def feed(self, chunk):
        self.events.append("feed")
        if self.fail:
            raise RuntimeError("recognition failed")
        return "候选"

    def finish(self):
        self.events.append("finish")
        return "问题"

    def cancel(self):
        self.events.append("cancel")


class Microphone:
    def __init__(self, events, chunks):
        self.events, self.data = events, chunks

    def chunks(self, *, cancel=None):
        self.events.append("open")
        try:
            for item in self.data:
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            self.events.append("close")


def endpoint():
    return SpeechEndpoint(EndpointConfig(rms_threshold=300, preroll_ms=40,
        min_voice_ms=60, silence_ms=80, wait_ms=400, max_speech_ms=400))


class CaptureFlowTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.reading = Reading(self.events)
        self.recognizer = Recognizer(self.events)
        self.voice = VoiceQuestionSession(self.reading, self.recognizer)

    def test_close_before_finish_and_resume(self):
        mic = Microphone(self.events, [pcm(0, 2), pcm(1000, 3), pcm(0, 4)])
        partials = []
        result = listen_for_question(self.voice, mic, endpoint_factory=endpoint, on_partial=partials.append)
        self.assertEqual((result.endpoint, result.question.status), (EndpointState.COMPLETE, QuestionStatus.ANSWER_READY))
        self.assertTrue(partials)
        self.assertEqual(self.events, ["pause", "start", "open", "feed", "feed", "close", "finish", "cancel", "resume"])

    def test_no_speech_requires_repeat(self):
        result = listen_for_question(self.voice, Microphone(self.events, [pcm(0, 20)]), endpoint_factory=endpoint)
        self.assertEqual((result.endpoint, result.question.status), (EndpointState.NO_SPEECH, QuestionStatus.REPEAT_REQUIRED))
        self.assertEqual(self.events, ["pause", "start", "open", "close", "cancel", "resume"])

    def test_capture_and_recognition_failure_close_before_resume(self):
        for failure in (AlsaCaptureError("device"), RuntimeError("recognition failed")):
            with self.subTest(failure=failure):
                self.events.clear()
                self.recognizer.fail = isinstance(failure, RuntimeError) and not isinstance(failure, AlsaCaptureError)
                data = [failure] if not self.recognizer.fail else [pcm(1000, 3)]
                with self.assertRaisesRegex(RuntimeError, str(failure)):
                    listen_for_question(self.voice, Microphone(self.events, data), endpoint_factory=endpoint)
                self.assertLess(self.events.index("close"), self.events.index("resume"))
                self.assertTrue(self.reading.is_playing)

    def test_cancel_and_early_eof_do_not_submit(self):
        for error in (CaptureCancelled("cancelled"), None):
            with self.subTest(error=error):
                self.events.clear()
                data = [error] if error else [pcm(1000, 3)]
                with self.assertRaises(AlsaCaptureError):
                    listen_for_question(self.voice, Microphone(self.events, data), endpoint_factory=endpoint)
                self.assertNotIn("finish", self.events)
                self.assertLess(self.events.index("close"), self.events.index("resume"))

    def test_limit_is_reported(self):
        result = listen_for_question(self.voice, Microphone(self.events, [pcm(1000, 20)]), endpoint_factory=endpoint)
        self.assertEqual(result.endpoint, EndpointState.LIMIT)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux pipe capture required")
class AlsaPipeTests(unittest.TestCase):
    def factory(self, script):
        self.processes = []
        def create(command, **kwargs):
            process = subprocess.Popen([sys.executable, "-u", "-c", script], **kwargs)
            self.processes.append(process)
            return process
        return create

    def test_blocks_and_early_close_release_process(self):
        factory = self.factory("import os,time; os.write(1, bytes(6400)); time.sleep(10)")
        with closing(AlsaStreamingInput(process_factory=factory).chunks()) as chunks:
            self.assertEqual(len(next(chunks)), 3200)
        self.assertIsNotNone(self.processes[0].poll())

    def test_stall_eof_and_cancel(self):
        for script, error in (("import time; time.sleep(10)", CaptureTimeout),
                              ("pass", AlsaCaptureError)):
            factory = self.factory(script)
            with self.assertRaises(error):
                next(AlsaStreamingInput(stall_timeout=0.2, process_factory=factory).chunks())
            self.assertIsNotNone(self.processes[0].poll())
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(CaptureCancelled):
            next(AlsaStreamingInput().chunks(cancel=cancel))


if __name__ == "__main__":
    unittest.main()
