"""Run permission refresh and bounded uploads away from the audio thread."""


class HostSyncWorker:
    def __init__(self, sync_once, *, interval=30, on_status=lambda *_: None):
        if type(interval) is not int or not 30 <= interval <= 300:
            raise ValueError("sync interval must be between 30 and 300 seconds")
        self.sync_once, self.interval, self.on_status = sync_once, interval, on_status

    def run(self, stop):
        delay = self.interval
        while not stop.is_set():
            try:
                acknowledged, preserved = self.sync_once()
            except Exception:
                self.on_status("sync", "unavailable")
                delay = min(300, max(self.interval, delay * 2))
            else:
                self.on_status("sync", "pending" if preserved else "ready")
                delay = self.interval
            if stop.wait(delay):
                break
