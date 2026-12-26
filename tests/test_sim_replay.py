"""Tests for the SIM-03 page session and deterministic simulator replay."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import types
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from device.reader.session.pages import (  # noqa: E402
    Action,
    PageAction,
    PageSession,
    RecognitionResult,
)
from device.simulator.replay import replay  # noqa: E402


def result(
    book_id: str,
    page_id: str,
    confident: bool = True,
    segment_id: str | None = None,
) -> RecognitionResult:
    return RecognitionResult(
        book_id=book_id,
        page_id=page_id,
        confident=confident,
        segment_id=segment_id,
    )


def select(book_id: str) -> dict[str, object]:
    return {"type": "select", "book_id": book_id}


def recognize(
    book_id: str,
    page_id: str,
    confident: bool = True,
    segment_id: str | None = None,
) -> dict[str, object]:
    event: dict[str, object] = {
        "type": "recognize",
        "book_id": book_id,
        "page_id": page_id,
        "confident": confident,
    }
    if segment_id is not None:
        event["segment_id"] = segment_id
    return event


class PageSessionTests(unittest.TestCase):
    def test_constructor_exposes_explicit_identifiers(self) -> None:
        session = PageSession("book-a", "page-1", "seg-1")

        self.assertEqual(session.book_id, "book-a")
        self.assertEqual(session.page_id, "page-1")
        self.assertEqual(session.segment_id, "seg-1")
        self.assertEqual(session.current_book_id, "book-a")
        self.assertEqual(session.current_page_id, "page-1")
        self.assertEqual(session.current_segment_id, "seg-1")

    def test_constructor_allows_missing_page_and_segment(self) -> None:
        session = PageSession("book-a")

        self.assertEqual(session.book_id, "book-a")
        self.assertIsNone(session.page_id)
        self.assertIsNone(session.segment_id)

    def test_constructor_rejects_invalid_identifiers(self) -> None:
        invalid_values = ["", "   ", "\t\n", None, 1, True, ["book"]]

        for value in invalid_values:
            with self.subTest(book_id=value):
                with self.assertRaises(ValueError):
                    PageSession(value)  # type: ignore[arg-type]

        for value in ["", "   ", 2, False]:
            with self.subTest(page_id=value):
                with self.assertRaises(ValueError):
                    PageSession("book-a", value)  # type: ignore[arg-type]
            with self.subTest(segment_id=value):
                with self.assertRaises(ValueError):
                    PageSession("book-a", "page-1", value)  # type: ignore[arg-type]

    def test_select_same_book_keeps_page_and_segment(self) -> None:
        session = PageSession("book-a", "page-1", "seg-1")

        session.select_book("book-a")

        self.assertEqual(session.book_id, "book-a")
        self.assertEqual(session.page_id, "page-1")
        self.assertEqual(session.segment_id, "seg-1")

    def test_select_new_book_resets_page_and_segment(self) -> None:
        session = PageSession("book-a", "page-1", "seg-1")

        session.select_book("book-b")

        self.assertEqual(session.book_id, "book-b")
        self.assertIsNone(session.page_id)
        self.assertIsNone(session.segment_id)

    def test_recognize_emits_immutable_action_only_on_page_change(self) -> None:
        session = PageSession("book-a", "page-0", "seg-0")

        action = session.recognize(result("book-a", "page-1"))

        self.assertIsInstance(action, PageAction)
        self.assertEqual(action, PageAction("book-a", "page-1"))
        self.assertEqual(action, Action("book-a", "page-1"))
        self.assertEqual(action.book_id, "book-a")
        self.assertEqual(action.page_id, "page-1")
        self.assertEqual(session.page_id, "page-1")
        self.assertIsNone(session.segment_id)
        self.assertEqual(action.to_dict(), {"book_id": "book-a", "page_id": "page-1"})

        with self.assertRaises(FrozenInstanceError):
            action.book_id = "book-b"  # type: ignore[misc]

        # The same confident page from the active book is a duplicate.
        self.assertIsNone(session.recognize(result("book-a", "page-1")))

    def test_same_page_changed_segment_emits_and_duplicate_does_not(self) -> None:
        session = PageSession("book-a", "page-1", "seg-1")

        action = session.recognize(result("book-a", "page-1", segment_id="seg-2"))

        self.assertEqual(action, PageAction("book-a", "page-1", "seg-2"))
        self.assertEqual(
            action.to_dict(),
            {"book_id": "book-a", "page_id": "page-1", "segment_id": "seg-2"},
        )
        self.assertEqual(session.page_id, "page-1")
        self.assertEqual(session.segment_id, "seg-2")

        self.assertIsNone(
            session.recognize(result("book-a", "page-1", segment_id="seg-2"))
        )
        self.assertEqual(session.segment_id, "seg-2")

        # Moving back to the original segment is another change.
        self.assertEqual(
            session.recognize(result("book-a", "page-1", segment_id="seg-1")),
            PageAction("book-a", "page-1", "seg-1"),
        )

    def test_page_only_action_omits_segment_id_when_serialized(self) -> None:
        page_only = PageAction("book-a", "page-1")
        segmented = PageAction("book-a", "page-1", "seg-1")

        self.assertEqual(
            page_only.to_dict(), {"book_id": "book-a", "page_id": "page-1"}
        )
        self.assertEqual(
            segmented.to_dict(),
            {"book_id": "book-a", "page_id": "page-1", "segment_id": "seg-1"},
        )

    def test_recognition_result_includes_segment_only_when_present(self) -> None:
        page_only = result("book-a", "page-1")
        segmented = result("book-a", "page-1", segment_id="seg-1")

        self.assertEqual(
            page_only.to_dict(),
            {"book_id": "book-a", "page_id": "page-1", "confident": True},
        )
        self.assertEqual(
            segmented.to_dict(),
            {
                "book_id": "book-a",
                "page_id": "page-1",
                "confident": True,
                "segment_id": "seg-1",
            },
        )

    def test_first_page_emits_action_when_session_has_no_page(self) -> None:
        session = PageSession("book-a")

        action = session.recognize(result("book-a", "page-1"))

        self.assertEqual(action, PageAction("book-a", "page-1"))
        self.assertEqual(session.page_id, "page-1")

    def test_low_confidence_is_ignored_without_mutation(self) -> None:
        session = PageSession("book-a", "page-1", "seg-1")

        for low_confidence in [
            result("book-a", "page-2", confident=False),
            result("book-a", "page-1", confident=False, segment_id="seg-2"),
        ]:
            with self.subTest(result=low_confidence):
                action = session.recognize(low_confidence)
                self.assertIsNone(action)
                self.assertEqual(session.book_id, "book-a")
                self.assertEqual(session.page_id, "page-1")
                self.assertEqual(session.segment_id, "seg-1")

    def test_stale_result_is_ignored_without_mutation(self) -> None:
        session = PageSession("book-a", "page-1", "seg-1")

        for stale in [
            result("book-b", "page-9", confident=True),
            result("book-b", "page-1", confident=True, segment_id="seg-2"),
        ]:
            with self.subTest(result=stale):
                action = session.recognize(stale)
                self.assertIsNone(action)
                self.assertEqual(session.book_id, "book-a")
                self.assertEqual(session.page_id, "page-1")
                self.assertEqual(session.segment_id, "seg-1")

    def test_recognize_accepts_a_mapping(self) -> None:
        session = PageSession("book-a")

        action = session.recognize(
            {"book_id": "book-a", "page_id": "page-1", "confident": True}
        )

        self.assertEqual(action, PageAction("book-a", "page-1"))

        action = session.recognize(
            {
                "book_id": "book-a",
                "page_id": "page-1",
                "confident": True,
                "segment_id": "seg-1",
            }
        )
        self.assertEqual(action, PageAction("book-a", "page-1", "seg-1"))

    def test_recognition_result_validates_all_fields(self) -> None:
        for book_id in ["", "   ", None, 7]:
            with self.subTest(book_id=book_id):
                with self.assertRaises(ValueError):
                    RecognitionResult(book_id, "page-1", True)  # type: ignore[arg-type]

        for page_id in ["", "   ", None, 7]:
            with self.subTest(page_id=page_id):
                with self.assertRaises(ValueError):
                    RecognitionResult("book-a", page_id, True)  # type: ignore[arg-type]

        for confident in [1, 0, "true", None, []]:
            with self.subTest(confident=confident):
                with self.assertRaises(ValueError):
                    RecognitionResult("book-a", "page-1", confident)  # type: ignore[arg-type]

        for segment_id in ["", "   ", 7, False, []]:
            with self.subTest(segment_id=segment_id):
                with self.assertRaises(ValueError):
                    RecognitionResult(
                        "book-a", "page-1", True, segment_id  # type: ignore[arg-type]
                    )
                with self.assertRaises(ValueError):
                    PageAction(
                        "book-a", "page-1", segment_id  # type: ignore[arg-type]
                    )

    def test_invalid_select_book_raises_before_mutation(self) -> None:
        session = PageSession("book-a", "page-1", "seg-1")

        for bad_book in ["", "   ", None, 12, True]:
            with self.subTest(book_id=bad_book):
                with self.assertRaises(ValueError):
                    session.select_book(bad_book)  # type: ignore[arg-type]
                self.assertEqual(session.book_id, "book-a")
                self.assertEqual(session.page_id, "page-1")
                self.assertEqual(session.segment_id, "seg-1")

    def test_invalid_recognitions_raise_before_mutation(self) -> None:
        session = PageSession("book-a", "page-1", "seg-1")
        invalid_results = [
            None,
            object(),
            {"book_id": "book-a", "page_id": "page-2"},
            {
                "book_id": "book-a",
                "page_id": "page-2",
                "confident": True,
                "extra": "no",
            },
            {"book_id": "book-a", "page_id": "", "confident": True},
            {"book_id": "book-a", "page_id": "page-2", "confident": 1},
            {
                "book_id": "book-a",
                "page_id": "page-1",
                "confident": True,
                "segment_id": "",
            },
            {
                "book_id": "book-a",
                "page_id": "page-1",
                "confident": True,
                "segment_id": "   ",
            },
            {
                "book_id": "book-a",
                "page_id": "page-1",
                "confident": True,
                "segment_id": 3,
            },
            # Invalid fields must still be rejected for a stale result.
            {"book_id": "book-b", "page_id": "page-2", "confident": "yes"},
            {
                "book_id": "book-b",
                "page_id": "page-1",
                "confident": True,
                "segment_id": "",
            },
            types.SimpleNamespace(book_id="book-a", page_id="", confident=True),
            types.SimpleNamespace(book_id="book-a", page_id="page-2", confident=1),
            types.SimpleNamespace(
                book_id="book-a", page_id="page-1", confident=True, segment_id=""
            ),
            types.SimpleNamespace(book_id="book-a"),
        ]

        for bad_result in invalid_results:
            with self.subTest(result=bad_result):
                with self.assertRaises(ValueError):
                    session.recognize(bad_result)
                self.assertEqual(session.book_id, "book-a")
                self.assertEqual(session.page_id, "page-1")
                self.assertEqual(session.segment_id, "seg-1")


class ReplayTests(unittest.TestCase):
    def test_replay_is_deterministic_and_uses_a_fresh_session(self) -> None:
        events = [
            select("book-a"),
            recognize("book-a", "page-1"),
            recognize("book-a", "page-1"),
            recognize("book-a", "page-2"),
            select("book-b"),
            recognize("book-b", "page-1"),
        ]
        original = copy.deepcopy(events)

        first = replay(events)
        second = replay(events)
        third = replay(events)

        expected = [
            PageAction("book-a", "page-1"),
            PageAction("book-a", "page-2"),
            PageAction("book-b", "page-1"),
        ]
        self.assertEqual(first, expected)
        self.assertEqual(second, expected)
        self.assertEqual(third, expected)
        self.assertIsNot(first, second)
        self.assertEqual(events, original)

        # A second run starts with no current page, so page-1 emits again.
        self.assertEqual(
            replay([select("book-a"), recognize("book-a", "page-1")]),
            [PageAction("book-a", "page-1")],
        )

    def test_duplicate_pages_emit_only_one_action(self) -> None:
        events = [
            select("book-a"),
            recognize("book-a", "page-1"),
            recognize("book-a", "page-1"),
            recognize("book-a", "page-1"),
        ]

        self.assertEqual(replay(events), [PageAction("book-a", "page-1")])

    def test_segment_changes_emit_once_and_replay_twice(self) -> None:
        events = [
            select("book-a"),
            recognize("book-a", "page-1", segment_id="seg-1"),
            recognize("book-a", "page-1", segment_id="seg-1"),  # duplicate
            recognize("book-a", "page-1", segment_id="seg-2"),  # segment change
            recognize("book-a", "page-1", segment_id="seg-2"),  # duplicate
            recognize("book-a", "page-2", segment_id="seg-2"),  # page change
            recognize(
                "book-a", "page-1", confident=False, segment_id="seg-3"
            ),  # low confidence
            recognize("book-b", "page-1", segment_id="seg-4"),  # stale
        ]
        original = copy.deepcopy(events)
        expected = [
            PageAction("book-a", "page-1", "seg-1"),
            PageAction("book-a", "page-1", "seg-2"),
            PageAction("book-a", "page-2", "seg-2"),
        ]

        first = replay(events)
        second = replay(events)

        self.assertEqual(first, expected)
        self.assertEqual(second, expected)
        self.assertIsNot(first, second)
        self.assertEqual(events, original)

    def test_switching_books_resets_page_and_ignores_stale_results(self) -> None:
        events = [
            select("book-a"),
            recognize("book-a", "page-1"),
            # Selecting the same book does not reset its page.
            select("book-a"),
            recognize("book-a", "page-1"),
            # A stale recognition after switching must not update book-b.
            select("book-b"),
            recognize("book-a", "page-1"),
            recognize("book-b", "page-2"),
            # Switching back resets the page, so page-1 emits again.
            select("book-a"),
            recognize("book-a", "page-1"),
        ]

        self.assertEqual(
            replay(events),
            [
                PageAction("book-a", "page-1"),
                PageAction("book-b", "page-2"),
                PageAction("book-a", "page-1"),
            ],
        )

    def test_low_confidence_and_stale_results_are_ignored(self) -> None:
        events = [
            select("book-a"),
            recognize("book-a", "page-1", confident=False),
            recognize("book-b", "page-9", confident=True),
            recognize("book-a", "page-2", confident=False),
            recognize("book-a", "page-2", confident=True),
            recognize("book-b", "page-9", confident=False),
        ]

        self.assertEqual(replay(events), [PageAction("book-a", "page-2")])

    def test_replay_accepts_wrapped_input_and_initial_identifiers(self) -> None:
        payload = {
            "book_id": "book-a",
            "page_id": "page-1",
            "segment_id": "seg-1",
            "events": [
                recognize(
                    "book-a", "page-1", segment_id="seg-1"
                ),  # already current: no action
                recognize("book-a", "page-2"),
            ],
        }

        self.assertEqual(replay(payload), [PageAction("book-a", "page-2")])

        events = [
            recognize("book-a", "page-1", segment_id="seg-1"),
            recognize("book-a", "page-2"),
        ]
        self.assertEqual(
            replay(events, "book-a", "page-1", "seg-1"),
            [PageAction("book-a", "page-2")],
        )
        self.assertEqual(
            replay({"events": [select("book-b"), recognize("book-b", "page-1")]}),
            [PageAction("book-b", "page-1")],
        )

    def test_recognize_before_select_has_no_active_book_and_no_action(self) -> None:
        events = [
            recognize("book-a", "page-1"),
            select("book-a"),
            recognize("book-a", "page-1"),
        ]

        self.assertEqual(replay(events), [PageAction("book-a", "page-1")])

    def test_invalid_replay_data_raises_value_error(self) -> None:
        invalid_inputs = [
            None,
            42,
            "events",
            b"events",
            {"event": []},
            {"events": "not a list"},
            {"events": [select("book-a")], "unknown": True},
            {"events": [select("book-a")], "initial": {"page_id": "page-1"}},
            {
                "events": [select("book-a")],
                "initial": {"book_id": "book-a"},
                "book_id": "book-a",
            },
            {"events": [select("book-a")], "page_id": "page-1"},
            [42],
            [None],
            [{}],
            [{"type": 1, "book_id": "book-a"}],
            [{"type": "unknown", "book_id": "book-a"}],
            [{"type": "select"}],
            [{"type": "select", "book_id": ""}],
            [{"type": "select", "book_id": "book-a", "extra": 1}],
            [{"type": "recognize", "book_id": "book-a", "page_id": "page-1"}],
            [
                {
                    "type": "recognize",
                    "book_id": "book-a",
                    "page_id": "page-1",
                    "confident": True,
                    "extra": 1,
                }
            ],
            [
                {
                    "type": "recognize",
                    "book_id": "book-a",
                    "page_id": "",
                    "confident": True,
                }
            ],
            [
                {
                    "type": "recognize",
                    "book_id": "book-a",
                    "page_id": "page-1",
                    "confident": 1,
                }
            ],
            [
                {
                    "type": "recognize",
                    "book_id": "book-a",
                    "page_id": "page-1",
                    "confident": "true",
                }
            ],
            [
                {
                    "type": "recognize",
                    "book_id": "book-a",
                    "page_id": "page-1",
                    "confident": True,
                    "segment_id": "",
                }
            ],
            [
                {
                    "type": "recognize",
                    "book_id": "book-a",
                    "page_id": "page-1",
                    "confident": True,
                    "segment_id": "   ",
                }
            ],
            [
                {
                    "type": "recognize",
                    "book_id": "book-a",
                    "page_id": "page-1",
                    "confident": True,
                    "segment_id": 5,
                }
            ],
            [select("book-a"), {"type": "recognize", "book_id": "book-a"}],
            {"not-an-event"},
        ]

        for bad_input in invalid_inputs:
            with self.subTest(bad_input=bad_input):
                with self.assertRaises(ValueError):
                    replay(bad_input)

    def test_invalid_replay_arguments_raise_value_error(self) -> None:
        events = [select("book-a")]

        with self.assertRaises(ValueError):
            replay(events, page_id="page-1")
        with self.assertRaises(ValueError):
            replay(events, book_id="")
        with self.assertRaises(ValueError):
            replay(events, book_id="book-a", segment_id="")
        with self.assertRaises(ValueError):
            replay(
                {"events": events, "initial": {"book_id": "book-a"}},
                book_id="book-b",
            )


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        # Write scratch files directly in the tests directory and remove them
        # afterwards.  This works even in sandboxes where Python's tempfile
        # helper creates directories with permissions the process cannot use.
        self.temp_path = Path(__file__).resolve().parent
        self._prefix = f"_sim03_cli_{os.getpid()}_{id(self)}_"
        self._created_files: list[Path] = []
        self.addCleanup(self._cleanup_scratch_files)

    def _cleanup_scratch_files(self) -> None:
        for path in self._created_files:
            path.unlink(missing_ok=True)

    def scratch_path(self, name: str) -> Path:
        path = self.temp_path / f"{self._prefix}{name}"
        self._created_files.append(path)
        return path

    def write_input(self, payload: object, name: str = "input.json") -> Path:
        path = self.scratch_path(name)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def run_cli(self, *args: object) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "device.simulator.replay", *(str(a) for a in args)],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )

    def test_cli_prints_deterministic_json_actions(self) -> None:
        input_path = self.write_input(
            {
                "events": [
                    select("book-a"),
                    recognize("book-a", "page-1"),
                    recognize("book-a", "page-1"),
                    recognize("book-a", "page-2", confident=False),
                    select("book-b"),
                    recognize("book-a", "page-1"),  # stale
                    recognize("book-b", "page-3"),
                ]
            }
        )
        expected = [
            {"book_id": "book-a", "page_id": "page-1"},
            {"book_id": "book-b", "page_id": "page-3"},
        ]

        first = self.run_cli(input_path)
        second = self.run_cli(input_path)

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(first.stderr, "")
        self.assertEqual(second.stderr, "")
        self.assertEqual(json.loads(first.stdout), expected)
        self.assertEqual(json.loads(second.stdout), expected)
        self.assertEqual(first.stdout, second.stdout)

    def test_cli_serializes_segment_only_when_present(self) -> None:
        input_path = self.write_input(
            {
                "events": [
                    select("book-a"),
                    recognize("book-a", "page-1", segment_id="seg-1"),
                    recognize("book-a", "page-1", segment_id="seg-1"),
                    recognize("book-a", "page-1", segment_id="seg-2"),
                    recognize("book-a", "page-2"),
                ]
            }
        )
        expected = [
            {"book_id": "book-a", "page_id": "page-1", "segment_id": "seg-1"},
            {"book_id": "book-a", "page_id": "page-1", "segment_id": "seg-2"},
            {"book_id": "book-a", "page_id": "page-2"},
        ]

        completed = self.run_cli(input_path)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stderr, "")
        actions = json.loads(completed.stdout)
        self.assertEqual(actions, expected)
        self.assertNotIn("segment_id", actions[-1])

    def test_cli_accepts_output_file_and_direct_script_execution(self) -> None:
        input_path = self.write_input(
            [select("book-a"), recognize("book-a", "page-1")]
        )
        output_path = self.scratch_path("actions.json")

        completed = self.run_cli(input_path, output_path)

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, "")
        self.assertEqual(
            json.loads(output_path.read_text(encoding="utf-8")),
            [{"book_id": "book-a", "page_id": "page-1"}],
        )

        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        direct = subprocess.run(
            [
                sys.executable,
                str(PROJECT_ROOT / "device" / "simulator" / "replay.py"),
                str(input_path),
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(direct.returncode, 0, direct.stderr)
        self.assertEqual(
            json.loads(direct.stdout),
            [{"book_id": "book-a", "page_id": "page-1"}],
        )

    def test_cli_returns_nonzero_for_invalid_input(self) -> None:
        input_path = self.write_input(
            {"events": [select("book-a"), {"type": "recognize", "book_id": "book-a"}]}
        )

        completed = self.run_cli(input_path)

        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(completed.stdout, "")
        self.assertIn("error:", completed.stderr.lower())
        self.assertNotIn("traceback", completed.stderr.lower())

    def test_cli_returns_nonzero_for_malformed_json_or_missing_file(self) -> None:
        malformed_path = self.scratch_path("malformed.json")
        malformed_path.write_text("{not json", encoding="utf-8")
        missing_path = self.scratch_path("missing.json")

        for path in (malformed_path, missing_path):
            with self.subTest(path=path.name):
                completed = self.run_cli(path)
                self.assertNotEqual(completed.returncode, 0)
                self.assertEqual(completed.stdout, "")
                self.assertIn("error:", completed.stderr.lower())
                self.assertNotIn("traceback", completed.stderr.lower())


if __name__ == "__main__":
    unittest.main()
