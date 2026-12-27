"""Listening and sentence-follow modes over the same reading session."""

from dataclasses import replace
from time import monotonic

from .sentence_follow import SentenceFollow


class ReadingModes:
    """Serialize mode changes, playback and question turns on the reading thread.

    Pass cancel_capture to stop the caller-owned microphone operation when the
    mode changes. The wrapper also invalidates outstanding question guards.
    """

    def __init__(self, reader, *, mode="listen", timeout=8.0, clock=monotonic, cancel_capture=lambda: None):
        if mode not in ("listen", "follow") or not callable(cancel_capture):
            raise ValueError("invalid reading mode or cancellation callback")
        self.reader, self.timeout, self.clock = reader, timeout, clock
        self.cancel_capture = cancel_capture
        self.mode = mode
        self._identity = object()
        self._holding = False
        self._hold_started = None
        self._follow = self._make_follow() if mode == "follow" else None
        self.finished = False

    def _make_follow(self):
        return SentenceFollow(self.reader, timeout=self.timeout, clock=self.clock)

    def __getattr__(self, name):
        return getattr(self.reader, name)

    @property
    def session(self):
        # A mode change invalidates a question even when the book is unchanged.
        return self._identity

    @property
    def prompt(self):
        return self._follow.prompt if self._follow else None

    @property
    def follow_feedback(self):
        return self._follow.feedback if self._follow else None

    @property
    def is_playing(self):
        return not self._holding and (self.prompt is not None or self.reader.is_playing)

    @property
    def is_paused(self):
        return self._holding or self.reader.is_paused

    def pause(self):
        if self.prompt is not None:
            self.cancel_capture()
            self._holding = True
            self._hold_started = self.clock()
            return True
        return self.reader.pause()

    def resume(self):
        if self._holding:
            self._holding = False
            if self.prompt is not None and self._hold_started is not None:
                self._follow.generation += 1
                self._follow.prompt = replace(self.prompt, generation=self._follow.generation,
                    deadline=self.prompt.deadline + self.clock() - self._hold_started)
            self._hold_started = None
            return True
        return self.reader.resume()

    def set_mode(self, mode):
        if mode not in ("listen", "follow"):
            raise ValueError("invalid reading mode")
        if mode == self.mode:
            return False
        follow = self._make_follow() if mode == "follow" else None
        was_playing = self.reader.is_playing
        self._identity = object()
        if self._follow:
            self._follow.cancel()
        self.cancel_capture()
        if was_playing:
            self.reader.pause()
        self.mode, self._follow = mode, follow
        self._holding = False
        self._hold_started = None
        self.finished = False
        if was_playing:
            self.reader.resume()
        return True

    def step(self):
        if self.finished or self._holding:
            return 0
        if self._follow:
            count = self._follow.step()
            self.finished = self._follow.finished
            return count
        if self.reader.is_finished:
            if not self.reader.go_next():
                self.finished = True
                return 0
        return self.reader.step()

    def submit_follow(self, prompt, transcript, **quality):
        if not self._follow or self._holding:
            return "stale"
        return self._follow.submit(prompt, transcript, **quality)

    def submit_follow_text(self, prompt, transcript):
        if not self._follow or self._holding:
            return "stale"
        return self._follow.submit_text(prompt, transcript)

    def skip_follow(self, prompt):
        return bool(self._follow and not self._holding and self._follow.skip(prompt))

    def replay_follow(self, prompt):
        return bool(self._follow and not self._holding and self._follow.replay(prompt))
