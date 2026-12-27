"""Tests for the durable SQLite reading-event journal."""

import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from device.reader.storage.progress import ProgressStore
from device.reader.sync.reading_events import (
    ReadingEventStateError,
    ReadingEventValidationError,
)
from device.reader.sync.reading_journal import (
    ReadingJournal,
    ReadingJournalConflictError,
    ReadingJournalStateError,
)


class QueuedIds:
    """Deterministic id_factory that fails if asked for too many IDs."""

    def __init__(self, values):
        self._values = list(values)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if not self._values:
            raise AssertionError("id_factory called more times than expected")
        return self._values.pop(0)


class QueuedClock:
    """Deterministic clock that fails if called more times than expected."""

    def __init__(self, values):
        self._values = list(values)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if not self._values:
            raise AssertionError("clock called more times than expected")
        return self._values.pop(0)


class CountingIds:
    def __init__(self, prefix="id", start=1):
        self.prefix = prefix
        self.counter = start
        self.calls = 0

    def __call__(self):
        self.calls += 1
        value = f"{self.prefix}-{self.counter}"
        self.counter += 1
        return value


class FixedClock:
    def __init__(self, start=None, seconds=None):
        self.base = start or datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self.seconds = list(seconds) if seconds is not None else None
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.seconds is None:
            return self.base
        return self.base + timedelta(seconds=next(self.seconds))


class ReadingJournalTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = os.path.join(
            tempfile.gettempdir(),
            f"reading-journal-test-{uuid.uuid4().hex}",
        )
        os.makedirs(self.temp_dir)
        self.addCleanup(shutil.rmtree, self.temp_dir, True)
        self.path = os.path.join(self.temp_dir, "journal.sqlite3")

    def make_journal(self, *, path=None, id_factory=None, clock=None):
        journal = ReadingJournal(
            path or self.path,
            id_factory=id_factory,
            clock=clock,
        )
        self.addCleanup(journal.close)
        return journal


class EnvelopeTests(ReadingJournalTestCase):
    def test_wire_envelopes_and_default_injectables(self):
        clock = QueuedClock(
            [
                datetime(
                    2025,
                    1,
                    1,
                    12,
                    0,
                    0,
                    123456,
                    tzinfo=timezone(timedelta(hours=2)),
                )
            ]
        )
        ids = QueuedIds(["id-1"])
        journal = self.make_journal(id_factory=ids, clock=clock)

        event = journal.started("profile-1", "session-1", "pack-1")
        self.assertEqual(
            event,
            {
                "event_id": "id-1",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 1,
                "kind": "started",
                "occurred_at": "2025-01-01T10:00:00.123456Z",
                "payload": {"pack_id": "pack-1"},
            },
        )
        self.assertEqual(
            json.loads(json.dumps(event)),
            event,
        )
        self.assertEqual(ids.calls, 1)
        self.assertEqual(clock.calls, 1)

        default_journal = self.make_journal(
            path=os.path.join(self.temp_dir, "defaults.sqlite3")
        )
        default_started = default_journal.started("profile-1", "s1", "pack-1")
        self.assertIsInstance(default_started["event_id"], str)
        self.assertTrue(default_started["event_id"])
        self.assertTrue(default_started["occurred_at"].endswith("Z"))
        parsed = datetime.fromisoformat(
            default_started["occurred_at"].replace("Z", "+00:00")
        )
        self.assertEqual(parsed.utcoffset(), timedelta(0))
        progressed = default_journal.progress("s1", "seg-1", 10, 20)
        self.assertNotEqual(progressed["event_id"], default_started["event_id"])
        self.assertEqual(progressed["seq"], 2)

    def test_assignment_question_and_no_raw_text(self):
        ids = QueuedIds(["e1", "e2", "e3", "e4", "e5", "e6"])
        journal = self.make_journal(
            id_factory=ids, clock=lambda: FixedClock()()
        )
        first = journal.started(
            "profile-1", "session-1", "pack-1", assignment_id="assign-1"
        )
        self.assertEqual(
            first["payload"],
            {"pack_id": "pack-1", "assignment_id": "assign-1"},
        )
        question = journal.question("session-1")
        self.assertEqual(question["payload"], {})
        self.assertEqual(question["kind"], "question")
        progress = journal.progress("session-1", "seg-2", 0, 100)
        self.assertEqual(
            set(progress["payload"]),
            {"segment_id", "offset_ms", "effective_ms"},
        )
        ended = journal.ended("session-1", "seg-2", 0, 100)
        self.assertEqual(
            set(ended["payload"]),
            {"segment_id", "offset_ms", "effective_ms"},
        )
        for envelope in journal.pending():
            self.assertEqual(
                set(envelope),
                {
                    "event_id",
                    "session_id",
                    "profile_id",
                    "seq",
                    "kind",
                    "occurred_at",
                    "payload",
                },
            )
            self.assertNotIn("text", envelope)
            self.assertNotIn("text", envelope["payload"])


class ReopenAndResumeTests(ReadingJournalTestCase):
    def test_reopen_resumes_with_stored_ids_and_timestamps(self):
        first_ids = QueuedIds(["old-1", "old-2", "old-3"])
        first_clock = QueuedClock(
            [
                datetime(2025, 1, 1, 1, 0, 0, tzinfo=timezone.utc),
                datetime(2025, 1, 1, 1, 0, 1, tzinfo=timezone.utc),
                datetime(2025, 1, 1, 1, 0, 2, tzinfo=timezone.utc),
            ]
        )
        journal = self.make_journal(id_factory=first_ids, clock=first_clock)
        started = journal.started("profile-1", "session-1", "pack-1")
        progress = journal.progress("session-1", "seg-1", 100, 100)
        question = journal.question("session-1")
        journal.close()

        # The reopened journal has exactly enough live IDs/timestamps for the
        # two new events.  Replaying old events must not consume them.
        second_ids = QueuedIds(["new-1", "new-2"])
        second_clock = QueuedClock(
            [
                datetime(2025, 1, 1, 1, 0, 3, tzinfo=timezone.utc),
                datetime(2025, 1, 1, 1, 0, 4, tzinfo=timezone.utc),
            ]
        )
        reopened = self.make_journal(
            id_factory=second_ids, clock=second_clock
        )
        resumed_progress = reopened.progress("session-1", "seg-1", 150, 250)
        ended = reopened.ended("session-1", "seg-1", 200, 300)

        self.assertEqual(resumed_progress["seq"], 4)
        self.assertEqual(resumed_progress["event_id"], "new-1")
        self.assertEqual(resumed_progress["profile_id"], "profile-1")
        self.assertEqual(resumed_progress["session_id"], "session-1")
        self.assertEqual(
            resumed_progress["occurred_at"], "2025-01-01T01:00:03Z"
        )
        self.assertEqual(ended["seq"], 5)
        self.assertEqual(ended["event_id"], "new-2")
        self.assertEqual(ended["occurred_at"], "2025-01-01T01:00:04Z")
        self.assertEqual(second_ids.calls, 2)
        self.assertEqual(second_clock.calls, 2)

        pending = reopened.pending()
        self.assertEqual(
            [event["event_id"] for event in pending],
            ["old-1", "old-2", "old-3", "new-1", "new-2"],
        )
        self.assertEqual(pending[0], started)
        self.assertEqual(pending[1], progress)
        self.assertEqual(pending[2], question)
        reopened.close()

        # A third reopen restores the terminal ended state from history.
        final = self.make_journal(
            id_factory=CountingIds("final"),
            clock=lambda: datetime(2025, 1, 2, tzinfo=timezone.utc),
        )
        with self.assertRaises(ReadingEventStateError):
            final.question("session-1")
        with self.assertRaises(ReadingEventStateError):
            final.progress("session-1", "seg-1", 0, 400)
        with self.assertRaises(ReadingEventStateError):
            final.ended("session-1", "seg-1", 0, 400)
        self.assertEqual(len(final.pending()), 5)

    def test_family_delivery_source_persists_and_replays_after_reopen(self):
        first = self.make_journal(
            id_factory=QueuedIds(["fam-1", "fam-2"]),
            clock=QueuedClock(
                [
                    datetime(2025, 1, 1, 1, 0, 0, tzinfo=timezone.utc),
                    datetime(2025, 1, 1, 1, 0, 1, tzinfo=timezone.utc),
                ]
            ),
        )
        started = first.started(
            "profile-1",
            "family-session",
            "pack-1",
            family_delivery_id="family-delivery-1",
        )
        self.assertEqual(
            started["payload"],
            {"pack_id": "pack-1", "family_delivery_id": "family-delivery-1"},
        )
        first.progress("family-session", "seg-1", 100, 100)
        first.close()

        reopened = self.make_journal(
            id_factory=QueuedIds(["fam-3"]),
            clock=QueuedClock(
                [datetime(2025, 1, 1, 1, 0, 2, tzinfo=timezone.utc)]
            ),
        )
        ended = reopened.ended("family-session", "seg-1", 200, 250)
        self.assertEqual(ended["seq"], 3)
        self.assertEqual(ended["event_id"], "fam-3")
        pending = reopened.pending()
        self.assertEqual(pending[0], started)
        self.assertEqual(
            pending[0]["payload"],
            {"pack_id": "pack-1", "family_delivery_id": "family-delivery-1"},
        )

        # The session source cannot be switched by starting it again with a
        # different source or identity.
        after = reopened.pending()
        for kwargs in (
            {"assignment_id": "assign-1"},
            {"family_delivery_id": "family-delivery-2"},
            {},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ReadingJournalStateError):
                    reopened.started(
                        "profile-1", "family-session", "pack-1", **kwargs
                    )
        self.assertEqual(reopened.pending(), after)

    def test_legacy_assignment_source_replays_after_reopen(self):
        first = self.make_journal(
            id_factory=QueuedIds(["legacy-1", "legacy-2"]),
            clock=QueuedClock(
                [
                    datetime(2025, 1, 1, 1, 0, 0, tzinfo=timezone.utc),
                    datetime(2025, 1, 1, 1, 0, 1, tzinfo=timezone.utc),
                ]
            ),
        )
        started = first.started(
            "profile-1", "legacy-session", "pack-1", assignment_id="assign-1"
        )
        first.progress("legacy-session", "seg-1", 0, 10)
        first.close()

        reopened = self.make_journal(
            id_factory=QueuedIds(["legacy-3"]),
            clock=QueuedClock(
                [datetime(2025, 1, 1, 1, 0, 2, tzinfo=timezone.utc)]
            ),
        )
        question = reopened.question("legacy-session")
        self.assertEqual(question["seq"], 3)
        self.assertEqual(
            reopened.pending()[0]["payload"],
            {"pack_id": "pack-1", "assignment_id": "assign-1"},
        )
        self.assertEqual(reopened.pending()[0], started)


class AcknowledgementTests(ReadingJournalTestCase):
    def test_ack_is_exact_idempotent_and_keeps_history(self):
        ids = QueuedIds(["a-1", "a-2", "a-3", "a-4"])
        journal = self.make_journal(
            id_factory=ids,
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        e1 = journal.started("profile-1", "session-1", "pack-1")
        e2 = journal.progress("session-1", "seg-1", 0, 10)
        journal.question("session-1")

        self.assertTrue(journal.acknowledge(e2["event_id"]))
        self.assertTrue(journal.acknowledge(e2["event_id"]))
        self.assertEqual(
            [event["event_id"] for event in journal.pending()],
            ["a-1", "a-3"],
        )
        self.assertFalse(journal.acknowledge("missing-event"))
        # An unknown acknowledgement must not disturb pending events.
        self.assertEqual(
            [event["event_id"] for event in journal.pending()],
            ["a-1", "a-3"],
        )

        journal.acknowledge(e1["event_id"])
        journal.acknowledge("a-3")
        self.assertEqual(journal.pending(), [])
        journal.close()

        # The acknowledged started event still restores session state.
        resumed = self.make_journal(
            id_factory=QueuedIds(["a-4"]),
            clock=lambda: datetime(2025, 1, 1, 0, 0, 5, tzinfo=timezone.utc),
        )
        ended = resumed.ended("session-1", "seg-1", 20, 30)
        self.assertEqual(ended["seq"], 4)
        self.assertEqual(ended["event_id"], "a-4")
        self.assertEqual(
            [event["event_id"] for event in resumed.pending()],
            ["a-4"],
        )
        resumed.close()

        # Even after acking everything, the event id remains reserved.
        resumed2 = self.make_journal(
            id_factory=QueuedIds(["a-1"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        with self.assertRaises(ReadingJournalConflictError):
            resumed2.started("profile-1", "session-2", "pack-2")
        recovered = self.make_journal(
            id_factory=QueuedIds(["fresh-1"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        self.assertEqual(
            recovered.started("profile-1", "session-2", "pack-2")["event_id"],
            "fresh-1",
        )
        self.assertEqual(
            [event["event_id"] for event in recovered.pending()],
            ["a-4", "fresh-1"],
        )


class ConflictAndRollbackTests(ReadingJournalTestCase):
    def test_duplicate_id_in_same_session_is_rejected_without_write(self):
        ids = QueuedIds(["dup-1", "dup-1", "uniq-2"])
        journal = self.make_journal(
            id_factory=ids,
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        started = journal.started("profile-1", "session-1", "pack-1")
        before = journal.pending()
        with self.assertRaises(ReadingEventStateError):
            journal.progress("session-1", "seg-1", 0, 10)
        self.assertEqual(journal.pending(), before)
        self.assertEqual(journal.pending(), [started])

        progressed = journal.progress("session-1", "seg-1", 0, 10)
        self.assertEqual(progressed["event_id"], "uniq-2")
        self.assertEqual(progressed["seq"], 2)
        self.assertEqual(len(journal.pending()), 2)

    def test_global_event_id_conflict_across_profiles_and_sessions(self):
        ids = QueuedIds(["shared", "shared", "s2-ok"])
        journal = self.make_journal(
            id_factory=ids,
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        first = journal.started("profile-a", "session-a", "pack-a")
        before = journal.pending()
        with self.assertRaises(ReadingJournalConflictError):
            journal.started("profile-b", "session-b", "pack-b")
        self.assertEqual(journal.pending(), before)
        self.assertEqual(journal.pending(), [first])
        # The rejected start must not have created session-b.
        with self.assertRaises(ReadingJournalStateError):
            journal.progress("session-b", "seg-1", 0, 1)
        self.assertEqual(journal.pending(), before)

        second = journal.started("profile-b", "session-b", "pack-b")
        self.assertEqual(second["event_id"], "s2-ok")
        self.assertEqual(second["profile_id"], "profile-b")

    def test_factory_and_clock_failures_do_not_leave_partial_writes(self):
        clock_values = [
            datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
            RuntimeError("clock boom"),
            datetime(2025, 1, 1, 0, 0, 2, tzinfo=timezone.utc),
            datetime(2025, 1, 1, 0, 0, 3, tzinfo=timezone.utc),
            datetime(2025, 1, 1, 0, 0, 4, tzinfo=timezone.utc),
        ]

        class Clock:
            def __init__(self):
                self.values = list(clock_values)

            def __call__(self):
                value = self.values.pop(0)
                if isinstance(value, BaseException):
                    raise value
                if value == "naive":
                    return datetime(2025, 1, 1)
                return value

        class Ids:
            def __init__(self):
                self.counter = 0
                self.fail_next = False

            def __call__(self):
                self.counter += 1
                if self.fail_next:
                    self.fail_next = False
                    raise LookupError("factory boom")
                return f"e-{self.counter}"

        ids = Ids()
        clock = Clock()
        journal = self.make_journal(id_factory=ids, clock=clock)
        started = journal.started("profile-1", "session-1", "pack-1")

        # Factory failure during a started call creates no session at all.
        ids.fail_next = True
        with self.assertRaises(LookupError):
            journal.started("profile-1", "session-new", "pack-1")
        self.assertEqual(journal.pending(), [started])
        with self.assertRaises(ReadingJournalStateError):
            journal.progress("session-new", "seg-1", 0, 1)

        # Factory failure during progress leaves history untouched and does
        # not consume a sequence number.
        ids.fail_next = True
        with self.assertRaises(LookupError):
            journal.progress("session-1", "seg-1", 0, 1)
        self.assertEqual(journal.pending(), [started])

        # Clock failure also leaves no partial write.
        with self.assertRaises(RuntimeError):
            journal.progress("session-1", "seg-1", 0, 1)
        self.assertEqual(journal.pending(), [started])

        # Invalid clock values are validation failures and roll back.
        clock.values.insert(0, "naive")
        with self.assertRaises(ReadingEventValidationError):
            journal.progress("session-1", "seg-1", 0, 1)
        self.assertEqual(journal.pending(), [started])

        # Sequence continues at 2 and storage is usable after the failures.
        # session-2 was never created; continue session-1.
        progressed = journal.progress("session-1", "seg-1", 0, 1)
        self.assertEqual(progressed["seq"], 2)
        self.assertIn("e-", progressed["event_id"])
        self.assertEqual(len(journal.pending()), 2)

        # A fresh connection can still write after all the rollbacks.
        other = self.make_journal(
            path=self.path,
            id_factory=QueuedIds(["other-1"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        other_event = other.question("session-1")
        self.assertEqual(other_event["seq"], 3)
        self.assertEqual(other_event["event_id"], "other-1")

    def test_invalid_states_and_arguments_are_rejected(self):
        ids = CountingIds("v")
        journal = self.make_journal(
            id_factory=ids,
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        for method in (
            lambda: journal.progress("unknown", "seg", 0, 0),
            lambda: journal.question("unknown"),
            lambda: journal.ended("unknown", "seg", 0, 0),
        ):
            with self.assertRaises(ReadingJournalStateError):
                method()
        self.assertEqual(journal.pending(), [])

        with self.assertRaises(ReadingEventValidationError):
            journal.started("profile-1", "session-1", "bad pack id")
        self.assertEqual(journal.pending(), [])
        with self.assertRaises(ReadingJournalStateError):
            journal.question("session-1")
        self.assertEqual(journal.pending(), [])

        started = journal.started("profile-1", "session-1", "pack-1")
        with self.assertRaises(ReadingEventStateError):
            journal.started("profile-1", "session-1", "pack-1")
        self.assertEqual(journal.pending(), [started])

        # Validation errors before metadata do not call the factory.
        before_calls = ids.calls
        for bad in (
            lambda: journal.progress("session-1", "seg", -1, 0),
            lambda: journal.progress("session-1", "seg", 0, True),
            lambda: journal.progress("session-1", "seg", 0, 2**31),
            lambda: journal.question("bad session id"),
            lambda: journal.ended("session-1", "seg", 0, -5),
        ):
            with self.assertRaises(ReadingEventValidationError):
                bad()
        self.assertEqual(ids.calls, before_calls)
        self.assertEqual(journal.pending(), [started])

        journal.progress("session-1", "seg-1", 0, 100)
        count = len(journal.pending())
        with self.assertRaises(ReadingEventStateError):
            journal.progress("session-1", "seg-1", 0, 99)
        self.assertEqual(len(journal.pending()), count)

        journal.ended("session-1", "seg-1", 0, 100)
        after_end = journal.pending()
        with self.assertRaises(ReadingEventStateError):
            journal.question("session-1")
        with self.assertRaises(ReadingEventStateError):
            journal.ended("session-1", "seg-1", 0, 100)
        with self.assertRaises(ReadingEventStateError):
            journal.progress("session-1", "seg-1", 0, 200)
        self.assertEqual(journal.pending(), after_end)

        with self.assertRaises(ReadingEventValidationError):
            journal.pending(-1)
        with self.assertRaises(ReadingEventValidationError):
            journal.pending(True)
        with self.assertRaises(ReadingEventValidationError):
            journal.acknowledge("")
        with self.assertRaises(ReadingEventValidationError):
            journal.acknowledge(123)

    def test_invalid_started_sources_are_rejected_before_any_write(self):
        ids = CountingIds("src")
        clock = FixedClock()
        journal = self.make_journal(id_factory=ids, clock=clock)

        with self.assertRaises(ReadingEventValidationError):
            journal.started(
                "profile-1",
                "session-1",
                "pack-1",
                "assign-1",
                family_delivery_id="family-delivery-1",
            )
        # Mutual exclusion is checked even when one side is an empty value.
        for assignment_id, family_delivery_id in (
            ("", "family-delivery-1"),
            ("assign-1", ""),
            ("", ""),
        ):
            with self.subTest(
                assignment_id=assignment_id,
                family_delivery_id=family_delivery_id,
            ):
                with self.assertRaises(ReadingEventValidationError):
                    journal.started(
                        "profile-1",
                        "session-1",
                        "pack-1",
                        assignment_id,
                        family_delivery_id=family_delivery_id,
                    )
        for bad in ("", " ", "bad id", "x" * 129, 42, True, b"family"):
            with self.subTest(family_delivery_id=bad):
                with self.assertRaises((ValueError, TypeError)):
                    journal.started(
                        "profile-1",
                        "session-1",
                        "pack-1",
                        family_delivery_id=bad,
                    )
        self.assertEqual((ids.calls, clock.calls), (0, 0))
        self.assertEqual(journal.pending(), [])
        with self.assertRaises(ReadingJournalStateError):
            journal.progress("session-1", "seg-1", 0, 1)

        started = journal.started(
            "profile-1",
            "session-1",
            "pack-1",
            family_delivery_id="family-delivery-1",
        )
        self.assertEqual(started["event_id"], "src-1")
        self.assertEqual(
            started["payload"],
            {"pack_id": "pack-1", "family_delivery_id": "family-delivery-1"},
        )
        self.assertEqual((ids.calls, clock.calls), (1, 1))


class ConcurrencyTests(ReadingJournalTestCase):
    def test_separate_connections_see_committed_state(self):
        first = self.make_journal(
            id_factory=QueuedIds(["c-1", "c-3"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        second = self.make_journal(
            id_factory=QueuedIds(["c-2", "c-4"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        first.started("profile-1", "session-1", "pack-1")
        p2 = second.progress("session-1", "seg-1", 0, 10)
        self.assertEqual(p2["seq"], 2)
        p3 = first.progress("session-1", "seg-1", 10, 20)
        self.assertEqual(p3["seq"], 3)
        e4 = second.ended("session-1", "seg-1", 20, 30)
        self.assertEqual(e4["seq"], 4)
        self.assertEqual(
            [event["seq"] for event in first.pending()],
            [1, 2, 3, 4],
        )

    def test_concurrent_threads_append_unique_sequences(self):
        setup = self.make_journal(
            id_factory=QueuedIds(["cc-0", "cc-end"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        setup.started("profile-1", "concurrent", "pack-1")

        barrier = threading.Barrier(3)
        results = []
        failures = []
        lock = threading.Lock()

        def worker(name, event_id):
            journal = ReadingJournal(
                self.path,
                id_factory=QueuedIds([event_id]),
                clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
            )
            try:
                barrier.wait(timeout=10)
                event = journal.progress("concurrent", "seg-1", 0, 10)
                with lock:
                    results.append(event)
            except BaseException as exc:  # pragma: no cover - failure path
                with lock:
                    failures.append(exc)
            finally:
                journal.close()

        threads = [
            threading.Thread(target=worker, args=(f"t{i}", f"cc-{i}"))
            for i in (1, 2)
        ]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10)
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(sorted(event["seq"] for event in results), [2, 3])
        self.assertEqual(
            sorted(event["event_id"] for event in results),
            ["cc-1", "cc-2"],
        )

        pending = setup.pending()
        self.assertEqual([event["seq"] for event in pending], [1, 2, 3])
        self.assertEqual(
            [event["event_id"] for event in pending][1:],
            [event["event_id"] for event in sorted(results, key=lambda e: e["seq"])],
        )

        ended = setup.ended("concurrent", "seg-1", 10, 20)
        self.assertEqual(ended["seq"], 4)

    def test_concurrent_started_allows_only_one_session_owner(self):
        barrier = threading.Barrier(3)
        successes = []
        errors = []
        lock = threading.Lock()

        def worker(index):
            journal = ReadingJournal(
                self.path,
                id_factory=QueuedIds([f"start-{index}"]),
                clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
            )
            try:
                barrier.wait(timeout=10)
                event = journal.started("profile-1", "same-session", "pack-1")
                with lock:
                    successes.append(event)
            except BaseException as exc:
                with lock:
                    errors.append(exc)
            finally:
                journal.close()

        threads = [
            threading.Thread(target=worker, args=(i,)) for i in (1, 2)
        ]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10)
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ReadingEventStateError)
        journal = self.make_journal(
            id_factory=CountingIds("after"),
            clock=lambda: datetime(2025, 1, 2, tzinfo=timezone.utc),
        )
        pending = journal.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["seq"], 1)
        self.assertEqual(journal.progress("same-session", "s", 0, 1)["seq"], 2)


class IsolationAndPendingTests(ReadingJournalTestCase):
    def test_profiles_and_sessions_isolated(self):
        ids = CountingIds("iso")
        journal = self.make_journal(
            id_factory=ids,
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        a1 = journal.started("profile-a", "session-a", "pack-a")
        b1 = journal.started("profile-b", "session-b", "pack-b")
        a2 = journal.started("profile-a", "session-a2", "pack-a2")
        self.assertEqual(a1["profile_id"], "profile-a")
        self.assertEqual(b1["profile_id"], "profile-b")
        self.assertEqual(a2["profile_id"], "profile-a")

        journal.progress("session-a", "seg-a", 0, 500)
        # session-b has its own effective_ms baseline.
        journal.progress("session-b", "seg-b", 0, 5)
        journal.progress("session-a2", "seg-a2", 0, 1)
        journal.ended("session-a", "seg-a", 10, 600)
        # Ending session-a does not end session-b or session-a2.
        b_end = journal.ended("session-b", "seg-b", 10, 50)
        a2_q = journal.question("session-a2")
        self.assertEqual(b_end["profile_id"], "profile-b")
        self.assertEqual(a2_q["profile_id"], "profile-a")
        self.assertEqual(a2_q["session_id"], "session-a2")

        # Restarting an existing session id under another profile conflicts.
        with self.assertRaises(ReadingEventStateError):
            journal.started("profile-b", "session-a", "pack-b")
        # Still ended for session-a.
        with self.assertRaises(ReadingEventStateError):
            journal.question("session-a")

        pending = journal.pending()
        self.assertEqual(
            [event["session_id"] for event in pending],
            [
                "session-a",
                "session-b",
                "session-a2",
                "session-a",
                "session-b",
                "session-a2",
                "session-a",
                "session-b",
                "session-a2",
            ],
        )
        self.assertEqual(
            [event["seq"] for event in pending],
            [1, 1, 1, 2, 2, 2, 3, 3, 3],
        )
        self.assertEqual(
            [event["event_id"] for event in pending],
            [f"iso-{index}" for index in range(1, 10)],
        )

    def test_pending_order_limit_and_fresh_dicts(self):
        ids = CountingIds("p")
        journal = self.make_journal(
            id_factory=ids,
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        journal.started("profile-1", "session-1", "pack-1")
        journal.started("profile-1", "session-2", "pack-2")
        journal.progress("session-1", "seg-1", 10, 20)
        journal.progress("session-2", "seg-1", 30, 40)

        all_events = journal.pending()
        self.assertEqual(
            [event["event_id"] for event in all_events],
            ["p-1", "p-2", "p-3", "p-4"],
        )
        self.assertEqual(
            [event["event_id"] for event in journal.pending(limit=2)],
            ["p-1", "p-2"],
        )
        self.assertEqual(journal.pending(limit=0), [])

        first_read = journal.pending()
        first_read[2]["payload"]["offset_ms"] = 999999
        first_read[2]["session_id"] = "mutated"
        first_read[0]["payload"]["pack_id"] = "mutated"
        first_read.clear()
        second_read = journal.pending()
        self.assertEqual(
            [event["event_id"] for event in second_read],
            ["p-1", "p-2", "p-3", "p-4"],
        )
        self.assertEqual(second_read[2]["payload"]["offset_ms"], 10)
        self.assertEqual(second_read[2]["session_id"], "session-1")
        self.assertEqual(second_read[0]["payload"]["pack_id"], "pack-1")
        self.assertIsNot(second_read[0], journal.pending()[0])
        self.assertIsNot(
            second_read[0]["payload"], journal.pending()[0]["payload"]
        )

        # Default pending limit is 100, ordered by insertion.
        more = self.make_journal(
            path=os.path.join(self.temp_dir, "many.sqlite3"),
            id_factory=CountingIds("m"),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        more.started("profile-1", "many", "pack-1")
        for step in range(1, 101):
            more.progress("many", "seg-1", step, step)
        self.assertEqual(len(more.pending()), 100)
        self.assertEqual(len(more.pending(limit=101)), 101)
        self.assertEqual(
            [event["event_id"] for event in more.pending(limit=100)],
            [f"m-{index}" for index in range(1, 101)],
        )
        first_id = more.pending(limit=1)[0]["event_id"]
        self.assertTrue(more.acknowledge(first_id))
        self.assertEqual(
            more.pending(limit=1)[0]["event_id"],
            "m-2",
        )

    def test_accepts_pathlike_and_context_manager(self):
        path = Path(self.temp_dir) / "pathlike.sqlite3"
        with ReadingJournal(
            path,
            id_factory=QueuedIds(["pl-1"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        ) as journal:
            event = journal.started("profile-1", "session-1", "pack-1")
            self.assertEqual(event["event_id"], "pl-1")
        reopened = self.make_journal(
            path=path,
            id_factory=QueuedIds(["pl-2"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        self.assertEqual(
            reopened.progress("session-1", "seg-1", 0, 1)["event_id"], "pl-2"
        )


class CoexistenceTests(ReadingJournalTestCase):
    def test_progress_store_and_journal_preserve_both_schemas_and_data(self):
        checkpoint = {
            "child_id": "child-1",
            "book_id": "book-1",
            "edition_id": "edition-1",
            "session_id": "progress-session",
            "segment_id": "progress-seg",
            "offset_ms": 100,
        }
        progress_event = {
            "event_id": "progress-e1",
            "session_id": "progress-session",
            "seq": 1,
            "payload": {"offset_ms": 100},
        }
        store = ProgressStore(self.path)
        self.addCleanup(store.close)
        store.save(checkpoint, progress_event)

        journal = self.make_journal(
            id_factory=QueuedIds(["journal-1", "journal-2"]),
            clock=lambda: datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        started = journal.started("profile-1", "journal-session", "pack-1")
        progressed = journal.progress("journal-session", "seg-1", 10, 20)
        store.close()
        journal.close()

        connection = sqlite3.connect(self.path)
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            indexes = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
        finally:
            connection.close()
        self.assertTrue(
            {"checkpoints", "events", "reading_event_journal"} <= tables
        )
        self.assertTrue(
            {
                "idx_events_pending",
                "idx_reading_event_journal_pending",
                "idx_reading_event_journal_session",
            }
            <= indexes
        )
        self.assertNotIn("idx_journal_pending", indexes)
        self.assertNotIn("idx_journal_session", indexes)

        reopened_store = ProgressStore(self.path)
        self.addCleanup(reopened_store.close)
        reopened_journal = self.make_journal(
            id_factory=QueuedIds(["journal-3"]),
            clock=lambda: datetime(2025, 1, 1, 0, 0, 5, tzinfo=timezone.utc),
        )

        self.assertEqual(
            reopened_store.get_checkpoint(
                "child-1", "book-1", "edition-1"
            ),
            checkpoint,
        )
        self.assertEqual(
            reopened_store.pending_events(),
            [
                {
                    "event_id": "progress-e1",
                    "session_id": "progress-session",
                    "seq": 1,
                    "payload": {"offset_ms": 100},
                }
            ],
        )
        self.assertEqual(reopened_journal.pending(), [started, progressed])

        # Both stores remain usable in the shared file after reopen.
        reopened_store.save(
            {**checkpoint, "offset_ms": 200},
            {
                "event_id": "progress-e2",
                "session_id": "progress-session",
                "seq": 2,
                "payload": {"offset_ms": 200},
            },
        )
        resumed = reopened_journal.question("journal-session")
        self.assertEqual(resumed["event_id"], "journal-3")
        self.assertEqual(resumed["seq"], 3)
        self.assertEqual(
            reopened_store.get_checkpoint(
                "child-1", "book-1", "edition-1"
            )["offset_ms"],
            200,
        )
        self.assertEqual(
            [event["event_id"] for event in reopened_store.pending_events()],
            ["progress-e1", "progress-e2"],
        )
        self.assertEqual(
            [event["event_id"] for event in reopened_journal.pending()],
            ["journal-1", "journal-2", "journal-3"],
        )


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
