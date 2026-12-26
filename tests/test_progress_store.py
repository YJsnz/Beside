"""SYNC-01 tests for the SQLite-backed ProgressStore.

Run from the repository root with either::

    python -m unittest discover -s tests -v
    python tests/test_progress_store.py -v

Only the standard library and real temporary SQLite files are used.
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.storage.progress import (  # noqa: E402
    ConflictError,
    ProgressConflictError,
    ProgressStore,
    ProgressValidationError,
    ValidationError,
)


def make_checkpoint(**overrides):
    value = {
        "child_id": "child-1",
        "book_id": "book-1",
        "edition_id": "edition-1",
        "session_id": "session-1",
        "segment_id": "segment-1",
        "offset_ms": 1000,
    }
    value.update(overrides)
    return value


def make_event(**overrides):
    value = {
        "event_id": "event-1",
        "session_id": "session-1",
        "seq": 1,
        "payload": {"segment_id": "segment-1", "offset_ms": 1000},
    }
    value.update(overrides)
    return value


class ProgressStoreTests(unittest.TestCase):
    def setUp(self):
        # Use a real temporary file (not an in-memory database).  Creating the
        # file beside the test keeps it on a writable filesystem even when the
        # process-wide TEMP directory is restricted; cleanup removes it.
        test_dir = Path(__file__).resolve().parent
        fd, self.db_path = tempfile.mkstemp(
            prefix="progress_test_", suffix=".sqlite3", dir=str(test_dir)
        )
        os.close(fd)
        self.addCleanup(self._remove_database, self.db_path)
        self.store = ProgressStore(self.db_path)
        self.addCleanup(self.store.close)

    @staticmethod
    def _remove_database(db_path):
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                os.remove(db_path + suffix)
            except FileNotFoundError:
                pass

    def open_store(self, path=None):
        store = ProgressStore(self.db_path if path is None else path)
        self.addCleanup(store.close)
        return store

    def save_for(self, event_id, session_id, seq, offset_ms):
        checkpoint = make_checkpoint(
            session_id=session_id,
            segment_id=f"segment-{seq}",
            offset_ms=offset_ms,
        )
        event = make_event(
            event_id=event_id,
            session_id=session_id,
            seq=seq,
            payload={"event": event_id, "offset_ms": offset_ms},
        )
        self.store.save(checkpoint, event)
        return checkpoint, event

    # ------------------------------------------------------------------
    # Basic persistence and lookup
    # ------------------------------------------------------------------
    def test_save_and_read_checkpoint_round_trip(self):
        checkpoint = make_checkpoint(
            child_id="child-42",
            book_id="book-7",
            edition_id="edition-3",
            session_id="session-a",
            segment_id="chapter-4-part-2",
            offset_ms=0,
        )
        event = make_event(
            event_id="evt-1",
            session_id="session-a",
            seq=1,
            payload={"chapter": 4, "offset_ms": 0, "finished": False},
        )

        self.store.save(checkpoint, event)

        self.assertEqual(
            self.store.get_checkpoint("child-42", "book-7", "edition-3"),
            checkpoint,
        )
        self.assertEqual(
            self.store.read_checkpoint("child-42", "book-7", "edition-3"),
            checkpoint,
        )
        self.assertEqual(
            self.store.load_checkpoint("child-42", "book-7", "edition-3"),
            checkpoint,
        )
        self.assertIsNone(
            self.store.get_checkpoint("child-unknown", "book-7", "edition-3")
        )
        pending = self.store.pending_events()
        self.assertEqual(pending, [event])

    def test_checkpoints_are_isolated_by_child_book_and_edition(self):
        keys = [
            ("child-1", "book-1", "edition-1"),
            ("child-2", "book-1", "edition-1"),
            ("child-1", "book-2", "edition-1"),
            ("child-1", "book-1", "edition-2"),
        ]
        saved = {}
        for index, (child_id, book_id, edition_id) in enumerate(keys, start=1):
            checkpoint = make_checkpoint(
                child_id=child_id,
                book_id=book_id,
                edition_id=edition_id,
                session_id="session-1",
                segment_id=f"segment-{index}",
                offset_ms=index * 100,
            )
            event = make_event(
                event_id=f"event-{index}",
                session_id="session-1",
                seq=index,
                payload={"key": [child_id, book_id, edition_id]},
            )
            self.store.save(checkpoint, event)
            saved[(child_id, book_id, edition_id)] = checkpoint

        for key, expected in saved.items():
            with self.subTest(key=key):
                self.assertEqual(self.store.get_checkpoint(*key), expected)

        # Updating one key must not touch any of the other three checkpoints.
        changed_key = ("child-1", "book-1", "edition-1")
        changed_checkpoint = make_checkpoint(
            child_id=changed_key[0],
            book_id=changed_key[1],
            edition_id=changed_key[2],
            session_id="session-1",
            segment_id="segment-new",
            offset_ms=4321,
        )
        self.store.save(
            changed_checkpoint,
            make_event(
                event_id="event-update",
                session_id="session-1",
                seq=10,
                payload={"updated": True},
            ),
        )
        for key, expected in saved.items():
            with self.subTest(key=key, after_update=True):
                if key == changed_key:
                    self.assertEqual(self.store.get_checkpoint(*key), changed_checkpoint)
                else:
                    self.assertEqual(self.store.get_checkpoint(*key), expected)

    # ------------------------------------------------------------------
    # Payload snapshots and idempotency
    # ------------------------------------------------------------------
    def test_payload_is_an_immutable_json_snapshot(self):
        payload = {
            "chapter": "chapter-1",
            "marks": [1, 2],
            "nested": {"ok": True, "note": None},
        }
        expected = {
            "chapter": "chapter-1",
            "marks": [1, 2],
            "nested": {"ok": True, "note": None},
        }
        self.store.save(make_checkpoint(), make_event(payload=payload))

        # Mutating the caller's original payload after save has no effect.
        payload["marks"].append(3)
        payload["nested"]["ok"] = False
        first_read = self.store.pending_events()
        self.assertEqual(first_read[0]["payload"], expected)

        # Mutating a returned payload also cannot alter stored state.
        first_read[0]["payload"]["marks"].append(99)
        first_read[0]["payload"]["nested"]["ok"] = False
        second_read = self.store.pending_events()
        self.assertEqual(second_read[0]["payload"], expected)
        self.assertIsNot(second_read[0]["payload"], first_read[0]["payload"])

    def test_idempotent_replay_does_not_revert_newer_progress(self):
        cp1 = make_checkpoint(segment_id="segment-1", offset_ms=100)
        ev1 = make_event(
            event_id="event-1",
            seq=1,
            payload={"segment": 1, "offset_ms": 100},
        )
        cp2 = make_checkpoint(segment_id="segment-2", offset_ms=900)
        ev2 = make_event(
            event_id="event-2",
            seq=2,
            payload={"segment": 2, "offset_ms": 900},
        )

        self.store.save(cp1, ev1)
        self.store.save(cp2, ev2)
        pending_before = self.store.pending_events()

        # Replaying the old event with its old checkpoint is a complete no-op.
        self.store.save(cp1, ev1)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(self.store.pending_events(), pending_before)

        # Replaying the current event is also a no-op rather than a duplicate.
        self.store.save(cp2, ev2)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-1", "event-2"],
        )

    def test_same_payload_with_different_key_order_is_idempotent(self):
        checkpoint = make_checkpoint(offset_ms=300)
        event = make_event(
            event_id="event-ordered",
            seq=1,
            payload={"a": 1, "b": {"x": [1, 2], "y": None}},
        )
        self.store.save(checkpoint, event)
        self.store.save(
            checkpoint,
            make_event(
                event_id="event-ordered",
                seq=1,
                payload={"b": {"y": None, "x": [1, 2]}, "a": 1},
            ),
        )

        pending = self.store.pending_events()
        self.assertEqual(len(pending), 1)
        self.assertEqual(
            pending[0]["payload"], {"a": 1, "b": {"x": [1, 2], "y": None}}
        )
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"),
            checkpoint,
        )

    # ------------------------------------------------------------------
    # Ordering, acknowledgement and session isolation
    # ------------------------------------------------------------------
    def test_pending_events_are_ordered_and_ack_is_explicit(self):
        # Save out of order across two sessions; seq is scoped to its session.
        self.save_for("e-s2-2", "session-2", 2, 220)
        self.save_for("e-s1-3", "session-1", 3, 130)
        self.save_for("e-s2-1", "session-2", 1, 210)
        self.save_for("e-s1-1", "session-1", 1, 110)
        self.save_for("e-s1-2", "session-1", 2, 120)

        pending = self.store.pending_events()
        self.assertEqual(
            [item["event_id"] for item in pending],
            ["e-s1-1", "e-s1-2", "e-s1-3", "e-s2-1", "e-s2-2"],
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events("session-2")],
            ["e-s2-1", "e-s2-2"],
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.get_pending_events("session-1")],
            ["e-s1-1", "e-s1-2", "e-s1-3"],
        )

        checkpoint_before_ack = self.store.get_checkpoint(
            "child-1", "book-1", "edition-1"
        )
        self.assertTrue(self.store.ack("e-s1-2"))
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["e-s1-1", "e-s1-3", "e-s2-1", "e-s2-2"],
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events("session-1")],
            ["e-s1-1", "e-s1-3"],
        )
        # Acknowledging is idempotent and does not change progress.
        self.assertTrue(self.store.ack("e-s1-2"))
        self.assertFalse(self.store.ack("event-does-not-exist"))
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"),
            checkpoint_before_ack,
        )

        self.assertTrue(self.store.acknowledge("e-s2-1"))
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events("session-2")],
            ["e-s2-2"],
        )

    def test_sessions_are_isolated_including_sequence_numbers(self):
        cp_a = make_checkpoint(
            session_id="session-a", segment_id="segment-a", offset_ms=10
        )
        cp_b = make_checkpoint(
            session_id="session-b", segment_id="segment-b", offset_ms=20
        )
        ev_a = make_event(
            event_id="event-a", session_id="session-a", seq=1, payload={"which": "a"}
        )
        ev_b = make_event(
            event_id="event-b", session_id="session-b", seq=1, payload={"which": "b"}
        )

        # The same seq value is legal in two different sessions.
        self.store.save(cp_a, ev_a)
        self.store.save(cp_b, ev_b)
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-a", "event-b"],
        )
        self.assertEqual(
            self.store.pending_events("session-a"),
            [ev_a],
        )

        self.assertTrue(self.store.ack("event-a"))
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-b"],
        )
        # Ack in one session does not touch the checkpoint, even though the
        # latest saved checkpoint belongs to session-b.
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp_b
        )

    def test_mismatched_checkpoint_and_event_session_is_rejected(self):
        checkpoint = make_checkpoint(session_id="session-a")
        event = make_event(event_id="event-mismatch", session_id="session-b")

        with self.assertRaises(ProgressValidationError) as raised:
            self.store.save(checkpoint, event)
        self.assertIsInstance(raised.exception, ValueError)
        self.assertIsNone(
            self.store.get_checkpoint("child-1", "book-1", "edition-1")
        )
        self.assertEqual(self.store.pending_events(), [])

    # ------------------------------------------------------------------
    # Conflicts
    # ------------------------------------------------------------------
    def test_conflicting_event_id_and_session_seq_are_rejected(self):
        cp1 = make_checkpoint(segment_id="segment-1", offset_ms=100)
        ev1 = make_event(event_id="event-1", seq=1, payload={"value": 1})
        cp2 = make_checkpoint(segment_id="segment-2", offset_ms=200)
        ev2 = make_event(event_id="event-2", seq=2, payload={"value": 2})
        self.store.save(cp1, ev1)
        self.store.save(cp2, ev2)
        pending_before = self.store.pending_events()
        conflicting_checkpoint = make_checkpoint(
            segment_id="segment-conflict", offset_ms=999
        )

        conflicts = [
            ("same id, different payload", make_event(
                event_id="event-1", seq=1, payload={"value": 999}
            )),
            ("same id, different seq", make_event(
                event_id="event-1", seq=3, payload={"value": 1}
            )),
            ("taken session seq", make_event(
                event_id="event-3", seq=1, payload={"value": 1}
            )),
            ("taken session seq 2", make_event(
                event_id="event-4", seq=2, payload={"value": 2}
            )),
        ]
        for label, conflicting_event in conflicts:
            with self.subTest(case=label):
                with self.assertRaises(ProgressConflictError) as raised:
                    self.store.save(conflicting_checkpoint, conflicting_event)
                self.assertIsInstance(raised.exception, ValueError)
                self.assertEqual(
                    self.store.get_checkpoint("child-1", "book-1", "edition-1"),
                    cp2,
                )
                self.assertEqual(self.store.pending_events(), pending_before)

        # Event id identity is global: it conflicts even when the new event
        # claims a different session and its matching checkpoint is supplied.
        ack_result = self.store.ack("event-1")
        self.assertTrue(ack_result)
        pending_after_ack = self.store.pending_events()
        cross_session_checkpoint = make_checkpoint(
            session_id="session-2", segment_id="segment-x", offset_ms=500
        )
        cross_session_event = make_event(
            event_id="event-1",
            session_id="session-2",
            seq=2,
            payload={"value": 1},
        )
        with self.assertRaises(ProgressConflictError):
            self.store.save(cross_session_checkpoint, cross_session_event)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(self.store.pending_events(), pending_after_ack)

        # Ack keeps dedup identity: neither an id conflict nor a seq conflict
        # becomes legal after acknowledgement.
        with self.assertRaises(ProgressConflictError):
            self.store.save(
                conflicting_checkpoint,
                make_event(event_id="event-1", seq=1, payload={"value": 999}),
            )
        with self.assertRaises(ProgressConflictError):
            self.store.save(
                conflicting_checkpoint,
                make_event(event_id="event-5", seq=1, payload={"value": 1}),
            )
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(self.store.pending_events(), pending_after_ack)

    # ------------------------------------------------------------------
    # Atomicity / rollback
    # ------------------------------------------------------------------
    def test_failed_event_write_rolls_back_existing_progress(self):
        cp1 = make_checkpoint(segment_id="segment-1", offset_ms=100)
        ev1 = make_event(event_id="event-1", seq=1, payload={"value": 1})
        cp2 = make_checkpoint(segment_id="segment-2", offset_ms=200)
        ev2 = make_event(event_id="event-2", seq=2, payload={"value": 2})
        self.store.save(cp1, ev1)

        with mock.patch.object(
            self.store, "_write_checkpoint", wraps=self.store._write_checkpoint
        ) as write_checkpoint, mock.patch.object(
            self.store,
            "_write_event",
            side_effect=RuntimeError("injected between progress and event writes"),
        ) as write_event:
            with self.assertRaisesRegex(RuntimeError, "injected"):
                self.store.save(cp2, ev2)
            # The progress write happened first and was then rolled back.
            self.assertEqual(write_checkpoint.call_count, 1)
            self.assertEqual(write_event.call_count, 1)

        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp1
        )
        self.assertEqual(self.store.pending_events(), [ev1])

        # The transaction left no half-written state behind; the same ids work.
        self.store.save(cp2, ev2)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-1", "event-2"],
        )

    def test_failed_event_write_rolls_back_new_progress(self):
        checkpoint = make_checkpoint(segment_id="segment-new", offset_ms=500)
        event = make_event(event_id="event-new", seq=1, payload={"value": "new"})

        with mock.patch.object(
            self.store, "_write_checkpoint", wraps=self.store._write_checkpoint
        ) as write_checkpoint, mock.patch.object(
            self.store,
            "_write_event",
            side_effect=RuntimeError("injected between progress and event writes"),
        ) as write_event:
            with self.assertRaisesRegex(RuntimeError, "injected"):
                self.store.save(checkpoint, event)
            self.assertEqual(write_checkpoint.call_count, 1)
            self.assertEqual(write_event.call_count, 1)

        self.assertIsNone(
            self.store.get_checkpoint("child-1", "book-1", "edition-1")
        )
        self.assertEqual(self.store.pending_events(), [])

        # Neither a checkpoint nor an event/dedup row survived the rollback.
        self.store.save(checkpoint, event)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"),
            checkpoint,
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-new"],
        )

    def test_sqlite_trigger_failure_between_writes_rolls_back(self):
        cp1 = make_checkpoint(segment_id="segment-1", offset_ms=100)
        ev1 = make_event(event_id="event-1", seq=1, payload={"value": 1})
        self.store.save(cp1, ev1)

        # Make SQLite itself abort the event INSERT after the checkpoint write.
        raw = sqlite3.connect(self.db_path)
        try:
            raw.execute(
                """
                CREATE TRIGGER fail_blocked_event
                BEFORE INSERT ON events
                WHEN NEW.event_id = 'event-blocked'
                BEGIN
                    SELECT RAISE(ABORT, 'injected event insert failure');
                END;
                """
            )
            raw.commit()
        finally:
            raw.close()

        cp2 = make_checkpoint(segment_id="segment-2", offset_ms=200)
        blocked_event = make_event(
            event_id="event-blocked", seq=2, payload={"value": 2}
        )
        with self.assertRaises(sqlite3.DatabaseError):
            self.store.save(cp2, blocked_event)

        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp1
        )
        self.assertEqual(self.store.pending_events(), [ev1])

        # A different event can still advance the same checkpoint afterward.
        self.store.save(
            cp2,
            make_event(event_id="event-allowed", seq=2, payload={"value": 2}),
        )
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-1", "event-allowed"],
        )

    # ------------------------------------------------------------------
    # Reopen / restart persistence and post-ack dedup
    # ------------------------------------------------------------------
    def test_restart_persists_progress_ack_state_and_dedup_identity(self):
        cp1 = make_checkpoint(segment_id="segment-1", offset_ms=100)
        ev1 = make_event(event_id="event-1", seq=1, payload={"value": 1})
        cp2 = make_checkpoint(segment_id="segment-2", offset_ms=200)
        ev2 = make_event(event_id="event-2", seq=2, payload={"value": 2})

        store1 = self.open_store()
        store1.save(cp1, ev1)
        store1.save(cp2, ev2)
        self.assertTrue(store1.ack("event-1"))
        store1.close()

        store2 = self.open_store(Path(self.db_path))
        self.assertEqual(
            store2.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(
            [item["event_id"] for item in store2.pending_events()], ["event-2"]
        )

        # After restart, replaying an acked duplicate must not resurrect it or
        # revert the newer checkpoint.
        store2.save(cp1, ev1)
        self.assertEqual(
            store2.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(
            [item["event_id"] for item in store2.pending_events()], ["event-2"]
        )

        # Dedup rows survived restart and ack: the acked event's seq is still
        # reserved, so a new event cannot reuse it.
        with self.assertRaises(ProgressConflictError):
            store2.save(
                make_checkpoint(segment_id="segment-x", offset_ms=999),
                make_event(event_id="event-x", seq=1, payload={"value": 1}),
            )
        self.assertEqual(
            store2.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )

        cp3 = make_checkpoint(segment_id="segment-3", offset_ms=300)
        ev3 = make_event(event_id="event-3", seq=3, payload={"value": 3})
        store2.save(cp3, ev3)
        self.assertTrue(store2.ack("event-2"))
        store2.close()

        store3 = self.open_store()
        self.assertEqual(
            store3.get_checkpoint("child-1", "book-1", "edition-1"), cp3
        )
        self.assertEqual(
            [item["event_id"] for item in store3.pending_events()], ["event-3"]
        )

        # Unacked event id/seq dedup also survives the second restart.
        store3.save(cp3, ev3)
        self.assertEqual(
            [item["event_id"] for item in store3.pending_events()], ["event-3"]
        )
        self.assertEqual(
            store3.get_checkpoint("child-1", "book-1", "edition-1"), cp3
        )
        # The previously acked seq=2 remains occupied too.
        with self.assertRaises(ProgressConflictError):
            store3.save(
                make_checkpoint(segment_id="segment-y", offset_ms=999),
                make_event(event_id="event-y", seq=2, payload={"value": 2}),
            )

    # ------------------------------------------------------------------
    # Invalid data and strict validation
    # ------------------------------------------------------------------
    def test_exception_aliases_are_value_errors(self):
        self.assertIs(ValidationError, ProgressValidationError)
        self.assertIs(ConflictError, ProgressConflictError)
        self.assertTrue(issubclass(ProgressValidationError, ValueError))
        self.assertTrue(issubclass(ProgressConflictError, ValueError))

    def test_invalid_checkpoints_are_rejected_without_writes(self):
        base = make_checkpoint()
        missing_child = dict(base)
        missing_child.pop("child_id")
        missing_offset = dict(base)
        missing_offset.pop("offset_ms")

        invalid_checkpoints = [
            ("not a mapping", None),
            ("list instead of mapping", ["child-1", "book-1"]),
            ("missing child_id", missing_child),
            ("missing offset_ms", missing_offset),
            ("extra field", {**base, "unexpected": True}),
            ("empty child_id", make_checkpoint(child_id="")),
            ("whitespace book_id", make_checkpoint(book_id="   ")),
            ("non-string edition_id", make_checkpoint(edition_id=7)),
            ("empty session_id", make_checkpoint(session_id="")),
            ("empty segment_id", make_checkpoint(segment_id="")),
            ("negative offset_ms", make_checkpoint(offset_ms=-1)),
            ("oversized offset_ms", make_checkpoint(offset_ms=2**63)),
            ("bool offset_ms", make_checkpoint(offset_ms=True)),
            ("float offset_ms", make_checkpoint(offset_ms=1.0)),
            ("string offset_ms", make_checkpoint(offset_ms="10")),
            ("none offset_ms", make_checkpoint(offset_ms=None)),
        ]

        for label, invalid_checkpoint in invalid_checkpoints:
            with self.subTest(case=label):
                with self.assertRaises(ProgressValidationError):
                    self.store.save(invalid_checkpoint, make_event())
                self.assertIsNone(
                    self.store.get_checkpoint("child-1", "book-1", "edition-1")
                )
                self.assertEqual(self.store.pending_events(), [])

    def test_invalid_events_are_rejected_without_writes(self):
        base_event = make_event()
        missing_event_id = dict(base_event)
        missing_event_id.pop("event_id")
        missing_session = dict(base_event)
        missing_session.pop("session_id")
        missing_seq = dict(base_event)
        missing_seq.pop("seq")
        missing_payload = dict(base_event)
        missing_payload.pop("payload")

        cyclic_payload = []
        cyclic_payload.append(cyclic_payload)

        invalid_events = [
            ("not a mapping", None),
            ("list instead of mapping", ["event-1", "session-1", 1]),
            ("missing event_id", missing_event_id),
            ("missing session_id", missing_session),
            ("missing seq", missing_seq),
            ("missing payload", missing_payload),
            ("extra field", {**base_event, "unexpected": True}),
            ("empty event_id", make_event(event_id="")),
            ("non-string event_id", make_event(event_id=12)),
            ("empty session_id", make_event(session_id="")),
            ("zero seq", make_event(seq=0)),
            ("negative seq", make_event(seq=-1)),
            ("oversized seq", make_event(seq=2**63)),
            ("bool seq", make_event(seq=True)),
            ("float seq", make_event(seq=1.0)),
            ("string seq", make_event(seq="1")),
            ("none seq", make_event(seq=None)),
            ("set payload", make_event(payload={"not", "json"})),
            ("object payload", make_event(payload=object())),
            ("nan payload", make_event(payload=float("nan"))),
            ("inf payload", make_event(payload=float("inf"))),
            ("negative inf payload", make_event(payload=float("-inf"))),
            ("tuple payload", make_event(payload=(1, 2))),
            ("non-string payload key", make_event(payload={1: "value"})),
            ("cyclic payload", make_event(payload=cyclic_payload)),
            (
                "nested non-json payload",
                make_event(payload={"nested": [{"bad": {1, 2}}]}),
            ),
        ]

        for label, invalid_event in invalid_events:
            with self.subTest(case=label):
                with self.assertRaises(ProgressValidationError):
                    self.store.save(make_checkpoint(), invalid_event)
                self.assertIsNone(
                    self.store.get_checkpoint("child-1", "book-1", "edition-1")
                )
                self.assertEqual(self.store.pending_events(), [])

    def test_read_and_ack_validate_their_arguments(self):
        for bad_identifier in ("", "   ", None, 5):
            with self.subTest(identifier=bad_identifier):
                with self.assertRaises(ProgressValidationError):
                    self.store.get_checkpoint(bad_identifier, "book-1", "edition-1")
                with self.assertRaises(ProgressValidationError):
                    self.store.get_checkpoint("child-1", bad_identifier, "edition-1")
                with self.assertRaises(ProgressValidationError):
                    self.store.get_checkpoint("child-1", "book-1", bad_identifier)
                with self.assertRaises(ProgressValidationError):
                    self.store.ack(bad_identifier)

        for bad_session in ("", "   ", 5):
            with self.subTest(session=bad_session):
                with self.assertRaises(ProgressValidationError):
                    self.store.pending_events(session_id=bad_session)

        # Empty session list lookup is different from an invalid session id.
        self.assertEqual(self.store.pending_events("unknown-session"), [])
        self.assertFalse(self.store.ack("unknown-event"))


    # ------------------------------------------------------------------
    # Revision: canonical checkpoint identity and stale sequence rejection
    # ------------------------------------------------------------------
    def test_same_event_id_with_different_checkpoint_is_rejected(self):
        cp1 = make_checkpoint(segment_id="segment-1", offset_ms=100)
        ev1 = make_event(event_id="event-1", seq=1, payload={"value": 1})
        cp2 = make_checkpoint(segment_id="segment-2", offset_ms=200)
        ev2 = make_event(event_id="event-2", seq=2, payload={"value": 2})
        self.store.save(cp1, ev1)
        self.store.save(cp2, ev2)

        conflicting_checkpoints = [
            ("different segment", make_checkpoint(
                segment_id="segment-other", offset_ms=100
            )),
            ("different offset", make_checkpoint(
                segment_id="segment-1", offset_ms=101
            )),
            ("different child", make_checkpoint(
                child_id="child-2", segment_id="segment-1", offset_ms=100
            )),
            ("different book", make_checkpoint(
                book_id="book-2", segment_id="segment-1", offset_ms=100
            )),
            ("different edition", make_checkpoint(
                edition_id="edition-2", segment_id="segment-1", offset_ms=100
            )),
        ]
        for label, conflicting_checkpoint in conflicting_checkpoints:
            with self.subTest(case=label):
                with self.assertRaises(ProgressConflictError):
                    self.store.save(conflicting_checkpoint, ev1)
                self.assertEqual(
                    self.store.get_checkpoint("child-1", "book-1", "edition-1"),
                    cp2,
                )
                self.assertEqual(
                    [item["event_id"] for item in self.store.pending_events()],
                    ["event-1", "event-2"],
                )

        # Changing the checkpoint's session (and matching event session) is a
        # different checkpoint for the same event id as well.
        cp_session2 = make_checkpoint(
            session_id="session-2", segment_id="segment-1", offset_ms=100
        )
        ev_session2 = make_event(
            event_id="event-1",
            session_id="session-2",
            seq=1,
            payload={"value": 1},
        )
        with self.assertRaises(ProgressConflictError):
            self.store.save(cp_session2, ev_session2)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )

        # Even an invalid session pairing for an existing event id is reported
        # as the event identity conflict.
        with self.assertRaises(ProgressConflictError):
            self.store.save(cp_session2, ev1)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-1", "event-2"],
        )

        # Matching identity remains idempotent and never reverts newer state.
        self.store.save(cp1, ev1)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-1", "event-2"],
        )

    def test_conflicting_checkpoint_is_rejected_after_ack(self):
        cp1 = make_checkpoint(segment_id="segment-1", offset_ms=100)
        ev1 = make_event(event_id="event-1", seq=1, payload={"value": 1})
        cp2 = make_checkpoint(segment_id="segment-2", offset_ms=200)
        ev2 = make_event(event_id="event-2", seq=2, payload={"value": 2})
        self.store.save(cp1, ev1)
        self.store.save(cp2, ev2)
        self.assertTrue(self.store.ack("event-1"))
        pending_after_ack = self.store.pending_events()

        conflicting_checkpoint = make_checkpoint(
            segment_id="segment-conflict", offset_ms=999
        )
        with self.assertRaises(ProgressConflictError):
            self.store.save(conflicting_checkpoint, ev1)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(self.store.pending_events(), pending_after_ack)

        # Replaying the exact original (acked) event is still idempotent: it
        # neither resurrects the event nor reverts the newer checkpoint.
        self.store.save(cp1, ev1)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(self.store.pending_events(), pending_after_ack)

    def test_conflicting_checkpoint_identity_survives_restart(self):
        cp1 = make_checkpoint(segment_id="segment-1", offset_ms=100)
        ev1 = make_event(event_id="event-1", seq=1, payload={"value": 1})
        store1 = self.open_store()
        store1.save(cp1, ev1)
        self.assertTrue(store1.ack("event-1"))
        store1.close()

        store2 = self.open_store()
        with self.assertRaises(ProgressConflictError):
            store2.save(
                make_checkpoint(segment_id="segment-other", offset_ms=100),
                ev1,
            )
        self.assertEqual(
            store2.get_checkpoint("child-1", "book-1", "edition-1"), cp1
        )
        self.assertEqual(store2.pending_events(), [])

        # Canonical checkpoint comparison is independent of mapping key order.
        reordered_checkpoint = {
            key: cp1[key] for key in reversed(list(cp1.keys()))
        }
        store2.save(reordered_checkpoint, ev1)
        self.assertEqual(
            store2.get_checkpoint("child-1", "book-1", "edition-1"), cp1
        )
        self.assertEqual(store2.pending_events(), [])

    def test_stale_seq_for_same_session_is_rejected_and_rolls_back(self):
        cp2 = make_checkpoint(segment_id="segment-2", offset_ms=500)
        ev2 = make_event(event_id="event-2", seq=2, payload={"value": 2})
        self.store.save(cp2, ev2)

        stale_checkpoint = make_checkpoint(segment_id="segment-1", offset_ms=100)
        stale_event = make_event(event_id="event-1", seq=1, payload={"value": 1})
        with self.assertRaises(ProgressConflictError):
            self.store.save(stale_checkpoint, stale_event)

        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-2"],
        )
        raw = sqlite3.connect(self.db_path)
        try:
            event_rows = raw.execute(
                "SELECT event_id, seq FROM events ORDER BY seq"
            ).fetchall()
        finally:
            raw.close()
        self.assertEqual(event_rows, [("event-2", 2)])

        # Stale sequence protection still applies after the newer event is acked.
        self.assertTrue(self.store.ack("event-2"))
        with self.assertRaises(ProgressConflictError):
            self.store.save(stale_checkpoint, stale_event)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp2
        )
        self.assertEqual(self.store.pending_events(), [])

        # A later sequence still advances the checkpoint normally.
        cp3 = make_checkpoint(segment_id="segment-3", offset_ms=600)
        ev3 = make_event(event_id="event-3", seq=3, payload={"value": 3})
        self.store.save(cp3, ev3)
        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp3
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["event-3"],
        )

    def test_backward_page_navigation_with_increasing_seq_is_allowed(self):
        session_id = "session-navigation"
        cp1 = make_checkpoint(
            session_id=session_id, segment_id="chapter-5", offset_ms=5000
        )
        ev1 = make_event(
            event_id="nav-1",
            session_id=session_id,
            seq=1,
            payload={"chapter": 5, "offset_ms": 5000},
        )
        cp2 = make_checkpoint(
            session_id=session_id, segment_id="chapter-2", offset_ms=200
        )
        ev2 = make_event(
            event_id="nav-2",
            session_id=session_id,
            seq=2,
            payload={"chapter": 2, "offset_ms": 200},
        )
        cp3 = make_checkpoint(
            session_id=session_id, segment_id="chapter-1", offset_ms=0
        )
        ev3 = make_event(
            event_id="nav-3",
            session_id=session_id,
            seq=3,
            payload={"chapter": 1, "offset_ms": 0},
        )

        self.store.save(cp1, ev1)
        self.store.save(cp2, ev2)
        self.store.save(cp3, ev3)

        self.assertEqual(
            self.store.get_checkpoint("child-1", "book-1", "edition-1"), cp3
        )
        self.assertEqual(
            [item["event_id"] for item in self.store.pending_events()],
            ["nav-1", "nav-2", "nav-3"],
        )


if __name__ == "__main__":
    unittest.main()
