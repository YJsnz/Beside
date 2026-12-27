"""Explicit, separate confirmation for sharing a child's reading idea."""

from .sharing_consent import ShareRequest


class IdeaSharing:
    def __init__(self, consent):
        self.consent = consent

    def offer(self, request, idea, *, confirm_child, send, simulated=False):
        """Ask once, then send only after a fresh permission check.

        The caller supplies the actual confirmation UI and authorized sender.
        No recording or idea is persisted by this flow.
        """
        if not isinstance(request, ShareRequest) or request.purpose != "idea":
            raise ValueError("an idea sharing request is required")
        if not isinstance(idea, str) or not idea.strip() or len(idea) > 1000:
            raise ValueError("idea must contain 1 to 1000 characters")
        if type(simulated) is not bool or not callable(confirm_child) or not callable(send):
            raise ValueError("invalid sharing callbacks")
        if (simulated or self.consent.has_decision(request)
                or self.consent.identity() != (request.child_id, request.session_id)
                or self.consent.permission(request) is not True):
            return False
        accepted = confirm_child(request)
        self.consent.decide(request, accepted=accepted is True)
        return self.consent.dispatch(request, lambda: send(request, idea))
