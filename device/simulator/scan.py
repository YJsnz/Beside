"""SIM-01: scan input simulator and CLI.

A scan is selected when it differs from the currently active book ID.
Removing the active book clears that state so the same book can be selected
again.
"""

from collections.abc import Sequence
from pathlib import Path
import sys

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from device.reader.session.selection import BookSelection  # noqa: E402

__all__ = ["ScanInput", "main"]


class ScanInput:
    """Track the currently active book selected by scan input."""

    def __init__(self, session: BookSelection | None = None) -> None:
        self.session = session if session is not None else BookSelection()
        self.selection = self.session

    def inject(self, book_id: str) -> str | None:
        """Scan ``book_id`` and return it if it is newly selected.

        Consecutive scans of the same book return ``None``. Raises
        ``ValueError`` for empty or non-string IDs without changing state.
        """
        return book_id if self.session.select(book_id) else None

    def remove(self) -> None:
        """Clear the active book so the same book can be selected again."""
        self.session.remove()


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI: positional IDs are scanned, and ``-`` removes."""
    args = sys.argv[1:] if argv is None else argv
    scanner = ScanInput()

    for value in args:
        if value == "-":
            scanner.remove()
            continue

        try:
            selected = scanner.inject(value)
        except ValueError as exc:
            print(f"scan: {exc}", file=sys.stderr)
            return 2

        if selected is not None:
            print(selected)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
