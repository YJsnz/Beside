"""Experimental energy-gated microphone monitor for a live hardware check.

This is not acoustic echo cancellation. The initial playback interval measures
leakage, and a sustained level above that baseline requests an interruption.
All PCM stays in bounded memory and is discarded on close.
"""

from array import array
from collections import deque
from contextlib import closing
import math
import queue
import sys
import threading

from device.reader.adapters.alsa_stream import AlsaStreamingInput


def rms(pcm):
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    return math.sqrt(sum(x * x for x in samples) / len(samples)) if samples else 0


class BargeInMonitor:
    def __init__(self, source=None, *, calibration_blocks=12, floor=650, multiplier=2.5, consecutive_blocks=4):
        if (calibration_blocks < 3 or floor <= 0 or multiplier <= 1 or type(consecutive_blocks) is not int
                or not 2 <= consecutive_blocks <= 10):
            raise ValueError("invalid barge-in thresholds")
        self.source = source if source is not None else AlsaStreamingInput()
        self.calibration_blocks = calibration_blocks
        self.consecutive_blocks = consecutive_blocks
        self.floor, self.multiplier = floor, multiplier
        self.stop_event = threading.Event()
        self.triggered = threading.Event()
        self.ready = threading.Event()
        self.audio = queue.Queue(maxsize=200)
        self.error = None
        self.threshold = None
        self.thread = None

    def start(self):
        if self.thread is not None:
            raise RuntimeError("monitor already started")
        self.thread = threading.Thread(target=self._watch, daemon=True)
        self.thread.start()
        return self

    def _watch(self):
        baseline, recent, consecutive = [], deque(maxlen=self.consecutive_blocks + 1), 0
        try:
            with closing(self.source.chunks(cancel=self.stop_event)) as chunks:
                for chunk in chunks:
                    if self.stop_event.is_set():
                        break
                    if self.triggered.is_set():
                        self.audio.put_nowait(chunk)
                        continue
                    level = rms(chunk)
                    recent.append(chunk)
                    if len(baseline) < self.calibration_blocks:
                        baseline.append(level)
                        if len(baseline) == self.calibration_blocks:
                            ordered = sorted(baseline)
                            self.threshold = max(self.floor, ordered[math.ceil(0.95 * len(ordered)) - 1]
                                                 * self.multiplier)
                            self.ready.set()
                        continue
                    consecutive = consecutive + 1 if level > self.threshold else 0
                    if consecutive >= self.consecutive_blocks:
                        for previous in recent:
                            self.audio.put_nowait(previous)
                        self.triggered.set()
                if not self.stop_event.is_set():
                    raise RuntimeError("microphone stream ended")
        except Exception as error:
            if not self.stop_event.is_set():
                self.error = error
                self.triggered.set()

    def chunks(self, *, cancel=None):
        """Supply the buffered onset and following live blocks to the question flow."""
        try:
            while not self.stop_event.is_set():
                if cancel is not None and cancel.is_set():
                    return
                if self.error is not None:
                    raise self.error
                try:
                    yield self.audio.get(timeout=0.1)
                except queue.Empty:
                    continue
        finally:
            self.stop()

    def stop(self):
        self.stop_event.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=4)
            if self.thread.is_alive():
                raise RuntimeError("microphone monitor did not stop")
        while True:
            try:
                self.audio.get_nowait()
            except queue.Empty:
                break
