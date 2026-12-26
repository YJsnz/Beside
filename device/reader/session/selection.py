"""Shared book selection session for SIM-01."""

__all__ = ["BookSelection"]


class BookSelection:
    """Track the currently selected book and how many selections opened."""

    def __init__(self) -> None:
        self.book_id: str | None = None
        self.open_count: int = 0

    def select(self, book_id: str) -> bool:
        """Select ``book_id`` and return whether it opened a new selection.

        Consecutive selections of the same book return ``False``. Raises
        ``ValueError`` for empty or non-string IDs without changing state.
        """
        if not isinstance(book_id, str) or book_id == "":
            raise ValueError("book_id must be a non-empty string")

        if book_id == self.book_id:
            return False

        self.book_id = book_id
        self.open_count += 1
        return True

    def remove(self) -> None:
        """Clear the active book so the same book can be selected again."""
        self.book_id = None
