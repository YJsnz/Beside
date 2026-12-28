import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock

from device.reader.sync.reminders import ReminderInbox
from device.reader.sync.replica import SyncReplica


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.replica = SyncReplica(root / "replica.db", scope="device")
        self.inbox = ReminderInbox(root / "receipts.db", self.replica, clock_ms=lambda: 100)
        self.item = {"profileId": "child", "assignmentId": "assignment", "status": "pending", "dueAtMs": 50,
                     "expiresAtMs": 150, "audioId": "approved"}
        self.order = []
        self.acks = []

    def tearDown(self):
        self.inbox.close()
        self.replica.close()
        self.tmp.cleanup()

    def apply(self, items):
        self.replica.apply({"version": 1, "scope": "device", "mode": "snapshot",
            "fromCursor": self.replica.cursor, "nextCursor": str(int(self.replica.cursor or 0) + 1),
            "changes": [{"kind": "reminder", "id": key, "value": value} for key, value in items]})

    def cycle(self, **overrides):
        callbacks = dict(reconcile=lambda: self.order.append("reconcile"),
            sync_progress=lambda: self.order.append("progress"), authorize=lambda p, a, assignment: a == "approved",
            play=lambda audio: self.order.append(audio) or True,
            acknowledge=lambda key, outcome: self.acks.append((key, outcome)) or True)
        callbacks.update(overrides)
        self.inbox.reconnect(**callbacks)

    def test_only_current_authorized_reminders_after_sync(self):
        self.apply([("valid", self.item), ("expired", dict(self.item, expiresAtMs=90)),
            ("done", dict(self.item, status="completed")), ("future", dict(self.item, dueAtMs=110)),
            ("revoked", dict(self.item, audioId="revoked"))])
        self.cycle()
        self.cycle()
        self.assertEqual(self.order, ["reconcile", "progress", "approved", "reconcile", "progress"])
        self.assertEqual(self.acks, [("valid", "played")])

    def test_reconcile_or_progress_failure_prevents_play(self):
        self.apply([("valid", self.item)])
        for name in ("reconcile", "sync_progress"):
            play = Mock()
            with self.assertRaises(OSError):
                self.cycle(**{name: Mock(side_effect=OSError()), "play": play})
            play.assert_not_called()

    def test_ack_retry_and_crash_recovery_do_not_replay(self):
        self.apply([("valid", self.item)])
        self.cycle(acknowledge=lambda *a: False)
        self.inbox.db.execute("INSERT INTO reminder_receipts(scope,id,outcome) VALUES ('device','crash','started')")
        self.inbox.db.commit()
        self.cycle()
        self.assertEqual(self.order.count("approved"), 1)
        self.assertCountEqual(self.acks, [("valid", "played"), ("crash", "interrupted")])

    def test_audio_failure_is_reported_without_replaying(self):
        self.apply([("valid", self.item)])
        self.cycle(play=Mock(side_effect=OSError()))
        self.cycle()
        self.assertEqual(self.acks, [("valid", "interrupted")])
        self.assertNotIn("approved", self.order)
