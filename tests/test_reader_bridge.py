"""Tests for the optional ReaderBridge reader/journal composition wrapper."""

from __future__ import annotations

import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from device.reader.session.offline_reader import OfflineReader
from device.reader.sync.reader_bridge import (
    ReaderBridge,
    ReaderBridgeIdentityError,
    ReaderBridgeStateError,
)
from device.reader.sync.reading_journal import (
    ReadingJournal,
    ReadingJournalStateError,
)

try:
    from test_offline_reader import build_pack_zip, make_pcm_and_wav, segment
except ImportError:  # pragma: no cover - when imported as tests.test_reader_bridge
    from tests.test_offline_reader import (
        build_pack_zip,
        make_pcm_and_wav,
        segment,
    )

from device.reader.library.installer import PackInstaller


class FlakyJournal:
    """Delegate to a real ReadingJournal, optionally failing named calls."""

    def __init__(self, inner: ReadingJournal, *, fail_once=()) -> None:
        self.inner = inner
        self.calls: list[str] = []
        self._fail_once = list(fail_once)

    def fail_next(self, kind: str) -> None:
        self._fail_once.append(kind)

    def _maybe_fail(self, kind: str) -> None:
        if kind in self._fail_once:
            self._fail_once.remove(kind)
            raise RuntimeError(f"injected journal {kind} failure")

    def started(
        self,
        profile_id,
        session_id,
        pack_id,
        assignment_id=None,
        *,
        family_delivery_id=None,
    ):
        self.calls.append("started")
        self._maybe_fail("started")
        if family_delivery_id is None:
            return self.inner.started(
                profile_id, session_id, pack_id, assignment_id
            )
        return self.inner.started(
            profile_id,
            session_id,
            pack_id,
            assignment_id,
            family_delivery_id=family_delivery_id,
        )

    def progress(self, session_id, segment_id, offset_ms, effective_ms):
        self.calls.append("progress")
        self._maybe_fail("progress")
        return self.inner.progress(
            session_id, segment_id, offset_ms, effective_ms
        )

    def question(self, session_id):
        self.calls.append("question")
        self._maybe_fail("question")
        return self.inner.question(session_id)

    def ended(self, session_id, segment_id, offset_ms, effective_ms):
        self.calls.append("ended")
        self._maybe_fail("ended")
        return self.inner.ended(
            session_id, segment_id, offset_ms, effective_ms
        )

    def pending(self, limit=100):
        return self.inner.pending(limit)

    def acknowledge(self, event_id):
        return self.inner.acknowledge(event_id)

    def close(self):
        self.inner.close()


class ReaderBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.gettempdir()) / f"bridge-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.library = self.root / "library"
        self.library.mkdir()
        self.db_path = self.root / "progress.sqlite3"
        self.journal_path = self.root / "journal.sqlite3"

    def install_pack(self, *, two_segments: bool = True):
        _pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        segments = [
            segment("s1", asset="audio/a.wav", start_ms=0, end_ms=400)
        ]
        if two_segments:
            segments.append(
                segment(
                    "s2",
                    asset="audio/a.wav",
                    start_ms=400,
                    end_ms=800,
                    page=2,
                    chapter="chapter-2",
                )
            )
        zip_path = build_pack_zip(
            self.root,
            assets=[("audio/a.wav", wav, 1000)],
            segments=segments,
            zip_name="bridge-pack.zip",
        )
        return PackInstaller(self.library).install(zip_path)

    def make_reader(
        self,
        *,
        child_id: str = "child-a",
        session_id: str = "session-1",
        chunks: list[bytes],
        chunk_frames: int = 100,
    ) -> OfflineReader:
        reader = OfflineReader(
            library_root=self.library,
            book_id="book-dev01",
            edition_id="edition-1",
            pack_revision=1,
            child_id=child_id,
            session_id=session_id,
            sqlite_path=self.db_path,
            sink=chunks.append,
            chunk_frames=chunk_frames,
        )
        self.addCleanup(reader.close)
        return reader

    def make_journal(
        self, *, fail_once=(), path: Path | None = None
    ) -> tuple[ReadingJournal, FlakyJournal]:
        inner = ReadingJournal(path or self.journal_path)
        self.addCleanup(inner.close)
        return inner, FlakyJournal(inner, fail_once=fail_once)

    @staticmethod
    def pending(inner_or_journal: ReadingJournal | FlakyJournal):
        journal = (
            inner_or_journal.inner
            if isinstance(inner_or_journal, FlakyJournal)
            else inner_or_journal
        )
        return journal.pending()

    # ------------------------------------------------------------------
    # Interval, segment change, pause/resume, finish payloads, state guards
    # ------------------------------------------------------------------
    def test_interval_segment_change_pause_resume_and_finish_payloads(self):
        pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=True)
        chunks: list[bytes] = []
        reader = self.make_reader(chunks=chunks)
        _inner, journal = self.make_journal()
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            assignment_id="assign-1",
            progress_interval_ms=250,
        )

        # Before start, transport/question/finish operations are guarded and
        # no audio has been emitted.
        with self.assertRaises(ReaderBridgeStateError):
            bridge.step()
        with self.assertRaises(ReaderBridgeStateError):
            bridge.pause()
        with self.assertRaises(ReaderBridgeStateError):
            bridge.resume()
        with self.assertRaises(ReaderBridgeStateError):
            bridge.record_child_question("q-early")
        with self.assertRaises(ReaderBridgeStateError):
            bridge.finish()
        self.assertEqual(chunks, [])
        self.assertEqual(self.pending(journal), [])

        self.assertTrue(bridge.start())
        # Starting twice never journals a second started event.
        self.assertFalse(bridge.start())
        self.assertEqual(chunks, [])
        events = self.pending(journal)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "started")
        self.assertEqual(events[0]["profile_id"], "profile-1")
        self.assertEqual(events[0]["session_id"], "session-1")
        self.assertEqual(events[0]["seq"], 1)
        self.assertEqual(
            events[0]["payload"],
            {"pack_id": "pack-1", "assignment_id": "assign-1"},
        )

        # 100ms chunks, interval 250ms: no progress at 100/200, one at 300.
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(len(self.pending(journal)), 1)
        self.assertEqual(bridge.step(), 100)
        events = self.pending(journal)
        self.assertEqual([e["kind"] for e in events], ["started", "progress"])
        self.assertEqual(
            events[1]["payload"],
            {"segment_id": "s1", "offset_ms": 300, "effective_ms": 300},
        )

        # Step 4 finishes s1 at 400ms; still under the next 250ms interval.
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(len(self.pending(journal)), 2)
        self.assertTrue(reader.is_finished)

        # Switching segments journals progress immediately on the next step,
        # with cumulative effective_ms continuing from 300 -> 500.
        self.assertTrue(reader.go_next())
        self.assertEqual(bridge.step(), 100)
        events = self.pending(journal)
        self.assertEqual(
            events[-1]["payload"],
            {"segment_id": "s2", "offset_ms": 100, "effective_ms": 500},
        )
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(len(events), len(self.pending(journal)))

        # Pause flushes changed progress (below interval) even at offset 200.
        self.assertTrue(bridge.pause())
        self.assertTrue(reader.is_paused)
        events = self.pending(journal)
        self.assertEqual(
            events[-1]["payload"],
            {"segment_id": "s2", "offset_ms": 200, "effective_ms": 600},
        )

        # Stepping while paused emits no audio and no progress.
        count_before = len(chunks)
        events_before = len(events)
        self.assertEqual(bridge.step(), 0)
        self.assertEqual(len(chunks), count_before)
        self.assertEqual(len(self.pending(journal)), events_before)

        # Resume delegates; next step emits the next chunk, below interval.
        self.assertTrue(bridge.resume())
        self.assertTrue(reader.is_playing)
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(len(self.pending(journal)), events_before)
        self.assertEqual(
            b"".join(chunks), pcm[0 : 400 * 2] + pcm[400 * 2 : 700 * 2]
        )

        # Finish writes final ended and delegates reader.finish exactly once.
        self.assertTrue(bridge.finish())
        self.assertTrue(reader.is_exited)
        self.assertFalse(bridge.finish())
        events = self.pending(journal)
        self.assertEqual(
            [e["kind"] for e in events],
            ["started", "progress", "progress", "progress", "ended"],
        )
        self.assertEqual(
            events[-1]["payload"],
            {"segment_id": "s2", "offset_ms": 300, "effective_ms": 700},
        )
        self.assertEqual(events[-1]["seq"], 5)
        # Payloads contain only protocol identifiers/numbers, never raw text.
        for event in events:
            self.assertEqual(
                set(event),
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
            self.assertNotIn("text", event["payload"])
            self.assertNotIn("question", event["payload"])

        # After finish the bridge guards further stepping/operations.
        with self.assertRaises(ReaderBridgeStateError):
            bridge.step()
        with self.assertRaises(ReaderBridgeStateError):
            bridge.pause()
        with self.assertRaises(ReaderBridgeStateError):
            bridge.resume()
        with self.assertRaises(ReaderBridgeStateError):
            bridge.record_child_question("q-after")
        with self.assertRaises(ReaderBridgeStateError):
            bridge.start()

    # ------------------------------------------------------------------
    # Family delivery source propagation and invalid source rejection
    # ------------------------------------------------------------------
    def test_family_delivery_source_propagates_through_bridge(self):
        _pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)
        chunks: list[bytes] = []
        reader = self.make_reader(chunks=chunks)
        _inner, journal = self.make_journal()
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            family_delivery_id="family-delivery-1",
            progress_interval_ms=1000,
        )
        self.assertIsNone(bridge.assignment_id)
        self.assertEqual(bridge.family_delivery_id, "family-delivery-1")
        self.assertTrue(bridge.start())
        self.assertEqual(chunks, [])
        events = self.pending(journal)
        self.assertEqual(len(events), 1)
        self.assertEqual(
            events[0]["payload"],
            {"pack_id": "pack-1", "family_delivery_id": "family-delivery-1"},
        )
        self.assertEqual(bridge.started_event, events[0])

        self.assertEqual(bridge.step(), 100)
        self.assertTrue(bridge.finish())
        events = self.pending(journal)
        self.assertEqual(
            [event["kind"] for event in events],
            ["started", "ended"],
        )
        self.assertEqual(
            events[0]["payload"],
            {"pack_id": "pack-1", "family_delivery_id": "family-delivery-1"},
        )

        # The source cannot be switched in the same journal session.
        _inner2, journal2 = self.make_journal(
            path=self.root / "journal-switch.sqlite3"
        )
        switch_reader = self.make_reader(
            child_id="child-switch",
            session_id="session-switch",
            chunks=[],
        )
        family_bridge = ReaderBridge(
            switch_reader,
            journal2,
            profile_id="profile-1",
            pack_id="pack-1",
            family_delivery_id="family-delivery-1",
            progress_interval_ms=1000,
        )
        self.assertTrue(family_bridge.start())
        assignment_bridge = ReaderBridge(
            switch_reader,
            journal2,
            profile_id="profile-1",
            pack_id="pack-1",
            assignment_id="assign-1",
            progress_interval_ms=1000,
        )
        with self.assertRaises(ReadingJournalStateError):
            assignment_bridge.start()
        self.assertEqual(
            [event["kind"] for event in self.pending(journal2)],
            ["started"],
        )
        self.assertEqual(
            self.pending(journal2)[0]["payload"],
            {"pack_id": "pack-1", "family_delivery_id": "family-delivery-1"},
        )

    def test_invalid_bridge_source_configuration_is_rejected(self):
        _pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)
        chunks: list[bytes] = []
        reader = self.make_reader(chunks=chunks)
        _inner, journal = self.make_journal()

        for assignment_id, family_delivery_id in (
            ("assign-1", "family-delivery-1"),
            ("", "family-delivery-1"),
            ("assign-1", ""),
        ):
            with self.subTest(
                assignment_id=assignment_id,
                family_delivery_id=family_delivery_id,
            ):
                with self.assertRaises(ValueError):
                    ReaderBridge(
                        reader,
                        journal,
                        profile_id="profile-1",
                        pack_id="pack-1",
                        assignment_id=assignment_id,
                        family_delivery_id=family_delivery_id,
                    )
                self.assertEqual(self.pending(journal), [])
                self.assertEqual(chunks, [])

        for bad in ("", "   ", 42, True, b"family", ["family"]):
            with self.subTest(family_delivery_id=bad):
                with self.assertRaises((ValueError, TypeError)):
                    ReaderBridge(
                        reader,
                        journal,
                        profile_id="profile-1",
                        pack_id="pack-1",
                        family_delivery_id=bad,
                    )
                self.assertEqual(self.pending(journal), [])
                self.assertEqual(chunks, [])

        # A family source with invalid protocol characters is still rejected
        # by the journal before any reading choice or audio occurs.
        invalid = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            family_delivery_id="bad id",
            progress_interval_ms=1000,
        )
        with self.assertRaises(ValueError):
            invalid.start()
        self.assertFalse(invalid.is_started)
        self.assertEqual(self.pending(journal), [])
        self.assertEqual(chunks, [])

    # ------------------------------------------------------------------
    # Awaiting-choice resolution and started failure before audio
    # ------------------------------------------------------------------
    def test_awaiting_choice_default_continue_start_over_and_started_failure(self):
        pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)

        # Produce a saved checkpoint at offset 200ms for child-a/book-dev01.
        first_chunks: list[bytes] = []
        first = self.make_reader(
            child_id="child-a", session_id="session-old", chunks=first_chunks
        )
        self.assertEqual(first.step(), 100)
        self.assertEqual(first.step(), 100)
        self.assertTrue(first.finish())
        first.close()

        # Reopen: the reader is awaiting an explicit choice and emits nothing.
        chunks: list[bytes] = []
        reader = self.make_reader(
            child_id="child-a", session_id="session-new", chunks=chunks
        )
        self.assertTrue(reader.awaiting_choice)
        self.assertTrue(reader.can_continue)
        _inner, journal = self.make_journal(
            fail_once=("started",), path=self.root / "journal-started.sqlite3"
        )
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=250,
        )

        # Journal failure: no audio output, no started stored, bridge unstarted.
        with self.assertRaises(RuntimeError):
            bridge.start()
        self.assertEqual(chunks, [])
        self.assertEqual(self.pending(journal), [])
        self.assertFalse(bridge.is_started)
        with self.assertRaises(ReaderBridgeStateError):
            bridge.step()
        self.assertEqual(chunks, [])

        # Retry journals started once, continues from the saved frame, and
        # only then can audio be emitted.
        self.assertTrue(bridge.start())
        self.assertFalse(reader.awaiting_choice)
        self.assertEqual([e["kind"] for e in self.pending(journal)], ["started"])
        self.assertEqual(chunks, [])
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(b"".join(chunks), pcm[200 * 2 : 300 * 2])
        self.assertTrue(bridge.finish())
        events = self.pending(journal)
        self.assertEqual([e["kind"] for e in events], ["started", "ended"])
        self.assertEqual(
            events[1]["payload"],
            {"segment_id": "s1", "offset_ms": 300, "effective_ms": 100},
        )

        # Explicit start_over replays from the beginning at frame zero.
        chunks_over: list[bytes] = []
        reader_over = self.make_reader(
            child_id="child-a", session_id="session-over", chunks=chunks_over
        )
        self.assertTrue(reader_over.awaiting_choice)
        _inner_over, journal_over = self.make_journal(
            path=self.root / "journal-over.sqlite3"
        )
        bridge_over = ReaderBridge(
            reader_over,
            journal_over,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=250,
        )
        self.assertTrue(bridge_over.start(choice="start_over"))
        self.assertEqual(reader_over.position_frames, 0)
        self.assertEqual(bridge_over.step(), 100)
        self.assertEqual(b"".join(chunks_over), pcm[0:200])
        self.assertTrue(bridge_over.finish())
        events_over = self.pending(journal_over)
        self.assertEqual(
            events_over[0]["payload"], {"pack_id": "pack-1"}
        )
        self.assertEqual(
            events_over[-1]["payload"],
            {"segment_id": "s1", "offset_ms": 100, "effective_ms": 100},
        )

    # ------------------------------------------------------------------
    # Progress journal failure retry (step and pause)
    # ------------------------------------------------------------------
    def test_step_progress_failure_is_retried_and_not_lost(self):
        _pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)
        chunks: list[bytes] = []
        reader = self.make_reader(chunks=chunks)
        _inner, journal = self.make_journal(fail_once=("progress",))
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=100,
        )
        self.assertTrue(bridge.start())

        with self.assertRaises(RuntimeError):
            bridge.step()
        self.assertEqual(chunks, [chunks[0]])
        self.assertEqual(
            [e["kind"] for e in self.pending(journal)], ["started"]
        )

        # The failed cumulative snapshot is retried before the next audio
        # chunk; the new chunk then reaches the next interval.
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(len(chunks), 2)
        events = self.pending(journal)
        self.assertEqual(
            [e["kind"] for e in events],
            ["started", "progress", "progress"],
        )
        self.assertEqual(
            events[1]["payload"],
            {"segment_id": "s1", "offset_ms": 100, "effective_ms": 100},
        )
        self.assertEqual(
            events[2]["payload"],
            {"segment_id": "s1", "offset_ms": 200, "effective_ms": 200},
        )

    def test_pause_progress_failure_is_retried(self):
        _pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)
        chunks: list[bytes] = []
        reader = self.make_reader(chunks=chunks)
        _inner, journal = self.make_journal(fail_once=("progress",))
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=1000,
        )
        self.assertTrue(bridge.start())
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(len(self.pending(journal)), 1)

        with self.assertRaises(RuntimeError):
            bridge.pause()
        self.assertTrue(reader.is_paused)
        self.assertEqual(len(self.pending(journal)), 1)

        # Calling pause again retries the pending flush even though the
        # reader was already paused.
        self.assertFalse(bridge.pause())
        events = self.pending(journal)
        self.assertEqual([e["kind"] for e in events], ["started", "progress"])
        self.assertEqual(
            events[1]["payload"],
            {"segment_id": "s1", "offset_ms": 200, "effective_ms": 200},
        )
        self.assertTrue(bridge.resume())
        self.assertEqual(bridge.step(), 100)

    # ------------------------------------------------------------------
    # Child question deduplication and failure retry
    # ------------------------------------------------------------------
    def test_record_child_question_deduplicates_and_survives_failures(self):
        _pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)
        chunks: list[bytes] = []
        reader = self.make_reader(chunks=chunks)
        _inner, journal = self.make_journal()
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=1000,
        )
        self.assertTrue(bridge.start())

        self.assertTrue(bridge.record_child_question("q-1"))
        self.assertFalse(bridge.record_child_question("q-1"))
        self.assertEqual(reader.facts["question_count"], 1)
        questions = [
            e for e in self.pending(journal) if e["kind"] == "question"
        ]
        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0]["payload"], {})

        # Injected question failure: the reader facts deduplicate the retry,
        # and journaling succeeds on the next call without a lost marker.
        journal.fail_next("question")
        with self.assertRaises(RuntimeError):
            bridge.record_child_question("q-2")
        self.assertEqual(reader.facts["question_count"], 2)
        self.assertEqual(
            len([e for e in self.pending(journal) if e["kind"] == "question"]),
            1,
        )
        self.assertTrue(bridge.record_child_question("q-2"))
        self.assertFalse(bridge.record_child_question("q-2"))
        self.assertEqual(reader.facts["question_count"], 2)
        self.assertEqual(
            len([e for e in self.pending(journal) if e["kind"] == "question"]),
            2,
        )

        # A failed question is also retried before the terminal ended event.
        journal.fail_next("question")
        with self.assertRaises(RuntimeError):
            bridge.record_child_question("q-3")
        self.assertTrue(bridge.finish())
        events = self.pending(journal)
        self.assertEqual(
            [e["kind"] for e in events],
            ["started", "question", "question", "question", "ended"],
        )
        for event in events:
            if event["kind"] == "question":
                self.assertEqual(event["payload"], {})
        self.assertEqual(reader.facts["question_count"], 3)

    # ------------------------------------------------------------------
    # Finish retry safety for journal ended and reader.finish failures
    # ------------------------------------------------------------------
    def test_finish_retries_journal_ended_failure(self):
        _pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)
        chunks: list[bytes] = []
        reader = self.make_reader(chunks=chunks)
        _inner, journal = self.make_journal(fail_once=("ended",))
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=1000,
        )
        self.assertTrue(bridge.start())
        self.assertEqual(bridge.step(), 100)

        with self.assertRaises(RuntimeError):
            bridge.finish()
        self.assertFalse(reader.is_exited)
        self.assertEqual(
            [e["kind"] for e in self.pending(journal)], ["started"]
        )

        self.assertTrue(bridge.finish())
        self.assertTrue(reader.is_exited)
        self.assertFalse(bridge.finish())
        events = self.pending(journal)
        self.assertEqual([e["kind"] for e in events], ["started", "ended"])
        self.assertEqual(
            events[-1]["payload"],
            {"segment_id": "s1", "offset_ms": 100, "effective_ms": 100},
        )

    def test_finish_retries_reader_finish_failure_without_duplicate_ended(self):
        _pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)

        for index, fail_after_side_effect in enumerate((False, True)):
            with self.subTest(fail_after_side_effect=fail_after_side_effect):
                chunks: list[bytes] = []
                reader = self.make_reader(
                    child_id=f"child-finish-{index}",
                    session_id=f"session-finish-{index}",
                    chunks=chunks,
                )
                _inner, journal = self.make_journal(
                    path=self.root / f"journal-finish-{index}.sqlite3"
                )
                bridge = ReaderBridge(
                    reader,
                    journal,
                    profile_id="profile-1",
                    pack_id="pack-1",
                    progress_interval_ms=1000,
                )
                self.assertTrue(bridge.start())
                self.assertEqual(bridge.step(), 100)

                original_finish = reader.finish
                calls = [0]

                def flaky_finish():
                    calls[0] += 1
                    if calls[0] == 1:
                        if fail_after_side_effect:
                            original_finish()
                        raise RuntimeError("injected reader finish failure")
                    return original_finish()

                reader.finish = flaky_finish  # type: ignore[method-assign]

                with self.assertRaises(RuntimeError):
                    bridge.finish()
                # ended was already written before reader.finish; retry must
                # not write it a second time.
                self.assertEqual(
                    [e["kind"] for e in self.pending(journal)],
                    ["started", "ended"],
                )
                self.assertEqual(
                    reader.is_exited, fail_after_side_effect
                )

                self.assertTrue(bridge.finish())
                self.assertTrue(reader.is_exited)
                self.assertFalse(bridge.finish())
                events = self.pending(journal)
                self.assertEqual(
                    [e["kind"] for e in events], ["started", "ended"]
                )
                self.assertEqual(
                    events[-1]["payload"],
                    {"segment_id": "s1", "offset_ms": 100, "effective_ms": 100},
                )

    # ------------------------------------------------------------------
    # Child/session switch rejection and new bridge for new identity
    # ------------------------------------------------------------------
    def test_child_and_session_switch_rejection_requires_new_bridge(self):
        _pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)
        chunks: list[bytes] = []
        reader = self.make_reader(chunks=chunks)
        inner, journal = self.make_journal()
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=1000,
        )
        self.assertTrue(bridge.start())
        self.assertEqual(bridge.step(), 100)
        chunks_before = list(chunks)
        events_before = len(self.pending(journal))

        # The reader itself switches identity; the old bridge rejects every
        # operation and never emits old-child audio or events under the new
        # identity.
        reader.switch_child("child-b", "session-b")
        for operation in (
            lambda: bridge.step(),
            lambda: bridge.pause(),
            lambda: bridge.resume(),
            lambda: bridge.record_child_question("q-new"),
            lambda: bridge.finish(),
            lambda: bridge.start(),
        ):
            with self.assertRaises(ReaderBridgeIdentityError):
                operation()
        self.assertEqual(chunks, chunks_before)
        self.assertEqual(len(self.pending(journal)), events_before)
        self.assertEqual(
            {e["session_id"] for e in self.pending(journal)}, {"session-1"}
        )

        # A new bridge bound to the new identity works normally.
        _inner_b, journal_b = self.make_journal(path=self.journal_path)
        bridge_b = ReaderBridge(
            reader,
            journal_b,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=1000,
        )
        self.assertEqual(bridge_b.child_id, "child-b")
        self.assertEqual(bridge_b.session_id, "session-b")
        self.assertTrue(bridge_b.start())
        self.assertEqual(bridge_b.step(), 100)
        self.assertTrue(bridge_b.finish())

        events = self.pending(inner)
        new_events = [e for e in events if e["session_id"] == "session-b"]
        self.assertEqual(
            [e["kind"] for e in new_events], ["started", "ended"]
        )
        self.assertEqual(
            new_events[-1]["payload"],
            {"segment_id": "s1", "offset_ms": 100, "effective_ms": 100},
        )
        # The old bridge remains permanently bound to its original identity.
        with self.assertRaises(ReaderBridgeIdentityError):
            bridge.step()

    # ------------------------------------------------------------------
    # Replay/resume in a new session starts a fresh effective-time baseline
    # ------------------------------------------------------------------
    def test_resume_replay_new_session_starts_fresh_effective_baseline(self):
        pcm, _wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(two_segments=False)

        chunks1: list[bytes] = []
        reader1 = self.make_reader(
            child_id="child-a", session_id="session-r1", chunks=chunks1
        )
        _inner1, journal1 = self.make_journal(
            path=self.root / "journal-r1.sqlite3"
        )
        bridge1 = ReaderBridge(
            reader1,
            journal1,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=1000,
        )
        self.assertTrue(bridge1.start())
        for _ in range(3):
            self.assertEqual(bridge1.step(), 100)
        self.assertTrue(bridge1.finish())
        reader1.close()

        # Reopen same child/book: default choice continues from 300ms, but
        # the new session's effective_ms starts at zero for new output only.
        chunks2: list[bytes] = []
        reader2 = self.make_reader(
            child_id="child-a", session_id="session-r2", chunks=chunks2
        )
        self.assertTrue(reader2.awaiting_choice)
        _inner2, journal2 = self.make_journal(
            path=self.root / "journal-r2.sqlite3"
        )
        bridge2 = ReaderBridge(
            reader2,
            journal2,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=100,
        )
        self.assertTrue(bridge2.start())
        self.assertEqual(reader2.position_frames, 300)
        self.assertEqual(bridge2.step(), 100)
        self.assertEqual(b"".join(chunks2), pcm[300 * 2 : 400 * 2])
        self.assertTrue(bridge2.finish())
        events = self.pending(journal2)
        self.assertEqual(
            [e["kind"] for e in events],
            ["started", "progress", "ended"],
        )
        self.assertEqual(
            events[1]["payload"],
            {"segment_id": "s1", "offset_ms": 400, "effective_ms": 100},
        )
        self.assertEqual(
            events[2]["payload"],
            {"segment_id": "s1", "offset_ms": 400, "effective_ms": 100},
        )


if __name__ == "__main__":
    unittest.main()
