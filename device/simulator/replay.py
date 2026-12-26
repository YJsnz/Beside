"""Deterministic SIM-03 simulator replay and JSON CLI.

Input is either a JSON list of events or an object with an ``events`` list::

    {
      "events": [
        {"type": "select", "book_id": "book-a"},
        {"type": "recognize", "book_id": "book-a",
         "page_id": "page-1", "confident": true},
        {"type": "recognize", "book_id": "book-a",
         "page_id": "page-1", "segment_id": "seg-1", "confident": true}
      ]
    }

``segment_id`` is optional in recognize events and, when present, must be a
non-empty string.  An optional initial session can be supplied in the input
object as direct
``book_id``/``page_id``/``segment_id`` fields or as an ``initial`` (or
``session``) object.  The command prints a JSON list of actions and never uses
the wall clock, randomness or shared session state.

Run it from the project root with::

    python -m device.simulator.replay input.json
    python -m device.simulator.replay input.json output.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    # Allow ``python device/simulator/replay.py`` as well as ``python -m ...``.
    _PROJECT_ROOT = Path(__file__).resolve().parents[2]
    if str(_PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(_PROJECT_ROOT))

from device.reader.session.pages import (  # noqa: E402
    PageAction,
    PageSession,
    RecognitionResult,
)

__all__ = ["main", "replay"]

_TOP_LEVEL_KEYS = frozenset(
    {"events", "initial", "session", "book_id", "page_id", "segment_id"}
)
_INITIAL_KEYS = frozenset({"book_id", "page_id", "segment_id"})
_SELECT_KEYS = frozenset({"type", "book_id"})
_RECOGNIZE_REQUIRED_KEYS = frozenset(
    {"type", "book_id", "page_id", "confident"}
)
_RECOGNIZE_OPTIONAL_KEYS = frozenset({"segment_id"})


def _split_input(
    payload: Any,
    book_id: str | None,
    page_id: str | None,
    segment_id: str | None,
) -> tuple[Any, tuple[str | None, str | None, str | None]]:
    """Separate top-level input wrapper/initial state from the event sequence."""
    payload_has_initial = False
    payload_initial: tuple[Any, Any, Any] = (None, None, None)

    if isinstance(payload, Mapping):
        unknown = set(payload.keys()) - _TOP_LEVEL_KEYS
        if unknown:
            names = ", ".join(sorted(str(name) for name in unknown))
            raise ValueError(f"unknown top-level input field(s): {names}")
        if "events" not in payload:
            raise ValueError("input object must contain an 'events' list")

        initial_sources = [name for name in ("initial", "session") if name in payload]
        if len(initial_sources) > 1:
            raise ValueError("specify only one of 'initial' and 'session'")
        has_direct_initial = any(name in payload for name in _INITIAL_KEYS)
        if initial_sources and has_direct_initial:
            raise ValueError(
                "initial state must be supplied either as an object or as direct fields"
            )

        if initial_sources:
            source_name = initial_sources[0]
            initial_object = payload[source_name]
            if not isinstance(initial_object, Mapping):
                raise ValueError(f"'{source_name}' must be an object")
            unknown_initial = set(initial_object.keys()) - _INITIAL_KEYS
            if unknown_initial:
                names = ", ".join(sorted(str(name) for name in unknown_initial))
                raise ValueError(f"unknown initial field(s): {names}")
            if initial_object.get("book_id") is None:
                raise ValueError("initial state requires a non-empty book_id")
            payload_initial = (
                initial_object.get("book_id"),
                initial_object.get("page_id"),
                initial_object.get("segment_id"),
            )
            payload_has_initial = True
        elif has_direct_initial:
            if payload.get("book_id") is None:
                raise ValueError("initial state requires a non-empty book_id")
            payload_initial = (
                payload.get("book_id"),
                payload.get("page_id"),
                payload.get("segment_id"),
            )
            payload_has_initial = True

        raw_events = payload["events"]
    else:
        raw_events = payload

    explicit_initial = any(
        value is not None for value in (book_id, page_id, segment_id)
    )
    if payload_has_initial and explicit_initial:
        raise ValueError(
            "initial state must be supplied either in the input or as arguments, not both"
        )

    if payload_has_initial:
        return raw_events, (payload_initial[0], payload_initial[1], payload_initial[2])
    if explicit_initial:
        if book_id is None:
            raise ValueError("book_id is required when page_id or segment_id is given")
        return raw_events, (book_id, page_id, segment_id)
    return raw_events, (None, None, None)


def _materialize_events(raw_events: Any) -> list[Any]:
    """Validate the event container and return a concrete list."""
    if raw_events is None or isinstance(
        raw_events, (str, bytes, bytearray, Mapping, set, frozenset)
    ):
        raise ValueError("events must be a list of event objects")
    try:
        return list(raw_events)
    except TypeError as exc:
        raise ValueError("events must be a sequence of event objects") from exc


def _check_keys(
    event: Mapping[str, Any],
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
) -> None:
    actual = set(event.keys())
    missing = sorted(required - actual)
    extra = sorted(str(key) for key in actual - required - optional)
    if not missing and not extra:
        return
    details: list[str] = []
    if missing:
        details.append("missing " + ", ".join(repr(key) for key in missing))
    if extra:
        details.append("unexpected " + ", ".join(repr(key) for key in extra))
    raise ValueError("event has invalid fields (" + "; ".join(details) + ")")


def replay(
    events: Any,
    book_id: str | None = None,
    page_id: str | None = None,
    segment_id: str | None = None,
) -> list[PageAction]:
    """Replay *events* through a fresh PageSession and return ordered actions.

    ``events`` may be a sequence of event mappings or a JSON-style input object
    containing ``events``.  Optional initial identifiers are copied into a new
    PageSession on every call.  The input is never mutated.
    """
    raw_events, initial = _split_input(events, book_id, page_id, segment_id)
    items = _materialize_events(raw_events)

    session: PageSession | None = None
    if initial[0] is not None:
        session = PageSession(initial[0], initial[1], initial[2])

    actions: list[PageAction] = []

    for index, event in enumerate(items):
        try:
            if not isinstance(event, Mapping):
                raise ValueError("event must be an object")
            if "type" not in event:
                raise ValueError("event is missing 'type'")

            event_type = event["type"]
            if not isinstance(event_type, str):
                raise ValueError("'type' must be a string")

            if event_type == "select":
                _check_keys(event, _SELECT_KEYS)
                if session is None:
                    session = PageSession(book_id=event["book_id"])
                else:
                    session.select_book(event["book_id"])
            elif event_type == "recognize":
                _check_keys(
                    event, _RECOGNIZE_REQUIRED_KEYS, _RECOGNIZE_OPTIONAL_KEYS
                )
                result = RecognitionResult(
                    book_id=event["book_id"],
                    page_id=event["page_id"],
                    confident=event["confident"],
                    segment_id=event.get("segment_id"),
                )
                if session is not None:
                    action = session.recognize(result)
                    if action is not None:
                        actions.append(action)
            else:
                raise ValueError(f"unsupported event type {event_type!r}")
        except ValueError as exc:
            raise ValueError(f"event {index}: {exc}") from exc

    return actions


def _actions_to_json(actions: Sequence[PageAction]) -> list[dict[str, str]]:
    return [action.to_dict() for action in actions]


def _load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m device.simulator.replay",
        description=(
            "Replay SIM-03 select/recognize events through a fresh PageSession "
            "and emit the resulting page actions as JSON."
        ),
    )
    parser.add_argument(
        "input_path",
        nargs="?",
        metavar="INPUT",
        help="JSON input file (or use --input)",
    )
    parser.add_argument(
        "output_path",
        nargs="?",
        metavar="OUTPUT",
        help="optional JSON output file; defaults to stdout (or use --output)",
    )
    parser.add_argument(
        "-i",
        "--input",
        dest="input_option",
        metavar="INPUT",
        help="JSON input file (alternative to positional INPUT)",
    )
    parser.add_argument(
        "-o",
        "--output",
        dest="output_option",
        metavar="OUTPUT",
        help="JSON output file (alternative to positional OUTPUT)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the replay CLI and return a process exit status."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.input_path is not None and args.input_option is not None:
        parser.error("INPUT was provided both positionally and with --input")
    if args.output_path is not None and args.output_option is not None:
        parser.error("OUTPUT was provided both positionally and with --output")

    input_path = (
        args.input_option if args.input_option is not None else args.input_path
    )
    if input_path is None:
        parser.error("an INPUT JSON file is required")

    output_path = (
        args.output_option if args.output_option is not None else args.output_path
    )

    try:
        payload = _load_json(input_path)
        actions = replay(payload)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    rendered = (
        json.dumps(
            _actions_to_json(actions),
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
    )

    if output_path is None:
        sys.stdout.write(rendered)
        return 0

    try:
        Path(output_path).write_text(rendered, encoding="utf-8")
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
