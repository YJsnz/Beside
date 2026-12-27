"""Unit tests for Q-05 synchronous reading question flow."""

from __future__ import annotations

import hashlib
import inspect
import io
import json
import shutil
import struct
import tempfile
import unittest
import uuid
import wave
import zipfile
from pathlib import Path

from device.reader.dialogue.evidence import RetrievalStatus
from device.reader.dialogue.pending_questions import (
    PendingQuestionConflictError,
    PendingQuestionError,
    PendingQuestionStore,
)
from device.reader.dialogue.question_flow import (
    InvalidQuestionFlowInputError,
    QuestionFlowStateError,
    UploadBinding,
    UploadBindingMismatchError,
    handle_reading_question,
)

try:  # The full repository provides the OfflineReader dependencies.
    from device.reader.library.installer import PackInstaller
    from device.reader.session.offline_reader import OfflineReader
except Exception:  # pragma: no cover - trimmed standalone workspace
    OfflineReader = None
    PackInstaller = None


SEGMENTS = [
    {
        "segmentId": "seg-1",
        "text": "Apple is red. Bananas are yellow.",
        "bookId": "book-1",
        "editionId": "ed-1",
    },
    {
        "segmentId": "seg-2",
        "text": "The sky is blue.",
        "bookId": "book-1",
        "editionId": "ed-1",
    },
]

KNOWLEDGE = [
    {
        "id": "k-apple",
        "segmentId": "seg-1",
        "questions": ["What color is the apple?", "Apple color"],
        "answer": "The apple is red.",
        "quote": "Apple is red",
        "bookId": "book-1",
        "editionId": "ed-1",
    },
]

AMBIGUOUS_KNOWLEDGE = [
    {
        "id": "k-one",
        "segmentId": "seg-1",
        "questions": ["Is it red?"],
        "answer": "Yes, it is red.",
        "quote": "Apple is red",
        "bookId": "book-1",
        "editionId": "ed-1",
    },
    {
        "id": "k-two",
        "segmentId": "seg-1",
        "questions": ["Is it red?"],
        "answer": "No, it is yellow.",
        "quote": "Bananas are yellow",
        "bookId": "book-1",
        "editionId": "ed-1",
    },
]


def make_pcm_and_wav(
    frames: int = 1000,
    rate: int = 1000,
    channels: int = 1,
    sample_width: int = 2,
) -> tuple[bytes, bytes]:
    """Create deterministic PCM bytes and a matching PCM WAV container."""
    pcm = bytearray()
    for index in range(frames):
        value = ((index * 37) % 20000) - 10000
        for _channel in range(channels):
            if sample_width == 2:
                pcm.extend(struct.pack("<h", value))
            else:
                raise ValueError("unsupported test sample width")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(sample_width)
        wav_file.setframerate(rate)
        wav_file.writeframes(bytes(pcm))
    return bytes(pcm), output.getvalue()


def build_pack_zip(
    directory: Path,
    *,
    book_id: str,
    edition_id: str,
    revision: int,
    assets: list[tuple[str, bytes, int]],
    segments: list[dict],
    zip_name: str = "pack.zip",
) -> Path:
    """Write a formal StoryPack v1 ZIP accepted by PackInstaller."""
    manifest = {
        "manifestVersion": 1,
        "bookId": book_id,
        "editionId": edition_id,
        "packRevision": revision,
        "language": "en",
        "narrationId": "narration-q05",
        "title": "Q-05 Synthetic Pack",
        "rights": {
            "scope": "test",
            "expiresAt": "2030-12-31T23:59:59Z",
            "reviewReference": "q05-test",
        },
        "sources": [{"id": "source-1", "provenance": "synthetic"}],
        "assets": [
            {
                "path": path,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "durationMs": duration_ms,
            }
            for path, data, duration_ms in assets
        ],
        "segments": segments,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=True).encode("utf-8")
    zip_path = directory / zip_name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", manifest_bytes)
        for path, data, _duration_ms in assets:
            archive.writestr(path, data)
    return zip_path


def segment(
    segment_id: str,
    *,
    asset: str,
    start_ms: int,
    end_ms: int,
    text: str,
    page: int = 1,
    chapter: str = "chapter-1",
) -> dict:
    return {
        "segmentId": segment_id,
        "page": page,
        "chapterId": chapter,
        "text": text,
        "audio": {"asset": asset, "startMs": start_ms, "endMs": end_ms},
        "sourceId": "source-1",
    }


class FakeSession:
    def __init__(self) -> None:
        self.is_exited = False


class FakeReader:
    """Minimal reader surface used by the flow; no audio or network exists."""

    def __init__(self, segments=None) -> None:
        self._child_id = "child-1"
        self._book_id = "book-1"
        self._edition_id = "ed-1"
        self._pack_revision = 3
        self._session_id = "session-1"
        self._segment_id = "seg-1"
        self._session = FakeSession()
        self._closed = False
        self._manifest = {"segments": list(segments or SEGMENTS)}
        self.switch_action = None

    @property
    def child_id(self):
        return self._child_id

    @property
    def book_id(self):
        return self._book_id

    @property
    def edition_id(self):
        return self._edition_id

    @property
    def pack_revision(self):
        return self._pack_revision

    @property
    def session_id(self):
        return self._session_id

    @property
    def current_segment_id(self):
        return self._segment_id

    @property
    def segment_id(self):
        return self._segment_id

    @property
    def session(self):
        return self._session

    @property
    def manifest(self):
        if self.switch_action is not None:
            action, self.switch_action = self.switch_action, None
            action()
        return self._manifest

    @property
    def is_closed(self):
        return self._closed

    @property
    def closed(self):
        return self._closed

    @property
    def is_exited(self):
        return self._session.is_exited

    @property
    def exited(self):
        return self._session.is_exited

    def switch_child(self, child_id="child-2", session_id="session-2"):
        self._child_id = child_id
        self._session_id = session_id
        self._session = FakeSession()

    def switch_segment(self, segment_id):
        self._segment_id = segment_id

    def exit_session(self):
        self._session.is_exited = True

    def close(self):
        self._closed = True


def make_binding(**overrides):
    values = {
        "child_id": "child-1",
        "book_id": "book-1",
        "edition_id": "ed-1",
        "pack_revision": 3,
        "profile_id": "profile-1",
        "pack_id": "pack-1",
        "assignment_id": "assignment-1",
    }
    values.update(overrides)
    return UploadBinding(**values)


class QuestionFlowTests(unittest.TestCase):
    def setUp(self):
        self.store = PendingQuestionStore(":memory:")
        self.reader = FakeReader()
        self.binding = make_binding()

    def tearDown(self):
        self.store.close()

    def _run(
        self,
        *,
        event_id="evt-1",
        question="What color is the apple?",
        knowledge_entries=KNOWLEDGE,
        upload_binding=None,
        reader=None,
        **kwargs,
    ):
        return handle_reading_question(
            reader or self.reader,
            event_id=event_id,
            question=question,
            pending_store=self.store,
            upload_binding=upload_binding or self.binding,
            knowledge_entries=knowledge_entries,
            **kwargs,
        )

    def test_answered_returns_traceable_matches_without_persisting(self):
        result = self._run(question="What color is the apple?")

        self.assertIs(result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(result.answer, "The apple is red.")
        self.assertEqual(result.event_id, "evt-1")
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.entry_id, "k-apple")
        self.assertEqual(match.segment_id, "seg-1")
        self.assertEqual(match.quote, "Apple is red")
        self.assertIsNone(result.pending_question)
        self.assertFalse(result.enqueued)
        self.assertEqual(
            self.store.list_pending("child-1", "book-1", "ed-1", "seg-1"), []
        )

    def test_needs_clarification_does_not_invent_answer_or_ticket(self):
        result = self._run(
            event_id="evt-clarify",
            question="Is it red?",
            knowledge_entries=AMBIGUOUS_KNOWLEDGE,
        )

        self.assertIs(result.status, RetrievalStatus.NEEDS_CLARIFICATION)
        self.assertIsNone(result.answer)
        self.assertEqual(
            set(result.candidate_answers),
            {"Yes, it is red.", "No, it is yellow."},
        )
        self.assertIsNone(result.pending_question)
        self.assertFalse(result.enqueued)
        self.assertEqual(
            self.store.list_pending("child-1", "book-1", "ed-1", "seg-1"), []
        )
        self.assertIsNone(self.store.get("evt-clarify"))

    def test_pending_miss_is_persisted_with_original_identity_and_context(self):
        result = self._run(
            event_id="evt-miss",
            question="What color is the sky?",
        )

        self.assertIs(result.status, RetrievalStatus.PENDING)
        self.assertIsNone(result.answer)
        self.assertEqual(result.matches, ())
        self.assertTrue(result.enqueued)
        stored = result.pending_question
        self.assertIsNotNone(stored)
        self.assertEqual(stored.event_id, "evt-miss")
        self.assertEqual(stored.child_id, "child-1")
        self.assertEqual(stored.book_id, "book-1")
        self.assertEqual(stored.edition_id, "ed-1")
        self.assertEqual(stored.segment_id, "seg-1")
        self.assertEqual(stored.question, "What color is the sky?")

        records = self.store.list_pending("child-1", "book-1", "ed-1", "seg-1")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].event_id, "evt-miss")
        self.assertEqual(
            self.store.get_upload_context("evt-miss"),
            {
                "child_id": "child-1",
                "book_id": "book-1",
                "edition_id": "ed-1",
                "segment_id": "seg-1",
                "profile_id": "profile-1",
                "pack_id": "pack-1",
                "assignment_id": "assignment-1",
            },
        )

    def test_optional_assignment_id_is_persisted_as_none(self):
        binding = make_binding(assignment_id=None)
        result = self._run(
            event_id="evt-no-assignment",
            question="Unmatched question",
            upload_binding=binding,
        )
        self.assertIs(result.status, RetrievalStatus.PENDING)
        context = self.store.get_upload_context("evt-no-assignment")
        self.assertIsNotNone(context)
        self.assertIsNone(context["assignment_id"])

    def test_duplicate_event_is_idempotent_and_conflicting_context_rejected(self):
        first = self._run(event_id="evt-repeat", question="Unmatched question")
        second = self._run(event_id="evt-repeat", question="Unmatched question")

        self.assertEqual(first.pending_question.event_id, "evt-repeat")
        self.assertEqual(second.pending_question.event_id, "evt-repeat")
        self.assertEqual(
            len(self.store.list_pending("child-1", "book-1", "ed-1", "seg-1")), 1
        )
        self.assertEqual(
            self.store.get_upload_context("evt-repeat")["assignment_id"],
            "assignment-1",
        )

        cross_task_binding = make_binding(assignment_id="assignment-2")
        with self.assertRaises(PendingQuestionConflictError):
            self._run(
                event_id="evt-repeat",
                question="Unmatched question",
                upload_binding=cross_task_binding,
            )
        self.assertEqual(
            self.store.get_upload_context("evt-repeat")["assignment_id"],
            "assignment-1",
        )
        self.assertEqual(
            len(self.store.list_pending("child-1", "book-1", "ed-1", "seg-1")), 1
        )

    def test_cross_child_edition_and_revision_bindings_are_rejected_without_write(self):
        mismatches = [
            {"child_id": "child-2"},
            {"book_id": "book-2"},
            {"edition_id": "ed-2"},
            {"pack_revision": 4},
        ]
        for index, override in enumerate(mismatches):
            with self.subTest(override=override):
                with self.assertRaises(UploadBindingMismatchError):
                    self._run(
                        event_id=f"evt-mismatch-{index}",
                        question="Unmatched question",
                        upload_binding=make_binding(**override),
                    )
        self.assertEqual(
            self.store.list_pending("child-1", "book-1", "ed-1", "seg-1"), []
        )

    def test_exited_and_closed_reader_are_rejected_without_write(self):
        self.reader.exit_session()
        with self.assertRaises(QuestionFlowStateError):
            self._run(event_id="evt-exited", question="What color is the apple?")
        self.assertIsNone(self.store.get("evt-exited"))

        other = FakeReader()
        other.close()
        with self.assertRaises(QuestionFlowStateError):
            self._run(
                event_id="evt-closed",
                question="What color is the apple?",
                reader=other,
            )
        self.assertIsNone(self.store.get("evt-closed"))
        self.assertEqual(
            self.store.list_pending("child-1", "book-1", "ed-1", "seg-1"), []
        )

    def test_blank_question_is_rejected_without_write(self):
        with self.assertRaises(InvalidQuestionFlowInputError):
            self._run(event_id="evt-blank", question="   ")
        self.assertEqual(
            self.store.list_pending("child-1", "book-1", "ed-1", "seg-1"), []
        )

    def test_segment_switch_during_call_fails_closed_before_enqueue(self):
        self.reader.switch_action = lambda: self.reader.switch_segment("seg-2")
        with self.assertRaises(QuestionFlowStateError):
            self._run(event_id="evt-switch-segment", question="Unmatched question")
        self.assertIsNone(self.store.get("evt-switch-segment"))
        self.assertEqual(
            self.store.list_pending("child-1", "book-1", "ed-1", "seg-1"), []
        )

    def test_session_switch_during_call_fails_closed_before_enqueue(self):
        self.reader.switch_action = lambda: self.reader.switch_child()
        with self.assertRaises(QuestionFlowStateError):
            self._run(event_id="evt-switch-session", question="Unmatched question")
        self.assertIsNone(self.store.get("evt-switch-session"))

    def test_post_enqueue_switch_is_detected_after_write(self):
        reader = self.reader

        class SwitchingStore:
            def __init__(self, inner):
                self.inner = inner

            def enqueue(self, **kwargs):
                stored = self.inner.enqueue(**kwargs)
                reader.switch_segment("seg-2")
                return stored

        switching_store = SwitchingStore(self.store)
        with self.assertRaises(QuestionFlowStateError):
            handle_reading_question(
                reader,
                event_id="evt-post-switch",
                question="Unmatched question",
                pending_store=switching_store,
                upload_binding=self.binding,
                knowledge_entries=KNOWLEDGE,
            )
        stored = self.store.get("evt-post-switch")
        self.assertIsNotNone(stored)
        # The atomic record retains the original snapshot identity.
        self.assertEqual(stored.segment_id, "seg-1")

    def test_storage_failure_propagates_and_fails_closed(self):
        class FailingStore:
            def __init__(self):
                self.calls = 0

            def enqueue(self, **kwargs):
                self.calls += 1
                raise RuntimeError("disk full")

        failing = FailingStore()
        with self.assertRaises(RuntimeError):
            handle_reading_question(
                self.reader,
                event_id="evt-storage-failure",
                question="Unmatched question",
                pending_store=failing,
                upload_binding=self.binding,
                knowledge_entries=KNOWLEDGE,
            )
        self.assertEqual(failing.calls, 1)

        closed_store = PendingQuestionStore(":memory:")
        closed_store.close()
        with self.assertRaises(PendingQuestionError):
            handle_reading_question(
                self.reader,
                event_id="evt-closed-store",
                question="Unmatched question",
                pending_store=closed_store,
                upload_binding=self.binding,
                knowledge_entries=KNOWLEDGE,
            )

    def test_mapping_binding_is_snapshotted_immutably(self):
        binding_dict = make_binding().as_dict()
        result = self._run(
            event_id="evt-dict-binding",
            question="Unmatched question",
            upload_binding=binding_dict,
        )
        binding_dict["assignment_id"] = "changed-after-call"
        context = self.store.get_upload_context("evt-dict-binding")
        self.assertIsNotNone(result.pending_question)
        self.assertEqual(context["assignment_id"], "assignment-1")

    @unittest.skipIf(OfflineReader is None, "OfflineReader dependencies unavailable")
    def test_actual_offline_reader_entry_point_is_synchronous(self):
        self.assertFalse(
            inspect.iscoroutinefunction(OfflineReader.handle_reading_question)
        )
        for alias in (
            "ask_question",
            "ask_reading_question",
            "handle_question",
            "process_question",
            "answer_reading_question",
            "answer_free_question",
            "submit_question",
            "submit_reading_question",
            "handle_question_flow",
            "run_question_flow",
            "run_reading_question",
            "process_reading_question",
            "process_free_question",
            "handle_free_question",
            "question_flow",
            "ask",
        ):
            self.assertFalse(hasattr(OfflineReader, alias), alias)

        answered = OfflineReader.handle_reading_question(
            self.reader,
            event_id="evt-entry-answered",
            question="What color is the apple?",
            pending_store=self.store,
            upload_binding=self.binding,
            knowledge_entries=KNOWLEDGE,
        )
        self.assertIs(answered.status, RetrievalStatus.ANSWERED)
        self.assertEqual(answered.answer, "The apple is red.")

        missed = OfflineReader.handle_reading_question(
            self.reader,
            event_id="evt-entry-miss",
            question="Unmatched through actual entry",
            pending_store=self.store,
            upload_binding=self.binding,
            knowledge_entries=KNOWLEDGE,
        )
        self.assertIs(missed.status, RetrievalStatus.PENDING)
        self.assertIsNotNone(self.store.get("evt-entry-miss"))
        self.assertEqual(
            self.store.get_upload_context("evt-entry-miss")["profile_id"],
            "profile-1",
        )

    @unittest.skipIf(
        OfflineReader is None or PackInstaller is None,
        "OfflineReader dependencies unavailable",
    )
    def test_real_offline_reader_question_flow_persists_sqlite_without_playback(
        self,
    ):
        root = Path(tempfile.gettempdir()) / f"q05-{uuid.uuid4().hex}"
        root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, root, True)
        library = root / "library"
        library.mkdir()
        progress_db_path = root / "progress.sqlite3"
        pending_db_path = root / "pending.sqlite3"

        _pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        zip_path = build_pack_zip(
            root,
            book_id="book-1",
            edition_id="ed-1",
            revision=3,
            assets=[("audio/book.wav", wav, 1000)],
            segments=[
                segment(
                    "seg-1",
                    asset="audio/book.wav",
                    start_ms=0,
                    end_ms=400,
                    text="Apple is red. Bananas are yellow.",
                ),
                segment(
                    "seg-2",
                    asset="audio/book.wav",
                    start_ms=400,
                    end_ms=800,
                    page=2,
                    chapter="chapter-2",
                    text="The sky is blue.",
                ),
            ],
        )
        PackInstaller(library).install(zip_path)

        pending_store = PendingQuestionStore(str(pending_db_path))
        self.addCleanup(pending_store.close)
        chunks: list[bytes] = []
        binding = make_binding()
        reader = OfflineReader(
            library_root=library,
            book_id="book-1",
            edition_id="ed-1",
            pack_revision=3,
            child_id="child-1",
            session_id="session-1",
            sqlite_path=progress_db_path,
            sink=chunks.append,
            chunk_frames=100,
        )
        self.addCleanup(reader.close)
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertEqual(reader.position_frames, 0)

        answered = reader.handle_reading_question(
            event_id="evt-real-hit",
            question="What color is the apple?",
            pending_store=pending_store,
            upload_binding=binding,
            knowledge_entries=KNOWLEDGE,
        )
        self.assertIs(answered.status, RetrievalStatus.ANSWERED)
        self.assertEqual(answered.answer, "The apple is red.")
        self.assertFalse(answered.enqueued)
        self.assertIsNone(pending_store.get("evt-real-hit"))
        self.assertIsNone(pending_store.get_upload_context("evt-real-hit"))

        missed = reader.handle_reading_question(
            event_id="evt-real-miss",
            question="Where is the moon?",
            pending_store=pending_store,
            upload_binding=binding,
            knowledge_entries=KNOWLEDGE,
        )
        self.assertIs(missed.status, RetrievalStatus.PENDING)
        self.assertTrue(missed.enqueued)
        self.assertIsNotNone(missed.pending_question)
        self.assertEqual(missed.pending_question.segment_id, "seg-1")

        persisted = PendingQuestionStore(str(pending_db_path))
        self.addCleanup(persisted.close)
        stored = persisted.get("evt-real-miss")
        self.assertIsNotNone(stored)
        self.assertEqual(stored.event_id, "evt-real-miss")
        self.assertEqual(stored.child_id, "child-1")
        self.assertEqual(stored.book_id, "book-1")
        self.assertEqual(stored.edition_id, "ed-1")
        self.assertEqual(stored.segment_id, "seg-1")
        self.assertEqual(stored.question, "Where is the moon?")
        self.assertEqual(
            persisted.get_upload_context("evt-real-miss"),
            {
                "child_id": "child-1",
                "book_id": "book-1",
                "edition_id": "ed-1",
                "segment_id": "seg-1",
                "profile_id": "profile-1",
                "pack_id": "pack-1",
                "assignment_id": "assignment-1",
            },
        )
        self.assertIsNone(persisted.get("evt-real-hit"))

        # The question flow must not play audio or alter the reading position.
        self.assertTrue(pending_db_path.exists())
        self.assertEqual(chunks, [])
        self.assertEqual(reader.position_frames, 0)
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertFalse(reader.is_exited)


if __name__ == "__main__":
    unittest.main()
