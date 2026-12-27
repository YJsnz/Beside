"""Bounded playback reference indexed by an explicit monotonic audio clock."""

from array import array
from bisect import bisect_right
from collections import deque
import math
import sys
import threading


def _number(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)


class PlaybackReference:
    """Store timestamped S16_LE output and sample it on the capture clock.

    Timestamps describe when the first sample is audible, in monotonic seconds.
    Gaps are unavailable. The caller must clear the buffer after a device reset.
    """

    def __init__(self, *, seconds=3.0):
        if not _number(seconds) or not .1 <= seconds <= 30:
            raise ValueError("reference duration must be between 0.1 and 30 seconds")
        self.seconds = seconds
        self._segments = deque()
        self._lock = threading.Lock()

    def clear(self):
        with self._lock:
            self._segments.clear()

    def append(self, pcm, *, sample_rate, channels, audible_at):
        if (type(sample_rate) is not int or not 8000 <= sample_rate <= 192000
                or type(channels) is not int or not 1 <= channels <= 8
                or not _number(audible_at)):
            raise ValueError("invalid playback format or timestamp")
        if (not isinstance(pcm, bytes) or not pcm or len(pcm) % (2 * channels)
                or len(pcm) / (2 * channels * sample_rate) > self.seconds):
            raise ValueError("invalid or oversized playback chunk")
        samples = array("h")
        samples.frombytes(pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        mono = array("h", (sum(samples[i:i + channels]) // channels
                           for i in range(0, len(samples), channels)))
        end = audible_at + len(mono) / sample_rate
        with self._lock:
            if self._segments and audible_at < self._segments[-1][1] - 1e-7:
                raise ValueError("playback reference overlaps or moves backwards")
            self._segments.append((audible_at, end, sample_rate, mono))
            while self._segments and self._segments[0][1] <= end - self.seconds:
                self._segments.popleft()

    def read(self, *, capture_end, byte_count):
        """Return 16 kHz mono PCM ending at capture_end, or None for any gap."""
        if (not _number(capture_end) or type(byte_count) is not int or byte_count <= 0
                or byte_count % 2 or byte_count / 32000 > self.seconds):
            raise ValueError("invalid capture interval")
        count = byte_count // 2
        start = capture_end - count / 16000
        with self._lock:
            segments = list(self._segments)
        starts = [segment[0] for segment in segments]
        result = array("h")
        for i in range(count):
            timestamp = start + i / 16000
            pos = bisect_right(starts, timestamp + 1e-9) - 1
            if pos < 0:
                return None
            begin, end, rate, samples = segments[pos]
            if timestamp >= end - 1e-9:
                return None
            index = int((timestamp - begin) * rate + 1e-5)
            if index < 0 or index >= len(samples):
                return None
            result.append(samples[index])
        if sys.byteorder != "little":
            result.byteswap()
        return result.tobytes()
