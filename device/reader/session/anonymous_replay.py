"""Optional anonymous replay using ordinary synthesized voice only."""
from dataclasses import dataclass
import time


@dataclass(frozen=True)
class ReplayScope:
    receiver_id: str
    book_id: str
    edition_id: str
    segment_id: str
    replay_id: str

    def __post_init__(self):
        if any(not isinstance(s, str) or not s.strip() for s in
               (self.receiver_id, self.book_id, self.edition_id, self.segment_id, self.replay_id)):
            raise ValueError("invalid replay scope")


@dataclass(frozen=True)
class ReplayGrant:
    scope: ReplayScope
    audio_id: str
    voice_id: str
    expires_at: int


class AnonymousReplay:
    """No cached grants. The server must verify recipient, position and consent.

    load_audio returns (voice_id, iterable of PCM chunks) from a verified local
    ordinary-voice asset. current_grant must recheck online revocation and scope.
    """

    def __init__(self, *, ordinary_voice_id, current_grant, load_audio, clock=time.time):
        if not isinstance(ordinary_voice_id, str) or not ordinary_voice_id.strip():
            raise ValueError("ordinary voice ID required")
        self.voice_id, self.current_grant, self.load_audio = ordinary_voice_id, current_grant, load_audio
        self.clock = clock

    def offer(self, scope, *, accepted, write):
        if not isinstance(scope, ReplayScope) or type(accepted) is not bool:
            raise ValueError("explicit replay choice required")
        if not accepted:
            return "skipped"

        def valid(grant):
            return (isinstance(grant, ReplayGrant) and grant.scope == scope
                    and isinstance(grant.audio_id, str) and bool(grant.audio_id.strip())
                    and grant.voice_id == self.voice_id and type(grant.expires_at) is int
                    and self.clock() < grant.expires_at)

        written = 0
        try:
            grant = self.current_grant(scope)
            if not valid(grant):
                return "unavailable"
            voice, chunks = self.load_audio(grant.audio_id)
            if voice != self.voice_id:
                return "unavailable"
            for chunk in chunks:
                if (not isinstance(chunk, bytes) or not chunk or len(chunk) % 2
                        or written + len(chunk) > 40_000_000):
                    return "interrupted"
                if self.current_grant(scope) != grant or not valid(grant):
                    return "interrupted"
                write(chunk)
                written += len(chunk)
            return "played" if written else "unavailable"
        except OSError:
            return "interrupted" if written else "unavailable"
