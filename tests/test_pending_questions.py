"""Tests for R03-01 local pending-question persistence."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from device.reader.dialogue.pending_questions import (  # noqa: E402
    InvalidPendingQuestionError,
    PendingQuestionConflictError,
    PendingQuestionNotFoundError,
    PendingQuestionStore,
    STATUS_CONFIRMED,
    STATUS_PENDING,
)
from device.reader.dialogue import pending_questions
from device.reader.dialogue.pending_questions import GrantBoundPendingStore


class PendingQuestionStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db_path = str(Path(self._tmp.name) / "pending_questions.sqlite3")
        self.store = PendingQuestionStore(self.db_path)
        self.addCleanup(self.store.close)

    def _enqueue(self, store=None, **overrides):
        values = {
            "event_id": "evt-1",
            "child_id": "child-1",
            "book_id": "book-1",
            "edition_id": "edition-1",
            "segment_id": "segment-1",
            "question": "Why do leaves change color?",
        }
        values.update(overrides)
        target = self.store if store is None else store
        return target.enqueue(**values)

    def _scope(self, **overrides):
        scope = {
            "child_id": "child-1",
            "book_id": "book-1",
            "edition_id": "edition-1",
            "segment_id": "segment-1",
        }
        scope.update(overrides)
        return scope

    def _reopen(self):
        reopened = PendingQuestionStore(self.db_path)
        self.addCleanup(reopened.close)
        return reopened

    def _execute_sql(self, sql):
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute(sql)
            connection.commit()
        finally:
            connection.close()

    def test_family_context_survives_legacy_schema_upgrade_and_conflicts(self):
        legacy = str(Path(self._tmp.name) / "legacy.sqlite3")
        with sqlite3.connect(legacy) as db:
            db.execute(pending_questions._CREATE_TABLE_SQL)
            db.execute("CREATE TABLE pending_question_upload_contexts "
                       "(event_id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, pack_id TEXT NOT NULL, assignment_id TEXT)")
            db.execute("INSERT INTO pending_questions VALUES (?,?,?,?,?,?,?,?,?)",
                       ("old", "child", "book", "edition", "segment", "question", "pending", "time", None))
            db.execute("INSERT INTO pending_question_upload_contexts VALUES (?,?,?,?)",
                       ("old", "profile", "pack", "assignment"))
        db.close()
        store = PendingQuestionStore(legacy)
        self.addCleanup(store.close)
        self.assertEqual(store.get_upload_context("old")["assignment_id"], "assignment")
        context = {"profile_id": "profile", "pack_id": "pack", "family_delivery_id": "delivery"}
        self._enqueue(store=store, upload_context=context)
        self.assertEqual(store.get_upload_context("evt-1")["family_delivery_id"], "delivery")
        with self.assertRaises(PendingQuestionConflictError):
            self._enqueue(store=store, upload_context={"profile_id": "profile", "pack_id": "pack"})
        with self.assertRaises(InvalidPendingQuestionError):
            self._enqueue(store=store, event_id="bad", upload_context=dict(context, assignment_id="class"))
        store.close()
        reopened = PendingQuestionStore(legacy)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.get_upload_context("evt-1")["family_delivery_id"], "delivery")

    def test_local_grant_is_immutable_for_a_pending_event(self):
        context = {"profile_id": "profile", "pack_id": "pack"}
        bound = GrantBoundPendingStore(self.store, "grant-a")
        self._enqueue(store=bound, upload_context=context)
        self.assertEqual(self.store.get_upload_context("evt-1")["local_grant_id"], "grant-a")
        with self.assertRaises(PendingQuestionConflictError):
            self._enqueue(store=GrantBoundPendingStore(self.store, "grant-b"), upload_context=context)

    # ------------------------------------------------------------ basic flows
    def test_enqueue_and_list_pending_round_trip(self):
        question = self._enqueue(question="  Why is the sky blue?  ")

        self.assertEqual(question.event_id, "evt-1")
        self.assertEqual(question.child_id, "child-1")
        self.assertEqual(question.book_id, "book-1")
        self.assertEqual(question.edition_id, "edition-1")
        self.assertEqual(question.segment_id, "segment-1")
        self.assertEqual(question.question, "  Why is the sky blue?  ")
        self.assertEqual(question.status, STATUS_PENDING)
        self.assertTrue(question.is_pending)
        self.assertFalse(question.is_confirmed)
        self.assertIsNone(question.confirmed_at)
        self.assertTrue(question.created_at)
        self.assertEqual(
            self.store.list_pending(**self._scope()),
            [question],
        )

    def test_enqueue_is_idempotent_for_identical_content(self):
        first = self._enqueue()
        second = self._enqueue()

        self.assertEqual(second, first)
        self.assertEqual(len(self.store.list_pending(**self._scope())), 1)
        self.assertEqual(self.store.get(first.event_id), first)

    def test_enqueue_conflicts_when_event_id_is_reused_with_other_content(self):
        original = self._enqueue()
        variants = {
            "child_id": "child-2",
            "book_id": "book-2",
            "edition_id": "edition-2",
            "segment_id": "segment-2",
            "question": "A different question?",
        }

        for field, changed_value in variants.items():
            with self.subTest(field=field):
                with self.assertRaises(PendingQuestionConflictError) as caught:
                    self._enqueue(**{field: changed_value})
                self.assertEqual(caught.exception.event_id, original.event_id)

        self.assertEqual(self.store.get(original.event_id), original)
        self.assertEqual(self.store.list_pending(**self._scope()), [original])
        self.assertEqual(
            self.store.list_pending(**self._scope(child_id="child-2")),
            [],
        )

    # ----------------------------------------------------------- scoping/order
    def test_list_pending_is_identity_scoped_and_fifo(self):
        first = self._enqueue(event_id="evt-a")
        second = self._enqueue(event_id="evt-b")
        child_two = self._enqueue(event_id="evt-child-2", child_id="child-2")
        other_book = self._enqueue(event_id="evt-book-2", book_id="book-2")
        other_edition = self._enqueue(
            event_id="evt-edition-2", edition_id="edition-2"
        )
        other_segment = self._enqueue(
            event_id="evt-segment-2", segment_id="segment-2"
        )

        self.assertEqual(
            [item.event_id for item in self.store.list_pending(**self._scope())],
            [first.event_id, second.event_id],
        )
        self.assertEqual(
            [item.event_id for item in self.store.list_pending(**self._scope(child_id="child-2"))],
            [child_two.event_id],
        )
        self.assertEqual(
            [item.event_id for item in self.store.list_pending(**self._scope(book_id="book-2"))],
            [other_book.event_id],
        )
        self.assertEqual(
            [item.event_id for item in self.store.list_pending(**self._scope(edition_id="edition-2"))],
            [other_edition.event_id],
        )
        self.assertEqual(
            [item.event_id for item in self.store.list_pending(**self._scope(segment_id="segment-2"))],
            [other_segment.event_id],
        )

        self.assertTrue(self.store.confirm(first.event_id))
        self.assertEqual(
            [item.event_id for item in self.store.list_pending(**self._scope())],
            [second.event_id],
        )

    # ------------------------------------------------------------- confirmation
    def test_confirm_by_id_is_idempotent_and_removes_from_pending(self):
        question = self._enqueue()

        self.assertTrue(self.store.confirm(question.event_id))
        confirmed = self.store.get(question.event_id)
        self.assertEqual(confirmed.status, STATUS_CONFIRMED)
        self.assertTrue(confirmed.is_confirmed)
        self.assertIsNotNone(confirmed.confirmed_at)
        first_confirmed_at = confirmed.confirmed_at
        self.assertEqual(self.store.list_pending(**self._scope()), [])

        self.assertFalse(self.store.confirm(question.event_id))
        self.assertFalse(self.store.confirm(question.event_id))
        reconfirmed = self.store.get(question.event_id)
        self.assertEqual(reconfirmed, confirmed)
        self.assertEqual(reconfirmed.confirmed_at, first_confirmed_at)

    def test_confirm_unknown_id_fails_without_side_effects(self):
        question = self._enqueue()

        with self.assertRaises(PendingQuestionNotFoundError) as caught:
            self.store.confirm("missing-event")

        self.assertEqual(caught.exception.event_id, "missing-event")
        self.assertEqual(self.store.list_pending(**self._scope()), [question])
        self.assertEqual(self.store.get(question.event_id), question)

    def test_confirmed_question_cannot_be_resurrected_by_resubmission(self):
        question = self._enqueue()
        self.assertTrue(self.store.confirm(question.event_id))
        confirmed = self.store.get(question.event_id)

        resubmitted = self._enqueue()
        self.assertEqual(resubmitted.status, STATUS_CONFIRMED)
        self.assertEqual(resubmitted, confirmed)
        self.assertEqual(self.store.list_pending(**self._scope()), [])

        with self.assertRaises(PendingQuestionConflictError):
            self._enqueue(question="Conflicting text for a confirmed event")
        self.assertEqual(self.store.get(question.event_id), confirmed)
        self.assertEqual(self.store.list_pending(**self._scope()), [])
        self.assertFalse(self.store.confirm(question.event_id))

    # -------------------------------------------------------- reopen persistence
    def test_reopen_preserves_pending_and_confirmed_state(self):
        pending_one = self._enqueue(event_id="evt-pending-1")
        pending_two = self._enqueue(event_id="evt-pending-2")
        to_confirm = self._enqueue(event_id="evt-confirmed")
        self.assertTrue(self.store.confirm(to_confirm.event_id))
        confirmed = self.store.get(to_confirm.event_id)
        self.store.close()

        reopened = self._reopen()
        self.assertEqual(
            reopened.get(to_confirm.event_id),
            confirmed,
        )
        self.assertEqual(
            [item.event_id for item in reopened.list_pending(**self._scope())],
            [pending_one.event_id, pending_two.event_id],
        )
        self.assertFalse(reopened.confirm(to_confirm.event_id))
        resubmitted = self._enqueue(store=reopened, event_id=to_confirm.event_id)
        self.assertEqual(resubmitted.status, STATUS_CONFIRMED)
        self.assertEqual(
            [item.event_id for item in reopened.list_pending(**self._scope())],
            [pending_one.event_id, pending_two.event_id],
        )

        self.assertTrue(reopened.confirm(pending_one.event_id))
        reopened.close()

        reopened_again = self._reopen()
        self.assertEqual(
            [item.event_id for item in reopened_again.list_pending(**self._scope())],
            [pending_two.event_id],
        )
        self.assertEqual(
            reopened_again.get(pending_one.event_id).status,
            STATUS_CONFIRMED,
        )
        self.assertEqual(
            reopened_again.get(to_confirm.event_id),
            confirmed,
        )
        self.assertFalse(reopened_again.confirm(pending_one.event_id))
        self.assertFalse(reopened_again.confirm(to_confirm.event_id))

    # --------------------------------------------------------------- validation
    def test_invalid_inputs_are_rejected_without_writing(self):
        invalid_values = [None, 42, b"bytes", "", "   ", "\t\n"]
        fields = [
            "event_id",
            "child_id",
            "book_id",
            "edition_id",
            "segment_id",
            "question",
        ]

        for field in fields:
            for invalid in invalid_values:
                with self.subTest(field=field, invalid=invalid):
                    with self.assertRaises(InvalidPendingQuestionError):
                        self._enqueue(**{field: invalid})

        for field in ("child_id", "book_id", "edition_id", "segment_id"):
            for invalid in invalid_values:
                with self.subTest(scope_field=field, invalid=invalid):
                    with self.assertRaises(InvalidPendingQuestionError):
                        self.store.list_pending(**self._scope(**{field: invalid}))

        for invalid in invalid_values:
            with self.subTest(confirm_event_id=invalid):
                with self.assertRaises(InvalidPendingQuestionError):
                    self.store.confirm(invalid)
            with self.subTest(get_event_id=invalid):
                with self.assertRaises(InvalidPendingQuestionError):
                    self.store.get(invalid)

        with self.assertRaises(TypeError):
            self.store.enqueue(
                event_id="evt-missing",
                child_id="child-1",
                book_id="book-1",
                edition_id="edition-1",
                segment_id="segment-1",
            )
        with self.assertRaises(TypeError):
            self.store.list_pending("child-1", "book-1", "edition-1")

        self.assertEqual(self.store.list_pending(**self._scope()), [])
        connection = sqlite3.connect(self.db_path)
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM pending_questions"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 0)

        stored = self._enqueue(event_id="evt-after-invalid")
        self.assertEqual(
            self.store.list_pending(**self._scope()),
            [stored],
        )

    # ---------------------------------------------------- transaction atomicity
    def test_failed_writes_roll_back_completely(self):
        self._execute_sql(
            """
            CREATE TRIGGER fail_pending_insert
            BEFORE INSERT ON pending_questions
            WHEN NEW.event_id = 'evt-insert-fail'
            BEGIN
                SELECT RAISE(ABORT, 'forced insert failure');
            END
            """
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self._enqueue(event_id="evt-insert-fail")

        self.assertIsNone(self.store.get("evt-insert-fail"))
        self.assertEqual(self.store.list_pending(**self._scope()), [])

        stored = self._enqueue(event_id="evt-confirm-fail")
        self._execute_sql(
            """
            CREATE TRIGGER fail_pending_confirm
            BEFORE UPDATE OF status, confirmed_at ON pending_questions
            WHEN OLD.event_id = 'evt-confirm-fail'
            BEGIN
                SELECT RAISE(ABORT, 'forced confirm failure');
            END
            """
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.store.confirm("evt-confirm-fail")

        self.assertEqual(self.store.get("evt-confirm-fail"), stored)
        self.assertEqual(
            self.store.list_pending(**self._scope()),
            [stored],
        )

        self._execute_sql("DROP TRIGGER fail_pending_confirm")
        self.assertTrue(self.store.confirm("evt-confirm-fail"))
        self.assertEqual(
            self.store.get("evt-confirm-fail").status,
            STATUS_CONFIRMED,
        )

    # ------------------------------------------------------------------ storage
    def test_schema_stores_only_question_data_and_status_metadata(self):
        connection = sqlite3.connect(self.db_path)
        try:
            columns = [
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(pending_questions)"
                ).fetchall()
            ]
        finally:
            connection.close()

        self.assertEqual(
            columns,
            [
                "event_id",
                "child_id",
                "book_id",
                "edition_id",
                "segment_id",
                "question",
                "status",
                "created_at",
                "confirmed_at",
            ],
        )
        self.assertFalse(any("audio" in column.lower() for column in columns))


if __name__ == "__main__":
    unittest.main()
