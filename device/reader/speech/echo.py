"""Frame-based SpeexDSP echo cancellation for synchronized PCM streams."""

import ctypes
from ctypes.util import find_library


class SpeexEchoCanceller:
    """Process mono S16_LE frames. The caller must align the playback reference."""

    def __init__(self, *, sample_rate=16000, frame_samples=320, filter_samples=3200):
        if (sample_rate != 16000 or type(frame_samples) is not int or frame_samples < 80
                or frame_samples > 640 or type(filter_samples) is not int
                or filter_samples < frame_samples or filter_samples > 16000):
            raise ValueError("invalid echo cancellation configuration")
        library = find_library("speexdsp")
        if not library:
            raise RuntimeError("SpeexDSP is unavailable")
        self._lib = ctypes.CDLL(library)
        self._lib.speex_echo_state_init.argtypes = [ctypes.c_int, ctypes.c_int]
        self._lib.speex_echo_state_init.restype = ctypes.c_void_p
        self._lib.speex_echo_state_destroy.argtypes = [ctypes.c_void_p]
        self._lib.speex_echo_state_destroy.restype = None
        self._lib.speex_echo_state_reset.argtypes = [ctypes.c_void_p]
        self._lib.speex_echo_state_reset.restype = None
        self._lib.speex_echo_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        self._lib.speex_echo_ctl.restype = ctypes.c_int
        self._lib.speex_echo_cancellation.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_int16)] * 3
        self._lib.speex_echo_cancellation.restype = None
        self._state = self._lib.speex_echo_state_init(frame_samples, filter_samples)
        if not self._state:
            raise RuntimeError("cannot create SpeexDSP echo state")
        rate = ctypes.c_int(sample_rate)
        if self._lib.speex_echo_ctl(self._state, 24, ctypes.byref(rate)) != 0:
            self.close()
            raise RuntimeError("cannot configure SpeexDSP sample rate")
        self.frame_samples = frame_samples

    def process(self, capture: bytes, reference: bytes | None) -> bytes:
        if not self._state:
            raise RuntimeError("echo canceller is closed")
        frame_bytes = self.frame_samples * 2
        if not isinstance(capture, bytes) or not capture or len(capture) % frame_bytes:
            raise ValueError("capture must contain complete PCM frames")
        if reference is None:
            self._lib.speex_echo_state_reset(self._state)
            return capture
        if not isinstance(reference, bytes) or len(reference) != len(capture):
            raise ValueError("reference must match capture length")
        # Speex consumes native-endian int16 samples. The public interface is S16_LE.
        import sys
        from array import array
        frame_type = ctypes.c_int16 * self.frame_samples
        result = bytearray()
        for offset in range(0, len(capture), frame_bytes):
            rec, play = capture[offset:offset + frame_bytes], reference[offset:offset + frame_bytes]
            if sys.byteorder != "little":
                rec_array, play_array = array("h"), array("h")
                rec_array.frombytes(rec)
                play_array.frombytes(play)
                rec_array.byteswap()
                play_array.byteswap()
                rec, play = rec_array.tobytes(), play_array.tobytes()
            rec_frame, play_frame, out = frame_type.from_buffer_copy(rec), frame_type.from_buffer_copy(play), frame_type()
            self._lib.speex_echo_cancellation(self._state, rec_frame, play_frame, out)
            data = bytes(out)
            if sys.byteorder != "little":
                samples = array("h")
                samples.frombytes(data)
                samples.byteswap()
                data = samples.tobytes()
            result.extend(data)
        return bytes(result)

    def close(self):
        if self._state:
            self._lib.speex_echo_state_destroy(self._state)
            self._state = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class EchoCancelledInput:
    """Wrap a chunk source with a caller-supplied, time-aligned reference provider.

    The provider receives the capture byte count and returns equal-length PCM or
    None when alignment is unavailable. The caller owns the canceller lifetime.
    """

    def __init__(self, source, reference_provider, canceller):
        self.source, self.reference_provider, self.canceller = source, reference_provider, canceller

    def chunks(self, *, cancel=None):
        from contextlib import closing
        with closing(self.source.chunks(cancel=cancel)) as chunks:
            for capture in chunks:
                yield self.canceller.process(capture, self.reference_provider(len(capture)))
