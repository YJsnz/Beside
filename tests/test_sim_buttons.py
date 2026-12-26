"""Tests for the shared debounced buttons adapter and virtual simulator."""

from __future__ import annotations

import dataclasses
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.adapters.buttons import (
    KEYS,
    ButtonEvent,
    Buttons,
)
from device.simulator.buttons import ButtonSimulator, Simulator


class TestButtonEvent(unittest.TestCase):
    def test_event_is_immutable(self) -> None:
        event = ButtonEvent("next", "short")
        self.assertEqual(event.key, "next")
        self.assertEqual(event.kind, "short")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(event, "key", "finish")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(event, "kind", "long")


class TestButtonsReleaseEvents(unittest.TestCase):
    def test_all_keys_emit_one_short_on_stable_release(self) -> None:
        for key in KEYS:
            with self.subTest(key=key):
                buttons = Buttons()
                self.assertEqual(buttons.raw(key, True, 0), [])
                self.assertEqual(buttons.advance(29), [])
                self.assertEqual(buttons.advance(30), [])
                self.assertEqual(buttons.raw(key, False, 100), [])
                self.assertEqual(buttons.advance(129), [])
                self.assertEqual(
                    buttons.advance(130),
                    [ButtonEvent(key, "short")],
                )
                # Exactly one event: later advances stay empty.
                self.assertEqual(buttons.advance(600), [])

    def test_no_event_on_press_even_when_held_past_long_threshold(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.advance(30), [])  # stable press edge
        self.assertEqual(buttons.advance(1000), [])  # still held, no event
        self.assertEqual(buttons.raw("next", False, 1000), [])
        self.assertEqual(buttons.advance(1029), [])
        self.assertEqual(
            buttons.advance(1030),
            [ButtonEvent("next", "long")],
        )
        self.assertEqual(buttons.advance(2000), [])

    def test_default_boundary_is_short_at_599_and_long_at_600(self) -> None:
        short = Buttons()
        self.assertEqual(short.raw("finish", True, 0), [])
        self.assertEqual(short.advance(30), [])
        self.assertEqual(short.raw("finish", False, 599), [])
        self.assertEqual(short.advance(628), [])
        self.assertEqual(
            short.advance(629),
            [ButtonEvent("finish", "short")],
        )

        long = Buttons()
        self.assertEqual(long.raw("finish", True, 0), [])
        self.assertEqual(long.advance(30), [])
        self.assertEqual(long.raw("finish", False, 600), [])
        self.assertEqual(long.advance(629), [])
        self.assertEqual(
            long.advance(630),
            [ButtonEvent("finish", "long")],
        )

    def test_configured_thresholds_and_boundaries(self) -> None:
        short = Buttons(debounce_ms=10, long_ms=50)
        self.assertEqual(short.raw("listen", True, 0), [])
        self.assertEqual(short.advance(10), [])
        self.assertEqual(short.raw("listen", False, 49), [])
        self.assertEqual(short.advance(58), [])
        self.assertEqual(
            short.advance(59),
            [ButtonEvent("listen", "short")],
        )

        long = Buttons(debounce_ms=10, long_ms=50)
        self.assertEqual(long.raw("listen", True, 0), [])
        self.assertEqual(long.advance(10), [])
        self.assertEqual(long.raw("listen", False, 50), [])
        self.assertEqual(long.advance(59), [])
        self.assertEqual(
            long.advance(60),
            [ButtonEvent("listen", "long")],
        )

    def test_duration_uses_debounced_press_edge(self) -> None:
        # The initial 0 ms press bounces away at 10 ms, so the stable press
        # edge is at 50 ms (raw press at 20 ms plus 30 ms debounce).
        buttons = Buttons(debounce_ms=30, long_ms=100)
        self.assertEqual(buttons.raw("previous", True, 0), [])
        self.assertEqual(buttons.raw("previous", False, 10), [])
        self.assertEqual(buttons.raw("previous", True, 20), [])
        self.assertEqual(buttons.advance(50), [])

        # Stable release edge is 119 + 30 = 149 ms.  The debounced duration
        # is 149 - 50 = 99 ms, which is short even though 149 - 0 >= 100.
        self.assertEqual(buttons.raw("previous", False, 119), [])
        self.assertEqual(buttons.advance(148), [])
        self.assertEqual(
            buttons.advance(149),
            [ButtonEvent("previous", "short")],
        )

    def test_duration_uses_debounced_release_edge(self) -> None:
        buttons = Buttons(debounce_ms=30, long_ms=110)
        self.assertEqual(buttons.raw("previous", True, 0), [])
        self.assertEqual(buttons.advance(30), [])  # stable press edge

        # First release bounce starts at 100 ms and is cancelled at 110 ms.
        # A new release starts at 115 ms and stabilizes at 145 ms.
        self.assertEqual(buttons.raw("previous", False, 100), [])
        self.assertEqual(buttons.raw("previous", True, 110), [])
        self.assertEqual(buttons.raw("previous", False, 115), [])
        self.assertEqual(buttons.advance(144), [])
        self.assertEqual(
            buttons.advance(145),
            [ButtonEvent("previous", "long")],
        )


class TestButtonsBounceAndInputHandling(unittest.TestCase):
    def test_press_and_release_bounce_emits_exactly_one_event(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.raw("next", False, 10), [])
        self.assertEqual(buttons.raw("next", True, 20), [])
        self.assertEqual(buttons.advance(49), [])
        self.assertEqual(buttons.advance(50), [])  # stable press edge

        self.assertEqual(buttons.raw("next", False, 80), [])
        self.assertEqual(buttons.raw("next", True, 90), [])
        self.assertEqual(buttons.raw("next", False, 100), [])
        self.assertEqual(buttons.advance(129), [])
        self.assertEqual(
            buttons.advance(130),
            [ButtonEvent("next", "short")],
        )
        self.assertEqual(buttons.advance(500), [])

    def test_glitch_shorter_than_debounce_is_ignored(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("question", True, 0), [])
        self.assertEqual(buttons.raw("question", False, 29), [])
        self.assertEqual(buttons.advance(100), [])

        # The ignored glitch did not leave the key stuck or pressed.
        self.assertEqual(buttons.raw("question", True, 100), [])
        self.assertEqual(buttons.advance(130), [])
        self.assertEqual(buttons.raw("question", False, 140), [])
        self.assertEqual(buttons.advance(170), [ButtonEvent("question", "short")])

    def test_duplicate_raw_sample_does_not_restart_debounce(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("question", True, 0), [])
        self.assertEqual(buttons.raw("question", True, 20), [])
        self.assertEqual(buttons.advance(30), [])  # stable press at 30
        self.assertEqual(buttons.raw("question", False, 40), [])
        self.assertEqual(
            buttons.advance(70),
            [ButtonEvent("question", "short")],
        )

    def test_raw_at_deadline_commits_pending_press_before_release(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("listen", True, 0), [])
        # The press deadline is exactly 30 ms: it must mature before the
        # release sample arriving at the same timestamp is applied.
        self.assertEqual(buttons.raw("listen", False, 30), [])
        self.assertEqual(buttons.advance(59), [])
        self.assertEqual(
            buttons.advance(60),
            [ButtonEvent("listen", "short")],
        )

    def test_pending_transition_for_other_key_processed_before_raw(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("previous", True, 0), [])
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.advance(30), [])

        self.assertEqual(buttons.raw("next", False, 40), [])
        # next stabilizes its release at 70 ms.  A raw call at 80 ms must
        # commit that transition at its deadline before applying new input.
        self.assertEqual(
            buttons.raw("previous", False, 80),
            [ButtonEvent("next", "short")],
        )
        self.assertEqual(buttons.advance(109), [])
        self.assertEqual(
            buttons.advance(110),
            [ButtonEvent("previous", "short")],
        )

    def test_other_key_transition_at_exact_deadline_before_raw(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("previous", True, 0), [])
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.advance(30), [])
        self.assertEqual(buttons.raw("previous", False, 50), [])

        # previous's release deadline is exactly 80 ms and must be committed
        # before next's raw release at 80 ms is applied.
        self.assertEqual(
            buttons.raw("next", False, 80),
            [ButtonEvent("previous", "short")],
        )
        self.assertEqual(buttons.advance(109), [])
        self.assertEqual(
            buttons.advance(110),
            [ButtonEvent("next", "short")],
        )

    def test_rapid_separate_presses_each_emit_short(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.advance(30), [])
        self.assertEqual(buttons.raw("next", False, 50), [])
        self.assertEqual(
            buttons.advance(80),
            [ButtonEvent("next", "short")],
        )

        self.assertEqual(buttons.raw("next", True, 80), [])
        self.assertEqual(buttons.advance(110), [])
        self.assertEqual(buttons.raw("next", False, 120), [])
        self.assertEqual(
            buttons.advance(150),
            [ButtonEvent("next", "short")],
        )
        self.assertEqual(buttons.advance(1000), [])

    def test_rapid_release_bounce_between_presses_does_not_double_emit(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.advance(30), [])

        self.assertEqual(buttons.raw("next", False, 40), [])
        self.assertEqual(buttons.raw("next", True, 60), [])  # cancels release
        self.assertEqual(buttons.raw("next", False, 100), [])
        self.assertEqual(buttons.advance(129), [])
        self.assertEqual(
            buttons.advance(130),
            [ButtonEvent("next", "short")],
        )
        self.assertEqual(buttons.advance(500), [])


class TestSimultaneousKeys(unittest.TestCase):
    def test_all_keys_released_together_emit_in_key_order(self) -> None:
        buttons = Buttons()
        for key in KEYS:
            self.assertEqual(buttons.raw(key, True, 0), [])
        self.assertEqual(buttons.advance(30), [])

        for key in KEYS:
            self.assertEqual(buttons.raw(key, False, 100), [])
        self.assertEqual(
            buttons.advance(130),
            [ButtonEvent(key, "short") for key in KEYS],
        )

    def test_events_are_ordered_by_deadline_across_keys(self) -> None:
        # A 102 ms threshold separates the two 100/105 ms presses below.
        buttons = Buttons(long_ms=102)
        self.assertEqual(buttons.raw("previous", True, 0), [])
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.advance(30), [])

        self.assertEqual(buttons.raw("next", False, 100), [])
        self.assertEqual(buttons.raw("previous", False, 105), [])

        # next's release deadline is 130 ms (100 ms => short); previous's is
        # 135 ms (105 ms => long).  Even though "previous" comes first in
        # KEYS, events must be emitted chronologically by deadline.
        self.assertEqual(
            buttons.advance(135),
            [
                ButtonEvent("next", "short"),
                ButtonEvent("previous", "long"),
            ],
        )


class TestValidationAndMonotonicTime(unittest.TestCase):
    def test_invalid_keys_rejected_before_any_mutation(self) -> None:
        buttons = Buttons()
        for bad_key in ("bogus", "", "NEXT", None, 1, b"next"):
            with self.subTest(key=bad_key):
                with self.assertRaises((TypeError, ValueError)):
                    buttons.raw(bad_key, True, 1000)  # type: ignore[arg-type]
        self.assertEqual(buttons.now_ms, 0)
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.advance(30), [])
        self.assertEqual(buttons.raw("next", False, 40), [])
        self.assertEqual(
            buttons.advance(70),
            [ButtonEvent("next", "short")],
        )

    def test_invalid_pressed_types_rejected_without_mutating_state(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("previous", True, 0), [])
        for bad_pressed in (1, 0, "true", None, [], ()):
            with self.subTest(pressed=bad_pressed):
                with self.assertRaises(TypeError):
                    buttons.raw("previous", bad_pressed, 1000)  # type: ignore[arg-type]
        self.assertEqual(buttons.now_ms, 0)
        self.assertEqual(buttons.advance(30), [])
        self.assertEqual(buttons.raw("previous", False, 40), [])
        self.assertEqual(
            buttons.advance(70),
            [ButtonEvent("previous", "short")],
        )

    def test_invalid_at_ms_types_and_negative_times_rejected(self) -> None:
        buttons = Buttons()
        for bad_time in (True, False, 1.0, "10", None, object()):
            with self.subTest(time=bad_time):
                with self.assertRaises(TypeError):
                    buttons.raw("next", True, bad_time)  # type: ignore[arg-type]
        for bad_time in (-1, -30):
            with self.subTest(time=bad_time):
                with self.assertRaises(ValueError):
                    buttons.raw("next", True, bad_time)
        for bad_time in (True, 1.0, "10", None, object()):
            with self.subTest(time=bad_time):
                with self.assertRaises(TypeError):
                    buttons.advance(bad_time)  # type: ignore[arg-type]
        for bad_time in (-1, -30):
            with self.subTest(time=bad_time):
                with self.assertRaises(ValueError):
                    buttons.advance(bad_time)
        self.assertEqual(buttons.now_ms, 0)
        self.assertEqual(buttons.raw("next", True, 0), [])

    def test_decreasing_time_is_rejected_without_mutation(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("next", True, 100), [])
        with self.assertRaises(ValueError):
            buttons.raw("next", False, 99)
        with self.assertRaises(ValueError):
            buttons.advance(99)
        with self.assertRaises(ValueError):
            buttons.raw("previous", True, 50)

        self.assertEqual(buttons.raw("next", True, 100), [])
        self.assertEqual(buttons.advance(130), [])
        self.assertEqual(buttons.raw("next", False, 150), [])
        self.assertEqual(
            buttons.advance(180),
            [ButtonEvent("next", "short")],
        )

    def test_equal_timestamps_are_accepted(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("next", True, 10), [])
        self.assertEqual(buttons.raw("next", True, 10), [])
        self.assertEqual(buttons.advance(10), [])
        self.assertEqual(buttons.raw("next", False, 10), [])
        self.assertEqual(buttons.advance(10), [])

        self.assertEqual(buttons.raw("next", True, 10), [])
        self.assertEqual(buttons.advance(40), [])
        self.assertEqual(buttons.raw("next", False, 50), [])
        self.assertEqual(
            buttons.advance(80),
            [ButtonEvent("next", "short")],
        )

    def test_invalid_call_does_not_flush_due_transition(self) -> None:
        buttons = Buttons()
        self.assertEqual(buttons.raw("next", True, 0), [])
        self.assertEqual(buttons.advance(30), [])
        self.assertEqual(buttons.raw("next", False, 40), [])  # due at 70

        with self.assertRaises(TypeError):
            buttons.raw("next", 1, 1000)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            buttons.raw("unknown", True, 1000)
        self.assertEqual(buttons.now_ms, 40)
        self.assertEqual(
            buttons.advance(70),
            [ButtonEvent("next", "short")],
        )

    def test_invalid_configuration_is_rejected(self) -> None:
        for kwargs, expected in (
            ({"debounce_ms": -1}, ValueError),
            ({"long_ms": -5}, ValueError),
            ({"debounce_ms": True}, TypeError),
            ({"long_ms": 1.0}, TypeError),
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(expected):
                    Buttons(**kwargs)  # type: ignore[arg-type]


class TestButtonSimulator(unittest.TestCase):
    def test_uses_shared_buttons_and_deterministic_virtual_clock(self) -> None:
        sim = ButtonSimulator()
        self.assertIsInstance(sim.buttons, Buttons)
        self.assertEqual(sim.now_ms, 0)

        self.assertEqual(sim.press("previous"), [])
        self.assertEqual(sim.advance(29), [])
        self.assertEqual(sim.advance(1), [])  # press stable at 30 ms
        self.assertEqual(sim.now_ms, 30)

        self.assertEqual(sim.release("previous"), [])
        self.assertEqual(sim.advance(29), [])
        self.assertEqual(
            sim.advance(1),
            [ButtonEvent("previous", "short")],
        )
        self.assertEqual(sim.now_ms, 60)
        self.assertEqual(sim.advance(500), [])

    def test_simulator_alias_and_shared_instance(self) -> None:
        sim = Simulator()
        self.assertIsInstance(sim, ButtonSimulator)
        self.assertIs(sim.buttons, sim.buttons)

    def test_simulator_all_keys_with_configured_long_release(self) -> None:
        for key in KEYS:
            with self.subTest(key=key):
                sim = ButtonSimulator(debounce_ms=10, long_ms=50)
                self.assertEqual(sim.press(key), [])
                self.assertEqual(sim.advance(10), [])
                self.assertEqual(sim.advance(50), [])
                self.assertEqual(sim.release(key), [])
                self.assertEqual(sim.advance(9), [])
                self.assertEqual(
                    sim.advance(1),
                    [ButtonEvent(key, "long")],
                )
                self.assertEqual(sim.now_ms, 70)

    def test_simulator_default_boundary_short_and_long(self) -> None:
        short = ButtonSimulator()
        self.assertEqual(short.press("finish"), [])
        self.assertEqual(short.advance(599), [])
        self.assertEqual(short.release("finish"), [])
        self.assertEqual(
            short.advance(30),
            [ButtonEvent("finish", "short")],
        )

        long = ButtonSimulator()
        self.assertEqual(long.press("finish"), [])
        self.assertEqual(long.advance(600), [])
        self.assertEqual(long.release("finish"), [])
        self.assertEqual(
            long.advance(30),
            [ButtonEvent("finish", "long")],
        )

    def test_simulator_press_can_supply_absolute_timestamp(self) -> None:
        sim = ButtonSimulator()
        self.assertEqual(sim.press("previous", at_ms=0), [])
        self.assertEqual(sim.advance(30), [])
        self.assertEqual(sim.release("previous", at_ms=30), [])
        self.assertEqual(sim.advance(20), [])
        self.assertEqual(sim.now_ms, 50)
        # Advancing with an absolute timestamp through raw input must flush
        # previous's pending release at its 60 ms deadline.
        self.assertEqual(sim.press("next", at_ms=70), [ButtonEvent("previous", "short")])
        self.assertEqual(sim.now_ms, 70)

    def test_simulator_simultaneous_keys(self) -> None:
        sim = ButtonSimulator()
        for key in KEYS:
            self.assertEqual(sim.press(key), [])
        self.assertEqual(sim.advance(30), [])
        for key in KEYS:
            self.assertEqual(sim.release(key), [])
        self.assertEqual(
            sim.advance(30),
            [ButtonEvent(key, "short") for key in KEYS],
        )

    def test_simulator_invalid_inputs_do_not_move_clock_or_state(self) -> None:
        sim = ButtonSimulator()
        self.assertEqual(sim.press("next"), [])

        for bad_key in ("bogus", None, 1):
            with self.subTest(key=bad_key):
                with self.assertRaises((TypeError, ValueError)):
                    sim.press(bad_key)  # type: ignore[arg-type]
                with self.assertRaises((TypeError, ValueError)):
                    sim.release(bad_key)  # type: ignore[arg-type]
        for bad_ms in (True, False, 1.5, "10", None, object()):
            with self.subTest(ms=bad_ms):
                with self.assertRaises(TypeError):
                    sim.advance(bad_ms)  # type: ignore[arg-type]
        for bad_ms in (-1, -10):
            with self.subTest(ms=bad_ms):
                with self.assertRaises(ValueError):
                    sim.advance(bad_ms)
        with self.assertRaises((TypeError, ValueError)):
            sim.press("bogus", at_ms=1000)
        with self.assertRaises(TypeError):
            sim.press("next", at_ms=True)
        with self.assertRaises(ValueError):
            sim.press("next", at_ms=-1)

        self.assertEqual(sim.now_ms, 0)
        self.assertEqual(sim.advance(30), [])
        self.assertEqual(sim.release("next"), [])
        self.assertEqual(
            sim.advance(30),
            [ButtonEvent("next", "short")],
        )


if __name__ == "__main__":
    unittest.main()
