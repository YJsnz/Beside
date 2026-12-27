"""Resolve authorized source candidates without losing their grant identity."""

from dataclasses import dataclass

from .source import InvalidReadingSourceError, ReadingSourceCandidate, ReadingSourceChoice, ReadingSourceResolver


@dataclass(frozen=True)
class SourceGrant:
    grant_id: str
    candidate: ReadingSourceCandidate

    def __post_init__(self):
        if (not isinstance(self.grant_id, str) or not 1 <= len(self.grant_id) <= 128
                or any(not 0x21 <= ord(c) <= 0x7e for c in self.grant_id)
                or not isinstance(self.candidate, ReadingSourceCandidate)):
            raise InvalidReadingSourceError("invalid source grant")


def resolve_grant(child_id, profile_id, pack_id, grants, selection=None):
    """Resolve only an explicitly scoped grant set; never fall back to free."""
    grants = tuple(grants)
    if (not all(isinstance(g, SourceGrant) for g in grants)
            or len({g.grant_id for g in grants}) != len(grants)):
        raise InvalidReadingSourceError("invalid or duplicate source grants")
    resolver = ReadingSourceResolver(child_id, profile_id, pack_id, (g.candidate for g in grants))
    choice = resolver.resolve(selection)
    matches = [g for g in grants if ReadingSourceChoice.from_candidate(g.candidate) == choice]
    if len(matches) != 1:
        raise InvalidReadingSourceError("source grant is ambiguous")
    return matches[0]
