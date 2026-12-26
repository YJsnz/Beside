"""FAM-11 tests for device.reader.session.child_switch (stdlib unittest only)."""

from __future__ import annotations

import unittest

from device.reader.session.child_switch import ChildSessionSwitcher, SessionToken


class CallbackFailure(Exception):
    """Distinct failure raised by fake callbacks so propagation can be checked."""


class FakeCallbacks:
    """Configurable, recording callbacks.

    The callbacks are written to be safe to call repeatedly for the same old child,
    as required by the switcher's retry contract.
    """

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.current_seen: list[tuple[str, str | None]] = []
        self.get_current = None
        self.save_errors: list[Exception | None] = []
        self.cancel_errors: list[Exception | None] = []
        self.saved: list[str] = []
        self.cancelled: list[str] = []

    def _record(self, kind: str, old_child_id: str) -> None:
        self.events.append((kind, old_child_id))
        if self.get_current is not None:
            self.current_seen.append((kind, self.get_current()))

    def save(self, old_child_id: str) -> None:
        self._record("save", old_child_id)
        if self.save_errors:
            error = self.save_errors.pop(0)
            if error is not None:
                raise error
        self.saved.append(old_child_id)

    def cancel(self, old_child_id: str) -> None:
        self._record("cancel", old_child_id)
        if self.cancel_errors:
            error = self.cancel_errors.pop(0)
            if error is not None:
                raise error
        self.cancelled.append(old_child_id)


class ChildSessionSwitcherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.callbacks = FakeCallbacks()
        self.switcher = ChildSessionSwitcher(
            save_checkpoint=self.callbacks.save,
            cancel_pending=self.callbacks.cancel,
        )
        self.callbacks.get_current = lambda: self.switcher.current_child_id

    def test_initial_selection_commits_without_callbacks(self) -> None:
        self.assertIsNone(self.switcher.current_child_id)
        self.assertEqual(self.switcher.generation, 0)
        self.assertIsNone(self.switcher.current_token)
        with self.assertRaises(RuntimeError):
            self.switcher.issue_token()

        # Even configured failures must not be touched during an initial selection.
        self.callbacks.save_errors.append(CallbackFailure("must not save"))
        self.callbacks.cancel_errors.append(CallbackFailure("must not cancel"))

        self.switcher.switch_to("child-a")

        self.assertEqual(self.switcher.current_child_id, "child-a")
        self.assertEqual(self.switcher.generation, 1)
        self.assertEqual(self.callbacks.events, [])
        self.assertEqual(self.callbacks.current_seen, [])
        self.assertEqual(self.callbacks.saved, [])
        self.assertEqual(self.callbacks.cancelled, [])
        self.assertEqual(len(self.callbacks.save_errors), 1)
        self.assertEqual(len(self.callbacks.cancel_errors), 1)

        token = self.switcher.issue_token()
        self.assertEqual(token.generation, 1)
        self.assertEqual(token.child_id, "child-a")
        self.assertTrue(self.switcher.is_token_valid(token))
        self.assertTrue(self.switcher.validate_token(token))
        self.assertEqual(self.switcher.current_token, token)

    def test_same_child_is_idempotent(self) -> None:
        self.switcher.switch_to("child-a")
        token = self.switcher.issue_token()

        self.switcher.switch_to("child-a")
        self.switcher.switch("child-a")  # alias

        self.assertEqual(self.switcher.current_child_id, "child-a")
        self.assertEqual(self.switcher.generation, 1)
        self.assertEqual(self.callbacks.events, [])
        self.assertEqual(self.callbacks.saved, [])
        self.assertEqual(self.callbacks.cancelled, [])
        self.assertTrue(self.switcher.is_token_valid(token))
        self.assertEqual(self.switcher.current_token, token)

    def test_switch_saves_then_cancels_old_before_committing(self) -> None:
        self.switcher.switch_to("child-a")
        token_a = self.switcher.issue_token()

        self.switcher.switch_to("child-b")

        self.assertEqual(
            self.callbacks.events,
            [("save", "child-a"), ("cancel", "child-a")],
        )
        # Both callbacks observe the old identity: commit happens only afterwards.
        self.assertEqual(
            self.callbacks.current_seen,
            [("save", "child-a"), ("cancel", "child-a")],
        )
        self.assertEqual(self.callbacks.saved, ["child-a"])
        self.assertEqual(self.callbacks.cancelled, ["child-a"])

        self.assertEqual(self.switcher.current_child_id, "child-b")
        self.assertEqual(self.switcher.generation, 2)
        token_b = self.switcher.issue_token()
        self.assertEqual(token_b.generation, 2)
        self.assertEqual(token_b.child_id, "child-b")
        self.assertTrue(self.switcher.is_token_valid(token_b))
        self.assertFalse(self.switcher.is_token_valid(token_a))
        self.assertFalse(self.switcher.validate_token(token_a))

    def test_save_failure_does_not_cancel_or_switch_and_allows_retry(self) -> None:
        self.switcher.switch_to("child-a")
        token_a = self.switcher.issue_token()
        failure = CallbackFailure("save failed")
        self.callbacks.save_errors.append(failure)

        with self.assertRaises(CallbackFailure) as raised:
            self.switcher.switch_to("child-b")
        self.assertIs(raised.exception, failure)

        # No cancel, no commit, no generation bump, old token remains usable.
        self.assertEqual(self.callbacks.events, [("save", "child-a")])
        self.assertEqual(self.callbacks.saved, [])
        self.assertEqual(self.callbacks.cancelled, [])
        self.assertEqual(self.switcher.current_child_id, "child-a")
        self.assertEqual(self.switcher.generation, 1)
        self.assertTrue(self.switcher.is_token_valid(token_a))

        # Safe retry: callbacks are invoked again for the same old child.
        self.switcher.switch_to("child-b")

        self.assertEqual(
            self.callbacks.events,
            [
                ("save", "child-a"),
                ("save", "child-a"),
                ("cancel", "child-a"),
            ],
        )
        # The first save raised (so it did not succeed); the retry's save succeeded once.
        self.assertEqual(self.callbacks.saved, ["child-a"])
        self.assertEqual(self.callbacks.cancelled, ["child-a"])
        self.assertEqual(self.switcher.current_child_id, "child-b")
        self.assertEqual(self.switcher.generation, 2)
        self.assertFalse(self.switcher.is_token_valid(token_a))
        token_b = self.switcher.issue_token()
        self.assertTrue(self.switcher.is_token_valid(token_b))

    def test_cancel_failure_keeps_identity_and_allows_retry(self) -> None:
        self.switcher.switch_to("child-a")
        token_a = self.switcher.issue_token()
        failure = CallbackFailure("cancel failed")
        self.callbacks.cancel_errors.append(failure)

        with self.assertRaises(CallbackFailure) as raised:
            self.switcher.switch_to("child-b")
        self.assertIs(raised.exception, failure)

        # Save succeeded, but cancellation failed, so nothing is committed yet.
        self.assertEqual(
            self.callbacks.events,
            [("save", "child-a"), ("cancel", "child-a")],
        )
        self.assertEqual(self.callbacks.saved, ["child-a"])
        self.assertEqual(self.callbacks.cancelled, [])
        self.assertEqual(self.switcher.current_child_id, "child-a")
        self.assertEqual(self.switcher.generation, 1)
        self.assertTrue(self.switcher.is_token_valid(token_a))

        # Retry calls both callbacks again for the same old child; idempotent callbacks
        # make the repeated save and repeated cancel safe.
        self.switcher.switch_to("child-b")

        self.assertEqual(
            self.callbacks.events,
            [
                ("save", "child-a"),
                ("cancel", "child-a"),
                ("save", "child-a"),
                ("cancel", "child-a"),
            ],
        )
        self.assertEqual(self.callbacks.saved, ["child-a", "child-a"])
        self.assertEqual(self.callbacks.cancelled, ["child-a"])
        self.assertEqual(self.switcher.current_child_id, "child-b")
        self.assertEqual(self.switcher.generation, 2)
        self.assertFalse(self.switcher.is_token_valid(token_a))
        token_b = self.switcher.issue_token()
        self.assertEqual(token_b.generation, 2)
        self.assertTrue(self.switcher.is_token_valid(token_b))
        self.assertEqual(
            self.callbacks.current_seen,
            [
                ("save", "child-a"),
                ("cancel", "child-a"),
                ("save", "child-a"),
                ("cancel", "child-a"),
            ],
        )

    def test_cancel_failure_can_be_retried_toward_a_different_child(self) -> None:
        self.switcher.switch_to("child-a")
        token_a = self.switcher.issue_token()
        self.callbacks.cancel_errors.append(CallbackFailure("cancel failed"))

        with self.assertRaises(CallbackFailure):
            self.switcher.switch_to("child-b")
        self.assertEqual(self.switcher.current_child_id, "child-a")

        self.switcher.switch_to("child-c")

        self.assertEqual(self.switcher.current_child_id, "child-c")
        self.assertEqual(self.switcher.generation, 2)
        self.assertEqual(
            self.callbacks.events,
            [
                ("save", "child-a"),
                ("cancel", "child-a"),
                ("save", "child-a"),
                ("cancel", "child-a"),
            ],
        )
        self.assertFalse(self.switcher.is_token_valid(token_a))
        self.assertTrue(self.switcher.is_token_valid(self.switcher.issue_token()))

    def test_late_event_token_invalidated_even_after_switching_back(self) -> None:
        self.switcher.switch_to("child-a")
        old_a_token = self.switcher.issue_token()
        self.assertEqual(old_a_token.generation, 1)

        self.switcher.switch_to("child-b")
        b_token = self.switcher.issue_token()
        self.assertEqual(b_token.generation, 2)
        self.assertFalse(self.switcher.is_token_valid(old_a_token))

        # Return to A: identity matches again, but the old A token must stay invalid.
        self.switcher.switch_to("child-a")
        new_a_token = self.switcher.issue_token()
        self.assertEqual(self.switcher.current_child_id, "child-a")
        self.assertEqual(self.switcher.generation, 3)
        self.assertEqual(new_a_token.child_id, "child-a")
        self.assertEqual(new_a_token.generation, 3)
        self.assertNotEqual(old_a_token.generation, new_a_token.generation)
        self.assertFalse(self.switcher.is_token_valid(old_a_token))
        self.assertFalse(self.switcher.validate_token(old_a_token))
        self.assertFalse(self.switcher.is_token_valid(b_token))
        self.assertTrue(self.switcher.is_token_valid(new_a_token))

        # A later switch also permanently invalidates the token issued on return.
        self.switcher.switch_to("child-b")
        self.assertFalse(self.switcher.is_token_valid(new_a_token))
        self.assertFalse(self.switcher.is_token_valid(old_a_token))
        self.assertEqual(self.switcher.generation, 4)
        self.assertEqual(
            self.callbacks.events,
            [
                ("save", "child-a"),
                ("cancel", "child-a"),
                ("save", "child-b"),
                ("cancel", "child-b"),
                ("save", "child-a"),
                ("cancel", "child-a"),
            ],
        )

    def test_foreign_and_fabricated_tokens_are_rejected(self) -> None:
        self.switcher.switch_to("child-a")
        other_callbacks = FakeCallbacks()
        other = ChildSessionSwitcher(
            save_checkpoint=other_callbacks.save,
            cancel_pending=other_callbacks.cancel,
        )
        other.switch_to("child-a")

        own_token = self.switcher.issue_token()
        other_token = other.issue_token()
        self.assertEqual(own_token.generation, other_token.generation)
        self.assertEqual(own_token.child_id, other_token.child_id)
        self.assertTrue(self.switcher.is_token_valid(own_token))
        self.assertTrue(other.is_token_valid(other_token))
        self.assertFalse(self.switcher.is_token_valid(other_token))
        self.assertFalse(other.is_token_valid(own_token))

        bogus_tokens = [
            None,
            "token",
            1,
            object(),
            (1, "child-a"),
            SessionToken(generation=1, child_id="child-a"),
        ]
        for token in bogus_tokens:
            with self.subTest(token=token):
                self.assertFalse(self.switcher.is_token_valid(token))
                self.assertFalse(self.switcher.validate_token(token))

    def test_invalid_child_ids_are_rejected_without_side_effects(self) -> None:
        invalid_ids = [
            None,
            123,
            1.5,
            True,
            "",
            " ",
            "\t\n",
            " child-a",
            "child-a ",
            "\u3000child-a",
            "child\na",
            "child\x00a",
            "child\u200ba",
            ["child-a"],
            {"child_id": "child-a"},
        ]

        for child_id in invalid_ids:
            with self.subTest(stage="before-first-selection", child_id=child_id):
                with self.assertRaises(ValueError):
                    self.switcher.switch_to(child_id)
                self.assertIsNone(self.switcher.current_child_id)
                self.assertEqual(self.switcher.generation, 0)
                self.assertEqual(self.callbacks.events, [])
                self.assertEqual(self.callbacks.saved, [])
                self.assertEqual(self.callbacks.cancelled, [])

        self.switcher.switch_to("child-a")
        token = self.switcher.issue_token()

        for child_id in invalid_ids:
            with self.subTest(stage="with-active-session", child_id=child_id):
                with self.assertRaises(ValueError):
                    self.switcher.switch_to(child_id)
                self.assertEqual(self.switcher.current_child_id, "child-a")
                self.assertEqual(self.switcher.generation, 1)
                self.assertTrue(self.switcher.is_token_valid(token))
                self.assertEqual(self.callbacks.events, [])
                self.assertEqual(self.callbacks.saved, [])
                self.assertEqual(self.callbacks.cancelled, [])

    def test_valid_ids_are_treated_as_opaque_strings(self) -> None:
        valid_ids = ["kid 1", "孩子-甲", "child/with/slash"]
        for child_id in valid_ids:
            with self.subTest(child_id=child_id):
                callbacks = FakeCallbacks()
                switcher = ChildSessionSwitcher(callbacks.save, callbacks.cancel)
                switcher.switch_to(child_id)
                self.assertEqual(switcher.current_child_id, child_id)
                self.assertEqual(callbacks.events, [])
                token = switcher.issue_token()
                self.assertEqual(token.child_id, child_id)
                self.assertTrue(switcher.is_token_valid(token))

    def test_callbacks_must_be_callable(self) -> None:
        bad_values = [None, 0, "callable", object()]
        for bad in bad_values:
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    ChildSessionSwitcher(bad, lambda _old: None)
                with self.assertRaises(TypeError):
                    ChildSessionSwitcher(lambda _old: None, bad)


if __name__ == "__main__":
    unittest.main()
