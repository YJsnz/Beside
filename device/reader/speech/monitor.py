"""Bounded microphone onset monitoring for spoken interruptions.

Energy gating is a provisional detector. It does not cancel speaker echo;
the host must calibrate and validate it against the actual audio hardware.
"""

from array import array
from collections import deque
from contextlib import closing
import math
import queue
import sys
import threading


def rms(pcm):
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    return math.sqrt(sum(x * x for x in samples) / len(samples)) if samples else 0


class SpeechMonitor:
    """One-use monitor. PCM stays in bounded memory and is discarded on stop."""

    def __init__(self, source, *, calibration_blocks=12, floor=650, multiplier=2.5, capacity=100):
        if (type(calibration_blocks) is not int or calibration_blocks < 3 or
                type(capacity) is not int or capacity < 4 or floor <= 0 or multiplier <= 1):
            raise ValueError("invalid speech monitor thresholds")
        self.source = source
        self.calibration_blocks, self.floor, self.multiplier = calibration_blocks, floor, multiplier
        self._queue = queue.Queue(maxsize=capacity)
        self._stop = threading.Event()
        self.triggered = threading.Event()
        self._thread = None
        self._error = None

    def start(self):
        if self._thread is not None:
            raise RuntimeError("monitor already started")
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()
        return self

    def _watch(self):
        baseline, recent, consecutive = [], deque(maxlen=3), 0
        try:
            with closing(self.source.chunks(cancel=self._stop)) as chunks:
                for block in chunks:
                    if self._stop.is_set():
                        return
                    if self.triggered.is_set():
                        self._queue.put_nowait(block)
                        continue
                    level = rms(block)
                    recent.append(block)
                    if len(baseline) < self.calibration_blocks:
                        baseline.append(level)
                        continue
                    threshold = max(self.floor, sorted(baseline)[math.ceil(len(baseline) * .95) - 1]
                                    * self.multiplier)
                    consecutive = consecutive + 1 if level > threshold else 0
                    if consecutive >= 2:
                        for previous in recent:
                            self._queue.put_nowait(previous)
                        self.triggered.set()
            if not self._stop.is_set():
                raise RuntimeError("microphone stream ended")
        except Exception as error:
            if not self._stop.is_set():
                self._error = error
                self.triggered.set()

    def check(self):
        if self._error is not None:
            raise RuntimeError("speech monitor failed") from self._error

    def chunks(self, *, cancel=None):
        if not self.triggered.is_set():
            raise RuntimeError("speech has not been detected")
        try:
            while not self._stop.is_set() and not (cancel is not None and cancel.is_set()):
                self.check()
                try:
                    yield self._queue.get(timeout=.1)
                except queue.Empty:
                    continue
        finally:
            self.stop()

    def stop(self):
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=4)
            if self._thread.is_alive():
                raise RuntimeError("speech monitor did not stop")
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
