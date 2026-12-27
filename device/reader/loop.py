"""Serialize NFC, reading and spontaneous speech turns on the reading thread."""

import time
import uuid


class ReaderLoop:
    """Own the NFC reader and runtime; the host owns the recognizer and TTS.

    monitor_factory creates a fresh SpeechMonitor for each listening interval.
    Playback and capture callbacks must be synchronous. The host chooses the
    child and resolves permissions before running this loop.
    """

    def __init__(self, runtime, nfc, recognizer, monitor_factory, *, dynamic_client=None,
                 ask_options=None, scan_interval=1.0, clock=time.monotonic, on_event=lambda event: None):
        if not callable(monitor_factory) or not callable(on_event) or scan_interval <= 0:
            raise ValueError("invalid reader loop configuration")
        self.runtime, self.nfc, self.recognizer = runtime, nfc, recognizer
        self.monitor_factory, self.dynamic_client = monitor_factory, dynamic_client
        self.ask_options = dict(ask_options or {})
        self.scan_interval, self.clock, self.on_event = scan_interval, clock, on_event
        self.monitor = None
        self._monitor_modes = None
        self._stop_event = None
        self.next_scan = 0.0

    def _stop_monitor(self):
        monitor, self.monitor = self.monitor, None
        self._monitor_modes = None
        if monitor is not None:
            monitor.stop()

    def tick(self):
        try:
            if self.monitor is not None:
                modes = self.runtime.modes
                if modes is not self._monitor_modes or modes.mode != "listen" or not modes.is_playing:
                    self._stop_monitor()
            if self.monitor is not None:
                self.monitor.check()
                if self.monitor.triggered.is_set():
                    monitor = self.monitor
                    self.monitor = None
                    self._monitor_modes = None
                    try:
                        options = dict(self.ask_options)
                        if self._stop_event is not None:
                            options.setdefault("cancel", self._stop_event)
                        result = self.runtime.ask(self.recognizer, monitor, event_id=uuid.uuid4().hex,
                                                  dynamic_client=self.dynamic_client, **options)
                        self.on_event(("question", result))
                    finally:
                        monitor.stop()
            now = self.clock()
            if now >= self.next_scan:
                self.next_scan = now + self.scan_interval
                uid = self.nfc.poll()
                if uid is not None:
                    self._stop_monitor()
                    self.on_event(("scan", self.runtime.scan(uid)))
            modes = self.runtime.modes
            listen = modes is not None and modes.mode == "listen" and modes.is_playing and not modes.awaiting_choice
            if listen and self.monitor is None:
                self.monitor = self.monitor_factory().start()
                self._monitor_modes = modes
            elif not listen:
                self._stop_monitor()
            if modes is not None and not modes.awaiting_choice:
                return self.runtime.step()
            return 0
        except BaseException:
            self._stop_monitor()
            raise

    def run(self, stop_event):
        self._stop_event = stop_event
        try:
            while not stop_event.is_set():
                count = self.tick()
                if not count:
                    stop_event.wait(.01)
        finally:
            self.close()

    def close(self):
        try:
            self._stop_monitor()
        finally:
            try:
                self.nfc.close()
            finally:
                self.runtime.close()
