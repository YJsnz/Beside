"""Play authorized, current reminders after reconciliation and progress upload."""
import sqlite3
import time


class ReminderInbox:
    """Play on the audio owner and flush receipts on the sync worker.

    Reminder IDs are immutable delivery IDs. A started playback is never
    automatically repeated after a crash, even if its completion is unknown.
    """

    def __init__(self, path, replica, *, clock_ms=lambda: int(time.time() * 1000)):
        self.replica, self.clock_ms = replica, clock_ms
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS reminder_receipts (
            scope TEXT NOT NULL, id TEXT NOT NULL, outcome TEXT NOT NULL,
            acknowledged INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(scope,id))""")
        self.db.commit()

    @staticmethod
    def _valid(item):
        return (isinstance(item, dict) and set(item) == {
            "profileId", "assignmentId", "status", "dueAtMs", "expiresAtMs", "audioId"}
            and all(isinstance(item[k], str) and item[k].strip() for k in ("profileId", "assignmentId", "audioId"))
            and item["status"] in ("pending", "completed")
            and type(item["dueAtMs"]) is int and type(item["expiresAtMs"]) is int
            and 0 <= item["dueAtMs"] < item["expiresAtMs"])

    def reconnect(self, *, reconcile, sync_progress, authorize, play, acknowledge):
        """Callbacks are synchronous and bounded. Failures before play stop the cycle.

        acknowledge(id, outcome) must return True only after server confirmation.
        authorize(profile_id, audio_id, assignment_id) must consult current trusted permissions.
        """
        if reconcile() is False or sync_progress() is False:
            raise OSError("reconciliation or progress synchronization failed")
        self.recover_started()
        self.play_pending(authorize=authorize, play=play)
        self.flush(acknowledge)

    def recover_started(self):
        """Call once at audio-owner startup, before any playback begins."""
        self.db.execute("UPDATE reminder_receipts SET outcome='interrupted' WHERE scope=? AND outcome='started'",
                        (self.replica.scope,))
        self.db.commit()

    def play_pending(self, *, authorize, play, limit=None):
        scope = self.replica.scope
        played = 0
        for key, item in self.replica.items("reminder"):
            if limit is not None and played >= limit:
                break
            if not self._valid(item) or item["status"] != "pending":
                continue
            now = self.clock_ms()
            if not item["dueAtMs"] <= now < item["expiresAtMs"]:
                continue
            if authorize(item["profileId"], item["audioId"], item["assignmentId"]) is not True:
                continue
            if self.db.execute("SELECT 1 FROM reminder_receipts WHERE scope=? AND id=?",
                               (scope, key)).fetchone():
                continue
            self.db.execute("INSERT INTO reminder_receipts(scope,id,outcome) VALUES (?,?,'started')", (scope, key))
            self.db.commit()
            try:
                outcome = "played" if play(item["audioId"]) is True else "interrupted"
            except Exception:
                outcome = "interrupted"
            self.db.execute("UPDATE reminder_receipts SET outcome=? WHERE scope=? AND id=?", (outcome, scope, key))
            self.db.commit()
            played += 1
        return played

    def flush(self, acknowledge):
        scope = self.replica.scope
        rows = self.db.execute("""SELECT id,outcome FROM reminder_receipts
            WHERE scope=? AND acknowledged=0 AND outcome IN ('played','interrupted')""", (scope,)).fetchall()
        for key, outcome in rows:
            if acknowledge(key, outcome) is True:
                self.db.execute("UPDATE reminder_receipts SET acknowledged=1 WHERE scope=? AND id=?", (scope, key))
                self.db.commit()

    def close(self):
        self.db.close()
