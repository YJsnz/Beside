from contextlib import closing
from ctypes.util import find_library
import math
import random
import sys
import unittest
from array import array
from unittest.mock import Mock

from device.reader.audio_pipeline import EchoAudioPipeline, TimedEchoInput
from device.reader.loop import ReaderLoop
from device.reader.speech.reference import PlaybackReference
from test_reader_loop import Source, block
import test_reader_runtime
from test_spoken_question import Recognizer, endpoint


def pcm(values):
    data = array("h", values)
    if sys.byteorder != "little":
        data.byteswap()
    return data.tobytes()


def energy(data):
    samples = array("h")
    samples.frombytes(data)
    if sys.byteorder != "little":
        samples.byteswap()
    return sum(x * x for x in samples) / len(samples)


class PipelineTests(unittest.TestCase):
    def test_reference_and_missing_clock_are_forwarded_and_closed(self):
        events = []
        reference = PlaybackReference()
        reference.append(pcm([123] * 320), sample_rate=16000, channels=1, audible_at=1)

        class Source:
            last_capture_end = 1.02

            def chunks(self, *, cancel=None):
                try:
                    yield pcm([7] * 320)
                    self.last_capture_end = None
                    yield pcm([8] * 320)
                finally:
                    events.append("source closed")

        class Canceller:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                events.append("canceller closed")

            def process(self, capture, ref):
                events.append(ref)
                return capture

        with closing(TimedEchoInput(Source(), reference, Canceller).chunks()) as chunks:
            self.assertEqual(next(chunks), pcm([7] * 320))
            self.assertEqual(next(chunks), pcm([8] * 320))
        self.assertEqual(events, [pcm([123] * 320), None, "source closed", "canceller closed"])

    def test_factory_shares_reference_and_calibration(self):
        pipeline = EchoAudioPipeline(capture_device="test", capture_offset=.01, output_offset=.02)
        monitor = pipeline.monitor_factory()
        output = pipeline.output_factory(sample_rate=16000, channels=1, device="null")
        self.assertIs(monitor.source.reference, output.reference)
        self.assertEqual(monitor.source.source.offset, .01)
        self.assertEqual(output.offset, .02)
        output.close()

    def test_reader_loop_accepts_timed_monitor_and_resumes(self):
        fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        sources, answers = [], []

        class TimedSource(Source):
            last_capture_end = None

        class Passthrough:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def process(self, capture, reference):
                return capture

        def source_factory(*args, **kwargs):
            source = TimedSource()
            sources.append(source)
            return source

        pipeline = EchoAudioPipeline(capture_device="test", capture_offset=0, output_offset=0,
            source_factory=source_factory, canceller_factory=Passthrough,
            monitor_options={"calibration_blocks": 3, "floor": 500})
        nfc = Mock()
        nfc.poll.side_effect = [fixture.uids[0], None, None]
        question = fixture.sample["entries"][0]["questions"][0]
        loop = ReaderLoop(fixture.runtime, nfc, Recognizer(question), pipeline.monitor_factory,
            scan_interval=.001, ask_options={"endpoint_factory": endpoint,
                                             "play_answer": lambda flow: answers.append(flow.answer)})
        self.addCleanup(loop.close)
        loop.tick()
        monitor = loop.monitor
        for level in (0, 0, 0, 1000, 1000, 1000, 1000, 0, 0, 0, 0):
            sources[0].blocks.put(block(level)[:640])
        self.assertTrue(monitor.triggered.wait(2))
        loop.tick()
        self.assertEqual(len(answers), 1)
        self.assertTrue(sources[0].closed)
        self.assertTrue(fixture.runtime.modes.is_playing)


@unittest.skipUnless(find_library("speexdsp"), "SpeexDSP unavailable")
class NativePipelineTests(unittest.TestCase):
    def test_timed_reference_reduces_synthetic_echo(self):
        rng = random.Random(23)
        reference = PlaybackReference()
        previous = [0] * 32
        before, after = [], []

        class Source:
            last_capture_end = None

            def chunks(self, *, cancel=None):
                nonlocal previous
                for i in range(400):
                    samples = [rng.randint(-12000, 12000) for _ in range(320)]
                    capture = pcm(int(x * .55) for x in (previous + samples)[:320])
                    previous = samples[-32:]
                    reference.append(pcm(samples), sample_rate=16000, channels=1, audible_at=1 + i * .02)
                    self.last_capture_end = 1 + (i + 1) * .02
                    if i >= 350:
                        before.append(energy(capture))
                    yield capture

        for i, output in enumerate(TimedEchoInput(Source(), reference).chunks()):
            if i >= 350:
                after.append(energy(output))
        self.assertGreater(10 * math.log10(sum(before) / max(1, sum(after))), 8)


if __name__ == "__main__":
    unittest.main()
