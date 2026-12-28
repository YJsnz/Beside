"""Idle playback, authorization freshness and durable receipt recovery."""
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from device.reader.sync.history_encouragement import IdleEncouragements


class ImmediateExecutor:
    def submit(self, fn, *args):
        future = Future()
        try:
            future.set_result(fn(*args))
        except Exception as exc:
            future.set_exception(exc)
        return future

    def shutdown(self, **kwargs):
        pass


class FakeClient:
    def __init__(self):
        self.items = [{"id":"message", "text":"继续加油，我陪着你！"}]
        self.receipts = []
        self.offline = False

    def fetch(self, profile):
        if self.offline:
            raise OSError()
        return self.items

    def acknowledge(self, profile, key, outcome):
        if self.offline:
            raise OSError()
        self.receipts.append((profile, key, outcome))
        return True


class IdleHistoryEncouragementTests(unittest.TestCase):
    def test_play_once_and_retry_receipt(self):
        with TemporaryDirectory() as folder:
            now = [10.0]
            client = FakeClient()
            access = SimpleNamespace(grants=lambda: [
                SimpleNamespace(binding=SimpleNamespace(child_id="child", profile_id="profile"))])
            played = []
            path = Path(folder) / "receipts.db"
            def make():
                return IdleEncouragements(path, "binding", access, client, played.append,
                                          clock=lambda: now[0], executor=ImmediateExecutor())
            gate = make()
            self.assertEqual(gate.tick("child", idle=False), 0)
            gate.tick("child", idle=True)  # fetch
            self.assertEqual(gate.tick("other", idle=True), 0)
            self.assertEqual(played, [])
            gate.tick("child", idle=True)
            self.assertEqual(gate.tick("child", idle=True), 1)
            self.assertEqual(len(played), 1)
            client.offline = True
            gate.tick("child", idle=True)  # receipt request
            gate.tick("child", idle=True)  # failure
            self.assertEqual(client.receipts, [])
            gate.close()
            client.offline = False
            gate = make()
            gate.tick("child", idle=True)
            gate.tick("child", idle=True)
            self.assertEqual(client.receipts, [("profile","message","played")])
            gate.tick("child", idle=True)
            gate.tick("child", idle=True)
            self.assertEqual(len(played), 1)
            gate.close()

    def test_crash_and_stale_fetch_do_not_replay(self):
        with TemporaryDirectory() as folder:
            now = [10.0]
            client = FakeClient()
            access = SimpleNamespace(grants=lambda: [
                SimpleNamespace(binding=SimpleNamespace(child_id="child", profile_id="profile"))])
            played = []
            path = Path(folder) / "receipts.db"
            gate = IdleEncouragements(path, "binding", access, client, played.append,
                                      clock=lambda: now[0], executor=ImmediateExecutor())
            gate.tick("child", idle=True)
            now[0] += 6
            self.assertEqual(gate.tick("child", idle=True), 0)
            gate.db.execute("INSERT INTO encouragement_receipts(scope,profile,id,outcome) VALUES "
                            "('binding','profile','message','started')")
            gate.db.commit()
            gate.close()
            gate = IdleEncouragements(path, "binding", access, client, played.append,
                                      clock=lambda: now[0], executor=ImmediateExecutor())
            gate.tick("child", idle=True)
            gate.tick("child", idle=True)
            self.assertEqual(client.receipts, [("profile","message","interrupted")])
            self.assertEqual(played, [])
            gate.close()
