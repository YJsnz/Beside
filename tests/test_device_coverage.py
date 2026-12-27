"""COV-02 device coverage emission tests (facts, events, journal, bridge)."""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from device.reader.session.reading_facts import ReadingFacts
from device.reader.sync.reader_bridge import ReaderBridge
from device.reader.sync.reading_events import (
    MAX_INT32,
    ReadingEventBuilder,
    ReadingEventStateError,
    ReadingEventValidationError,
)
from device.reader.sync.reading_journal import (
    ReadingJournal,
    ReadingJournalStateError,
)

try:
    from test_offline_reader import build_pack_zip, make_pcm_and_wav, segment
except ImportError:  # pragma: no cover - when imported as tests.test_device_coverage
    from tests.test_offline_reader import (
        build_pack_zip,
        make_pcm_and_wav,
        segment,
    )

UTC = timezone.utc
T0 = datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC)


class CoverageFactsTests(unittest.TestCase):
    def test_legacy_snapshot_shape_is_unchanged(self) -> None:
        facts = ReadingFacts()
        facts.record_frames("seg", 0, 400, 100, 1000)
        facts.record_question("q-1")
        self.assertEqual(
            facts.snapshot(),
            {
                "effective_ms": 100,
                "repeated_source_ms": 0,
                "unique_source_ms": 100,
                "question_count": 1,
            },
        )

    def test_adjacent_fractions_merge_before_conservative_rounding(self) -> None:
        facts = ReadingFacts()
        for q4 in range(4):
            facts.record_frames("seg", q4, q4 + 1, 1, 1000)
        # Four adjacent 0.25 ms intervals merge into exactly [0, 1).
        self.assertEqual(facts.coverage, {"seg": [(0, 1)]})
        self.assertEqual(facts.coverage(), {"seg": [(0, 1)]})
        self.assertEqual(facts.coverage_intervals(), {"seg": [(0, 1)]})

        # [0.25, 1.25) ms is conservatively empty: no whole integer ms is
        # fully backed by recorded output.
        narrow = ReadingFacts()
        narrow.record_frames("seg", 1, 5, 1, 1000)
        self.assertEqual(narrow.coverage, {})

        # A wider fractional interval keeps only its fully covered integer ms.
        wider = ReadingFacts()
        wider.record_frames("seg", 1, 9, 2, 1000)  # [0.25, 2.25)
        self.assertEqual(wider.coverage, {"seg": [(1, 2)]})

    def test_gaps_and_repeated_playback_are_preserved_in_union(self) -> None:
        facts = ReadingFacts()
        facts.record_frames("seg", 0, 400, 100, 1000)
        facts.record_frames("seg", 1200, 1600, 100, 1000)
        self.assertEqual(facts.coverage, {"seg": [(0, 100), (300, 400)]})

        facts.record_frames("seg", 0, 400, 100, 1000)
        self.assertEqual(facts.coverage, {"seg": [(0, 100), (300, 400)]})
        self.assertEqual(facts.snapshot()["repeated_source_ms"], 100)

        facts.record_frames("seg-2", 0, 400, 100, 1000)
        self.assertEqual(
            facts.coverage,
            {"seg": [(0, 100), (300, 400)], "seg-2": [(0, 100)]},
        )

    def test_non_reading_modes_do_not_create_coverage(self) -> None:
        facts = ReadingFacts()
        for mode in ("paused", "waiting", "demo", "question"):
            facts.record_playback("seg", 0, 1000, 500, mode=mode)
            facts.record_frames("seg", 0, 400, 100, 1000, mode=mode)
        self.assertEqual(facts.coverage, {})
        self.assertEqual(facts.snapshot()["effective_ms"], 0)

        with self.assertRaises(ValueError):
            facts.record_frames("seg", 0, 400, 100, 1000, mode="idle")

        facts.record_frames("seg", 0, 400, 100, 1000)
        self.assertEqual(facts.coverage, {"seg": [(0, 100)]})


class CoverageEventBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ids = iter(f"ev-{index}" for index in range(1, 20))
        self.clock_value = T0
        self.builder = ReadingEventBuilder(
            "profile-1",
            "session-1",
            id_factory=lambda: next(self.ids),
            clock=lambda: self.clock_value,
        )

    def test_coverage_envelope_does_not_change_effective_time(self) -> None:
        started = self.builder.started("pack-1")
        coverage = self.builder.coverage("seg-1", 100, 350)
        progress = self.builder.progress("seg-1", 350, 0)
        ended = self.builder.ended("seg-1", 350, 0)

        self.assertEqual(started["seq"], 1)
        self.assertEqual(
            coverage,
            {
                "event_id": "ev-2",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 2,
                "kind": "coverage",
                "occurred_at": "2026-04-01T12:00:00Z",
                "payload": {
                    "segment_id": "seg-1",
                    "start_ms": 100,
                    "end_ms": 350,
                },
            },
        )
        self.assertEqual(progress["seq"], 3)
        self.assertEqual(progress["payload"]["effective_ms"], 0)
        self.assertEqual(ended["seq"], 4)
        self.assertEqual(ended["payload"]["effective_ms"], 0)

    def test_invalid_coverage_is_rejected_without_advancing_state(self) -> None:
        coverage = self.builder.coverage
        with self.assertRaises(ReadingEventStateError):
            coverage("seg-1", 0, 1)

        self.builder.started("pack-1")
        bad_values = [
            ("", 0, 1),
            ("bad id", 0, 1),
            ("seg-1", True, 1),
            ("seg-1", 0, True),
            ("seg-1", -1, 1),
            ("seg-1", 1, 1),
            ("seg-1", 2, 1),
            ("seg-1", 0, MAX_INT32 + 1),
            ("seg-1", "0", 1),
        ]
        for args in bad_values:
            with self.subTest(args=args):
                with self.assertRaises(
                    (ReadingEventValidationError, ValueError, TypeError)
                ):
                    self.builder.coverage(*args)
        event = self.builder.coverage("seg-1", 0, 1)
        self.assertEqual((event["event_id"], event["seq"]), ("ev-2", 2))

        self.builder.ended("seg-1", 0, 0)
        with self.assertRaises(ReadingEventStateError):
            self.builder.coverage("seg-1", 0, 1)


class CoverageJournalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = Path(tempfile.gettempdir()) / f"device-coverage-{uuid.uuid4().hex}"
        self.temp_dir.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.temp_dir, True)
        self.path = self.temp_dir / "journal.sqlite3"

    def make_journal(self, ids, clock=None):
        values = iter(ids)
        journal = ReadingJournal(
            self.path,
            id_factory=lambda: next(values),
            clock=clock or (lambda: T0),
        )
        self.addCleanup(journal.close)
        return journal

    def test_coverage_roundtrip_reopen_replay_and_terminal_ordering(self) -> None:
        journal = self.make_journal(["e1", "e2", "e3"])
        started = journal.started("profile-1", "session-1", "pack-1")
        coverage = journal.coverage("session-1", "seg-1", 100, 250)
        self.assertEqual(coverage["seq"], 2)
        self.assertEqual(
            coverage["payload"],
            {"segment_id": "seg-1", "start_ms": 100, "end_ms": 250},
        )
        journal.close()

        reopened = self.make_journal(["e4", "e5"])
        progress = reopened.progress("session-1", "seg-1", 250, 150)
        self.assertEqual(progress["seq"], 3)
        self.assertEqual(
            [event["event_id"] for event in reopened.pending()],
            ["e1", "e2", "e4"],
        )
        ended = reopened.ended("session-1", "seg-1", 300, 200)
        self.assertEqual(ended["seq"], 4)
        self.assertEqual(ended["event_id"], "e5")
        with self.assertRaises(ReadingEventStateError):
            reopened.coverage("session-1", "seg-1", 0, 100)
        self.assertEqual(reopened.pending()[0], started)
        self.assertEqual(reopened.pending()[1], coverage)

    def test_invalid_coverage_rejected_without_partial_write(self) -> None:
        journal = self.make_journal(["v1", "v2"])
        journal.started("profile-1", "session-1", "pack-1")
        with self.assertRaises(ReadingEventValidationError):
            journal.coverage("session-1", "seg-1", 10, 10)
        with self.assertRaises(ReadingEventValidationError):
            journal.coverage("session-1", "seg-1", True, 10)
        with self.assertRaises(ReadingEventValidationError):
            journal.coverage("bad id", "seg-1", 0, 10)
        self.assertEqual(
            [event["kind"] for event in journal.pending()], ["started"]
        )
        with self.assertRaises(ReadingJournalStateError):
            journal.coverage("unknown-session", "seg-1", 0, 10)
        event = journal.coverage("session-1", "seg-1", 0, 10)
        self.assertEqual((event["event_id"], event["seq"]), ("v2", 2))

    def test_legacy_schema_migration_preserves_queued_data_and_order(self) -> None:
        old_rows = [
            {
                "insertion_id": 1,
                "event_id": "old-1",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 1,
                "kind": "started",
                "occurred_at": "2025-01-01T00:00:00Z",
                "payload": {"pack_id": "pack-1"},
                "acknowledged": 1,
            },
            {
                "insertion_id": 2,
                "event_id": "old-2",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 2,
                "kind": "progress",
                "occurred_at": "2025-01-01T00:00:01Z",
                "payload": {
                    "segment_id": "seg-1",
                    "offset_ms": 100,
                    "effective_ms": 100,
                },
                "acknowledged": 0,
            },
            {
                "insertion_id": 3,
                "event_id": "old-3",
                "session_id": "session-1",
                "profile_id": "profile-1",
                "seq": 3,
                "kind": "question",
                "occurred_at": "2025-01-01T00:00:02Z",
                "payload": {},
                "acknowledged": 1,
            },
        ]
        connection = sqlite3.connect(self.path)
        try:
            connection.execute(
                """
                CREATE TABLE reading_event_journal (
                    insertion_id    INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id        TEXT NOT NULL UNIQUE,
                    session_id      TEXT NOT NULL,
                    profile_id      TEXT NOT NULL,
                    seq             INTEGER NOT NULL CHECK (seq > 0),
                    kind            TEXT NOT NULL CHECK (
                        kind IN ('started', 'progress', 'question', 'ended')
                    ),
                    occurred_at     TEXT NOT NULL,
                    payload_json    TEXT NOT NULL,
                    envelope_json   TEXT NOT NULL,
                    acknowledged    INTEGER NOT NULL DEFAULT 0 CHECK (acknowledged IN (0, 1)),
                    UNIQUE (session_id, seq)
                )
                """
            )
            connection.execute(
                "CREATE INDEX idx_reading_event_journal_pending "
                "ON reading_event_journal (acknowledged, insertion_id)"
            )
            connection.execute(
                "CREATE INDEX idx_reading_event_journal_session "
                "ON reading_event_journal (session_id, seq)"
            )
            for row in old_rows:
                envelope = {
                    "event_id": row["event_id"],
                    "session_id": row["session_id"],
                    "profile_id": row["profile_id"],
                    "seq": row["seq"],
                    "kind": row["kind"],
                    "occurred_at": row["occurred_at"],
                    "payload": row["payload"],
                }
                connection.execute(
                    """
                    INSERT INTO reading_event_journal
                        (insertion_id, event_id, session_id, profile_id, seq,
                         kind, occurred_at, payload_json, envelope_json,
                         acknowledged)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["insertion_id"],
                        row["event_id"],
                        row["session_id"],
                        row["profile_id"],
                        row["seq"],
                        row["kind"],
                        row["occurred_at"],
                        json.dumps(row["payload"], sort_keys=True, separators=(",", ":")),
                        json.dumps(envelope, separators=(",", ":")),
                        row["acknowledged"],
                    ),
                )
            connection.commit()
        finally:
            connection.close()

        journal = self.make_journal(["new-1", "new-2"])
        self.assertEqual(
            journal.pending(),
            [
                {
                    "event_id": "old-2",
                    "session_id": "session-1",
                    "profile_id": "profile-1",
                    "seq": 2,
                    "kind": "progress",
                    "occurred_at": "2025-01-01T00:00:01Z",
                    "payload": {
                        "segment_id": "seg-1",
                        "offset_ms": 100,
                        "effective_ms": 100,
                    },
                }
            ],
        )
        coverage = journal.coverage("session-1", "seg-1", 100, 300)
        self.assertEqual((coverage["event_id"], coverage["seq"]), ("new-1", 4))
        ended = journal.ended("session-1", "seg-1", 300, 300)
        self.assertEqual((ended["event_id"], ended["seq"]), ("new-2", 5))
        pending = journal.pending()
        self.assertEqual(
            [event["event_id"] for event in pending],
            ["old-2", "new-1", "new-2"],
        )
        journal.close()

        connection = sqlite3.connect(self.path)
        try:
            rows = connection.execute(
                "SELECT event_id, acknowledged FROM reading_event_journal "
                "ORDER BY insertion_id"
            ).fetchall()
            indexes = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
            table_sql = connection.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'reading_event_journal'"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(
            rows,
            [
                ("old-1", 1),
                ("old-2", 0),
                ("old-3", 1),
                ("new-1", 0),
                ("new-2", 0),
            ],
        )
        self.assertIn("coverage", table_sql)
        self.assertTrue(
            {
                "idx_reading_event_journal_pending",
                "idx_reading_event_journal_session",
            }
            <= indexes
        )

        # Reopening an already migrated database is idempotent and replays the
        # coverage event before accepting another event.
        reopened = self.make_journal(["new-3"])
        with self.assertRaises((ReadingJournalStateError, ReadingEventStateError)):
            reopened.question("session-1")
        self.assertEqual(
            [event["event_id"] for event in reopened.pending()],
            ["old-2", "new-1", "new-2"],
        )


class FlakyCoverageJournal:
    """Delegate to a real journal, failing selected calls before writing."""

    def __init__(self, inner: ReadingJournal, *, fail_kinds=()) -> None:
        self.inner = inner
        self.calls: list[str] = []
        self._fail_kinds = list(fail_kinds)

    def fail_next(self, kind: str) -> None:
        self._fail_kinds.append(kind)

    def fail_call(self, kind: str, occurrence: int) -> None:
        self._fail_kinds.append((kind, occurrence))

    def _maybe_fail(self, kind: str) -> None:
        self.calls.append(kind)
        occurrence = self.calls.count(kind)
        for index, item in enumerate(self._fail_kinds):
            if item == kind or item == (kind, occurrence):
                del self._fail_kinds[index]
                raise RuntimeError(f"injected journal {kind} failure")

    def started(self, *args, **kwargs):
        self._maybe_fail("started")
        return self.inner.started(*args, **kwargs)

    def progress(self, *args, **kwargs):
        self._maybe_fail("progress")
        return self.inner.progress(*args, **kwargs)

    def coverage(self, *args, **kwargs):
        self._maybe_fail("coverage")
        return self.inner.coverage(*args, **kwargs)

    def question(self, *args, **kwargs):
        self._maybe_fail("question")
        return self.inner.question(*args, **kwargs)

    def ended(self, *args, **kwargs):
        self._maybe_fail("ended")
        return self.inner.ended(*args, **kwargs)

    def pending(self, limit=100):
        return self.inner.pending(limit)

    def acknowledge(self, event_id):
        return self.inner.acknowledge(event_id)

    def close(self):
        self.inner.close()


class CoverageBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = (
            Path(tempfile.gettempdir()) / f"bridge-coverage-{uuid.uuid4().hex}"
        )
        self.root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.library = self.root / "library"
        self.library.mkdir()
        self.db_path = self.root / "progress.sqlite3"
        self.journal_path = self.root / "journal.sqlite3"
        self._install_pack()

    def _install_pack(self):
        _pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        segments = [
            segment("s1", asset="audio/a.wav", start_ms=0, end_ms=400),
            segment(
                "s2",
                asset="audio/a.wav",
                start_ms=400,
                end_ms=800,
                page=2,
                chapter="chapter-2",
            ),
        ]
        zip_path = build_pack_zip(
            self.root,
            assets=[("audio/a.wav", wav, 1000)],
            segments=segments,
            zip_name="coverage-pack.zip",
        )
        return PackInstaller(self.library).install(zip_path)

    def make_reader(
        self,
        *,
        child_id: str = "child-a",
        session_id: str = "session-1",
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
            sink=lambda _pcm: None,
            chunk_frames=chunk_frames,
        )
        self.addCleanup(reader.close)
        return reader

    def make_journal(
        self, path: Path | None = None, *, fail_kinds=()
    ):
        inner = ReadingJournal(path or self.journal_path)
        self.addCleanup(inner.close)
        wrapped = FlakyCoverageJournal(inner, fail_kinds=fail_kinds)
        return inner, wrapped

    @staticmethod
    def coverage_events(events):
        return [event for event in events if event["kind"] == "coverage"]

    def test_coverage_batches_on_progress_flush_and_precedes_ended(self) -> None:
        reader = self.make_reader()
        inner, journal = self.make_journal()
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=250,
        )
        self.assertTrue(bridge.start())

        self.assertEqual(bridge.step(), 100)
        self.assertEqual(bridge.step(), 100)
        self.assertEqual(
            [event["kind"] for event in inner.pending()], ["started"]
        )
        self.assertEqual(bridge.step(), 100)
        events = inner.pending()
        self.assertEqual(
            [event["kind"] for event in events],
            ["started", "coverage", "progress"],
        )
        self.assertEqual(
            events[1]["payload"],
            {"segment_id": "s1", "start_ms": 0, "end_ms": 300},
        )

        self.assertEqual(bridge.step(), 100)
        self.assertEqual(len(inner.pending()), 3)

        self.assertTrue(reader.go_next())
        self.assertEqual(bridge.step(), 100)
        events = inner.pending()
        coverage = self.coverage_events(events)
        self.assertEqual(
            [event["payload"] for event in coverage],
            [
                {"segment_id": "s1", "start_ms": 0, "end_ms": 300},
                {"segment_id": "s1", "start_ms": 300, "end_ms": 400},
                {"segment_id": "s2", "start_ms": 0, "end_ms": 100},
            ],
        )
        self.assertEqual(events[-1]["kind"], "progress")

        # Pausing only flushes already played frames; it creates no coverage.
        count_before_pause = len(coverage)
        self.assertTrue(bridge.pause())
        self.assertEqual(
            len(self.coverage_events(inner.pending())), count_before_pause
        )
        self.assertEqual(bridge.step(), 0)
        self.assertEqual(
            len(self.coverage_events(inner.pending())), count_before_pause
        )

        self.assertTrue(bridge.resume())
        self.assertEqual(bridge.step(), 100)
        self.assertTrue(bridge.finish())
        events = inner.pending()
        self.assertEqual(events[-1]["kind"], "ended")
        coverage = self.coverage_events(events)
        self.assertEqual(
            coverage[-1]["payload"],
            {"segment_id": "s2", "start_ms": 100, "end_ms": 200},
        )
        self.assertEqual(
            [event["kind"] for event in events].count("coverage"), 4
        )
        self.assertLess(
            max(index for index, event in enumerate(events)
                if event["kind"] == "coverage"),
            len(events) - 1,
        )

    def test_seek_gaps_and_repeated_playback_only_cover_actual_frames(self) -> None:
        reader = self.make_reader()
        inner, journal = self.make_journal()
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=10_000,
        )
        self.assertTrue(bridge.start())
        self.assertEqual(bridge.step(), 100)

        # Jump to s2 without playing the rest of s1.
        self.assertTrue(reader.go_next())
        self.assertEqual(bridge.step(), 100)
        self.assertTrue(bridge.finish())
        events = inner.pending()
        self.assertEqual(
            [event["payload"] for event in self.coverage_events(events)],
            [
                {"segment_id": "s1", "start_ms": 0, "end_ms": 100},
                {"segment_id": "s2", "start_ms": 0, "end_ms": 100},
            ],
        )

        # Replaying already covered frames in the same session adds no
        # duplicate coverage event; progress still updates.
        reader2 = self.make_reader(
            child_id="child-repeat", session_id="session-2"
        )
        inner2, journal2 = self.make_journal(
            path=self.root / "journal-repeat.sqlite3"
        )
        bridge2 = ReaderBridge(
            reader2,
            journal2,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=10_000,
        )
        self.assertTrue(bridge2.start())
        self.assertEqual(bridge2.step(), 100)
        self.assertTrue(reader2.go_next())
        self.assertEqual(bridge2.step(), 100)
        self.assertTrue(reader2.go_previous())
        self.assertEqual(bridge2.step(), 100)  # repeats s1 [0, 100]
        self.assertTrue(bridge2.finish())
        events2 = inner2.pending()
        self.assertEqual(
            [event["payload"] for event in self.coverage_events(events2)],
            [
                {"segment_id": "s1", "start_ms": 0, "end_ms": 100},
                {"segment_id": "s2", "start_ms": 0, "end_ms": 100},
            ],
        )

    def test_resume_reopen_emits_only_newly_played_coverage(self) -> None:
        reader1 = self.make_reader(session_id="session-1")
        inner1, journal1 = self.make_journal(
            path=self.root / "journal-resume-1.sqlite3"
        )
        bridge1 = ReaderBridge(
            reader1,
            journal1,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=10_000,
        )
        self.assertTrue(bridge1.start())
        for _ in range(3):
            self.assertEqual(bridge1.step(), 100)
        self.assertTrue(bridge1.finish())
        reader1.close()
        self.assertEqual(
            [event["payload"] for event in self.coverage_events(
                inner1.pending()
            )],
            [{"segment_id": "s1", "start_ms": 0, "end_ms": 300}],
        )

        # Reopen the same book at the saved 300 ms offset in a new session.
        reader2 = self.make_reader(session_id="session-2")
        self.assertTrue(reader2.awaiting_choice)
        inner2, journal2 = self.make_journal(
            path=self.root / "journal-resume-2.sqlite3"
        )
        bridge2 = ReaderBridge(
            reader2,
            journal2,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=10_000,
        )
        self.assertTrue(bridge2.start(choice="continue"))
        self.assertEqual(reader2.position_frames, 300)
        self.assertEqual(bridge2.step(), 100)
        self.assertTrue(bridge2.finish())
        self.assertEqual(
            [event["payload"] for event in self.coverage_events(
                inner2.pending()
            )],
            [{"segment_id": "s1", "start_ms": 300, "end_ms": 400}],
        )

    def test_coverage_failure_is_retried_without_duplicate_writes(self) -> None:
        reader = self.make_reader()
        inner, journal = self.make_journal(fail_kinds=("coverage",))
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
        self.assertEqual(
            [event["kind"] for event in inner.pending()], ["started"]
        )

        # The next step retries the failed coverage and progress before
        # emitting more audio, then flushes the next batch.
        self.assertEqual(bridge.step(), 100)
        events = inner.pending()
        self.assertEqual(
            [event["kind"] for event in events],
            ["started", "coverage", "progress", "coverage", "progress"],
        )
        self.assertEqual(
            [event["payload"] for event in self.coverage_events(events)],
            [
                {"segment_id": "s1", "start_ms": 0, "end_ms": 100},
                {"segment_id": "s1", "start_ms": 100, "end_ms": 200},
            ],
        )
        self.assertTrue(bridge.finish())
        events = inner.pending()
        self.assertEqual(
            [event["payload"] for event in self.coverage_events(events)],
            [
                {"segment_id": "s1", "start_ms": 0, "end_ms": 100},
                {"segment_id": "s1", "start_ms": 100, "end_ms": 200},
            ],
        )

    def test_finish_coverage_failure_is_safely_retryable(self) -> None:
        reader = self.make_reader()
        inner, journal = self.make_journal()
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=10_000,
        )
        self.assertTrue(bridge.start())
        self.assertEqual(bridge.step(), 100)
        journal.fail_next("coverage")

        with self.assertRaises(RuntimeError):
            bridge.finish()
        self.assertFalse(reader.is_exited)
        self.assertEqual(
            [event["kind"] for event in inner.pending()], ["started"]
        )

        self.assertTrue(bridge.finish())
        self.assertTrue(reader.is_exited)
        self.assertFalse(bridge.finish())
        events = inner.pending()
        self.assertEqual(
            [event["kind"] for event in events],
            ["started", "coverage", "ended"],
        )
        self.assertEqual(
            events[-2]["payload"],
            {"segment_id": "s1", "start_ms": 0, "end_ms": 100},
        )

    def test_partial_coverage_failure_retries_only_unwritten_interval(self) -> None:
        reader = self.make_reader()
        inner, journal = self.make_journal()
        bridge = ReaderBridge(
            reader,
            journal,
            profile_id="profile-1",
            pack_id="pack-1",
            progress_interval_ms=10_000,
        )
        self.assertTrue(bridge.start())
        self.assertEqual(bridge.step(), 100)
        self.assertTrue(reader.go_next())
        # The segment-change flush commits s1 coverage, then fails on s2.
        journal.fail_call("coverage", 2)
        with self.assertRaises(RuntimeError):
            bridge.step()
        self.assertFalse(reader.is_exited)
        self.assertEqual(
            [event["payload"] for event in self.coverage_events(
                inner.pending()
            )],
            [{"segment_id": "s1", "start_ms": 0, "end_ms": 100}],
        )

        self.assertTrue(bridge.finish())
        events = inner.pending()
        self.assertEqual(
            [event["payload"] for event in self.coverage_events(events)],
            [
                {"segment_id": "s1", "start_ms": 0, "end_ms": 100},
                {"segment_id": "s2", "start_ms": 0, "end_ms": 100},
            ],
        )
        self.assertEqual(events[-1]["kind"], "ended")


if __name__ == "__main__":
    unittest.main()
