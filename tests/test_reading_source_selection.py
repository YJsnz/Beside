"""Tests for the P01-06 reading-source selection device interaction."""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.planner import (
    InvalidReadingSourceError,
    ReadingSourceCandidate,
    ReadingSourceChoice,
    ReadingSourceKind,
    ReadingSourceOption,
    ReadingSourceResolver,
    ReadingSourceSelection,
    ReadingSourceSelectionError,
    ReadingSourceScope,
    SourceSelection,
    SourceSelectionNotConfirmedError,
    create_reader_bridge,
)
from device.reader.sync.reader_bridge import (
    ReaderBridge,
    ReaderBridgeSourceError,
)


CHILD = "child-a"
PROFILE = "profile-1"
PACK = "pack-1"


class ButtonEvent:
    """Minimal button event object exposing only key / kind."""

    def __init__(self, key, kind):
        self.key = key
        self.kind = kind


class EnumLike:
    def __init__(self, value):
        self.value = value


class RecordingSpeak:
    """Records spoken text and can raise on chosen attempt numbers."""

    def __init__(self, fail_on_calls=()):
        self.calls = []
        self.attempts = 0
        self.fail_on_calls = set(fail_on_calls)

    def __call__(self, text):
        self.attempts += 1
        if self.attempts in self.fail_on_calls:
            raise RuntimeError(f"speaker failure #{self.attempts}")
        self.calls.append(text)


def short(key):
    return ButtonEvent(key, "short")


def long_press(key):
    return ButtonEvent(key, "long")


def make_resolver(*candidates):
    return ReadingSourceResolver(
        child_id=CHILD,
        profile_id=PROFILE,
        pack_id=PACK,
        candidates=list(candidates),
    )


FAMILY = ReadingSourceCandidate.family_delivery(
    CHILD, PROFILE, PACK, "delivery-1"
)
ASSIGNMENT_1 = ReadingSourceCandidate.class_assignment(
    CHILD, PROFILE, PACK, "assignment-1"
)
ASSIGNMENT_2 = ReadingSourceCandidate.class_assignment(
    CHILD, PROFILE, PACK, "assignment-2"
)
SCOPE = ReadingSourceScope(CHILD, PROFILE, PACK)


class FakeReader:
    def __init__(self, child_id=CHILD, session_id="session-1"):
        self.child_id = child_id
        self.session_id = session_id
        self.session = object()
        self.awaiting_choice = False
        self.current_segment_id = "segment-1"
        self.offset_ms = 0
        self.facts = {"effective_ms": 0}
        self.is_paused = False
        self.is_playing = False
        self.is_exited = False

    def step(self):
        return 0

    def pause(self):
        return True

    def resume(self):
        return True

    def finish(self):
        self.is_exited = True
        return True

    def record_child_question(self, event_id):
        return True


class FakeJournal:
    def __init__(self):
        self.started_calls = []
        self.events = []

    def started(
        self,
        profile_id,
        session_id,
        pack_id,
        assignment_id,
        *,
        family_delivery_id=None,
    ):
        payload = {"pack_id": pack_id}
        if assignment_id is not None:
            payload["assignment_id"] = assignment_id
        if family_delivery_id is not None:
            payload["family_delivery_id"] = family_delivery_id
        self.started_calls.append(
            {
                "profile_id": profile_id,
                "session_id": session_id,
                "pack_id": pack_id,
                "assignment_id": assignment_id,
                "family_delivery_id": family_delivery_id,
                "payload": payload,
            }
        )
        event = {"kind": "started", "payload": payload}
        self.events.append(event)
        return event

    def progress(self, *args, **kwargs):
        event = {"kind": "progress"}
        self.events.append(event)
        return event

    def question(self, *args, **kwargs):
        event = {"kind": "question"}
        self.events.append(event)
        return event

    def ended(self, *args, **kwargs):
        event = {"kind": "ended"}
        self.events.append(event)
        return event


class MultiSourceSelectionTests(unittest.TestCase):
    def setUp(self):
        self.speak = RecordingSpeak()
        self.labels = {
            FAMILY: "爸爸布置的故事",
            ASSIGNMENT_1.source_id: "第一课作业",
            ReadingSourceKind.CLASS_ASSIGNMENT: "课堂作业",
        }
        self.resolver = make_resolver(FAMILY, ASSIGNMENT_1, ASSIGNMENT_2)
        self.selection = ReadingSourceSelection(
            self.resolver, self.labels, self.speak
        )

    def test_initial_options_always_offer_free_plus_all_scoped_sources(self):
        options = self.selection.options
        self.assertEqual(len(options), 4)
        self.assertEqual(
            [option.kind for option in options],
            [
                ReadingSourceKind.FREE,
                ReadingSourceKind.FAMILY_DELIVERY,
                ReadingSourceKind.CLASS_ASSIGNMENT,
                ReadingSourceKind.CLASS_ASSIGNMENT,
            ],
        )
        self.assertTrue(options[0].is_free)
        self.assertEqual(options[0].scope, SCOPE)
        self.assertEqual(
            [option.candidate for option in options],
            [ReadingSourceCandidate.free(CHILD, PROFILE, PACK), FAMILY, ASSIGNMENT_1, ASSIGNMENT_2],
        )
        self.assertEqual(
            [option.label for option in options],
            ["自由阅读", "爸爸布置的故事", "第一课作业", "课堂作业"],
        )
        self.assertIsInstance(options[0], ReadingSourceOption)
        self.assertEqual(len(self.selection), 4)
        self.assertEqual(
            self.selection.candidates,
            tuple(option.candidate for option in options),
        )

        # Nothing is silently selected, even with several tasks available.
        self.assertEqual(self.selection.state, "selecting")
        self.assertIsNone(self.selection.selected_choice)
        self.assertIsNone(self.selection.selected_label)
        self.assertFalse(self.selection.confirmed)
        self.assertEqual(self.selection.current_kind, ReadingSourceKind.FREE)
        self.assertEqual(self.selection.current_label, "自由阅读")

        self.assertEqual(len(self.speak.calls), 1)
        prompt = self.speak.calls[0]
        self.assertIn("请选择", prompt)
        for label in ("自由阅读", "爸爸布置的故事", "第一课作业", "课堂作业"):
            self.assertIn(label, prompt)

    def test_next_previous_cycle_and_listen_confirms_highlighted_source(self):
        self.selection.handle_event(short("next"))
        self.assertEqual(self.selection.current_kind, ReadingSourceKind.FAMILY_DELIVERY)
        self.assertEqual(self.selection.current_label, "爸爸布置的故事")
        self.assertIn("爸爸布置的故事", self.speak.calls[-1])
        self.assertIsNone(self.selection.selected_choice)

        self.selection.handle_event(short("next"))
        self.assertEqual(self.selection.current_candidate, ASSIGNMENT_1)
        self.selection.handle_event(short("next"))
        self.assertEqual(self.selection.current_candidate, ASSIGNMENT_2)
        self.selection.handle_event(short("next"))
        self.assertEqual(self.selection.current_candidate, self.selection.options[0].candidate)

        self.selection.handle_event(short("previous"))
        self.assertEqual(self.selection.current_candidate, ASSIGNMENT_2)
        self.selection.handle_event(short("previous"))
        self.assertEqual(self.selection.current_candidate, ASSIGNMENT_1)

        self.selection.handle_event(short("listen"))
        choice = self.selection.selected_choice
        self.assertEqual(
            choice,
            ReadingSourceChoice.class_assignment(
                CHILD, PROFILE, PACK, "assignment-1"
            ),
        )
        self.assertEqual(choice.kind, ReadingSourceKind.CLASS_ASSIGNMENT)
        self.assertEqual(choice.scope, SCOPE)
        self.assertEqual(choice.assignment_id, "assignment-1")
        self.assertIsNone(choice.family_delivery_id)
        self.assertEqual(self.selection.state, "selected")
        self.assertTrue(self.selection.confirmed)
        self.assertEqual(self.selection.selected_label, "第一课作业")
        self.assertIn("已选择", self.speak.calls[-1])
        self.assertIn("第一课作业", self.speak.calls[-1])

        # The exposed choice is immutable.
        with self.assertRaises(dataclasses.FrozenInstanceError):
            choice.assignment_id = "assignment-2"  # type: ignore[misc]

    def test_selected_state_ignores_navigation_and_repeat_listen(self):
        self.selection.handle_event(short("listen"))
        self.assertEqual(
            self.selection.selected_choice,
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )
        calls_after_confirm = len(self.speak.calls)

        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("previous"))
        self.selection.handle_event(short("listen"))

        self.assertEqual(
            self.selection.selected_choice,
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )
        self.assertEqual(self.selection.state, "selected")
        self.assertEqual(len(self.speak.calls), calls_after_confirm)

    def test_label_forms_align_sequence_and_pair_inputs(self):
        # Candidate-only sequence: free gets its default label.
        speak_a = RecordingSpeak()
        resolver = make_resolver(FAMILY, ASSIGNMENT_1)
        selection_a = ReadingSourceSelection(
            resolver, ["家庭任务", "课堂任务"], speak_a
        )
        self.assertEqual(
            [option.label for option in selection_a.options],
            ["自由阅读", "家庭任务", "课堂任务"],
        )

        # Full-options sequence: free first, then scoped candidates.
        speak_b = RecordingSpeak()
        selection_b = ReadingSourceSelection(
            resolver, ["随便读", "家庭任务", "课堂任务"], speak_b
        )
        self.assertEqual(
            [option.label for option in selection_b.options],
            ["随便读", "家庭任务", "课堂任务"],
        )
        self.assertIn("随便读", speak_b.calls[0])

        # Pair sequence converted to a keyed mapping.
        speak_c = RecordingSpeak()
        selection_c = ReadingSourceSelection(
            resolver,
            [
                ("free", "自由时间"),
                ("delivery-1", "亲子任务"),
                ("assignment-1", "班级任务"),
            ],
            speak_c,
        )
        self.assertEqual(
            [option.label for option in selection_c.options],
            ["自由时间", "亲子任务", "班级任务"],
        )

        # Free label overrides the default.
        speak_d = RecordingSpeak()
        selection_d = ReadingSourceSelection(
            resolver, free_label="自己阅读", speak=speak_d
        )
        self.assertEqual(selection_d.current_label, "自己阅读")
        self.assertIn("自己阅读", speak_d.calls[0])

    def test_restart_clears_confirmation_and_returns_to_free(self):
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("listen"))
        self.assertTrue(self.selection.confirmed)
        self.assertEqual(self.selection.current_kind, ReadingSourceKind.FAMILY_DELIVERY)

        self.selection.restart()
        self.assertEqual(self.selection.state, "selecting")
        self.assertIsNone(self.selection.selected_choice)
        self.assertIsNone(self.selection.selected_label)
        self.assertFalse(self.selection.confirmed)
        self.assertEqual(self.selection.current_kind, ReadingSourceKind.FREE)
        self.assertIn("请选择", self.speak.calls[-1])


class FreeSourceTests(unittest.TestCase):
    def test_free_only_offers_free_and_requires_confirmation(self):
        speak = RecordingSpeak()
        resolver = make_resolver()
        selection = ReadingSourceSelection(resolver, speak=speak)
        self.assertEqual(len(selection), 1)
        self.assertTrue(selection.current_candidate.is_free)
        self.assertEqual(selection.state, "selecting")
        self.assertIsNone(selection.selected_choice)

        selection.handle_event(short("next"))
        selection.handle_event(short("previous"))
        self.assertEqual(selection.state, "selecting")
        self.assertIsNone(selection.selected_choice)

        selection.handle_event(short("listen"))
        self.assertEqual(selection.state, "selected")
        choice = selection.selected_choice
        self.assertEqual(choice, ReadingSourceChoice.free(CHILD, PROFILE, PACK))
        self.assertTrue(choice.is_free)
        self.assertIsNone(choice.family_delivery_id)
        self.assertIsNone(choice.assignment_id)
        self.assertIsNone(choice.source_id)
        self.assertEqual(choice.journal_source_fields(), {})
        self.assertEqual(choice.scope, SCOPE)

    def test_free_is_offered_even_when_resolver_includes_free_candidate(self):
        speak = RecordingSpeak()
        free_candidate = ReadingSourceCandidate.free(CHILD, PROFILE, PACK)
        resolver = make_resolver(ASSIGNMENT_1, free_candidate)
        selection = ReadingSourceSelection(
            resolver,
            {free_candidate: "自由读", ASSIGNMENT_1: "作业"},
            speak,
        )
        self.assertEqual(len(selection), 2)
        self.assertEqual(
            [option.kind for option in selection.options],
            [ReadingSourceKind.FREE, ReadingSourceKind.CLASS_ASSIGNMENT],
        )
        self.assertEqual(selection.labels, ("自由读", "作业"))

        # A full-length label sequence for resolver candidates follows the
        # resolver's candidate order and still offers free first.
        speak2 = RecordingSpeak()
        selection2 = ReadingSourceSelection(
            resolver, ["作业任务", "自由阅读时间"], speak2
        )
        self.assertEqual(
            [option.kind for option in selection2.options],
            [ReadingSourceKind.FREE, ReadingSourceKind.CLASS_ASSIGNMENT],
        )
        self.assertEqual(selection2.labels, ("自由阅读时间", "作业任务"))

    def test_free_can_be_confirmed_when_tasks_are_available(self):
        speak = RecordingSpeak()
        resolver = make_resolver(FAMILY, ASSIGNMENT_1)
        selection = ReadingSourceSelection(resolver, speak=speak)
        selection.handle_event(short("listen"))
        choice = selection.selected_choice
        self.assertEqual(choice, ReadingSourceChoice.free(CHILD, PROFILE, PACK))
        self.assertEqual(choice.scope, SCOPE)
        self.assertEqual(selection.selected_label, "自由阅读")


class CancelTests(unittest.TestCase):
    def setUp(self):
        self.speak = RecordingSpeak()
        self.resolver = make_resolver(FAMILY, ASSIGNMENT_1)
        self.selection = ReadingSourceSelection(
            self.resolver, ["家庭任务", "课堂任务"], self.speak
        )

    def test_finish_short_cancels_without_confirming(self):
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("finish"))

        self.assertIsNone(self.selection.selected_choice)
        self.assertIsNone(self.selection.selected_label)
        self.assertEqual(self.selection.state, "cancelled")
        self.assertFalse(self.selection.confirmed)
        self.assertIn("取消", self.speak.calls[-1])

        # Cancelled state ignores all events until explicit restart().
        call_count = len(self.speak.calls)
        for key in ("previous", "next", "listen", "finish"):
            self.selection.handle_event(short(key))
        self.assertIsNone(self.selection.selected_choice)
        self.assertEqual(self.selection.state, "cancelled")
        self.assertEqual(len(self.speak.calls), call_count)

        self.selection.restart()
        self.assertEqual(self.selection.state, "selecting")
        self.assertEqual(self.selection.current_kind, ReadingSourceKind.FREE)
        self.selection.handle_event(short("next"))
        self.selection.handle_event(short("listen"))
        self.assertEqual(
            self.selection.selected_choice,
            ReadingSourceChoice.family_delivery(
                CHILD, PROFILE, PACK, "delivery-1"
            ),
        )

    def test_finish_after_confirmation_clears_selection(self):
        self.selection.handle_event(short("listen"))
        self.assertEqual(
            self.selection.selected_choice,
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )

        self.selection.handle_event(short("finish"))
        self.assertIsNone(self.selection.selected_choice)
        self.assertEqual(self.selection.state, "cancelled")
        self.assertIn("取消", self.speak.calls[-1])


class IgnoredEventTests(unittest.TestCase):
    def setUp(self):
        self.speak = RecordingSpeak()
        self.resolver = make_resolver(FAMILY, ASSIGNMENT_1)
        self.selection = ReadingSourceSelection(
            self.resolver, ["家庭任务", "课堂任务"], self.speak
        )

    def test_long_presses_are_ignored_for_all_keys(self):
        calls_before = len(self.speak.calls)
        for key in ("previous", "next", "listen", "finish"):
            with self.subTest(key=key):
                self.selection.handle_event(long_press(key))
        self.assertEqual(self.selection.state, "selecting")
        self.assertIsNone(self.selection.selected_choice)
        self.assertEqual(self.selection.current_kind, ReadingSourceKind.FREE)
        self.assertEqual(len(self.speak.calls), calls_before)

    def test_unknown_keys_kinds_and_malformed_events_are_ignored(self):
        calls_before = len(self.speak.calls)
        for event in (
            short("menu"),
            short("question"),
            ButtonEvent("previous", "double"),
            ButtonEvent("listen", "unknown"),
            ButtonEvent(None, "short"),
            ButtonEvent("next", None),
            ButtonEvent("finish", "long_press"),
            object(),
            None,
            "not-an-event",
        ):
            with self.subTest(event=event):
                self.selection.handle_event(event)
        self.assertEqual(self.selection.state, "selecting")
        self.assertIsNone(self.selection.selected_choice)
        self.assertEqual(self.selection.current_kind, ReadingSourceKind.FREE)
        self.assertEqual(len(self.speak.calls), calls_before)

    def test_event_compatibility_aliases_case_enum_and_minimal_object(self):
        self.selection.handle_event(ButtonEvent("NEXT", "SHORT"))
        self.assertEqual(self.selection.current_kind, ReadingSourceKind.FAMILY_DELIVERY)

        self.selection.handle_event(
            ButtonEvent(EnumLike("listen"), EnumLike("short_press"))
        )
        self.assertEqual(self.selection.state, "selected")
        self.assertEqual(
            self.selection.selected_choice,
            ReadingSourceChoice.family_delivery(
                CHILD, PROFILE, PACK, "delivery-1"
            ),
        )

        speak = RecordingSpeak()
        selection = ReadingSourceSelection(
            self.resolver, ["家庭任务", "课堂任务"], speak
        )

        class MinimalEvent:
            key = "next"
            kind = "tap"

        selection.handle_event(MinimalEvent())
        self.assertEqual(selection.current_kind, ReadingSourceKind.FAMILY_DELIVERY)
        self.assertEqual(ReadingSourceSelection, SourceSelection)


class InvalidInputTests(unittest.TestCase):
    def test_invalid_resolver_is_rejected_without_speech(self):
        speak = RecordingSpeak()
        resolver = make_resolver(FAMILY)
        for bad in (None, object(), "resolver", resolver.scope, FAMILY):
            with self.subTest(bad=bad):
                with self.assertRaises(InvalidReadingSourceError):
                    ReadingSourceSelection(bad, speak=speak)
                with self.assertRaises(ValueError):
                    ReadingSourceSelection(bad, speak=speak)
        self.assertEqual(speak.calls, [])
        self.assertEqual(speak.attempts, 0)

    def test_missing_or_invalid_speak_is_rejected(self):
        resolver = make_resolver(FAMILY)
        with self.assertRaises(TypeError):
            ReadingSourceSelection(resolver)
        with self.assertRaises(TypeError):
            ReadingSourceSelection(resolver, ["家庭任务"], None)
        with self.assertRaises(TypeError):
            ReadingSourceSelection(resolver, ["家庭任务"], "not-callable")

    def test_invalid_labels_are_rejected_without_speech(self):
        speak = RecordingSpeak()
        resolver = make_resolver(FAMILY, ASSIGNMENT_1)
        invalid_cases = [
            "one label",
            123,
            ["家庭任务", ""],
            ["家庭任务", "   "],
            ["家庭任务", None],
            ["家庭任务"],
            ["自由阅读", "家庭任务", "课堂任务", "多余"],
            {"delivery-1": "家庭任务"},  # assignment label missing
            {FAMILY: ""},
            {FAMILY: "家庭任务", ASSIGNMENT_1: 7},
            [],
        ]
        for labels in invalid_cases:
            with self.subTest(labels=labels):
                with self.assertRaises(InvalidReadingSourceError):
                    ReadingSourceSelection(resolver, labels, speak)
        with self.assertRaises(InvalidReadingSourceError):
            ReadingSourceSelection(resolver, free_label="", speak=speak)
        with self.assertRaises(InvalidReadingSourceError):
            ReadingSourceSelection(
                resolver,
                ["家庭任务", "课堂任务"],
                speak=speak,
                candidate_labels=["a", "b"],
            )
        self.assertEqual(speak.calls, [])
        self.assertEqual(speak.attempts, 0)

    def test_invalid_pair_sequence_and_resolver_alias_validation(self):
        speak = RecordingSpeak()
        resolver = make_resolver(FAMILY, ASSIGNMENT_1)
        with self.assertRaises(InvalidReadingSourceError):
            ReadingSourceSelection(
                resolver,
                [("delivery-1", "家庭任务"), ("assignment-1", "")],
                speak,
            )
        with self.assertRaises(InvalidReadingSourceError):
            ReadingSourceSelection(
                resolver,
                labels=["家庭任务", "课堂任务"],
                speak=speak,
                display_labels=["a", "b"],
            )
        self.assertEqual(speak.attempts, 0)

        # The candidate_labels alias works and missing task labels are caught
        # before any speech occurs.
        good = RecordingSpeak()
        selection = ReadingSourceSelection(
            resolver,
            candidate_labels=["家庭任务", "课堂任务"],
            speak=good,
        )
        self.assertEqual(selection.labels, ("自由阅读", "家庭任务", "课堂任务"))

        missing_speak = RecordingSpeak()
        with self.assertRaises(InvalidReadingSourceError):
            ReadingSourceSelection(
                resolver,
                candidate_labels=["家庭任务"],
                speak=missing_speak,
            )
        self.assertEqual(missing_speak.attempts, 0)


class SpeechFailureTests(unittest.TestCase):
    def setUp(self):
        self.resolver = make_resolver(FAMILY, ASSIGNMENT_1)

    def test_initial_prompt_failure_propagates(self):
        speak = RecordingSpeak(fail_on_calls=[1])
        with self.assertRaises(RuntimeError):
            ReadingSourceSelection(self.resolver, ["家庭任务", "课堂任务"], speak)
        self.assertEqual(speak.calls, [])

    def test_navigation_failure_propagates_and_keeps_index(self):
        speak = RecordingSpeak(fail_on_calls=[2])
        selection = ReadingSourceSelection(
            self.resolver, ["家庭任务", "课堂任务"], speak
        )
        with self.assertRaises(RuntimeError):
            selection.handle_event(short("next"))

        self.assertEqual(selection.current_kind, ReadingSourceKind.FREE)
        self.assertEqual(selection.state, "selecting")
        self.assertIsNone(selection.selected_choice)
        self.assertEqual(len(speak.calls), 1)

        # Retrying after the failure works from the original candidate.
        selection.handle_event(short("next"))
        self.assertEqual(selection.current_kind, ReadingSourceKind.FAMILY_DELIVERY)
        self.assertEqual(len(speak.calls), 2)

    def test_confirmation_failure_propagates_and_does_not_commit(self):
        speak = RecordingSpeak(fail_on_calls=[3])
        selection = ReadingSourceSelection(
            self.resolver, ["家庭任务", "课堂任务"], speak
        )
        selection.handle_event(short("next"))

        with self.assertRaises(RuntimeError):
            selection.handle_event(short("listen"))

        self.assertIsNone(selection.selected_choice)
        self.assertIsNone(selection.selected_label)
        self.assertEqual(selection.state, "selecting")
        self.assertFalse(selection.confirmed)
        self.assertEqual(selection.current_kind, ReadingSourceKind.FAMILY_DELIVERY)

        selection.handle_event(short("listen"))
        self.assertEqual(
            selection.selected_choice,
            ReadingSourceChoice.family_delivery(
                CHILD, PROFILE, PACK, "delivery-1"
            ),
        )
        self.assertEqual(selection.state, "selected")

    def test_cancel_failure_propagates_and_keeps_selection(self):
        speak = RecordingSpeak(fail_on_calls=[3])
        selection = ReadingSourceSelection(
            self.resolver, ["家庭任务", "课堂任务"], speak
        )
        selection.handle_event(short("listen"))
        self.assertEqual(
            selection.selected_choice,
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )

        with self.assertRaises(RuntimeError):
            selection.handle_event(short("finish"))

        self.assertEqual(
            selection.selected_choice,
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )
        self.assertEqual(selection.state, "selected")
        self.assertTrue(selection.confirmed)

        selection.handle_event(short("finish"))
        self.assertIsNone(selection.selected_choice)
        self.assertEqual(selection.state, "cancelled")

    def test_cancel_failure_while_selecting_keeps_candidate(self):
        speak = RecordingSpeak(fail_on_calls=[3])
        selection = ReadingSourceSelection(
            self.resolver, ["家庭任务", "课堂任务"], speak
        )
        selection.handle_event(short("next"))
        with self.assertRaises(RuntimeError):
            selection.handle_event(short("finish"))

        self.assertEqual(selection.state, "selecting")
        self.assertEqual(selection.current_kind, ReadingSourceKind.FAMILY_DELIVERY)
        self.assertIsNone(selection.selected_choice)

    def test_restart_failure_propagates_and_keeps_previous_state(self):
        speak = RecordingSpeak(fail_on_calls=[4])
        selection = ReadingSourceSelection(
            self.resolver, ["家庭任务", "课堂任务"], speak
        )
        selection.handle_event(short("next"))
        selection.handle_event(short("listen"))
        choice = selection.selected_choice
        self.assertEqual(selection.state, "selected")

        with self.assertRaises(RuntimeError):
            selection.restart()

        self.assertEqual(selection.selected_choice, choice)
        self.assertEqual(selection.selected_label, "家庭任务")
        self.assertEqual(selection.state, "selected")
        self.assertEqual(selection.current_kind, ReadingSourceKind.FAMILY_DELIVERY)

        selection.restart()
        self.assertIsNone(selection.selected_choice)
        self.assertEqual(selection.state, "selecting")
        self.assertEqual(selection.current_kind, ReadingSourceKind.FREE)


class BridgeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.speak = RecordingSpeak()
        self.resolver = make_resolver(FAMILY, ASSIGNMENT_1, ASSIGNMENT_2)
        self.selection = ReadingSourceSelection(
            self.resolver,
            {
                FAMILY: "家庭任务",
                ASSIGNMENT_1: "课堂作业一",
                ASSIGNMENT_2: "课堂作业二",
            },
            self.speak,
        )
        self.reader = FakeReader()
        self.journal = FakeJournal()

    def _confirm(self, steps):
        for _ in range(steps):
            self.selection.handle_event(short("next"))
        self.selection.handle_event(short("listen"))
        return self.selection.selected_choice

    def test_bridge_cannot_be_created_before_confirmation_or_after_cancel(self):
        with self.assertRaises(SourceSelectionNotConfirmedError):
            self.selection.create_bridge(self.reader, self.journal)
        with self.assertRaises(ReadingSourceSelectionError):
            self.selection.create_bridge(self.reader, self.journal)
        with self.assertRaises(ValueError):
            self.selection.create_bridge(self.reader, self.journal)
        with self.assertRaises(RuntimeError):
            self.selection.create_bridge(self.reader, self.journal)
        with self.assertRaises(SourceSelectionNotConfirmedError):
            create_reader_bridge(self.selection, self.reader, self.journal)
        self.assertEqual(self.journal.started_calls, [])

        self.selection.handle_event(short("finish"))
        with self.assertRaises(SourceSelectionNotConfirmedError):
            self.selection.create_bridge(self.reader, self.journal)
        self.assertEqual(self.journal.started_calls, [])

        # Restart then confirm, but cancel after confirmation also blocks.
        self.selection.restart()
        self._confirm(0)
        self.assertTrue(self.selection.confirmed)
        self.selection.handle_event(short("finish"))
        with self.assertRaises(SourceSelectionNotConfirmedError):
            self.selection.create_bridge(self.reader, self.journal)

    def test_assignment_choice_propagates_to_bridge_and_journal(self):
        choice = self._confirm(3)
        self.assertEqual(
            choice,
            ReadingSourceChoice.class_assignment(
                CHILD, PROFILE, PACK, "assignment-2"
            ),
        )
        bridge = self.selection.create_bridge(
            self.reader, self.journal, progress_interval_ms=1000
        )
        self.assertIsInstance(bridge, ReaderBridge)
        self.assertEqual(bridge.source_choice, choice)
        self.assertEqual(bridge.source_choice.scope, SCOPE)
        self.assertEqual(bridge.child_id, CHILD)
        self.assertEqual(bridge.profile_id, PROFILE)
        self.assertEqual(bridge.pack_id, PACK)
        self.assertEqual(bridge.assignment_id, "assignment-2")
        self.assertIsNone(bridge.family_delivery_id)
        self.assertEqual(bridge.progress_interval_ms, 1000)

        self.assertTrue(bridge.start())
        self.assertEqual(
            self.journal.started_calls[-1]["payload"],
            {"pack_id": PACK, "assignment_id": "assignment-2"},
        )

        # The bridge pins the confirmed source and rejects switching.
        with self.assertRaises(ReaderBridgeSourceError):
            bridge.start(choice=ReadingSourceChoice.free(CHILD, PROFILE, PACK))
        with self.assertRaises(ReaderBridgeSourceError):
            bridge.start(choice=choice)
        self.assertEqual(
            self.journal.started_calls[-1]["payload"],
            {"pack_id": PACK, "assignment_id": "assignment-2"},
        )

    def test_family_delivery_choice_propagates_to_bridge_and_journal(self):
        choice = self._confirm(1)
        self.assertEqual(
            choice,
            ReadingSourceChoice.family_delivery(
                CHILD, PROFILE, PACK, "delivery-1"
            ),
        )
        bridge = create_reader_bridge(self.selection, self.reader, self.journal)
        self.assertIsInstance(bridge, ReaderBridge)
        self.assertEqual(bridge.source_choice, choice)
        self.assertEqual(bridge.family_delivery_id, "delivery-1")
        self.assertIsNone(bridge.assignment_id)
        self.assertTrue(bridge.start())
        self.assertEqual(
            self.journal.started_calls[-1]["payload"],
            {"pack_id": PACK, "family_delivery_id": "delivery-1"},
        )

    def test_free_choice_propagates_to_bridge_and_journal(self):
        choice = self._confirm(0)
        self.assertTrue(choice.is_free)
        bridge = self.selection.create_bridge(self.reader, self.journal)
        self.assertEqual(bridge.source_choice, choice)
        self.assertTrue(bridge.source_choice.is_free)
        self.assertIsNone(bridge.assignment_id)
        self.assertIsNone(bridge.family_delivery_id)
        self.assertEqual(bridge.profile_id, PROFILE)
        self.assertEqual(bridge.pack_id, PACK)
        self.assertTrue(bridge.start())
        self.assertEqual(
            self.journal.started_calls[-1]["payload"],
            {"pack_id": PACK},
        )

    def test_bridge_creation_preserves_scope_and_rejects_other_child(self):
        choice = self._confirm(3)
        self.assertEqual(
            choice,
            ReadingSourceChoice.class_assignment(
                CHILD, PROFILE, PACK, "assignment-2"
            ),
        )
        other_reader = FakeReader(child_id="child-b", session_id="session-2")
        with self.assertRaises(ReaderBridgeSourceError):
            self.selection.create_bridge(other_reader, self.journal)
        with self.assertRaises(ReaderBridgeSourceError):
            create_reader_bridge(self.selection, other_reader, self.journal)
        self.assertEqual(self.journal.started_calls, [])

        bridge = self.selection.create_bridge(self.reader, self.journal)
        self.assertEqual(bridge.source_choice, choice)
        self.assertEqual(bridge.source_choice.scope.child_id, CHILD)
        self.assertEqual(bridge.source_choice.scope.profile_id, PROFILE)
        self.assertEqual(bridge.source_choice.scope.pack_id, PACK)
        self.assertEqual(bridge.assignment_id, "assignment-2")
        self.assertIsNone(bridge.family_delivery_id)


if __name__ == "__main__":
    unittest.main()
