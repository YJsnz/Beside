"""Offline permission gate for basic, detail and thinking narration editions."""

from dataclasses import dataclass
import json
import math
import time

NARRATION_MODES = frozenset({"basic", "detail", "thinking"})


@dataclass(frozen=True)
class EditionScope:
    child_id: str
    book_id: str
    edition_id: str
    revision: int
    mode: str

    def __post_init__(self):
        if (any(not isinstance(s, str) or not s.strip() for s in (self.child_id, self.book_id, self.edition_id))
                or type(self.revision) is not int or self.revision < 1 or self.mode not in NARRATION_MODES):
            raise ValueError("invalid narration scope")

    @property
    def key(self):
        return json.dumps([self.child_id, self.book_id, self.edition_id, self.revision, self.mode],
                          ensure_ascii=False, separators=(",", ":"))


class EditionAccess:
    """Read only explicit, unexpired grants from the synchronized replica."""

    def __init__(self, replica, *, clock=time.time):
        self.replica, self.clock = replica, clock

    def allowed(self, scope):
        if not isinstance(scope, EditionScope):
            return False
        grant = self.replica.get("permission", scope.key)
        if not isinstance(grant, dict) or set(grant) != {"scope", "enabled", "expiresAt"}:
            return False
        expiry = grant["expiresAt"]
        return (grant["scope"] == scope.key and grant["enabled"] is True and not isinstance(expiry, bool)
                and isinstance(expiry, (int, float)) and math.isfinite(expiry) and self.clock() < expiry)

    def require(self, scope):
        if not self.allowed(scope):
            raise PermissionError("narration edition is not authorized")
        return scope

    def select(self, child_id, book_id, mode, editions):
        """Select a distinct installed edition for each narration mode.

        editions maps mode to (edition_id, revision). Distinct edition IDs let
        the existing progress store keep checkpoints independent.
        """
        if mode not in NARRATION_MODES or not isinstance(editions, dict) or mode not in editions:
            raise ValueError("invalid narration catalog")
        if any(not isinstance(v, (tuple, list)) or len(v) != 2 or not isinstance(v[0], str)
               or not v[0].strip() or type(v[1]) is not int or v[1] < 1 for v in editions.values()):
            raise ValueError("invalid narration edition")
        ids = [value[0] for value in editions.values()]
        if len(ids) != len(editions) or len(set(ids)) != len(ids) or not set(editions) <= NARRATION_MODES:
            raise ValueError("narration modes require distinct edition IDs")
        edition_id, revision = editions[mode]
        return self.require(EditionScope(child_id, book_id, edition_id, revision, mode))

    def open_reader(self, scope, factory):
        """Construct a guarded reader only after checking the exact grant."""
        self.require(scope)
        reader = factory(child_id=scope.child_id, book_id=scope.book_id,
                         edition_id=scope.edition_id, pack_revision=scope.revision)
        return AuthorizedEditionReader(self, scope, reader)


class AuthorizedEditionReader:
    def __init__(self, access, scope, reader):
        self.access, self.scope, self.reader = access, scope, reader

    def __getattr__(self, name):
        return getattr(self.reader, name)

    def _check(self):
        if not self.access.allowed(self.scope):
            if self.reader.is_playing:
                self.reader.pause()
            raise PermissionError("narration edition permission expired or revoked")

    def step(self, **kwargs):
        self._check()
        return self.reader.step(**kwargs)

    def resume(self):
        self._check()
        return self.reader.resume()

    def go_next(self):
        self._check()
        return self.reader.go_next()

    def go_previous(self):
        self._check()
        return self.reader.go_previous()

    def replay_current_segment(self):
        self._check()
        return self.reader.replay_current_segment()

    def choose(self, choice):
        self._check()
        return self.reader.choose(choice)

    def start_over(self):
        self._check()
        return self.reader.start_over()

    def continue_reading(self):
        self._check()
        return self.reader.continue_reading()
