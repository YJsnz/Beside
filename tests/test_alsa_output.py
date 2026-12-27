"""Unit tests for the ALSA adapter; no audio device is opened."""

import subprocess
import unittest
from unittest.mock import Mock

from device.reader.adapters.alsa_output import AlsaOutputError, AlsaPcmOutput


class FakePipe:
    def __init__(self, limit=1000, error=None):
        self.data = bytearray()
        self.limit = limit
        self.error = error
        self.closed = False

    def write(self, data):
        if self.error:
            raise self.error
        count = min(len(data), self.limit)
        self.data.extend(data[:count])
        return count

    def flush(self):
        pass

    def close(self):
        self.closed = True


class FakeProcess:
    def __init__(self, pipe=None, exit_code=0):
        self.stdin = pipe or FakePipe()
        self.exit_code = exit_code
        self.running = True
        self.terminated = False
        self.killed = False
        self.timeout = False

    def poll(self):
        return None if self.running else self.exit_code

    def wait(self, timeout=None):
        if self.timeout:
            raise subprocess.TimeoutExpired("aplay", timeout)
        self.running = False
        return self.exit_code

    def terminate(self):
        self.terminated = True
        self.running = False

    def kill(self):
        self.killed = True
        self.timeout = False
        self.running = False


class AlsaOutputTests(unittest.TestCase):
    def test_abort_discards_output_and_closes(self):
        process = FakeProcess()
        out = AlsaPcmOutput(process_factory=Mock(return_value=process))
        out.write(b"ab")
        out.abort()
        self.assertTrue(process.terminated)
        out.abort()
        out.close()
        with self.assertRaises(AlsaOutputError):
            out.write(b"cd")

    def test_lazy_open_and_command(self):
        process = FakeProcess()
        factory = Mock(return_value=process)
        out = AlsaPcmOutput(16000, 2, "test-device", process_factory=factory)
        factory.assert_not_called()
        self.assertEqual(out.write(b"12345678"), 8)
        self.assertEqual(process.stdin.data, b"12345678")
        factory.assert_called_once_with(
            ["aplay", "-q", "-D", "test-device", "-t", "raw", "-f", "S16_LE", "-r", "16000", "-c", "2"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, bufsize=0,
        )
        out.close()
        self.assertTrue(process.stdin.closed)

    def test_pause_drains_and_resume_reopens(self):
        first, second = FakeProcess(), FakeProcess()
        factory = Mock(side_effect=[first, second])
        out = AlsaPcmOutput(process_factory=factory)
        out.write(b"ab")
        out.pause()
        out.pause()
        self.assertTrue(first.stdin.closed)
        self.assertFalse(first.running)
        with self.assertRaises(AlsaOutputError):
            out.write(b"cd")
        out.resume()
        out.resume()
        out.write(b"cd")
        out.close()
        out.close()
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(second.stdin.data, b"cd")

    def test_short_writes_are_completed(self):
        process = FakeProcess(FakePipe(limit=1))
        with AlsaPcmOutput(process_factory=Mock(return_value=process)) as out:
            self.assertEqual(out.write(b"abcd"), 4)
        self.assertEqual(process.stdin.data, b"abcd")

    def test_broken_pipe_aborts_and_disallows_retry(self):
        process = FakeProcess(FakePipe(error=BrokenPipeError()))
        out = AlsaPcmOutput(process_factory=Mock(return_value=process))
        with self.assertRaises(AlsaOutputError):
            out.write(b"ab")
        self.assertTrue(process.terminated)
        with self.assertRaises(AlsaOutputError):
            out.write(b"ab")
        out.close()

    def test_zero_write_and_failed_exit(self):
        for process in (FakeProcess(FakePipe(limit=0)), FakeProcess(exit_code=1)):
            if process.exit_code:
                process.running = False
            out = AlsaPcmOutput(process_factory=Mock(return_value=process))
            with self.assertRaises(AlsaOutputError):
                out.write(b"ab")
            out.close()

    def test_drain_failure_and_timeout(self):
        for timeout in (False, True):
            process = FakeProcess(exit_code=0 if timeout else 2)
            process.timeout = timeout
            out = AlsaPcmOutput(process_factory=Mock(return_value=process))
            out.write(b"ab")
            with self.assertRaises(AlsaOutputError):
                out.pause()
            if timeout:
                self.assertTrue(process.killed)
            out.close()

    def test_start_failure(self):
        out = AlsaPcmOutput(process_factory=Mock(side_effect=FileNotFoundError()))
        with self.assertRaises(AlsaOutputError):
            out.write(b"ab")
        out.close()

    def test_validation_and_closed_state(self):
        for kwargs in ({"sample_rate": 0}, {"channels": True}, {"device": ""}, {"stop_timeout": float("nan")}):
            with self.assertRaises(ValueError):
                AlsaPcmOutput(**kwargs)
        out = AlsaPcmOutput()
        with self.assertRaises(ValueError):
            out.write(b"a")
        self.assertEqual(out.write(b""), 0)
        out.close()
        for action in (lambda: out.write(b"ab"), out.pause, out.resume):
            with self.assertRaises(AlsaOutputError):
                action()


if __name__ == "__main__":
    unittest.main()
