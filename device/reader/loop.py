"""Serialize NFC, reading and spontaneous speech turns on the reading thread."""

import time
import uuid

from .speech.endpoint import SpeechEndpoint
from .speech.follow_capture import FollowCapture


class ReaderLoop:
    """Own the NFC reader and runtime; the host owns the recognizer and TTS.

    monitor_factory creates a fresh SpeechMonitor for each listening interval.
    Playback and capture callbacks must be synchronous. The host chooses the
    child and resolves permissions before running this loop.
    """

    def __init__(self, runtime, nfc, recognizer, monitor_factory, *, dynamic_client=None,
                 ask_options=None, follow_microphone=None, follow_endpoint_factory=SpeechEndpoint,
                 scan_interval=1.0, clock=time.monotonic, on_event=lambda event: None):
        if not callable(monitor_factory) or not callable(on_event) or scan_interval <= 0:
            raise ValueError("invalid reader loop configuration")
        self.runtime, self.nfc, self.recognizer = runtime, nfc, recognizer
        self.monitor_factory, self.dynamic_client = monitor_factory, dynamic_client
        self.ask_options = dict(ask_options or {})
        self.follow_microphone = follow_microphone
        self.follow_endpoint_factory = follow_endpoint_factory
        self.follow = self._follow_modes = self._follow_prompt = None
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

    def _stop_follow(self):
        capture, self.follow = self.follow, None
        self._follow_modes = self._follow_prompt = None
        if capture is not None:
            capture.close()

    @staticmethod
    def _listening(modes):
        return (modes is not None and modes.mode == "listen" and not modes.awaiting_choice
                and not modes.finished and not modes.is_paused
                and (modes.is_playing or modes.reader.is_finished))

    def tick(self):
        try:
            if self.follow is not None:
                modes = self.runtime.modes
                if modes is not self._follow_modes or modes.prompt is not self._follow_prompt:
                    self._stop_follow()
                elif self.follow.done.is_set():
                    capture, prompt = self.follow, self._follow_prompt
                    self._stop_follow()
                    if capture.error is not None:
                        raise RuntimeError("follow capture failed") from capture.error
                    if capture.text is not None:
                        status = modes.submit_follow_text(prompt, capture.text)
                        if status in ("matched_text", "retry"):
                            self.on_event(("practice", (prompt, capture.text, capture.audio_ms)))
                        self.on_event(("follow", status))
            if self.monitor is not None:
                modes = self.runtime.modes
                if modes is not self._monitor_modes or not self._listening(modes):
                    self._stop_monitor()
            if self.monitor is not None:
                self.monitor.check()
                if self.monitor.triggered.is_set():
                    if not modes.is_playing and modes.reader.is_finished:
                        self.runtime.step()
                        if modes.finished:
                            self._stop_monitor()
                    if self.monitor is None:
                        return 0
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
                    self._stop_follow()
                    self.on_event(("scan", self.runtime.scan(uid)))
            modes = self.runtime.modes
            listen = self._listening(modes)
            if listen and self.monitor is None:
                self.monitor = self.monitor_factory().start()
                self._monitor_modes = modes
            elif not listen:
                self._stop_monitor()
            if modes is not None and not modes.awaiting_choice:
                count = self.runtime.step()
                if (self.follow_microphone is not None and modes.mode == "follow" and modes.prompt is not None
                        and self.follow is None and not modes.is_paused):
                    drain = getattr(modes.reader, "drain_narration", None)
                    if callable(drain):
                        drain()
                    self._follow_modes, self._follow_prompt = modes, modes.prompt
                    self.follow = FollowCapture(self.recognizer, self.follow_microphone,
                        endpoint_factory=self.follow_endpoint_factory).start()
                return count
            return 0
        except BaseException:
            self._stop_monitor()
            self._stop_follow()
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
                self._stop_follow()
            finally:
                try:
                    self.nfc.close()
                finally:
                    self.runtime.close()
