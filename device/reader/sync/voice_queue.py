"""Bounded, process-local retries for explicitly shared voice clips."""

from threading import RLock

from ..session.sharing_consent import ShareRequest
from ..session.voice_invitation import VoiceClip


class VoiceShareQueue:
    """Never persist raw audio. The service must deduplicate by action_id.

    send(request, clip, idempotency_key=...) must return the acknowledged
    action ID, or raise OSError for a retryable transport failure.
    """

    def __init__(self, consent, capacity=8):
        if type(capacity) is not int or capacity < 1:
            raise ValueError("positive capacity required")
        self.consent = consent
        self.capacity = capacity
        self._pending = {}
        self._lock = RLock()

    def enqueue(self, request, clip):
        if (not isinstance(request, ShareRequest) or request.purpose not in ("family_voice", "question_audio")
                or not isinstance(clip, VoiceClip)):
            raise ValueError("voice share request and validated clip required")
        with self._lock:
            if not self.consent.allowed(request):
                return False
            if request.action_id in self._pending:
                if self._pending[request.action_id] != (request, clip):
                    raise ValueError("conflicting action ID")
                return True
            if len(self._pending) >= self.capacity:
                raise OverflowError("voice share queue full")
            self._pending[request.action_id] = (request, clip)
            return True

    def flush_once(self, send):
        if not callable(send):
            raise TypeError("sender must be callable")
        results = {}
        with self._lock:
            for key, (request, clip) in list(self._pending.items()):
                try:
                    status = self.consent.attempt_delivery(
                        request, lambda: send(request, clip, idempotency_key=key))
                except BaseException:
                    del self._pending[key]
                    raise
                results[key] = status
                if status != "retry":
                    del self._pending[key]
        return results

    def clear(self):
        with self._lock:
            for request, _ in self._pending.values():
                self.consent.revoke(request)
            self._pending.clear()
