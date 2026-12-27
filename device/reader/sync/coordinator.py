"""Coordinate WSS hints and periodic HTTPS reconciliation."""

from time import monotonic

from .realtime import RealtimeSync


class SyncCoordinator:
    """Run on a sync worker, with the replica and HTTP client owned by that worker.

    pull must complete authorization reconciliation and all pages before return.
    Call request_refresh for critical operations before using remote permissions.
    """

    def __init__(self, connect, pull, *, clock=monotonic, interval=30, **realtime_options):
        if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not 1 <= interval <= 300:
            raise ValueError("invalid reconciliation interval")
        self.pull, self.clock, self.interval = pull, clock, interval
        self.last_sync = None
        self.next_attempt = 0.0
        self.requested = False
        self.realtime = RealtimeSync(connect, self._pull, clock=clock, **realtime_options)

    def _pull(self):
        self.pull()
        self.last_sync = self.clock()
        self.next_attempt = self.last_sync + self.interval
        self.requested = False

    def request_refresh(self):
        self.requested = True

    def tick(self):
        state = self.realtime.tick()
        if state == "stopped":
            return state
        now = self.clock()
        if self.requested or now >= self.next_attempt:
            try:
                self._pull()
            except Exception:
                self.next_attempt = now + self.interval
                self.requested = False
                return "https_unavailable"
        return state

    def close(self):
        self.realtime.close()
