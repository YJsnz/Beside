"""unittest coverage for persisted pending-question upload contexts."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest

_WORKSPACE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _WORKSPACE_ROOT not in sys.path:
    sys.path.insert(0, _WORKSPACE_ROOT)

from device.reader.dialogue.pending_questions import (  # noqa: E402
    InvalidPendingQuestionError,
    PendingQuestionConflictError,
    PendingQuestionStore,
    STATUS_CONFIRMED,
    STATUS_PENDING,
)


_LEGACY_SCHEMA = """
CREATE TABLE IF NOT EXISTS pending_questions (
    event_id TEXT PRIMARY KEY NOT NULL,
    child_id TEXT NOT NULL,
    book_id TEXT NOT NULL,
    edition_id TEXT NOT NULL,
    segment_id TEXT NOT NULL,
    question TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'confirmed')),
    created_at TEXT NOT NULL,
    confirmed_at TEXT,
    CHECK (
        (status = 'pending' AND confirmed_at IS NULL)
        OR (status = 'confirmed' AND confirmed_at IS NOT NULL)
    )
)
"""

_SCOPE = {
    "child_id": "child-1",
    "book_id": "book-1",
    "edition_id": "edition-1",
    "segment_id": "segment-1",
}


def _load_question_sync_client():
    """Import the upload client, stubbing only a missing https_client module.

    The task snapshot may contain question_sync.py without its sibling
    ``device.reader.sync.https_client`` module.  The stub exists solely so the
    real QuestionSyncClient context-resolution logic can still be exercised
    without network access or any file change.
    """

    try:
        module = importlib.import_module(
            "device.reader.dialogue.question_sync"
        )
        return module.QuestionSyncClient
    except ImportError:
        pass

    stub = types.ModuleType("device.reader.sync.https_client")

    class _ReadingSyncError(Exception):
        pass

    stub.ReadingSyncError = _ReadingSyncError
    for name in (
        "ClientConfigurationError",
        "TokenError",
        "TokenProviderError",
        "InvalidTokenError",
        "NetworkError",
        "ResponseError",
        "ResponseValidationError",
        "ResponseTooLarge",
        "HttpStatusError",
        "AuthenticationError",
        "RedirectError",
        "RequestValidationError",
        "StorageError",
    ):
        setattr(stub, name, type(name, (_ReadingSyncError,), {}))

    stub.MAX_RESPONSE_BYTES = 1024 * 1024
    stub.MAX_RESPONSE_BODY_BYTES = 1024 * 1024
    stub.DEFAULT_TIMEOUT = 10
    stub.ENDPOINT_PATH = "/v1/events"

    class _ReadingHttpsClient:
        pass

    stub.ReadingHttpsClient = _ReadingHttpsClient

    def _unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate object key")
            result[key] = value
        return result

    def _reject_constant(value):
        raise ValueError(f"invalid JSON constant: {value}")

    stub._unique_object = _unique_object
    stub._reject_constant = _reject_constant

    parent_name = "device.reader.sync"
    try:
        parent = importlib.import_module(parent_name)
    except ImportError:
        parent = types.ModuleType(parent_name)
        parent.__path__ = []
        sys.modules[parent_name] = parent
    parent.https_client = stub
    sys.modules["device.reader.sync.https_client"] = stub
    sys.modules.pop("device.reader.dialogue.question_sync", None)

    module = importlib.import_module("device.reader.dialogue.question_sync")
    return module.QuestionSyncClient


class PendingQuestionContextStoreTests(unittest.TestCase):
    def _temp_dir(self) -> str:
        path = tempfile.mkdtemp(
            prefix="q04_context_",
            dir=os.path.dirname(os.path.abspath(__file__)),
        )
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def _db_path(self) -> str:
        return os.path.join(self._temp_dir(), "pending_questions.sqlite3")

    def test_context_survives_close_reopen_and_confirmation(self) -> None:
        path = self._db_path()
        upload_context = {
            "profile_id": "profile-1",
            "pack_id": "pack-1",
            "assignment_id": "assignment-1",
        }
        expected = {
            "child_id": "child-1",
            "book_id": "book-1",
            "edition_id": "edition-1",
            "segment_id": "segment-1",
            "profile_id": "profile-1",
            "pack_id": "pack-1",
            "assignment_id": "assignment-1",
        }

        with PendingQuestionStore(path) as store:
            created = store.enqueue(
                "event-reopen",
                question="Why is the sky blue?",
                upload_context=upload_context,
                **_SCOPE,
            )
            self.assertEqual(created.status, STATUS_PENDING)
            self.assertEqual(
                store.get_upload_context("event-reopen"), expected
            )

        with PendingQuestionStore(path) as reopened:
            self.assertEqual(
                reopened.get_upload_context("event-reopen"), expected
            )
            stored = reopened.get("event-reopen")
            self.assertIsNotNone(stored)
            self.assertEqual(stored.question, "Why is the sky blue?")
            self.assertTrue(reopened.confirm("event-reopen"))
            self.assertEqual(
                reopened.get_upload_context("event-reopen"), expected
            )

        with PendingQuestionStore(path) as reopened_again:
            stored = reopened_again.get("event-reopen")
            self.assertEqual(stored.status, STATUS_CONFIRMED)
            self.assertIsNotNone(stored.confirmed_at)
            self.assertEqual(
                reopened_again.get_upload_context("event-reopen"), expected
            )

    def test_legacy_database_without_context_table_is_supported(self) -> None:
        path = self._db_path()
        conn = sqlite3.connect(path)
        try:
            conn.execute(_LEGACY_SCHEMA)
            conn.execute(
                "INSERT INTO pending_questions ("
                "event_id, child_id, book_id, edition_id, segment_id, "
                "question, status, created_at, confirmed_at"
                ") VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, NULL)",
                (
                    "legacy-event",
                    "child-1",
                    "book-1",
                    "edition-1",
                    "segment-1",
                    "Legacy question?",
                    "2024-01-01T00:00:00+00:00",
                ),
            )
            conn.commit()
        finally:
            conn.close()

        with PendingQuestionStore(path) as store:
            legacy = store.get("legacy-event")
            self.assertIsNotNone(legacy)
            self.assertEqual(legacy.question, "Legacy question?")
            self.assertIsNone(store.get_upload_context("legacy-event"))
            self.assertEqual(
                [item.event_id for item in store.list_pending(**_SCOPE)],
                ["legacy-event"],
            )

            # Identical re-enqueue without context stays idempotent.
            again = store.enqueue(
                "legacy-event",
                question="Legacy question?",
                **_SCOPE,
            )
            self.assertEqual(again.event_id, "legacy-event")
            self.assertIsNone(store.get_upload_context("legacy-event"))

            # A new context must not be grafted onto a legacy record.
            with self.assertRaises(PendingQuestionConflictError):
                store.enqueue(
                    "legacy-event",
                    question="Legacy question?",
                    upload_context={
                        "profile_id": "profile-1",
                        "pack_id": "pack-1",
                    },
                    **_SCOPE,
                )
            self.assertIsNone(store.get_upload_context("legacy-event"))

            self.assertTrue(store.confirm("legacy-event"))
            self.assertIsNone(store.get_upload_context("legacy-event"))

            # New records still gain contexts in the migrated database.
            store.enqueue(
                "new-event",
                question="A brand new question?",
                upload_context={
                    "profile_id": "profile-2",
                    "pack_id": "pack-2",
                },
                **_SCOPE,
            )
            self.assertEqual(
                store.get_upload_context("new-event"),
                {
                    **_SCOPE,
                    "profile_id": "profile-2",
                    "pack_id": "pack-2",
                    "assignment_id": None,
                },
            )

    def test_idempotent_enqueue_and_conflicts(self) -> None:
        path = self._db_path()
        context = {
            "profile_id": "profile-1",
            "pack_id": "pack-1",
            "assignment_id": "assignment-1",
        }
        with PendingQuestionStore(path) as store:
            first = store.enqueue(
                "event-idem",
                question="Question one?",
                upload_context=context,
                **_SCOPE,
            )
            repeated = store.enqueue(
                "event-idem",
                question="Question one?",
                upload_context=dict(context),
                **_SCOPE,
            )
            self.assertEqual(first, repeated)

            conflict_cases = [
                ("Question changed?", context),
                ("Question one?", {"profile_id": "profile-2", **{
                    k: v for k, v in context.items() if k != "profile_id"
                }}),
                ("Question one?", {"profile_id": "profile-1", "pack_id": "pack-2",
                                   "assignment_id": "assignment-1"}),
                ("Question one?", {"profile_id": "profile-1", "pack_id": "pack-1",
                                   "assignment_id": "assignment-2"}),
                ("Question one?", {"profile_id": "profile-1", "pack_id": "pack-1"}),
            ]
            for question, conflicting_context in conflict_cases:
                with self.subTest(question=question, context=conflicting_context):
                    with self.assertRaises(PendingQuestionConflictError):
                        store.enqueue(
                            "event-idem",
                            question=question,
                            upload_context=conflicting_context,
                            **_SCOPE,
                        )
            # No conflicting attempt changed the persisted record/context.
            self.assertEqual(store.get("event-idem").question, "Question one?")
            self.assertEqual(
                store.get_upload_context("event-idem"),
                {
                    **_SCOPE,
                    "profile_id": "profile-1",
                    "pack_id": "pack-1",
                    "assignment_id": "assignment-1",
                },
            )

            self.assertTrue(store.confirm("event-idem"))
            after_confirm = store.enqueue(
                "event-idem",
                question="Question one?",
                upload_context=context,
                **_SCOPE,
            )
            self.assertEqual(after_confirm.status, STATUS_CONFIRMED)
            self.assertEqual(
                store.get_upload_context("event-idem")["assignment_id"],
                "assignment-1",
            )
            with self.assertRaises(PendingQuestionConflictError):
                store.enqueue(
                    "event-idem",
                    question="Question one?",
                    upload_context={
                        "profile_id": "profile-1",
                        "pack_id": "pack-1",
                        "assignment_id": "assignment-other",
                    },
                    **_SCOPE,
                )

            # Context cannot be silently dropped or added on a duplicate.
            store.enqueue(
                "event-no-context",
                question="No context?",
                **_SCOPE,
            )
            with self.assertRaises(PendingQuestionConflictError):
                store.enqueue(
                    "event-no-context",
                    question="No context?",
                    upload_context={"profile_id": "profile-1", "pack_id": "pack-1"},
                    **_SCOPE,
                )
            self.assertIsNone(store.get_upload_context("event-no-context"))

            store.enqueue(
                "event-with-context",
                question="Has context?",
                upload_context={"profile_id": "profile-1", "pack_id": "pack-1"},
                **_SCOPE,
            )
            with self.assertRaises(PendingQuestionConflictError):
                store.enqueue(
                    "event-with-context",
                    question="Has context?",
                    **_SCOPE,
                )
            self.assertEqual(
                store.get_upload_context("event-with-context")["profile_id"],
                "profile-1",
            )

    def test_missing_context_and_missing_record_return_none(self) -> None:
        path = self._db_path()
        with PendingQuestionStore(path) as store:
            store.enqueue(
                "event-plain",
                question="No upload context here?",
                **_SCOPE,
            )
            self.assertIsNone(store.get_upload_context("event-plain"))
            self.assertIsNone(store.get_upload_context("event-not-stored"))
            store.enqueue(
                "event-plain",
                question="No upload context here?",
                upload_context=None,
                **_SCOPE,
            )
            self.assertIsNone(store.get_upload_context("event-plain"))

            store.enqueue(
                "event-explicit-none",
                question="Assignment omitted?",
                upload_context={
                    "profile_id": "profile-1",
                    "pack_id": "pack-1",
                    "assignment_id": None,
                },
                **_SCOPE,
            )
            self.assertEqual(
                store.get_upload_context("event-explicit-none"),
                {
                    **_SCOPE,
                    "profile_id": "profile-1",
                    "pack_id": "pack-1",
                    "assignment_id": None,
                },
            )

    def test_invalid_upload_context_is_rejected_without_writes(self) -> None:
        path = self._db_path()
        invalid_contexts = [
            "not-a-mapping",
            ["profile-1", "pack-1"],
            {},
            {"profile_id": "profile-1"},
            {"pack_id": "pack-1"},
            {"profile_id": "", "pack_id": "pack-1"},
            {"profile_id": "   ", "pack_id": "pack-1"},
            {"profile_id": "profile-1", "pack_id": ""},
            {"profile_id": "profile-1", "pack_id": "  "},
            {"profile_id": 123, "pack_id": "pack-1"},
            {"profile_id": "profile-1", "pack_id": None},
            {"profile_id": "profile-1", "pack_id": "pack-1", "assignment_id": ""},
            {"profile_id": "profile-1", "pack_id": "pack-1", "assignment_id": "   "},
            {"profile_id": "profile-1", "pack_id": "pack-1", "assignment_id": 7},
            {
                "profile_id": "profile-1",
                "pack_id": "pack-1",
                "child_id": "child-1",
            },
        ]
        with PendingQuestionStore(path) as store:
            for index, bad_context in enumerate(invalid_contexts):
                event_id = f"event-invalid-{index}"
                with self.subTest(context=bad_context):
                    with self.assertRaises(InvalidPendingQuestionError):
                        store.enqueue(
                            event_id,
                            question="Invalid context?",
                            upload_context=bad_context,
                            **_SCOPE,
                        )
                    self.assertIsNone(store.get(event_id))
                    self.assertIsNone(store.get_upload_context(event_id))

    def test_failed_context_insert_rolls_back_question_insert(self) -> None:
        path = self._db_path()
        with PendingQuestionStore(path):
            pass

        conn = sqlite3.connect(path)
        try:
            conn.execute(
                "CREATE TRIGGER fail_context_insert "
                "BEFORE INSERT ON pending_question_upload_contexts "
                "WHEN NEW.event_id = 'event-rollback' "
                "BEGIN SELECT RAISE(ABORT, 'forced context failure'); END"
            )
            conn.commit()
        finally:
            conn.close()

        with PendingQuestionStore(path) as store:
            with self.assertRaises(sqlite3.DatabaseError):
                store.enqueue(
                    "event-rollback",
                    question="Must not be partially stored?",
                    upload_context={
                        "profile_id": "profile-1",
                        "pack_id": "pack-1",
                    },
                    **_SCOPE,
                )
            self.assertIsNone(store.get("event-rollback"))
            self.assertIsNone(store.get_upload_context("event-rollback"))
            self.assertEqual(store.list_pending(**_SCOPE), [])

            # The store remains usable after the rolled-back transaction.
            store.enqueue(
                "event-after-rollback",
                question="Still works?",
                upload_context={
                    "profile_id": "profile-1",
                    "pack_id": "pack-1",
                },
                **_SCOPE,
            )
            self.assertIsNotNone(store.get("event-after-rollback"))
            self.assertIsNotNone(
                store.get_upload_context("event-after-rollback")
            )

    def test_orphan_context_insert_is_rejected(self) -> None:
        path = self._db_path()
        with PendingQuestionStore(path) as store:
            connection, owns_connection = store._acquire_connection()
            try:
                self.assertEqual(
                    connection.execute("PRAGMA foreign_keys").fetchone()[0], 1
                )
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(
                        "INSERT INTO pending_question_upload_contexts ("
                        "event_id, profile_id, pack_id, assignment_id"
                        ") VALUES (?, ?, ?, ?)",
                        ("orphan-event", "profile-1", "pack-1", None),
                    )
            finally:
                if owns_connection:
                    connection.close()

            store.enqueue(
                "event-valid-context",
                question="Valid context?",
                upload_context={"profile_id": "profile-1", "pack_id": "pack-1"},
                **_SCOPE,
            )
            self.assertEqual(
                store.get_upload_context("event-valid-context")["profile_id"],
                "profile-1",
            )

    def test_two_children_are_isolated(self) -> None:
        path = self._db_path()
        shared_scope = {
            "book_id": "book-1",
            "edition_id": "edition-1",
            "segment_id": "segment-1",
        }
        with PendingQuestionStore(path) as store:
            store.enqueue(
                "event-child-a",
                child_id="child-a",
                question="Child A question?",
                upload_context={
                    "profile_id": "profile-a",
                    "pack_id": "pack-a",
                    "assignment_id": "assignment-a",
                },
                **shared_scope,
            )
            store.enqueue(
                "event-child-b",
                child_id="child-b",
                question="Child B question?",
                upload_context={
                    "profile_id": "profile-b",
                    "pack_id": "pack-b",
                },
                **shared_scope,
            )

            self.assertEqual(
                store.get_upload_context("event-child-a"),
                {
                    "child_id": "child-a",
                    **shared_scope,
                    "profile_id": "profile-a",
                    "pack_id": "pack-a",
                    "assignment_id": "assignment-a",
                },
            )
            self.assertEqual(
                store.get_upload_context("event-child-b"),
                {
                    "child_id": "child-b",
                    **shared_scope,
                    "profile_id": "profile-b",
                    "pack_id": "pack-b",
                    "assignment_id": None,
                },
            )
            self.assertEqual(
                [q.event_id for q in store.list_pending("child-a", **shared_scope)],
                ["event-child-a"],
            )
            self.assertEqual(
                [q.event_id for q in store.list_pending("child-b", **shared_scope)],
                ["event-child-b"],
            )

            self.assertTrue(store.confirm("event-child-a"))
            self.assertEqual(
                store.list_pending("child-a", **shared_scope), []
            )
            self.assertEqual(
                [q.event_id for q in store.list_pending("child-b", **shared_scope)],
                ["event-child-b"],
            )
            self.assertEqual(
                store.get_upload_context("event-child-b")["profile_id"],
                "profile-b",
            )
            self.assertEqual(
                store.get("event-child-a").status, STATUS_CONFIRMED
            )
            self.assertEqual(
                store.get("event-child-b").status, STATUS_PENDING
            )

            # Reusing the same event id for the other child must conflict and
            # must not overwrite either child's context.
            with self.assertRaises(PendingQuestionConflictError):
                store.enqueue(
                    "event-child-a",
                    child_id="child-b",
                    question="Child A question?",
                    upload_context={
                        "profile_id": "profile-a",
                        "pack_id": "pack-a",
                        "assignment_id": "assignment-a",
                    },
                    **shared_scope,
                )
            self.assertEqual(
                store.get_upload_context("event-child-a")["child_id"],
                "child-a",
            )
            self.assertEqual(
                store.get_upload_context("event-child-b")["child_id"],
                "child-b",
            )

    def test_upload_client_uses_persisted_context(self) -> None:
        QuestionSyncClient = _load_question_sync_client()
        path = self._db_path()
        with PendingQuestionStore(path) as store:
            store.enqueue(
                "event-upload",
                question="Upload this question?",
                upload_context={
                    "profile_id": "profile-upload",
                    "pack_id": "pack-upload",
                    "assignment_id": "assignment-upload",
                },
                **_SCOPE,
            )
            store.enqueue(
                "event-missing-context",
                question="Do not upload without context?",
                **_SCOPE,
            )

            client = object.__new__(QuestionSyncClient)
            client._store = store
            client._obtain_token = lambda: "test-token"
            sent = []

            def fake_send(headers, body):
                sent.append((headers, body))
                return b'{"question_id":"question-123","created":true}'

            client._send = fake_send

            result = client.sync_once(
                store=store,
                context_resolver=store.get_upload_context,
                **_SCOPE,
            )

            self.assertEqual(result.confirmed, ["event-upload"])
            self.assertEqual(result.preserved, ["event-missing-context"])
            self.assertEqual(
                result.outcomes["event-upload"], "confirmed"
            )
            self.assertEqual(
                result.outcomes["event-missing-context"],
                "preserved_missing_context",
            )
            self.assertEqual(len(sent), 1)
            headers, body = sent[0]
            self.assertEqual(headers["Authorization"], "Bearer test-token")
            payload = json.loads(body.decode("utf-8"))
            self.assertEqual(
                payload,
                {
                    "source_event_id": "event-upload",
                    "profile_id": "profile-upload",
                    "pack_id": "pack-upload",
                    "segment_id": "segment-1",
                    "question_text": "Upload this question?",
                    "assignment_id": "assignment-upload",
                },
            )

            self.assertTrue(store.get("event-upload").is_confirmed)
            self.assertTrue(store.get("event-missing-context").is_pending)
            self.assertEqual(
                store.get_upload_context("event-upload")["assignment_id"],
                "assignment-upload",
            )

            # A context without assignment_id omits that optional wire field.
            store.enqueue(
                "event-no-assignment",
                question="No assignment?",
                upload_context={
                    "profile_id": "profile-upload",
                    "pack_id": "pack-upload",
                },
                **_SCOPE,
            )
            second_result = client.sync_once(
                store=store,
                context_resolver=store.get_upload_context,
                **_SCOPE,
            )
            self.assertEqual(second_result.confirmed, ["event-no-assignment"])
            self.assertEqual(len(sent), 2)
            second_payload = json.loads(sent[1][1].decode("utf-8"))
            self.assertNotIn("assignment_id", second_payload)
            self.assertEqual(
                second_payload["source_event_id"], "event-no-assignment"
            )


if __name__ == "__main__":
    unittest.main()
