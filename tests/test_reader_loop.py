"""Spontaneous speech monitoring and serialized reader-loop integration."""

import queue
import struct
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from device.reader.loop import ReaderLoop
from device.reader.speech.monitor import SpeechMonitor
import test_reader_runtime
from test_spoken_question import Recognizer, endpoint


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
            ask_options={"endpoint_factory": endpoint, "play_answer": lambda flow: answers.append(flow.answer)},
            on_event=events.append)
        self.addCleanup(loop.close)
        loop.tick()
        first = loop.monitor
        for level in (0, 0, 0, 1000, 1000, 1000, 0, 0, 0, 0):
            sources[0].blocks.put(block(level))
        self.assertTrue(first.triggered.wait(2))
        loop.tick()
        self.assertEqual(len(answers), 1)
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
        runtime.modes = SimpleNamespace(mode="listen", is_playing=True, awaiting_choice=False)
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
        runtime.modes = SimpleNamespace(mode="listen", is_playing=True, awaiting_choice=False)
        loop.tick()
        monitors[0].stop.assert_called_once()
        runtime.ask.assert_not_called()
