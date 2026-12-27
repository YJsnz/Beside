import ctypes
from contextlib import closing
from ctypes.util import find_library
import sys
import threading
import unittest

from device.reader.adapters.alsa_input import AlsaCaptureError, CaptureCancelled
from device.reader.adapters.alsa_reference_input import NativeAlsaTimedInput


class FakeCapture:
    def __init__(self):
        self.events = []
        self.delay = 160
        self.read_result = 800

    def snd_pcm_open(self, handle, *_):
        ctypes.cast(handle, ctypes.POINTER(ctypes.c_void_p))[0] = 1
        return 0

    def snd_pcm_format_value(self, _):
        return 2

    def snd_pcm_set_params(self, *_):
        return 0

    def snd_pcm_wait(self, *_):
        return 1

    def snd_pcm_readi(self, handle, data, size):
        count = min(size, self.read_result)
        if count > 0:
            ctypes.memset(data, 0, count * 2)
        return count

    def snd_pcm_delay(self, handle, delay):
        ctypes.cast(delay, ctypes.POINTER(ctypes.c_long))[0] = self.delay
        return 0

    def snd_pcm_drop(self, _):
        self.events.append("drop")

    def snd_pcm_close(self, _):
        self.events.append("close")


class FakeInput(NativeAlsaTimedInput):
    def __init__(self, lib, **kwargs):
        super().__init__(**kwargs)
        self.lib = lib

    def _load(self):
        return self.lib


class TimedInputTests(unittest.TestCase):
    def test_partial_reads_timestamp_and_cleanup(self):
        lib = FakeCapture()
        source = FakeInput(lib, clock=lambda: 10, capture_offset=.02)
        with closing(source.chunks()) as chunks:
            self.assertEqual(next(chunks), bytes(3200))
            self.assertAlmostEqual(source.last_capture_end, 10.01)
            with self.assertRaises(AlsaCaptureError):
                next(source.chunks())
        self.assertIsNone(source.last_capture_end)
        self.assertEqual(lib.events, ["drop", "close"])

    def test_cancel_and_read_error_close(self):
        lib = FakeCapture()
        source = FakeInput(lib)
        stop = threading.Event()
        stop.set()
        with self.assertRaises(CaptureCancelled):
            next(source.chunks(cancel=stop))
        lib.read_result = -32
        with self.assertRaises(AlsaCaptureError):
            next(source.chunks())
        self.assertEqual(lib.events, ["drop", "close"])


@unittest.skipUnless(sys.platform.startswith("linux") and find_library("asound"), "ALSA unavailable")
class NativeCaptureTests(unittest.TestCase):
    def test_null_capture_lifecycle(self):
        source = NativeAlsaTimedInput("null")
        with closing(source.chunks()) as chunks:
            self.assertEqual(len(next(chunks)), 3200)
        self.assertIsNone(source.last_capture_end)


if __name__ == "__main__":
    unittest.main()
