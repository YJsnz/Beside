"""Typed, immutable reading-source selection for one device reading session.

A session is scoped to one exact child, profile, and pack.  For that scope the
reader may read free, a family delivery, or a class assignment.  The resolver
validates scoped candidates and resolves an explicit selection without ever
silently choosing one task when several sources are available.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Optional


MAX_ID_LENGTH = 128


class ReadingSourceError(Exception):
    """Base error for reading-source planning failures."""


class InvalidReadingSourceError(ReadingSourceError, ValueError, TypeError):
    """A scope, candidate, or selection is invalid or inconsistent."""


class AmbiguousReadingSourceError(InvalidReadingSourceError):
    """Several sources exist for the scope and no explicit choice was made."""


def _validate_id(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise InvalidReadingSourceError(f"{label} must be a string")
    if not 1 <= len(value) <= MAX_ID_LENGTH:
        raise InvalidReadingSourceError(
            f"{label} must contain between 1 and {MAX_ID_LENGTH} characters"
        )
    if any(ord(character) < 0x21 or ord(character) > 0x7E for character in value):
        raise InvalidReadingSourceError(
            f"{label} must contain only printable, non-whitespace ASCII characters"
        )
    return value


class ReadingSourceKind(str, Enum):
    """The three supported reading source kinds."""

    FREE = "free"
    FAMILY_DELIVERY = "family_delivery"
    CLASS_ASSIGNMENT = "class_assignment"

    def __str__(self) -> str:
        return self.value

    @property
    def is_free(self) -> bool:
        return self is ReadingSourceKind.FREE


@dataclass(frozen=True)
class ReadingSourceScope:
    """The exact child/profile/pack a reading source is scoped to."""

    child_id: str
    profile_id: str
    pack_id: str

    def __post_init__(self) -> None:
        _validate_id(self.child_id, "child_id")
        _validate_id(self.profile_id, "profile_id")
        _validate_id(self.pack_id, "pack_id")


@dataclass(frozen=True)
class _ReadingSourceValue:
    kind: ReadingSourceKind
    scope: ReadingSourceScope
    family_delivery_id: Optional[str] = None
    assignment_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ReadingSourceKind):
            raise InvalidReadingSourceError("kind must be a ReadingSourceKind")
        if not isinstance(self.scope, ReadingSourceScope):
            raise InvalidReadingSourceError("scope must be a ReadingSourceScope")
        if self.family_delivery_id is not None:
            _validate_id(self.family_delivery_id, "family_delivery_id")
        if self.assignment_id is not None:
            _validate_id(self.assignment_id, "assignment_id")

        if self.kind is ReadingSourceKind.FREE:
            if self.family_delivery_id is not None or self.assignment_id is not None:
                raise InvalidReadingSourceError(
                    "free reading source must not carry a delivery or assignment id"
                )
        elif self.kind is ReadingSourceKind.FAMILY_DELIVERY:
            if self.assignment_id is not None or self.family_delivery_id is None:
                raise InvalidReadingSourceError(
                    "family delivery source requires only family_delivery_id"
                )
        elif self.assignment_id is None or self.family_delivery_id is not None:
            raise InvalidReadingSourceError(
                "class assignment source requires only assignment_id"
            )

    @classmethod
    def free(
        cls, child_id: str, profile_id: str, pack_id: str
    ) -> "_ReadingSourceValue":
        return cls(
            ReadingSourceKind.FREE,
            ReadingSourceScope(child_id, profile_id, pack_id),
        )

    @classmethod
    def family_delivery(
        cls,
        child_id: str,
        profile_id: str,
        pack_id: str,
        family_delivery_id: str,
    ) -> "_ReadingSourceValue":
        return cls(
            ReadingSourceKind.FAMILY_DELIVERY,
            ReadingSourceScope(child_id, profile_id, pack_id),
            family_delivery_id=family_delivery_id,
        )

    @classmethod
    def class_assignment(
        cls,
        child_id: str,
        profile_id: str,
        pack_id: str,
        assignment_id: str,
    ) -> "_ReadingSourceValue":
        return cls(
            ReadingSourceKind.CLASS_ASSIGNMENT,
            ReadingSourceScope(child_id, profile_id, pack_id),
            assignment_id=assignment_id,
        )

    @property
    def child_id(self) -> str:
        return self.scope.child_id

    @property
    def profile_id(self) -> str:
        return self.scope.profile_id

    @property
    def pack_id(self) -> str:
        return self.scope.pack_id

    @property
    def is_free(self) -> bool:
        return self.kind is ReadingSourceKind.FREE

    @property
    def source_id(self) -> Optional[str]:
        if self.family_delivery_id is not None:
            return self.family_delivery_id
        return self.assignment_id

    def journal_source_fields(self) -> dict[str, str]:
        if self.family_delivery_id is not None:
            return {"family_delivery_id": self.family_delivery_id}
        if self.assignment_id is not None:
            return {"assignment_id": self.assignment_id}
        return {}


@dataclass(frozen=True)
class ReadingSourceCandidate(_ReadingSourceValue):
    """One immutable candidate source available for an exact scope."""


@dataclass(frozen=True)
class ReadingSourceChoice(_ReadingSourceValue):
    """One immutable, resolved reading source pinned to an exact scope."""

    @classmethod
    def from_candidate(cls, candidate: ReadingSourceCandidate) -> "ReadingSourceChoice":
        if not isinstance(candidate, ReadingSourceCandidate):
            raise InvalidReadingSourceError(
                "candidate must be a ReadingSourceCandidate"
            )
        return cls(
            candidate.kind,
            candidate.scope,
            candidate.family_delivery_id,
            candidate.assignment_id,
        )


def _validate_candidates(
    scope: ReadingSourceScope, candidates: Iterable[ReadingSourceCandidate]
) -> tuple[ReadingSourceCandidate, ...]:
    if candidates is None:
        candidates = ()
    try:
        items = tuple(candidates)
    except TypeError:
        raise InvalidReadingSourceError("candidates must be an iterable") from None

    validated = []
    seen_free = False
    seen_ids: set[str] = set()
    for item in items:
        if not isinstance(item, ReadingSourceCandidate):
            raise InvalidReadingSourceError(
                "candidate must be a ReadingSourceCandidate"
            )
        if item.scope != scope:
            raise InvalidReadingSourceError(
                "candidate is scoped to a different child/profile/pack"
            )
        if item.kind is ReadingSourceKind.FREE:
            if seen_free:
                raise InvalidReadingSourceError("duplicate free reading source candidate")
            seen_free = True
        else:
            source_id = item.source_id
            assert source_id is not None
            if source_id in seen_ids:
                raise InvalidReadingSourceError(
                    f"duplicate reading source id: {source_id!r}"
                )
            seen_ids.add(source_id)
        validated.append(item)
    return tuple(validated)


class ReadingSourceResolver:
    """Resolve one explicit source choice for an exact child/profile/pack."""

    def __init__(
        self,
        child_id: str,
        profile_id: str,
        pack_id: str,
        candidates: Iterable[ReadingSourceCandidate] = (),
    ) -> None:
        self._scope = ReadingSourceScope(child_id, profile_id, pack_id)
        self._candidates = _validate_candidates(self._scope, candidates)

    @property
    def scope(self) -> ReadingSourceScope:
        return self._scope

    @property
    def candidates(self) -> tuple[ReadingSourceCandidate, ...]:
        return self._candidates

    def _choice_for(
        self,
        kind: ReadingSourceKind,
        family_delivery_id: Optional[str] = None,
        assignment_id: Optional[str] = None,
    ) -> ReadingSourceChoice:
        probe = ReadingSourceChoice(
            kind, self._scope, family_delivery_id, assignment_id
        )
        if probe.is_free:
            return probe
        for candidate in self._candidates:
            if (
                candidate.kind is probe.kind
                and candidate.family_delivery_id == probe.family_delivery_id
                and candidate.assignment_id == probe.assignment_id
            ):
                return ReadingSourceChoice.from_candidate(candidate)
        label = (
            f"family delivery {family_delivery_id!r}"
            if kind is ReadingSourceKind.FAMILY_DELIVERY
            else f"assignment {assignment_id!r}"
        )
        raise InvalidReadingSourceError(
            f"{label} is not an available reading source for the exact "
            "child/profile/pack"
        )

    def resolve(self, selection: object = None) -> ReadingSourceChoice:
        """Resolve an explicit selection, or the sole available source."""
        if selection is None:
            if not self._candidates:
                raise InvalidReadingSourceError(
                    "no reading source is available; select free or a scoped source explicitly"
                )
            if len(self._candidates) == 1:
                return ReadingSourceChoice.from_candidate(self._candidates[0])
            raise AmbiguousReadingSourceError(
                "multiple reading sources exist for this child/profile/pack; "
                "an explicit selection is required"
            )

        if isinstance(selection, (ReadingSourceCandidate, ReadingSourceChoice)):
            if selection.scope != self._scope:
                raise InvalidReadingSourceError(
                    "selection is scoped to a different child/profile/pack"
                )
            return self._choice_for(
                selection.kind,
                selection.family_delivery_id,
                selection.assignment_id,
            )
        if selection is ReadingSourceKind.FREE or selection == "free":
            return self._choice_for(ReadingSourceKind.FREE)
        if isinstance(selection, ReadingSourceKind):
            raise InvalidReadingSourceError(
                f"selection for {selection.value} must include its id"
            )
        raise InvalidReadingSourceError("unsupported reading source selection")

    def resolve_free(self) -> ReadingSourceChoice:
        return self._choice_for(ReadingSourceKind.FREE)

    def resolve_family_delivery(
        self, family_delivery_id: str
    ) -> ReadingSourceChoice:
        return self._choice_for(
            ReadingSourceKind.FAMILY_DELIVERY,
            family_delivery_id=family_delivery_id,
        )

    def resolve_class_assignment(self, assignment_id: str) -> ReadingSourceChoice:
        return self._choice_for(
            ReadingSourceKind.CLASS_ASSIGNMENT,
            assignment_id=assignment_id,
        )


__all__ = [
    "AmbiguousReadingSourceError",
    "InvalidReadingSourceError",
    "MAX_ID_LENGTH",
    "ReadingSourceCandidate",
    "ReadingSourceChoice",
    "ReadingSourceError",
    "ReadingSourceKind",
    "ReadingSourceResolver",
    "ReadingSourceScope",
]
