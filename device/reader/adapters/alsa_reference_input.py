"""Nonblocking ALSA capture with estimated monotonic capture timestamps."""

import ctypes
from ctypes.util import find_library
import errno
import math
import threading
import time

from .alsa_input import AlsaCaptureError, CaptureCancelled, CaptureTimeout


class NativeAlsaTimedInput:
    """Yield 100 ms mono S16_LE blocks and expose last_capture_end.

    The end timestamp is an estimate based on ALSA capture delay. It is None
    when ALSA cannot report delay. The consumer must close the generator.
    """

    def __init__(self, device="plughw:CARD=Device,DEV=0", *, stall_timeout=3.0,
                 capture_offset=0.0, clock=time.monotonic):
        if (not isinstance(device, str) or not device.strip() or "\0" in device
                or isinstance(stall_timeout, bool) or not isinstance(stall_timeout, (int, float))
                or not math.isfinite(stall_timeout) or stall_timeout <= 0
                or isinstance(capture_offset, bool) or not isinstance(capture_offset, (int, float))
                or not math.isfinite(capture_offset) or abs(capture_offset) > 2):
            raise ValueError("invalid timed capture configuration")
        self.device, self.stall_timeout, self.offset, self.clock = device, stall_timeout, capture_offset, clock
        self.last_capture_end = None
        self._active = threading.Lock()

    @staticmethod
    def _load():
        path = find_library("asound")
        if not path:
            raise AlsaCaptureError("ALSA library unavailable")
        lib = ctypes.CDLL(path)
        signatures = {
            "snd_pcm_open": ([ctypes.POINTER(ctypes.c_void_p), ctypes.c_char_p, ctypes.c_int, ctypes.c_int], ctypes.c_int),
            "snd_pcm_set_params": ([ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
                                    ctypes.c_uint, ctypes.c_int, ctypes.c_uint], ctypes.c_int),
            "snd_pcm_format_value": ([ctypes.c_char_p], ctypes.c_int),
            "snd_pcm_wait": ([ctypes.c_void_p, ctypes.c_int], ctypes.c_int),
            "snd_pcm_readi": ([ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong], ctypes.c_long),
            "snd_pcm_delay": ([ctypes.c_void_p, ctypes.POINTER(ctypes.c_long)], ctypes.c_int),
            "snd_pcm_drop": ([ctypes.c_void_p], ctypes.c_int),
            "snd_pcm_close": ([ctypes.c_void_p], ctypes.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, result
        return lib

    def chunks(self, *, cancel=None):
        if not self._active.acquire(blocking=False):
            raise AlsaCaptureError("capture is already active")
        handle, lib = ctypes.c_void_p(), None
        try:
            self.last_capture_end = None
            if cancel is not None and cancel.is_set():
                raise CaptureCancelled("capture cancelled")
            lib = self._load()
            # Capture stream 1, nonblocking mode 1, interleaved access 3.
            code = lib.snd_pcm_open(ctypes.byref(handle), self.device.encode(), 1, 1)
            if code < 0:
                raise AlsaCaptureError(f"ALSA capture open failed: {code}")
            code = lib.snd_pcm_set_params(handle, lib.snd_pcm_format_value(b"S16_LE"), 3, 1, 16000, 1, 80000)
            if code < 0:
                raise AlsaCaptureError(f"ALSA capture configuration failed: {code}")
            deadline = self.clock() + self.stall_timeout
            pending = bytearray()
            while True:
                if cancel is not None and cancel.is_set():
                    raise CaptureCancelled("capture cancelled")
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise CaptureTimeout("ALSA capture stalled")
                ready = lib.snd_pcm_wait(handle, max(1, min(100, int(remaining * 1000))))
                if ready < 0:
                    raise AlsaCaptureError(f"ALSA capture wait failed: {ready}")
                if not ready:
                    continue
                size = (3200 - len(pending)) // 2
                data = ctypes.create_string_buffer(size * 2)
                count = lib.snd_pcm_readi(handle, data, size)
                if count == -errno.EAGAIN:
                    continue
                if count <= 0 or count > size:
                    raise AlsaCaptureError(f"ALSA capture read failed: {count}")
                pending.extend(data.raw[:count * 2])
                deadline = self.clock() + self.stall_timeout
                if len(pending) == 3200:
                    delay = ctypes.c_long()
                    before = self.clock()
                    status = lib.snd_pcm_delay(handle, ctypes.byref(delay))
                    after = self.clock()
                    self.last_capture_end = ((before + after) / 2 - delay.value / 16000 + self.offset
                                             if status >= 0 and delay.value >= 0 else None)
                    yield bytes(pending)
                    pending.clear()
        finally:
            if handle and lib is not None:
                lib.snd_pcm_drop(handle)
                lib.snd_pcm_close(handle)
            self.last_capture_end = None
            self._active.release()
