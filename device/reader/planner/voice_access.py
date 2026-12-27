"""Revocable personalized narration with ordinary-voice fallback."""
from dataclasses import dataclass
import json
import math
import time


@dataclass(frozen=True)
class VoiceScope:
    child_id: str
    book_id: str
    edition_id: str
    revision: int
    voice_id: str

    def __post_init__(self):
        if (any(not isinstance(s, str) or not s.strip() for s in
                (self.child_id, self.book_id, self.edition_id, self.voice_id))
                or type(self.revision) is not int or self.revision < 1):
            raise ValueError("invalid voice scope")

    @property
    def key(self):
        return "voice:" + json.dumps([self.child_id, self.book_id, self.edition_id, self.revision, self.voice_id],
                                     ensure_ascii=False, separators=(",", ":"))


class VoiceAccess:
    def __init__(self, replica, online_verified, *, clock=time.time):
        self.replica, self.online_verified, self.clock = replica, online_verified, clock

    def allowed(self, scope):
        if not isinstance(scope, VoiceScope):
            return False
        try:
            if self.online_verified() is not True:
                return False
        except OSError:
            return False
        grant = self.replica.get("permission", scope.key)
        if not isinstance(grant, dict) or set(grant) != {"scope", "enabled", "expiresAt"}:
            return False
        expiry = grant["expiresAt"]
        return (grant["scope"] == scope.key and grant["enabled"] is True and type(expiry) in (int, float)
                and math.isfinite(expiry) and self.clock() < expiry)


class VoiceFallbackReader:
    """Check every output chunk. On revocation reopen ordinary audio at the same segment.

    Factories must verify installed resources and return readers for the same
    child and book. The ordinary edition has its own checkpoint.
    """

    def __init__(self, access, scope, *, custom_factory, ordinary_factory):
        self.access, self.scope = access, scope
        self.ordinary_factory = ordinary_factory
        self.custom = access.allowed(scope)
        self.reader = custom_factory() if self.custom else ordinary_factory()
        self._validate(self.reader)

    def _validate(self, reader):
        valid = (reader.child_id, reader.book_id) == (self.scope.child_id, self.scope.book_id)
        voice = reader.installed_pack.manifest.get("narrationId")
        if self.custom:
            valid = valid and (reader.edition_id, reader.pack_revision, voice) == (
                self.scope.edition_id, self.scope.revision, self.scope.voice_id)
        else:
            valid = valid and bool(voice) and voice != self.scope.voice_id
        if not valid:
            reader.close()
            raise ValueError("voice reader identity mismatch")

    def _ensure(self):
        if not self.custom or self.access.allowed(self.scope):
            return
        old = self.reader
        segment = old.current_segment_id
        save_error = None
        try:
            if not old.awaiting_choice and not old.is_exited:
                old.finish()
        except Exception as error:
            save_error = error
        finally:
            old.close()
            self.reader = None
            self.custom = False
        ordinary = self.ordinary_factory()
        self._validate(ordinary)
        try:
            if segment not in ordinary.segment_ids:
                raise ValueError("ordinary edition lacks the current segment")
            ordinary.start_over()
            while ordinary.current_segment_id != segment:
                if not ordinary.go_next():
                    raise ValueError("could not locate ordinary segment")
        except BaseException:
            ordinary.close()
            raise
        self.reader = ordinary
        if save_error is not None:
            raise save_error

    def step(self):
        self._ensure()
        if self.reader is None:
            raise RuntimeError("voice reader unavailable")
        return self.reader.step()

    def close(self):
        if self.reader is not None:
            self.reader.close()
            self.reader = None
