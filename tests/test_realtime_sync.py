import json
import unittest
from unittest.mock import Mock, patch

from device.reader.sync.realtime import RealtimeSync, WssTransport
from device.reader.sync.https_client import ClientConfigurationError, ReadingSyncError


class RealtimeTests(unittest.TestCase):
    def test_heartbeat_reconnect_and_pull_before_notification(self):
        now = [0]
        first, second = Mock(), Mock()
        first.receive.side_effect = [None, '{"type":"heartbeat"}', None, RuntimeError()]
        second.receive.return_value = '{"type":"changed"}'
        connect = Mock(side_effect=[first, second])
        pull = Mock()
        sync = RealtimeSync(connect, pull, clock=lambda: now[0], jitter=lambda a, b: 0)
        self.assertEqual(sync.tick(), "connected")
        pull.assert_called_once()
        now[0] = 30
        self.assertEqual(sync.tick(), "connected")
        first.send.assert_called_once_with(json.dumps({"type": "heartbeat"}))
        now[0] = 60
        sync.tick()
        now[0] = 61
        self.assertEqual(sync.tick(), "disconnected")
        first.close.assert_called_once()
        self.assertEqual(sync.tick(), "backoff")
        now[0] = 62
        self.assertEqual(sync.tick(), "connected")
        self.assertEqual(pull.call_count, 3)
        self.assertEqual(sync.last_sync, 62)
        sync.close()
        self.assertEqual(sync.tick(), "stopped")

    def test_missing_heartbeat_and_pull_failure_do_not_advance_sync(self):
        now = [0]
        transport = Mock()
        transport.receive.return_value = None
        pull = Mock()
        sync = RealtimeSync(lambda: transport, pull, clock=lambda: now[0], jitter=lambda a, b: 0)
        sync.tick()
        now[0] = 90
        self.assertEqual(sync.tick(), "disconnected")
        pull.side_effect = RuntimeError()
        now[0] = 91
        self.assertEqual(sync.tick(), "disconnected")
        self.assertEqual(sync.last_sync, 0)

    def test_wss_configuration_rejects_unsafe_urls(self):
        for url in ("ws://example.org", "wss://user@example.org", "wss://example.org/?token=x"):
            with self.assertRaises(ClientConfigurationError):
                WssTransport(url, "token")
