"""Optional ALSA playback sink with estimated audible-time reference stamps."""

import ctypes
from ctypes.util import find_library
import math
import time

from .alsa_output import AlsaOutputError


class NativeAlsaReferenceOutput:
    """A synchronous S16_LE sink. Use one writing thread per instance.

    ALSA delay estimates the DAC time. Acoustic and capture latency still need
    calibration on the actual devices. The reference is optional for playback.
    """

    def __init__(self, sample_rate=22050, channels=1, device="plughw:CARD=Device,DEV=0", *,
                 reference=None, output_offset=0.0, clock=time.monotonic):
        if (type(sample_rate) is not int or not 8000 <= sample_rate <= 192000
                or type(channels) is not int or not 1 <= channels <= 8
                or not isinstance(device, str) or not device.strip() or "\0" in device
                or isinstance(output_offset, bool) or not isinstance(output_offset, (int, float))
                or not math.isfinite(output_offset) or abs(output_offset) > 2):
            raise ValueError("invalid native ALSA configuration")
        self.rate, self.channels, self.device = sample_rate, channels, device
        self.reference, self.offset, self.clock = reference, output_offset, clock
        self._handle = ctypes.c_void_p()
        self._closed = self._failed = self._paused = False
        self._last_end = None
        self._lib = None

    def _load(self):
        if self._lib is not None:
            return
        path = find_library("asound")
        if not path:
            raise AlsaOutputError("ALSA library unavailable")
        lib = ctypes.CDLL(path)
        signatures = {
            "snd_pcm_open": ([ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p, ctypes.c_int, ctypes.c_int], ctypes.c_int),
            "snd_pcm_set_params": ([ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
                                    ctypes.c_uint, ctypes.c_int, ctypes.c_uint], ctypes.c_int),
            "snd_pcm_writei": ([ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong], ctypes.c_long),
            "snd_pcm_delay": ([ctypes.c_void_p, ctypes.POINTER(ctypes.c_long)], ctypes.c_int),
            "snd_pcm_drain": ([ctypes.c_void_p], ctypes.c_int),
            "snd_pcm_drop": ([ctypes.c_void_p], ctypes.c_int),
            "snd_pcm_close": ([ctypes.c_void_p], ctypes.c_int),
            "snd_pcm_format_value": ([ctypes.c_char_p], ctypes.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, result
        self._lib = lib

    def _open(self):
        self._load()
        # Playback stream 0, interleaved read/write access 3.
        code = self._lib.snd_pcm_open(ctypes.byref(self._handle), self.device.encode(), 0, 0)
        if code < 0:
            raise AlsaOutputError(f"ALSA open failed: {code}")
        fmt = self._lib.snd_pcm_format_value(b"S16_LE")
        code = self._lib.snd_pcm_set_params(self._handle, fmt, 3, self.channels, self.rate, 1, 80000)
        if code < 0:
            self._release(drain=False)
            raise AlsaOutputError(f"ALSA configuration failed: {code}")

    def validate_format(self, sample_rate, channels, sample_width):
        if (sample_rate, channels, sample_width) != (self.rate, self.channels, 2):
            raise ValueError("ALSA format mismatch")

    def _forget(self):
        self._last_end = None
        if self.reference is not None:
            self.reference.clear()

    def _stamp(self, pcm, frames):
        if self.reference is None:
            return
        delay = ctypes.c_long()
        before = self.clock()
        code = self._lib.snd_pcm_delay(self._handle, ctypes.byref(delay))
        after = self.clock()
        if code < 0 or delay.value < 0 or frames / self.rate > self.reference.seconds:
            self._forget()
            return
        start = (before + after) / 2 + (delay.value - frames) / self.rate + self.offset
        if self._last_end is not None:
            if abs(start - self._last_end) <= .02:
                start = self._last_end
            elif start < self._last_end:
                self._forget()
        self.reference.append(pcm, sample_rate=self.rate, channels=self.channels, audible_at=start)
        self._last_end = start + frames / self.rate

    def write(self, pcm):
        if self._closed or self._failed or self._paused:
            raise AlsaOutputError("output is closed, failed or paused")
        width = 2 * self.channels
        if not isinstance(pcm, bytes) or len(pcm) % width:
            raise ValueError("pcm must contain whole S16_LE frames")
        if not pcm:
            return 0
        try:
            if not self._handle:
                self._open()
            data = ctypes.create_string_buffer(pcm)
            offset = 0
            while offset < len(pcm):
                frames = (len(pcm) - offset) // width
                written = self._lib.snd_pcm_writei(self._handle, ctypes.byref(data, offset), frames)
                if written <= 0 or written > frames:
                    raise AlsaOutputError(f"ALSA write failed: {written}")
                end = offset + written * width
                self._stamp(pcm[offset:end], written)
                offset = end
        except Exception:
            self._failed = True
            self._forget()
            self._release(drain=False)
            raise
        return len(pcm)

    def _release(self, *, drain):
        if not self._handle:
            return
        handle, self._handle = self._handle, ctypes.c_void_p()
        try:
            code = (self._lib.snd_pcm_drain(handle) if drain else self._lib.snd_pcm_drop(handle))
        finally:
            self._lib.snd_pcm_close(handle)
        if code < 0 and drain:
            self._forget()
            self._failed = True
            raise AlsaOutputError(f"ALSA drain failed: {code}")

    def pause(self):
        if self._closed or self._failed:
            raise AlsaOutputError("output is closed or failed")
        if not self._paused:
            self._release(drain=True)
            self._paused = True

    def resume(self):
        if self._closed or self._failed:
            raise AlsaOutputError("output is closed or failed")
        self._paused = False

    def close(self):
        if not self._closed:
            self._closed = True
            self._release(drain=True)

    def abort(self):
        if not self._closed:
            self._closed = True
            self._forget()
            self._release(drain=False)
