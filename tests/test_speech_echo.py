"""Synthetic, non-recorded echo cancellation tests."""

import math
import random
import unittest
from array import array
from contextlib import closing
from ctypes.util import find_library

from device.reader.speech.echo import EchoCancelledInput, SpeexEchoCanceller


def pcm(samples):
    import sys
    result = array("h", samples)
    if sys.byteorder != "little":
        result.byteswap()
    return result.tobytes()


def energy(data):
    import sys
    samples = array("h")
    samples.frombytes(data)
    if sys.byteorder != "little":
        samples.byteswap()
    return sum(x * x for x in samples) / len(samples)


class EchoInputTests(unittest.TestCase):
    def test_reference_is_requested_per_chunk_and_source_closes(self):
        events = []

        class Source:
            def chunks(self, *, cancel=None):
                try:
                    yield b"ab"
                    yield b"cd"
                finally:
                    events.append("closed")

        class Canceller:
            def process(self, capture, reference):
                events.append((capture, reference))
                return capture.upper()

        source = EchoCancelledInput(Source(), lambda size: b"x" * size, Canceller())
        with closing(source.chunks()) as chunks:
            self.assertEqual(next(chunks), b"AB")
        self.assertEqual(events, [(b"ab", b"xx"), "closed"])

    def test_invalid_config_rejected_before_loading_library(self):
        for config in ({"sample_rate": 8000}, {"frame_samples": 0}, {"filter_samples": 100}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                SpeexEchoCanceller(**config)


@unittest.skipUnless(find_library("speexdsp"), "SpeexDSP is not installed")
class NativeEchoTests(unittest.TestCase):
    def test_frames_bypass_and_lifetime(self):
        with SpeexEchoCanceller() as canceller:
            capture = pcm([100] * 320)
            self.assertEqual(canceller.process(capture, None), capture)
            for rec, ref in ((b"", None), (b"x", None), (capture, b"x")):
                with self.subTest(rec=len(rec)), self.assertRaises(ValueError):
                    canceller.process(rec, ref)
            self.assertEqual(len(canceller.process(capture * 2, capture * 2)), len(capture) * 2)
        canceller.close()
        with self.assertRaises(RuntimeError):
            canceller.process(capture, None)

    def test_synthetic_delayed_echo_is_reduced_after_adaptation(self):
        rng = random.Random(41)
        reference = [rng.randint(-12000, 12000) for _ in range(320 * 400)]
        capture = [int(reference[i - 32] * .55) if i >= 32 else 0 for i in range(len(reference))]
        before, after = [], []
        with SpeexEchoCanceller() as canceller:
            for start in range(0, len(reference), 320):
                rec = pcm(capture[start:start + 320])
                out = canceller.process(rec, pcm(reference[start:start + 320]))
                if start >= 320 * 350:
                    before.append(energy(rec))
                    after.append(energy(out))
        reduction_db = 10 * math.log10(sum(before) / max(1, sum(after)))
        self.assertGreater(reduction_db, 8)


if __name__ == "__main__":
    unittest.main()
