"""Coordinate synchronized reminders with the single audio owner."""
from threading import Event
from time import monotonic


class IdleReminders:
    def __init__(self, inbox, access, progress_pending, play, *, clock=monotonic):
        self.inbox, self.access = inbox, access
        self.progress_pending, self.play, self.clock = progress_pending, play, clock
        self.ready = Event()
        self.synced_at = None
        self.inbox.recover_started()

    def begin_sync(self):
        self.ready.clear()

    def sync_completed(self):
        self.synced_at = self.clock()
        self.ready.set()

    def tick(self, child_id, *, idle):
        """Called only on the audio thread. Never interrupt a reading session."""
        if not idle or not child_id or not self.ready.is_set():
            return 0
        self.ready.clear()
        if self.synced_at is None or not 0 <= self.clock() - self.synced_at <= 60 or self.progress_pending():
            return 0

        def authorize(profile, audio, assignment):
            return audio == "task-unread" and any(
                g.binding.child_id == child_id and g.binding.profile_id == profile
                and g.binding.assignment_id == assignment for g in self.access.grants())

        return self.inbox.play_pending(authorize=authorize, play=self.play, limit=1)
