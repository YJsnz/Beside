"""Invite a child to share a short voice clip, with explicit consent first."""

from dataclasses import dataclass

from .sharing_consent import ShareRequest


@dataclass(frozen=True, repr=False)
class VoiceClip:
    pcm: bytes
    sample_rate: int

    def __post_init__(self):
        if (type(self.sample_rate) is not int or not 8000 <= self.sample_rate <= 48000
                or not isinstance(self.pcm, bytes) or not 0 < len(self.pcm) <= self.sample_rate * 2 * 10
                or len(self.pcm) % 2):
            raise ValueError("expected at most 10 seconds of mono PCM16")


class VoiceInvitation:
    def __init__(self, consent):
        self.consent = consent

    def record(self, request, *, confirm_child, capture, simulated=False):
        """Return a clip only after a separate invitation and current permission."""
        if not isinstance(request, ShareRequest) or request.purpose not in ("family_voice", "question_audio"):
            raise ValueError("voice sharing request required")
        if (simulated or self.consent.has_decision(request)
                or self.consent.identity() != (request.child_id, request.session_id)
                or self.consent.permission(request) is not True):
            return None
        self.consent.decide(request, accepted=confirm_child(request) is True)
        if not self.consent.allowed(request):
            return None
        try:
            clip = capture()
            if not isinstance(clip, VoiceClip):
                raise ValueError("capture must return a validated voice clip")
            if not self.consent.allowed(request):
                return None
            return clip
        except BaseException:
            self.consent.revoke(request)
            raise
