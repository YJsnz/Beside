"""Tests for bounded microphone capture without opening a real device."""

import subprocess
import threading
import unittest
from unittest.mock import Mock

from device.reader.adapters.alsa_input import (
    AlsaCaptureError, AlsaPcmInput, CaptureCancelled, CaptureTimeout,
)


class FakeCapture:
    def __init__(self, pcm=b"", code=0, action=None):
        self.pcm, self.returncode, self.action = pcm, code, action
        self.running = True
        self.terminated = False
        self.killed = False

    def poll(self):
        return None if self.running else self.returncode

    def communicate(self, timeout):
        if self.action and self.running:
            self.action()
            raise subprocess.TimeoutExpired("arecord", timeout)
        self.running = False
        return self.pcm, b""

    def terminate(self):
        self.terminated = True
        self.running = False

    def kill(self):
        self.killed = True
        self.running = False


class AlsaInputTests(unittest.TestCase):
    def test_capture_exact_frames_and_command(self):
        process = FakeCapture(b"abcdefgh")
        factory = Mock(return_value=process)
        capture = AlsaPcmInput(4, 1, "test", process_factory=factory)
        self.assertEqual(capture.capture(0.5), b"abcd")
        factory.assert_called_once_with(
            ["arecord", "-q", "-D", "test", "-t", "raw", "-f", "S16_LE", "-r", "4", "-c", "1", "-d", "1"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.assertFalse(process.running)

    def test_cancel_before_start(self):
        event = threading.Event()
        event.set()
        factory = Mock()
        with self.assertRaises(CaptureCancelled):
            AlsaPcmInput(process_factory=factory).capture(cancel=event)
        factory.assert_not_called()

    def test_cancel_during_capture_discards_and_stops(self):
        event = threading.Event()
        process = FakeCapture(b"private", action=event.set)
        with self.assertRaises(CaptureCancelled):
            AlsaPcmInput(process_factory=Mock(return_value=process)).capture(cancel=event)
        self.assertTrue(process.terminated)

    def test_timeout_stops_process(self):
        process = FakeCapture(action=lambda: None)
        clock = Mock(side_effect=[0, 0, 5])
        with self.assertRaises(CaptureTimeout):
            AlsaPcmInput(process_factory=Mock(return_value=process), clock=clock).capture(1)
        self.assertTrue(process.terminated)

    def test_device_failure_and_short_pcm(self):
        for process in (FakeCapture(b"", code=1), FakeCapture(b"a"), FakeCapture(b"ab")):
            with self.assertRaises(AlsaCaptureError):
                AlsaPcmInput(4, process_factory=Mock(return_value=process)).capture(1)
            self.assertFalse(process.running)
        with self.assertRaises(AlsaCaptureError):
            AlsaPcmInput(process_factory=Mock(side_effect=FileNotFoundError())).capture()

    def test_invalid_configuration_and_duration(self):
        for kwargs in ({"sample_rate": 0}, {"sample_rate": 192001}, {"channels": True},
                       {"channels": 9}, {"device": ""}):
            with self.assertRaises(ValueError):
                AlsaPcmInput(**kwargs)
        capture = AlsaPcmInput(process_factory=Mock())
        for seconds in (0, -1, 31, float("nan"), float("inf"), True, "1"):
            with self.assertRaises(ValueError):
                capture.capture(seconds)
        with self.assertRaises(ValueError):
            AlsaPcmInput(192000, 8, process_factory=Mock()).capture(30)


if __name__ == "__main__":
    unittest.main()
