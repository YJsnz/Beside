"""Spontaneous speech monitoring and serialized reader-loop integration."""

import queue
import struct
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from device.reader.loop import ReaderLoop
from device.reader.speech.monitor import SpeechMonitor
from device.reader.speech.endpoint import EndpointConfig, SpeechEndpoint
import test_reader_runtime
from test_spoken_question import Recognizer, endpoint
from test_spoken_question import Microphone
from test_reading_modes import ModeReader
from device.reader.session.reading_modes import ReadingModes


class Source:
    def __init__(self):
        self.blocks = queue.Queue()
        self.closed = False

    def chunks(self, *, cancel):
        try:
            while not cancel.is_set():
                try:
                    block = self.blocks.get(timeout=.02)
                except queue.Empty:
                    continue
                if isinstance(block, Exception):
                    raise block
                yield block
        finally:
            self.closed = True


def block(level):
    return struct.pack("<h", level) * 1600


class ReaderLoopTests(unittest.TestCase):
    def test_monitor_ignores_short_bursts_until_sustained_speech(self):
        three, continue_voice, stop = threading.Event(), threading.Event(), threading.Event()
        class SourceWithBursts:
            def chunks(self, *, cancel):
                yield from [block(100)] * 3 + [block(2000)] * 3
                three.set()
                continue_voice.wait(2)
                yield block(2000)
                stop.wait(2)
        monitor = SpeechMonitor(SourceWithBursts(), calibration_blocks=3).start()
        try:
            self.assertTrue(three.wait(2))
            self.assertFalse(monitor.triggered.is_set())
            continue_voice.set()
            self.assertTrue(monitor.triggered.wait(2))
        finally:
            continue_voice.set()
            stop.set()
            monitor.stop()

    def test_active_question_pauses_answers_and_resumes(self):
        fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        sources, events, answers = [], [], []

        def monitor():
            source = Source()
            sources.append(source)
            return SpeechMonitor(source, calibration_blocks=3, floor=500)

        nfc = Mock()
        nfc.poll.side_effect = [fixture.uids[0], None, None]
        question = fixture.sample["entries"][0]["questions"][0]
        loop = ReaderLoop(fixture.runtime, nfc, Recognizer(question), monitor, scan_interval=.001,
            ask_options={"endpoint_factory": lambda: SpeechEndpoint(EndpointConfig(rms_threshold=300,
                preroll_ms=40, min_voice_ms=60, silence_ms=80, wait_ms=400, max_speech_ms=1000)),
                "play_answer": lambda flow: answers.append(flow.answer)},
            on_event=events.append)
        self.addCleanup(loop.close)
        loop.tick()
        first = loop.monitor
        for level in (0, 0, 0, 1000, 1000, 1000, 1000, 0, 0, 0, 0):
            sources[0].blocks.put(block(level))
        self.assertTrue(first.triggered.wait(2))
        loop.tick()
        self.assertEqual(len(answers), 1, events)
        self.assertTrue(sources[0].closed)
        self.assertTrue(fixture.runtime.modes.is_playing)
        self.assertIsNot(loop.monitor, first)
        self.assertEqual([e[0] for e in events], ["scan", "question"])

    def test_monitor_failure_stops_without_submitting(self):
        source = Source()
        monitor = SpeechMonitor(source, calibration_blocks=3).start()
        self.addCleanup(monitor.stop)
        source.blocks.put(OSError("capture failed"))
        self.assertTrue(monitor.triggered.wait(2))
        with self.assertRaisesRegex(RuntimeError, "speech monitor failed"):
            monitor.check()
        monitor.stop()
        self.assertTrue(source.closed)

    def test_changed_book_drops_old_trigger(self):
        runtime = Mock()
        runtime.modes = SimpleNamespace(mode="listen", is_playing=True, is_paused=False,
                                        awaiting_choice=False, finished=False)
        nfc = Mock()
        nfc.poll.return_value = None
        monitors = []
        def factory():
            monitor = Mock()
            monitor.start.return_value = monitor
            monitor.triggered = threading.Event()
            monitors.append(monitor)
            return monitor
        loop = ReaderLoop(runtime, nfc, object(), factory)
        self.addCleanup(loop.close)
        loop.tick()
        monitors[0].triggered.set()
        runtime.modes = SimpleNamespace(mode="listen", is_playing=True, is_paused=False,
                                        awaiting_choice=False, finished=False)
        loop.tick()
        monitors[0].stop.assert_called_once()
        runtime.ask.assert_not_called()

    def test_monitor_survives_natural_segment_boundaries(self):
        fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        nfc = Mock()
        nfc.poll.side_effect = [fixture.uids[0]] + [None] * 20
        monitor = Mock()
        monitor.start.return_value = monitor
        monitor.triggered = threading.Event()
        factory = Mock(return_value=monitor)
        loop = ReaderLoop(fixture.runtime, nfc, object(), factory, scan_interval=.001)
        self.addCleanup(loop.close)
        for _ in range(10):
            loop.tick()
        self.assertNotEqual(fixture.runtime.modes.current_segment_id, "pond-1")
        factory.assert_called_once()

    def test_trigger_at_boundary_advances_before_question(self):
        fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        nfc = Mock()
        nfc.poll.side_effect = [fixture.uids[0]] + [None] * 20
        monitor = Mock()
        monitor.start.return_value = monitor
        monitor.triggered = threading.Event()
        monitor.chunks.side_effect = lambda **kwargs: Microphone().chunks(**kwargs)
        answers = []
        question = fixture.sample["entries"][2]["questions"][0]
        loop = ReaderLoop(fixture.runtime, nfc, Recognizer(question), lambda: monitor,
            ask_options={"endpoint_factory": endpoint, "play_answer": lambda flow: answers.append(flow.answer)})
        self.addCleanup(loop.close)
        for _ in range(4):
            loop.tick()
        self.assertTrue(fixture.runtime.modes.reader.is_finished)
        monitor.triggered.set()
        loop.tick()
        self.assertEqual(len(answers), 1)

    def test_follow_capture_advances_only_matching_text(self):
        reader = ModeReader()
        reader.awaiting_choice = False
        modes = ReadingModes(reader, mode="follow")
        runtime = Mock()
        runtime.modes = modes
        runtime.step.side_effect = modes.step
        nfc = Mock()
        nfc.poll.return_value = None
        events = []
        loop = ReaderLoop(runtime, nfc, Recognizer("Apple is red"), Mock(),
            follow_microphone=Microphone(), follow_endpoint_factory=endpoint, on_event=events.append)
        self.addCleanup(loop.close)
        loop.tick()
        prompt = modes.prompt
        self.assertTrue(loop.follow.done.wait(2))
        self.assertEqual(modes.submit_follow_text(prompt, "Apple is blue"), "retry")
        loop.tick()
        self.assertIn(("follow", "matched_text"), events)
        self.assertEqual(modes.submit_follow_text(prompt, "Apple is red"), "stale")
        self.assertEqual(modes.current_segment_id, "seg-2")
