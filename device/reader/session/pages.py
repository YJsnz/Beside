"""Shared page session state for SIM-03.

The session owns the active book, the current page and the current segment.
It is deliberately deterministic: it has no clock, randomness, I/O or global
state.  ``select_book`` and ``recognize`` validate every input before changing
anything, and ``recognize`` returns an immutable action only when a confident
recognition from the active book moves the session to a different page or
segment.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "Action",
    "PageAction",
    "PageSession",
    "RecognitionResult",
]


def _require_identifier(
    value: object, name: str, *, optional: bool = False
) -> str | None:
    """Return *value* when it is a non-empty identifier, else raise ValueError."""
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


@dataclass(frozen=True)
class PageAction:
    """Immutable request to display a page or segment of the active book."""

    book_id: str
    page_id: str
    segment_id: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.book_id, "book_id")
        _require_identifier(self.page_id, "page_id")
        _require_identifier(self.segment_id, "segment_id", optional=True)

    def to_dict(self) -> dict[str, str]:
        action = {"book_id": self.book_id, "page_id": self.page_id}
        if self.segment_id is not None:
            action["segment_id"] = self.segment_id
        return action


@dataclass(frozen=True)
class RecognitionResult:
    """Validated result of recognizing a page or segment."""

    book_id: str
    page_id: str
    confident: bool
    segment_id: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.book_id, "book_id")
        _require_identifier(self.page_id, "page_id")
        _require_identifier(self.segment_id, "segment_id", optional=True)
        if type(self.confident) is not bool:
            raise ValueError("confident must be a bool")

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "book_id": self.book_id,
            "page_id": self.page_id,
            "confident": self.confident,
        }
        if self.segment_id is not None:
            result["segment_id"] = self.segment_id
        return result


# Convenient alias for callers that use the shorter name.
Action = PageAction

_RECOGNITION_REQUIRED_KEYS = frozenset({"book_id", "page_id", "confident"})
_RECOGNITION_KEYS = _RECOGNITION_REQUIRED_KEYS | {"segment_id"}


def _as_recognition(result: Any) -> RecognitionResult:
    """Validate and normalize a recognition result before any state change."""
    if isinstance(result, RecognitionResult):
        # Re-validate in case the object was forged or bypassed __post_init__.
        return RecognitionResult(
            result.book_id,
            result.page_id,
            result.confident,
            result.segment_id,
        )

    if isinstance(result, Mapping):
        keys = set(result.keys())
        if not _RECOGNITION_REQUIRED_KEYS <= keys or keys - _RECOGNITION_KEYS:
            raise ValueError(
                "recognition result must contain book_id, page_id and confident, "
                "with optional segment_id"
            )
        return RecognitionResult(
            book_id=result["book_id"],
            page_id=result["page_id"],
            confident=result["confident"],
            segment_id=result.get("segment_id"),
        )

    attributes = ("book_id", "page_id", "confident")
    if all(hasattr(result, attribute) for attribute in attributes):
        try:
            return RecognitionResult(
                book_id=getattr(result, "book_id"),
                page_id=getattr(result, "page_id"),
                confident=getattr(result, "confident"),
                segment_id=getattr(result, "segment_id", None),
            )
        except (AttributeError, TypeError) as exc:
            raise ValueError("invalid recognition result") from exc

    raise ValueError(
        "recognition result must be a RecognitionResult, a mapping or an object "
        "with book_id, page_id and confident"
    )


class PageSession:
    """Track the active book and emit actions when the page or segment changes."""

    __slots__ = ("_book_id", "_page_id", "_segment_id")

    def __init__(
        self,
        book_id: str,
        page_id: str | None = None,
        segment_id: str | None = None,
    ) -> None:
        valid_book_id = _require_identifier(book_id, "book_id")
        valid_page_id = _require_identifier(page_id, "page_id", optional=True)
        valid_segment_id = _require_identifier(
            segment_id, "segment_id", optional=True
        )

        self._book_id = valid_book_id
        self._page_id = valid_page_id
        self._segment_id = valid_segment_id

    @property
    def book_id(self) -> str:
        return self._book_id

    @property
    def page_id(self) -> str | None:
        return self._page_id

    @property
    def segment_id(self) -> str | None:
        return self._segment_id

    # Readable aliases for callers that prefer explicit "current" names.
    @property
    def current_book_id(self) -> str:
        return self._book_id

    @property
    def current_page_id(self) -> str | None:
        return self._page_id

    @property
    def current_segment_id(self) -> str | None:
        return self._segment_id

    def select_book(self, book_id: str) -> None:
        """Select *book_id*, clearing the page and segment when the book changes."""
        new_book_id = _require_identifier(book_id, "book_id")

        if new_book_id != self._book_id:
            self._book_id = new_book_id
            self._page_id = None
            self._segment_id = None

    def recognize(self, result: RecognitionResult | Mapping[str, Any] | Any) -> PageAction | None:
        """Apply a recognition result and return an action on a page/segment change.

        Validation happens first, even for stale results.  Results for another
        book, low-confidence results and identical page/segment pairs are
        ignored without changing the session.
        """
        recognition = _as_recognition(result)

        if recognition.book_id != self._book_id:
            return None
        if not recognition.confident:
            return None
        if (
            recognition.page_id == self._page_id
            and recognition.segment_id == self._segment_id
        ):
            return None

        self._page_id = recognition.page_id
        self._segment_id = recognition.segment_id
        return PageAction(
            book_id=self._book_id,
            page_id=recognition.page_id,
            segment_id=recognition.segment_id,
        )
