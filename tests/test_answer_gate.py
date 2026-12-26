"""Tests for R04-06 stale-answer gate."""

from __future__ import annotations

from pathlib import Path
import sys
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.dialogue.answer_gate import (  # noqa: E402
    AnswerGate,
    NoActiveSessionError,
)


class AnswerGateTests(unittest.TestCase):
    def make_gate(self, **overrides):
        values = {
            "child_id": "child-a",
            "book_id": "book-1",
            "edition": "edition-1",
            "session_id": "session-1",
        }
        values.update(overrides)
        return AnswerGate(**values)

    def test_late_answer_after_new_question_is_rejected_without_playback(self):
        gate = self.make_gate()
        old_token = gate.start_answer()
        self.assertEqual(gate.round, 0)

        self.assertEqual(gate.new_question(), 1)

        played = []
        self.assertFalse(gate.deliver(old_token, "old answer", played.append))
        self.assertEqual(played, [])
        self.assertEqual(gate.round, 1)

        new_token = gate.start_answer()
        self.assertTrue(gate.deliver(new_token, "new answer", played.append))
        self.assertEqual(played, ["new answer"])
        self.assertEqual(gate.new_question(), 2)

    def test_switching_away_and_back_never_restores_old_token(self):
        with self.subTest("switch child"):
            gate = self.make_gate()
            old_token = gate.start_answer()
            gate.switch_child("child-b")
            gate.switch_child("child-a")
            played = []
            self.assertFalse(gate.deliver(old_token, "late", played.append))
            self.assertEqual(played, [])

        with self.subTest("switch book"):
            gate = self.make_gate()
            old_token = gate.start_answer()
            gate.switch_book("book-2", "edition-2")
            gate.switch_book("book-1", "edition-1")
            played = []
            self.assertFalse(gate.deliver(old_token, "late", played.append))
            self.assertEqual(played, [])

        with self.subTest("switch edition"):
            gate = self.make_gate()
            old_token = gate.start_answer()
            gate.switch_edition("edition-2")
            gate.switch_edition("edition-1")
            played = []
            self.assertFalse(gate.deliver(old_token, "late", played.append))
            self.assertEqual(played, [])

        with self.subTest("switch session"):
            gate = self.make_gate()
            old_token = gate.start_answer()
            gate.switch_session("session-2")
            gate.switch_session("session-1")
            played = []
            self.assertFalse(gate.deliver(old_token, "late", played.append))
            self.assertEqual(played, [])

        with self.subTest("exit and re-enter original session"):
            gate = self.make_gate()
            old_token = gate.start_answer()
            gate.exit_session()
            self.assertIsNone(gate.session_id)
            with self.assertRaises(NoActiveSessionError):
                gate.start_answer()
            gate.switch_session("session-1")
            played = []
            self.assertFalse(gate.deliver(old_token, "late", played.append))
            self.assertEqual(played, [])
            new_token = gate.start_answer()
            self.assertTrue(gate.deliver(new_token, "fresh", played.append))
            self.assertEqual(played, ["fresh"])

    def test_duplicate_delivery_plays_only_once(self):
        gate = self.make_gate()
        token = gate.start_answer()
        played = []

        self.assertTrue(gate.deliver(token, "answer", played.append))
        self.assertFalse(gate.deliver(token, "answer", played.append))
        self.assertEqual(played, ["answer"])

    def test_duplicate_result_id_with_fresh_token_plays_only_once(self):
        gate = self.make_gate()
        played = []

        first = gate.start_answer()
        self.assertTrue(
            gate.deliver(first, "answer", played.append, result_id="answer-1")
        )
        second = gate.start_answer()
        self.assertFalse(
            gate.deliver(second, "answer", played.append, result_id="answer-1")
        )
        self.assertEqual(played, ["answer"])

        # The rejected duplicate token is consumed as well.
        self.assertFalse(gate.deliver(second, "answer", played.append))

    def test_cancel_success_is_idempotent_and_blocks_delivery(self):
        gate = self.make_gate()
        token = gate.start_answer()
        cancelled = []
        played = []

        def cancel_backend():
            cancelled.append("once")

        self.assertTrue(gate.cancel(token, cancel_backend))
        self.assertEqual(cancelled, ["once"])
        self.assertFalse(gate.cancel(token, cancel_backend))
        self.assertEqual(cancelled, ["once"])
        self.assertFalse(gate.deliver(token, "late", played.append))
        self.assertEqual(played, [])

    def test_cancel_failure_still_invalidates_token_and_propagates(self):
        gate = self.make_gate()
        token = gate.start_answer()
        played = []
        cancel_calls = []

        def failing_cancel():
            # The token must already be invalid before the callback runs.
            self.assertFalse(gate.deliver(token, "late", played.append))
            cancel_calls.append("called")
            raise RuntimeError("cancel backend failed")

        with self.assertRaisesRegex(RuntimeError, "cancel backend failed"):
            gate.cancel(token, failing_cancel)

        self.assertEqual(cancel_calls, ["called"])
        self.assertEqual(played, [])
        self.assertFalse(gate.deliver(token, "late", played.append))
        self.assertEqual(played, [])

        # A retry is idempotent: no second callback and no exception.
        self.assertFalse(gate.cancel(token, failing_cancel))
        self.assertEqual(cancel_calls, ["called"])

    def test_playback_failure_propagates_and_consumes_answer(self):
        gate = self.make_gate()
        token = gate.start_answer()
        attempts = []

        def failing_playback(result):
            attempts.append(result)
            raise RuntimeError("speaker failed")

        with self.assertRaisesRegex(RuntimeError, "speaker failed"):
            gate.deliver(token, "answer", failing_playback, result_id="answer-1")
        self.assertEqual(attempts, ["answer"])

        # Neither the old token nor a new token for the same result may retry.
        self.assertFalse(gate.deliver(token, "answer", attempts.append))
        fresh_token = gate.start_answer()
        self.assertFalse(
            gate.deliver(fresh_token, "answer", attempts.append, result_id="answer-1")
        )
        self.assertEqual(attempts, ["answer"])
        self.assertFalse(gate.cancel(token, lambda: attempts.append("cancelled")))
        self.assertEqual(attempts, ["answer"])

    def test_callbacks_are_synchronous_on_calling_thread(self):
        gate = self.make_gate()
        token = gate.start_answer()
        caller = threading.get_ident()
        seen = []

        def playback(result):
            seen.append(("play", result, threading.get_ident()))

        self.assertTrue(gate.deliver(token, "answer", playback))
        self.assertEqual(seen, [("play", "answer", caller)])

        token = gate.start_answer()
        seen.clear()

        def cancel_backend():
            seen.append(("cancel", threading.get_ident()))

        self.assertTrue(gate.cancel(token, cancel_backend))
        self.assertEqual(seen, [("cancel", caller)])

    def test_concurrent_duplicate_deliveries_play_once(self):
        gate = self.make_gate()
        token = gate.start_answer()
        barrier = threading.Barrier(2)
        calls = []
        calls_lock = threading.Lock()
        outcomes = []
        outcomes_lock = threading.Lock()

        def playback(result):
            with calls_lock:
                calls.append(result)

        def worker():
            barrier.wait(timeout=2)
            accepted = gate.deliver(token, "answer", playback)
            with outcomes_lock:
                outcomes.append(accepted)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

        self.assertEqual(calls, ["answer"])
        self.assertEqual(sorted(outcomes), [False, True])

    def test_concurrent_delivery_and_cancel_are_serialized(self):
        for _ in range(20):
            gate = self.make_gate()
            token = gate.start_answer()
            barrier = threading.Barrier(2)
            played = []
            cancelled = []
            outcomes = {}

            def deliver_worker():
                barrier.wait(timeout=2)
                outcomes["deliver"] = gate.deliver(token, "answer", played.append)

            def cancel_worker():
                barrier.wait(timeout=2)
                outcomes["cancel"] = gate.cancel(token, lambda: cancelled.append(True))

            threads = [
                threading.Thread(target=deliver_worker),
                threading.Thread(target=cancel_worker),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())

            self.assertEqual(len(played) + len(cancelled), 1)
            if played:
                self.assertEqual(played, ["answer"])
                self.assertEqual(cancelled, [])
                self.assertEqual(outcomes, {"deliver": True, "cancel": False})
            else:
                self.assertEqual(cancelled, [True])
                self.assertEqual(outcomes, {"deliver": False, "cancel": True})


if __name__ == "__main__":
    unittest.main()
