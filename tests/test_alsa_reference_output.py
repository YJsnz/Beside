import ctypes
from ctypes.util import find_library
import sys
import unittest

from device.reader.adapters.alsa_output import AlsaOutputError
from device.reader.adapters.alsa_reference_output import NativeAlsaReferenceOutput
from device.reader.speech.reference import PlaybackReference


class FakeAlsa:
    def __init__(self, delay=1600, write=320):
        self.delay, self.write_result = delay, write
        self.events = []

    def snd_pcm_writei(self, handle, data, frames):
        return min(frames, self.write_result)

    def snd_pcm_delay(self, handle, delay):
        ctypes.cast(delay, ctypes.POINTER(ctypes.c_long))[0] = self.delay
        return 0

    def snd_pcm_drain(self, handle):
        self.events.append("drain")
        return 0

    def snd_pcm_drop(self, handle):
        self.events.append("drop")
        return 0

    def snd_pcm_close(self, handle):
        self.events.append("close")
        return 0


class FakeOutput(NativeAlsaReferenceOutput):
    def _open(self):
        self._lib = FakeAlsa()
        self._handle = ctypes.c_void_p(1)


class ReferenceOutputTests(unittest.TestCase):
    def test_delay_timestamp_pause_resume_and_abort(self):
        ref = PlaybackReference()
        output = FakeOutput(sample_rate=16000, reference=ref, clock=lambda: 10)
        self.assertEqual(output.write(b"\x01\x00" * 320), 640)
        self.assertEqual(ref.read(capture_end=10.1, byte_count=640), b"\x01\x00" * 320)
        lib = output._lib
        output.pause()
        self.assertEqual(lib.events, ["drain", "close"])
        with self.assertRaises(AlsaOutputError):
            output.write(b"\x00\x00")
        output.resume()
        output.write(b"\x00\x00" * 320)
        lib = output._lib
        output.abort()
        self.assertEqual(lib.events, ["drop", "close"])
        self.assertIsNone(ref.read(capture_end=10.1, byte_count=640))
        output.close()

    def test_write_failure_clears_reference_and_closes(self):
        ref = PlaybackReference()
        output = FakeOutput(sample_rate=16000, reference=ref)
        output._open()
        output._lib.write_result = -32
        lib = output._lib
        with self.assertRaises(AlsaOutputError):
            output.write(b"\x00\x00" * 320)
        self.assertEqual(lib.events, ["drop", "close"])
        with self.assertRaises(AlsaOutputError):
            output.write(b"\x00\x00")

    def test_invalid_format(self):
        with self.assertRaises(ValueError):
            NativeAlsaReferenceOutput(sample_rate=0)
        output = FakeOutput()
        with self.assertRaises(ValueError):
            output.write(b"x")
        output.close()


@unittest.skipUnless(sys.platform.startswith("linux") and find_library("asound"), "ALSA unavailable")
class NativeNullTests(unittest.TestCase):
    def test_null_device_lifecycle(self):
        output = NativeAlsaReferenceOutput(sample_rate=16000, device="null", reference=PlaybackReference())
        try:
            self.assertEqual(output.write(b"\x00\x00" * 320), 640)
            output.pause()
            output.resume()
            self.assertEqual(output.write(b"\x00\x00" * 320), 640)
        finally:
            output.close()


if __name__ == "__main__":
    unittest.main()
