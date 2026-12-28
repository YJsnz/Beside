import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from device.reader.sync.idle_reminders import IdleReminders
from device.reader.sync.reminders import ReminderInbox
from device.reader.sync.replica import SyncReplica


class IdleReminderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.replica = SyncReplica(root / "replica.db", scope="binding")
        self.inbox = ReminderInbox(root / "receipts.db", self.replica, clock_ms=lambda: 100)
        self.grant = SimpleNamespace(binding=SimpleNamespace(
            child_id="child", profile_id="profile", assignment_id="assignment"))
        self.access = SimpleNamespace(grants=lambda: [self.grant])
        self.pending = False
        self.now = 10
        self.play = Mock(return_value=True)
        self.gate = IdleReminders(self.inbox, self.access, lambda: self.pending, self.play, clock=lambda: self.now)
        self.item = {"profileId": "profile", "assignmentId": "assignment", "status": "pending",
                     "dueAtMs": 50, "expiresAtMs": 150, "audioId": "task-unread"}
        self.replica.apply({"version": 1, "scope": "binding", "mode": "snapshot", "fromCursor": None,
            "nextCursor": "one", "changes": [{"kind": "reminder", "id": "reminder", "value": self.item}]})

    def tearDown(self):
        self.inbox.close()
        self.replica.close()
        self.tmp.cleanup()

    def test_requires_fresh_sync_idle_child_and_uploaded_progress(self):
        self.assertEqual(self.gate.tick("child", idle=True), 0)
        self.gate.sync_completed()
        self.assertEqual(self.gate.tick("child", idle=False), 0)
        self.pending = True
        self.assertEqual(self.gate.tick("child", idle=True), 0)
        self.pending = False
        self.gate.sync_completed()
        self.now = 71
        self.assertEqual(self.gate.tick("child", idle=True), 0)
        self.play.assert_not_called()
        self.gate.sync_completed()
        self.assertEqual(self.gate.tick("child", idle=True), 1)
        self.gate.sync_completed()
        self.assertEqual(self.gate.tick("child", idle=True), 0)
        self.play.assert_called_once_with("task-unread")

    def test_wrong_child_assignment_or_revoked_grant_never_plays(self):
        self.gate.sync_completed()
        self.assertEqual(self.gate.tick("other", idle=True), 0)
        self.grant.binding.assignment_id = "other"
        self.gate.sync_completed()
        self.assertEqual(self.gate.tick("child", idle=True), 0)
        self.access.grants = lambda: []
        self.gate.sync_completed()
        self.assertEqual(self.gate.tick("child", idle=True), 0)
        self.gate.begin_sync()
        self.assertEqual(self.gate.tick("child", idle=True), 0)
        self.play.assert_not_called()

    def test_receipts_flush_separately_and_recover_interrupted(self):
        self.inbox.db.execute("INSERT INTO reminder_receipts(scope,id,outcome) VALUES ('binding','crashed','started')")
        self.inbox.db.commit()
        self.inbox.recover_started()
        self.gate.sync_completed()
        self.gate.tick("child", idle=True)
        ack = Mock(return_value=False)
        self.inbox.flush(ack)
        self.assertEqual(ack.call_count, 2)
        ack.return_value = True
        self.inbox.flush(ack)
        self.inbox.flush(ack)
        self.assertEqual(ack.call_count, 4)
