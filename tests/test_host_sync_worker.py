"""Check retry, cancellation and bounded delays without network access."""

import unittest

from device.reader.sync.host_worker import HostSyncWorker


class StopAfter:
    def __init__(self, count):
        self.count, self.delays = count, []

    def is_set(self):
        return len(self.delays) >= self.count

    def wait(self, delay):
        self.delays.append(delay)
        return self.is_set()


class HostSyncWorkerTests(unittest.TestCase):
    def test_retry_then_recover_and_stop(self):
        outcomes = iter([OSError(), OSError(), (2, 1), (0, 0)])
        statuses = []
        def sync():
            result = next(outcomes)
            if isinstance(result, Exception):
                raise result
            return result
        stop = StopAfter(4)
        HostSyncWorker(sync, interval=30, on_status=lambda *s: statuses.append(s)).run(stop)
        self.assertEqual(stop.delays, [60, 120, 30, 30])
        self.assertEqual([s[1] for s in statuses], ["unavailable", "unavailable", "pending", "ready"])

    def test_backoff_is_bounded_and_invalid_intervals_rejected(self):
        def fail():
            raise OSError()
        stop = StopAfter(8)
        HostSyncWorker(fail, interval=300).run(stop)
        self.assertEqual(stop.delays, [300] * 8)
        for interval in (True, 0, 29, 301, "30"):
            with self.assertRaises(ValueError):
                HostSyncWorker(fail, interval=interval)


if __name__ == "__main__":
    unittest.main()
