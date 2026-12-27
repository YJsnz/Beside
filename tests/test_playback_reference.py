import unittest
from array import array
import sys

from device.reader.speech.reference import PlaybackReference


def pcm(values):
    data = array("h", values)
    if sys.byteorder != "little":
        data.byteswap()
    return data.tobytes()


class PlaybackReferenceTests(unittest.TestCase):
    def test_stereo_downmix_and_rate_conversion(self):
        reference = PlaybackReference()
        reference.append(pcm([100, 300, 500, 700] * 80), sample_rate=8000, channels=2, audible_at=10)
        actual = reference.read(capture_end=10.02, byte_count=640)
        self.assertEqual(actual, pcm([200, 200, 600, 600] * 80))

    def test_contiguous_chunks_and_missing_interval(self):
        reference = PlaybackReference()
        reference.append(pcm([100] * 320), sample_rate=16000, channels=1, audible_at=1)
        reference.append(pcm([200] * 320), sample_rate=16000, channels=1, audible_at=1.02)
        self.assertEqual(reference.read(capture_end=1.04, byte_count=1280), pcm([100] * 320 + [200] * 320))
        reference.append(pcm([300] * 320), sample_rate=16000, channels=1, audible_at=1.06)
        self.assertIsNone(reference.read(capture_end=1.08, byte_count=1280))
        reference.clear()
        self.assertIsNone(reference.read(capture_end=1.08, byte_count=640))

    def test_eviction_and_invalid_input(self):
        reference = PlaybackReference(seconds=.1)
        for i in range(3):
            reference.append(pcm([i] * 800), sample_rate=16000, channels=1, audible_at=i * .05)
        self.assertIsNone(reference.read(capture_end=.05, byte_count=1600))
        with self.assertRaises(ValueError):
            reference.append(pcm([1]), sample_rate=16000, channels=1, audible_at=.01)
        with self.assertRaises(ValueError):
            reference.append(b"x", sample_rate=16000, channels=1, audible_at=2)
        with self.assertRaises(ValueError):
            reference.read(capture_end=1, byte_count=3)
        with self.assertRaises(ValueError):
            reference.read(capture_end=float("nan"), byte_count=2)


if __name__ == "__main__":
    unittest.main()
