import unittest
from contextlib import closing
import json
from unittest.mock import Mock

from device.reader.sync.coordinator import SyncCoordinator
from device.reader.sync.change_pull import ChangePullClient
from device.reader.sync.replica import SyncReplica
from test_question_sync import FakeResponse
from test_sync_replica import page, change


class CoordinatorTests(unittest.TestCase):
    def test_https_fallback_and_critical_refresh(self):
        now = [0]
        connect = Mock(side_effect=OSError())
        pull = Mock()
        sync = SyncCoordinator(connect, pull, clock=lambda: now[0], jitter=lambda a, b: 0)
        self.assertEqual(sync.tick(), "disconnected")
        self.assertEqual(pull.call_count, 1)
        now[0] = 10
        sync.tick()
        self.assertEqual(pull.call_count, 1)
        sync.request_refresh()
        sync.tick()
        self.assertEqual(pull.call_count, 2)
        now[0] = 40
        sync.tick()
        self.assertEqual(pull.call_count, 3)

    def test_failed_pull_does_not_refresh_last_sync(self):
        now = [0]
        socket = Mock()
        socket.receive.return_value = None
        pull = Mock()
        sync = SyncCoordinator(lambda: socket, pull, clock=lambda: now[0])
        sync.tick()
        now[0] = 30
        pull.side_effect = OSError()
        self.assertEqual(sync.tick(), "https_unavailable")
        self.assertEqual(sync.last_sync, 0)
        sync.close()
        self.assertEqual(sync.tick(), "stopped")

    def test_disconnected_wss_still_applies_published_plan(self):
        now = [0]
        responses = iter([page(None, "c1", [change("plan", "p", {"revision": 1})]),
                          page("c1", "c2", [change("plan", "p", None)])])
        client = ChangePullClient("https://example.invalid", lambda: "token",
            transport=lambda *args: FakeResponse(body=json.dumps(next(responses))))
        with closing(SyncReplica(":memory:", scope="binding-1")) as replica:
            sync = SyncCoordinator(Mock(side_effect=OSError()), lambda: client.pull_once(replica),
                                   clock=lambda: now[0], jitter=lambda a, b: 0)
            sync.tick()
            self.assertEqual(replica.get("plan", "p"), {"revision": 1})
            now[0] = 30
            sync.tick()
            self.assertIsNone(replica.get("plan", "p"))
            self.assertEqual(replica.cursor, "c2")
