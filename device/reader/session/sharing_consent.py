"""Per-action child consent layered over current guardian permissions."""

from dataclasses import dataclass
from threading import RLock

PURPOSES = frozenset({"idea", "question_audio", "family_voice", "anonymous_replay"})


@dataclass(frozen=True)
class ShareRequest:
    child_id: str
    session_id: str
    action_id: str
    purpose: str

    def __post_init__(self):
        if (self.purpose not in PURPOSES or any(not isinstance(v, str) or not v.strip()
                for v in (self.child_id, self.session_id, self.action_id))):
            raise ValueError("invalid share request")


class SharingConsent:
    """Keep explicit decisions only for this process; never retain the payload.

    The permission and identity callbacks must read the current trusted state.
    Dispatch is serialized with local decisions. Remote services still need
    independent authorization and revocation checks.
    """

    def __init__(self, current_identity, guardian_permission):
        if not callable(current_identity) or not callable(guardian_permission):
            raise TypeError("identity and permission callbacks required")
        self.identity, self.permission = current_identity, guardian_permission
        self._decisions = {}
        self._lock = RLock()

    def decide(self, request, *, accepted, simulated=False):
        if not isinstance(request, ShareRequest) or type(accepted) is not bool or type(simulated) is not bool:
            raise ValueError("explicit consent decision required")
        with self._lock:
            if request not in self._decisions:
                self._decisions[request] = accepted and not simulated

    def has_decision(self, request):
        with self._lock:
            return request in self._decisions

    def allowed(self, request):
        if not isinstance(request, ShareRequest):
            return False
        with self._lock:
            if self._decisions.get(request) is not True:
                return False
            if self.identity() != (request.child_id, request.session_id) or self.permission(request) is not True:
                self._decisions[request] = False
                return False
            return True

    def revoke(self, request):
        with self._lock:
            self._decisions[request] = False

    def dispatch(self, request, send):
        """Invoke a one-time sender only while this exact action is authorized."""
        if not callable(send):
            raise TypeError("sender must be callable")
        with self._lock:
            if not self.allowed(request):
                return False
            self._decisions[request] = False
            send()
            return True

    def attempt_delivery(self, request, send):
        """Keep consent for a retry only when delivery fails with a network error.

        The sender must use action_id as an idempotency key and return that
        exact key only after the service acknowledges it. Use a bounded timeout.
        """
        if not callable(send):
            raise TypeError("sender must be callable")
        with self._lock:
            if not self.allowed(request):
                return "denied"
            try:
                acknowledgement = send()
            except OSError:
                return "retry"
            except BaseException:
                self._decisions[request] = False
                raise
            self._decisions[request] = False
            return "delivered" if acknowledgement == request.action_id else "invalid_ack"
