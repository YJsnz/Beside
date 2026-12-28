"""Cancellable, memory-only capture for one sentence-follow turn."""

from contextlib import closing
import threading

from .endpoint import EndpointState, SpeechEndpoint


class FollowCapture:
    """Capture on a worker; only the reading thread may apply the result."""

    def __init__(self, recognizer, microphone, *, endpoint_factory=SpeechEndpoint):
        self.recognizer, self.microphone = recognizer, microphone
        self.endpoint_factory = endpoint_factory
        self.cancel = threading.Event()
        self.done = threading.Event()
        self.text = None
        self.audio_ms = 0
        self.error = None
        self.thread = None

    def start(self):
        if self.thread is not None:
            raise RuntimeError("follow capture already started")
        self.thread = threading.Thread(target=self._capture, daemon=True)
        self.thread.start()
        return self

    def _capture(self):
        active = False
        try:
            endpoint = self.endpoint_factory()
            self.recognizer.start()
            active = True
            with closing(self.microphone.chunks(cancel=self.cancel)) as chunks:
                for chunk in chunks:
                    update = endpoint.feed(chunk)
                    if update.pcm:
                        self.audio_ms += len(update.pcm) // 32
                        self.recognizer.feed(update.pcm)
                    if update.terminal:
                        if update.state is EndpointState.COMPLETE and not self.cancel.is_set():
                            self.text = self.recognizer.finish()
                            active = False
                        break
                else:
                    if not self.cancel.is_set():
                        raise RuntimeError("follow microphone ended before endpoint")
        except Exception as error:
            if not self.cancel.is_set():
                self.error = error
        finally:
            if active:
                try:
                    self.recognizer.cancel()
                except Exception as error:
                    if self.error is None and not self.cancel.is_set():
                        self.error = error
            self.done.set()

    def close(self):
        self.cancel.set()
        if self.thread is not None:
            self.thread.join(timeout=4)
            if self.thread.is_alive():
                raise RuntimeError("follow capture did not stop")
