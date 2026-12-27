"""Tests for P01-06 reading-source selection and ReaderBridge integration."""

from __future__ import annotations

import dataclasses
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from device.reader.library.installer import PackInstaller
from device.reader.planner import (
    AmbiguousReadingSourceError,
    InvalidReadingSourceError,
    ReadingSourceCandidate,
    ReadingSourceChoice,
    ReadingSourceKind,
    ReadingSourceResolver,
    ReadingSourceScope,
)
from device.reader.session.offline_reader import OfflineReader
from device.reader.sync.reader_bridge import (
    BridgeError,
    BridgeIdentityError,
    BridgeStateError,
    ReaderBridge,
    ReaderBridgeError,
    ReaderBridgeIdentityError,
    ReaderBridgeSourceError,
    ReaderBridgeStateError,
)
from device.reader.sync.reading_journal import (
    ReadingJournal,
    ReadingJournalStateError,
)

try:
    from test_offline_reader import build_pack_zip, make_pcm_and_wav, segment
except ImportError:  # pragma: no cover - when imported as tests.test_reading_source
    from tests.test_offline_reader import (
        build_pack_zip,
        make_pcm_and_wav,
        segment,
    )


CHILD = "child-a"
PROFILE = "profile-1"
PACK = "pack-1"


class ReadingSourcePlannerTests(unittest.TestCase):
    def make_resolver(self, *candidates):
        return ReadingSourceResolver(
            child_id=CHILD,
            profile_id=PROFILE,
            pack_id=PACK,
            candidates=list(candidates),
        )

    def test_same_pack_multiple_sources_require_explicit_selection(self):
        delivery = ReadingSourceCandidate.family_delivery(
            CHILD, PROFILE, PACK, "delivery-1"
        )
        assignment_a = ReadingSourceCandidate.class_assignment(
            CHILD, PROFILE, PACK, "assignment-1"
        )
        assignment_b = ReadingSourceCandidate.class_assignment(
            CHILD, PROFILE, PACK, "assignment-2"
        )
        resolver = self.make_resolver(delivery, assignment_a, assignment_b)

        with self.assertRaises(AmbiguousReadingSourceError):
            resolver.resolve()

        choice = resolver.resolve_family_delivery("delivery-1")
        self.assertEqual(choice.kind, ReadingSourceKind.FAMILY_DELIVERY)
        self.assertEqual(choice.family_delivery_id, "delivery-1")
        self.assertIsNone(choice.assignment_id)
        self.assertEqual(
            choice.journal_source_fields(),
            {"family_delivery_id": "delivery-1"},
        )

        choice_b = resolver.resolve_class_assignment("assignment-2")
        self.assertEqual(choice_b.kind, ReadingSourceKind.CLASS_ASSIGNMENT)
        self.assertEqual(choice_b.assignment_id, "assignment-2")
        self.assertIsNone(choice_b.family_delivery_id)
        self.assertEqual(
            choice_b.journal_source_fields(),
            {"assignment_id": "assignment-2"},
        )
        self.assertEqual(
            resolver.resolve(assignment_a),
            ReadingSourceChoice.class_assignment(
                CHILD, PROFILE, PACK, "assignment-1"
            ),
        )
        self.assertEqual(
            resolver.resolve(
                ReadingSourceChoice.family_delivery(
                    CHILD, PROFILE, PACK, "delivery-1"
                )
            ),
            choice,
        )

        with self.assertRaises(InvalidReadingSourceError):
            resolver.resolve_class_assignment("assignment-missing")
        with self.assertRaises(InvalidReadingSourceError):
            resolver.resolve_family_delivery("delivery-unknown")
        with self.assertRaises(InvalidReadingSourceError):
            resolver.resolve(ReadingSourceKind.FAMILY_DELIVERY)
        with self.assertRaises(InvalidReadingSourceError):
            resolver.resolve({"kind": "family_delivery", "family_delivery_id": "delivery-1"})

    def test_single_source_may_resolve_without_ambiguity(self):
        assignment = ReadingSourceCandidate.class_assignment(
            CHILD, PROFILE, PACK, "assignment-1"
        )
        resolver = self.make_resolver(assignment)
        self.assertEqual(
            resolver.resolve(),
            ReadingSourceChoice.class_assignment(
                CHILD, PROFILE, PACK, "assignment-1"
            ),
        )

    def test_explicit_free_has_no_source_identifiers(self):
        assignment = ReadingSourceCandidate.class_assignment(
            CHILD, PROFILE, PACK, "assignment-1"
        )
        resolver = self.make_resolver(assignment)
        free = resolver.resolve_free()
        self.assertEqual(free.kind, ReadingSourceKind.FREE)
        self.assertTrue(free.is_free)
        self.assertIsNone(free.family_delivery_id)
        self.assertIsNone(free.assignment_id)
        self.assertIsNone(free.source_id)
        self.assertEqual(free.journal_source_fields(), {})
        self.assertEqual(
            resolver.resolve("free"),
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )
        self.assertEqual(
            resolver.resolve(ReadingSourceKind.FREE),
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )

        # Explicit free is always valid, even when a free option is listed.
        free_and_task = self.make_resolver(
            ReadingSourceCandidate.free(CHILD, PROFILE, PACK),
            assignment,
        )
        self.assertEqual(
            free_and_task.resolve_free(),
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )
        with self.assertRaises(AmbiguousReadingSourceError):
            free_and_task.resolve()

        # With no candidates, only an explicit free selection succeeds.
        empty = self.make_resolver()
        with self.assertRaises(InvalidReadingSourceError):
            empty.resolve()
        self.assertEqual(
            empty.resolve_free(),
            ReadingSourceChoice.free(CHILD, PROFILE, PACK),
        )

    def test_cross_child_profile_pack_candidates_and_selections_rejected(self):
        wrong_scope_candidates = (
            ReadingSourceCandidate.class_assignment(
                "child-b", PROFILE, PACK, "assignment-1"
            ),
            ReadingSourceCandidate.family_delivery(
                CHILD, "profile-b", PACK, "delivery-1"
            ),
            ReadingSourceCandidate.class_assignment(
                CHILD, PROFILE, "pack-b", "assignment-1"
            ),
        )
        for candidate in wrong_scope_candidates:
            with self.subTest(candidate=candidate):
                with self.assertRaises(InvalidReadingSourceError):
                    self.make_resolver(candidate)

        resolver = self.make_resolver(
            ReadingSourceCandidate.class_assignment(
                CHILD, PROFILE, PACK, "assignment-1"
            )
        )
        wrong_choice = ReadingSourceChoice.class_assignment(
            CHILD, "profile-b", PACK, "assignment-1"
        )
        with self.assertRaises(InvalidReadingSourceError):
            resolver.resolve(wrong_choice)
        with self.assertRaises(InvalidReadingSourceError):
            resolver.resolve(
                ReadingSourceCandidate.class_assignment(
                    "child-b", PROFILE, PACK, "assignment-1"
                )
            )

    def test_duplicate_ids_and_inconsistent_candidates_rejected(self):
        with self.assertRaises(InvalidReadingSourceError):
            self.make_resolver(
                ReadingSourceCandidate.family_delivery(
                    CHILD, PROFILE, PACK, "same-id"
                ),
                ReadingSourceCandidate.family_delivery(
                    CHILD, PROFILE, PACK, "same-id"
                ),
            )
        with self.assertRaises(InvalidReadingSourceError):
            self.make_resolver(
                ReadingSourceCandidate.class_assignment(
                    CHILD, PROFILE, PACK, "same-id"
                ),
                ReadingSourceCandidate.class_assignment(
                    CHILD, PROFILE, PACK, "same-id"
                ),
            )
        with self.assertRaises(InvalidReadingSourceError):
            self.make_resolver(
                ReadingSourceCandidate.family_delivery(
                    CHILD, PROFILE, PACK, "shared-id"
                ),
                ReadingSourceCandidate.class_assignment(
                    CHILD, PROFILE, PACK, "shared-id"
                ),
            )
        with self.assertRaises(InvalidReadingSourceError):
            self.make_resolver(
                ReadingSourceCandidate.free(CHILD, PROFILE, PACK),
                ReadingSourceCandidate.free(CHILD, PROFILE, PACK),
            )

        scope = ReadingSourceScope(CHILD, PROFILE, PACK)
        inconsistent = (
            (ReadingSourceKind.FREE, "delivery-1", None),
            (ReadingSourceKind.FREE, None, "assignment-1"),
            (ReadingSourceKind.FAMILY_DELIVERY, "delivery-1", "assignment-1"),
            (ReadingSourceKind.FAMILY_DELIVERY, None, None),
            (ReadingSourceKind.CLASS_ASSIGNMENT, "delivery-1", None),
            (ReadingSourceKind.CLASS_ASSIGNMENT, None, None),
        )
        for kind, family_delivery_id, assignment_id in inconsistent:
            with self.subTest(kind=kind, family=family_delivery_id, assignment=assignment_id):
                with self.assertRaises(InvalidReadingSourceError):
                    ReadingSourceCandidate(
                        kind, scope, family_delivery_id, assignment_id
                    )
        with self.assertRaises(InvalidReadingSourceError):
            ReadingSourceCandidate.class_assignment(
                CHILD, PROFILE, PACK, ""
            )
        with self.assertRaises(InvalidReadingSourceError):
            self.make_resolver(ReadingSourceCandidate.free(CHILD, PROFILE, PACK), "not-a-candidate")

    def test_choice_candidate_scope_and_resolver_are_immutable(self):
        candidate = ReadingSourceCandidate.family_delivery(
            CHILD, PROFILE, PACK, "delivery-1"
        )
        choice = ReadingSourceChoice.from_candidate(candidate)
        resolver = self.make_resolver(candidate)
        self.assertIsInstance(resolver.candidates, tuple)
        self.assertEqual(resolver.candidates, (candidate,))

        with self.assertRaises(dataclasses.FrozenInstanceError):
            choice.family_delivery_id = "delivery-2"  # type: ignore[misc]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            candidate.kind = ReadingSourceKind.FREE  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            resolver.candidates = ()  # type: ignore[misc]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            choice.scope.child_id = "child-b"  # type: ignore[misc]

        self.assertEqual(choice.scope, ReadingSourceScope(CHILD, PROFILE, PACK))
        self.assertEqual(choice.child_id, CHILD)
        self.assertEqual(choice.profile_id, PROFILE)
        self.assertEqual(choice.pack_id, PACK)


class ReadingSourceBridgeTests(unittest.TestCase):
    def test_public_bridge_error_aliases_are_preserved(self):
        self.assertIs(BridgeError, ReaderBridgeError)
        self.assertIs(BridgeStateError, ReaderBridgeStateError)
        self.assertIs(BridgeIdentityError, ReaderBridgeIdentityError)

    def setUp(self) -> None:
        self.root = Path(tempfile.gettempdir()) / f"source-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.library = self.root / "library"
        self.library.mkdir()
        self.db_path = self.root / "progress.sqlite3"
        self._install_pack()

    def _install_pack(self):
        _pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        zip_path = build_pack_zip(
            self.root,
            assets=[("audio/a.wav", wav, 1000)],
            segments=[
                segment("s1", asset="audio/a.wav", start_ms=0, end_ms=400)
            ],
            zip_name="source-pack.zip",
        )
        return PackInstaller(self.library).install(zip_path)

    def make_reader(self, *, child_id=CHILD, session_id="session-1", chunks=None):
        if chunks is None:
            chunks = []
        reader = OfflineReader(
            library_root=self.library,
            book_id="book-dev01",
            edition_id="edition-1",
            pack_revision=1,
            child_id=child_id,
            session_id=session_id,
            sqlite_path=self.db_path,
            sink=chunks.append,
            chunk_frames=100,
        )
        self.addCleanup(reader.close)
        return reader, chunks

    def make_journal(self, name: str):
        journal = ReadingJournal(self.root / name)
        self.addCleanup(journal.close)
        return journal

    def test_selected_source_is_passed_to_journal_for_each_kind(self):
        cases = (
            (
                "free",
                ReadingSourceChoice.free(CHILD, PROFILE, PACK),
                {"pack_id": PACK},
            ),
            (
                "family",
                ReadingSourceChoice.family_delivery(
                    CHILD, PROFILE, PACK, "delivery-1"
                ),
                {"pack_id": PACK, "family_delivery_id": "delivery-1"},
            ),
            (
                "assignment",
                ReadingSourceChoice.class_assignment(
                    CHILD, PROFILE, PACK, "assignment-1"
                ),
                {"pack_id": PACK, "assignment_id": "assignment-1"},
            ),
        )
        for index, (name, choice, expected_payload) in enumerate(cases):
            with self.subTest(kind=name):
                reader, chunks = self.make_reader(
                    session_id=f"session-{index}"
                )
                journal = self.make_journal(f"journal-{index}.sqlite3")
                bridge = ReaderBridge.from_source_choice(
                    reader,
                    journal,
                    choice,
                    progress_interval_ms=1000,
                )
                self.assertEqual(bridge.source_choice, choice)
                self.assertEqual(bridge.source_choice.kind, choice.kind)
                self.assertEqual(bridge.profile_id, PROFILE)
                self.assertEqual(bridge.pack_id, PACK)
                self.assertEqual(
                    bridge.assignment_id, choice.assignment_id
                )
                self.assertEqual(
                    bridge.family_delivery_id, choice.family_delivery_id
                )
                self.assertTrue(bridge.start())
                events = journal.pending()
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["kind"], "started")
                self.assertEqual(events[0]["payload"], expected_payload)
                self.assertEqual(bridge.started_event, events[0])
                self.assertEqual(chunks, [])
                self.assertEqual(bridge.step(), 100)
                self.assertTrue(bridge.finish())
                self.assertEqual(
                    [event["kind"] for event in journal.pending()],
                    ["started", "coverage", "ended"],
                )
                coverage_event = journal.pending()[1]
                self.assertEqual(
                    set(coverage_event["payload"]),
                    {"segment_id", "start_ms", "end_ms"},
                )
                self.assertEqual(
                    coverage_event["payload"]["segment_id"], "s1"
                )
                self.assertLess(
                    coverage_event["payload"]["start_ms"],
                    coverage_event["payload"]["end_ms"],
                )

    def test_bridge_can_be_created_from_resolved_choice(self):
        reader, _chunks = self.make_reader(session_id="session-resolver")
        journal = self.make_journal("journal-resolver.sqlite3")
        resolver = ReadingSourceResolver(
            child_id=CHILD,
            profile_id=PROFILE,
            pack_id=PACK,
            candidates=[
                ReadingSourceCandidate.class_assignment(
                    CHILD, PROFILE, PACK, "assignment-1"
                ),
                ReadingSourceCandidate.class_assignment(
                    CHILD, PROFILE, PACK, "assignment-2"
                ),
            ],
        )
        choice = resolver.resolve_class_assignment("assignment-2")
        bridge = ReaderBridge.from_source_choice(reader, journal, choice)
        self.assertEqual(bridge.assignment_id, "assignment-2")
        self.assertIsNone(bridge.family_delivery_id)
        self.assertEqual(bridge.source_choice.kind, ReadingSourceKind.CLASS_ASSIGNMENT)
        self.assertTrue(bridge.start())
        self.assertEqual(
            journal.pending()[0]["payload"],
            {"pack_id": PACK, "assignment_id": "assignment-2"},
        )

    def test_choice_is_pinned_and_cannot_be_silently_switched(self):
        reader, chunks = self.make_reader(session_id="session-pinned")
        journal = self.make_journal("journal-pinned.sqlite3")
        family_choice = ReadingSourceChoice.family_delivery(
            CHILD, PROFILE, PACK, "delivery-1"
        )
        assignment_choice = ReadingSourceChoice.class_assignment(
            CHILD, PROFILE, PACK, "assignment-1"
        )
        bridge = ReaderBridge.from_source_choice(
            reader, journal, family_choice, progress_interval_ms=1000
        )
        self.assertTrue(bridge.start())
        self.assertEqual(bridge.family_delivery_id, "delivery-1")
        self.assertIsNone(bridge.assignment_id)

        with self.assertRaises(ReaderBridgeSourceError):
            bridge.start(choice=assignment_choice)
        with self.assertRaises(ReaderBridgeSourceError):
            bridge.start(choice={"kind": "class_assignment", "assignment_id": "assignment-1"})
        with self.assertRaises(ReaderBridgeSourceError):
            bridge.start(choice=ReadingSourceKind.FREE)
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(
            journal.pending()[0]["payload"],
            {"pack_id": PACK, "family_delivery_id": "delivery-1"},
        )
        self.assertEqual(len(chunks), 1)
        self.assertTrue(bridge.finish())

        # A second bridge on the same journal/reader session with another
        # source is rejected by the journal and cannot overwrite the source.
        other_reader, _ = self.make_reader(session_id="session-pinned")
        switch_bridge = ReaderBridge(
            other_reader,
            journal,
            profile_id=PROFILE,
            pack_id=PACK,
            assignment_id="assignment-1",
            progress_interval_ms=1000,
        )
        with self.assertRaises(ReadingJournalStateError):
            switch_bridge.start()
        self.assertEqual(
            journal.pending()[0]["payload"],
            {"pack_id": PACK, "family_delivery_id": "delivery-1"},
        )

    def test_bridge_factory_rejects_choice_scope_and_argument_mismatches(self):
        reader, _ = self.make_reader(session_id="session-bad")
        journal = self.make_journal("journal-bad.sqlite3")

        with self.assertRaises(ReaderBridgeSourceError):
            ReaderBridge.from_source_choice(
                reader,
                journal,
                ReadingSourceChoice.family_delivery(
                    "child-b", PROFILE, PACK, "delivery-1"
                ),
            )
        with self.assertRaises(ReaderBridgeSourceError):
            ReaderBridge.from_source_choice(
                reader, journal, object()  # type: ignore[arg-type]
            )
        self.assertEqual(journal.pending(), [])


if __name__ == "__main__":
    unittest.main()
