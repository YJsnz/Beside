"""Unit tests for SIM-01 scan input simulator."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import subprocess
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from device.reader.session.selection import BookSelection  # noqa: E402
from device.simulator.scan import ScanInput, main  # noqa: E402


class BookSelectionTests(unittest.TestCase):
    def test_select_opens_one_selection_per_book_change(self) -> None:
        session = BookSelection()
        self.assertIsNone(session.book_id)
        self.assertEqual(session.open_count, 0)

        self.assertTrue(session.select("book-1"))
        self.assertEqual(session.book_id, "book-1")
        self.assertEqual(session.open_count, 1)

        self.assertFalse(session.select("book-1"))
        self.assertEqual(session.open_count, 1)

        self.assertTrue(session.select("book-2"))
        self.assertEqual(session.book_id, "book-2")
        self.assertEqual(session.open_count, 2)

    def test_invalid_ids_are_rejected_without_changing_state(self) -> None:
        session = BookSelection()
        self.assertTrue(session.select("book-1"))

        for invalid in ["", None, 42, b"book-2", ["book-2"]]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    session.select(invalid)  # type: ignore[arg-type]
                self.assertEqual(session.book_id, "book-1")
                self.assertEqual(session.open_count, 1)


class ScanInputTests(unittest.TestCase):
    def test_first_scan_is_selected(self) -> None:
        scanner = ScanInput()
        self.assertEqual(scanner.inject("book-1"), "book-1")

    def test_duplicate_scans_are_ignored(self) -> None:
        scanner = ScanInput()
        self.assertEqual(scanner.inject("book-1"), "book-1")
        self.assertIsNone(scanner.inject("book-1"))
        self.assertIsNone(scanner.inject("book-1"))

    def test_changed_book_is_selected(self) -> None:
        scanner = ScanInput()
        self.assertEqual(scanner.inject("book-1"), "book-1")
        self.assertEqual(scanner.inject("book-2"), "book-2")
        self.assertIsNone(scanner.inject("book-2"))
        self.assertEqual(scanner.inject("book-1"), "book-1")

    def test_remove_resets_so_same_book_is_selected_again(self) -> None:
        scanner = ScanInput()
        self.assertEqual(scanner.inject("book-1"), "book-1")
        self.assertIsNone(scanner.inject("book-1"))
        self.assertIsNone(scanner.remove())
        self.assertEqual(scanner.inject("book-1"), "book-1")
        self.assertIsNone(scanner.inject("book-1"))

    def test_remove_without_active_book_is_safe(self) -> None:
        scanner = ScanInput()
        self.assertIsNone(scanner.remove())
        self.assertEqual(scanner.inject("book-1"), "book-1")

    def test_empty_id_is_rejected_without_changing_state(self) -> None:
        scanner = ScanInput()
        with self.assertRaises(ValueError):
            scanner.inject("")
        self.assertEqual(scanner.inject("book-1"), "book-1")

        with self.assertRaises(ValueError):
            scanner.inject("")
        self.assertIsNone(scanner.inject("book-1"))

        scanner.remove()
        with self.assertRaises(ValueError):
            scanner.inject("")
        self.assertEqual(scanner.inject("book-1"), "book-1")

    def test_two_injected_scans_open_one_shared_selection(self) -> None:
        session = BookSelection()
        scanner = ScanInput(session)
        self.assertIs(scanner.session, session)

        self.assertEqual(scanner.inject("book-1"), "book-1")
        self.assertIsNone(scanner.inject("book-1"))
        self.assertEqual(session.book_id, "book-1")
        self.assertEqual(session.open_count, 1)

    def test_switching_books_opens_a_second_selection(self) -> None:
        session = BookSelection()
        scanner = ScanInput(session)

        self.assertEqual(scanner.inject("book-1"), "book-1")
        self.assertEqual(scanner.inject("book-2"), "book-2")
        self.assertEqual(session.book_id, "book-2")
        self.assertEqual(session.open_count, 2)

    def test_remove_clears_shared_session_without_resetting_open_count(self) -> None:
        session = BookSelection()
        scanner = ScanInput(session)

        self.assertEqual(scanner.inject("book-1"), "book-1")
        scanner.remove()
        self.assertIsNone(session.book_id)
        self.assertEqual(session.open_count, 1)

        self.assertEqual(scanner.inject("book-1"), "book-1")
        self.assertEqual(session.open_count, 2)

    def test_non_string_ids_are_rejected_without_changing_state(self) -> None:
        invalid_ids = [None, 42, 3.14, b"book-1", ["book-1"], {"id": "book-1"}]
        for invalid in invalid_ids:
            with self.subTest(invalid=invalid):
                scanner = ScanInput()
                self.assertEqual(scanner.inject("book-1"), "book-1")

                with self.assertRaises(ValueError):
                    scanner.inject(invalid)
                self.assertIsNone(scanner.inject("book-1"))

                scanner.remove()
                with self.assertRaises(ValueError):
                    scanner.inject(invalid)
                self.assertEqual(scanner.inject("book-1"), "book-1")


class CliTests(unittest.TestCase):
    def run_cli(self, *args: str) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_prints_only_selected_ids_one_per_line(self) -> None:
        code, stdout, stderr = self.run_cli(
            "book-1", "book-1", "book-2", "-", "book-1", "book-1", "book-3"
        )
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "book-1\nbook-2\nbook-1\nbook-3\n")
        self.assertEqual(stderr, "")

    def test_removal_alone_produces_no_output(self) -> None:
        code, stdout, stderr = self.run_cli("-", "-")
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "")

    def test_invalid_id_is_rejected_on_stderr(self) -> None:
        code, stdout, stderr = self.run_cli("")
        self.assertNotEqual(code, 0)
        self.assertEqual(stdout, "")
        self.assertIn("non-empty string", stderr)

    def test_script_entry_point_runs_cli(self) -> None:
        script = PROJECT_ROOT / "device" / "simulator" / "scan.py"
        result = subprocess.run(
            [sys.executable, "-B", str(script), "book-1", "book-1", "-", "book-1"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "book-1\nbook-1\n")
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
