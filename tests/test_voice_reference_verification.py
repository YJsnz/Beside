"""Verify the edited reference against a supplied source without private files."""
from array import array
from pathlib import Path
import sys
import tempfile
import unittest
import wave

from lab.voice.verify_voice_reference import verify


def write_wav(path, values, rate=48000):
    samples = array("h", values)
    if sys.byteorder != "little":
        samples.byteswap()
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(samples.tobytes())


class VoiceReferenceTests(unittest.TestCase):
    def test_prefix_match_and_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.wav", Path(tmp) / "b.wav"
            write_wav(a, [100, -80] * 20)
            write_wav(b, [101, -80] * 20)
            self.assertEqual(verify(a, b, frames=20)["maximum_channel_sum_difference"], 1)
            write_wav(b, [110, -80] * 20)
            with self.assertRaises(ValueError):
                verify(a, b, frames=20)
            write_wav(b, [100, -80] * 10)
            with self.assertRaises(ValueError):
                verify(a, b, frames=20)
            write_wav(b, [100, -80] * 20, rate=16000)
            with self.assertRaises(ValueError):
                verify(a, b, frames=20)
