"""Tests for R15-01 book-scan resume flow.

Uses a real SQLite-backed ``ProgressStore`` and generated PCM WAV files.
No audio hardware, clock, network, or git is used.
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
import uuid
import wave
from pathlib import Path

from device.reader.adapters.buttons import SHORT, ButtonEvent
from device.reader.player.navigation import NavigationController
from device.reader.session.resume import (
    CHOICE_CONTINUE,
    CHOICE_START_OVER,
    InvalidResumeCheckpointError,
    ReadingResumeSession,
    SessionStateError,
)
from device.reader.storage.progress import ProgressStore

CHILD_ID = "child-1"
BOOK_ID = "book-1"
EDITION_ID = "edition-1"


def make_wav(frames: int, frame_rate: int = 8000) -> tuple[bytes, bytes]:
    """Generate a mono 16-bit PCM WAV and return (wav_bytes, raw_pcm)."""
    pcm = bytearray()
    for index in range(frames):
        sample = (index * 37 + 11) & 0x7FFF
        pcm.extend(sample.to_bytes(2, "little"))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(frame_rate)
        wav_file.writeframes(bytes(pcm))
    return buffer.getvalue(), bytes(pcm)


class RecordingSink:
    """Callable playback sink that records every accepted chunk."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.data = bytearray()

    def __call__(self, pcm: bytes) -> int:
        self.chunks.append(pcm)
        self.data.extend(pcm)
        return len(pcm)


class EventIdentitySource:
    """Independent event-id and sequence provider for one session."""

    def __init__(self, prefix: str) -> None:
        self._prefix = prefix
        self._event_number = 0
        self._sequence = 0

    def next_event_id(self) -> str:
        self._event_number += 1
        return f"{self._prefix}-event-{self._event_number}"

    def next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence


class ResumeTestBase(unittest.TestCase):
    def setUp(self) -> None:
        # Prefer a directory next to the workspace, falling back to the system
        # temp directory when the working directory is not writable.
        candidate = Path.cwd() / (
            f"_test_reading_resume_{os.getpid()}_{uuid.uuid4().hex}"
        )
        try:
            candidate.mkdir(parents=True)
            self.root = candidate
            self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        except OSError:
            self._temp_dir = tempfile.TemporaryDirectory()
            self.addCleanup(self._temp_dir.cleanup)
            self.root = Path(self._temp_dir.name)
        self.db_path = self.root / "progress.sqlite3"

        self.wav_a, self.pcm_a = make_wav(8000, frame_rate=8000)
        self.wav_b, self.pcm_b = make_wav(8000, frame_rate=8000)
        self.path_a = self.root / "seg-a.wav"
        self.path_b = self.root / "seg-b.wav"
        self.path_a.write_bytes(self.wav_a)
        self.path_b.write_bytes(self.wav_b)

        self.segment_ids = ("seg-a", "seg-b")
        self.wav_sources = {"seg-a": self.path_a, "seg-b": self.path_b}
        self.frame_size = 2

    def make_store(self) -> ProgressStore:
        return ProgressStore(self.db_path)

    def identity(self, **overrides: str) -> dict[str, str]:
        values = {
            "child_id": CHILD_ID,
            "book_id": BOOK_ID,
            "edition_id": EDITION_ID,
            "session_id": "session-1",
        }
        values.update(overrides)
        return values

    def make_session(
        self,
        store: ProgressStore,
        sink: RecordingSink,
        *,
        session_id: str = "session-1",
        prefix: str = "session-1",
        identity_overrides: dict[str, str] | None = None,
        factory=None,
        segment_ids=None,
        wav_sources=None,
    ) -> ReadingResumeSession:
        identity_values = self.identity(session_id=session_id)
        if identity_overrides:
            identity_values.update(identity_overrides)
        ids = EventIdentitySource(prefix)
        kwargs = {}
        if factory is not None:
            kwargs["navigation_factory"] = factory
        return ReadingResumeSession(
            segment_ids or self.segment_ids,
            wav_sources or self.wav_sources,
            sink,
            identity=identity_values,
            progress_store=store,
            event_id_provider=ids,
            sequence_provider=ids,
            chunk_frames=400,
            **kwargs,
        )

    def seed_checkpoint(
        self,
        store: ProgressStore,
        *,
        segment_id: str = "seg-b",
        offset_ms: int = 250,
        child_id: str = CHILD_ID,
        book_id: str = BOOK_ID,
        edition_id: str = EDITION_ID,
        session_id: str = "old-session",
    ) -> None:
        checkpoint = {
            "child_id": child_id,
            "book_id": book_id,
            "edition_id": edition_id,
            "session_id": session_id,
            "segment_id": segment_id,
            "offset_ms": offset_ms,
        }
        store.save(
            checkpoint,
            {
                "event_id": f"seed-{child_id}-{book_id}-{edition_id}-{segment_id}-{offset_ms}",
                "session_id": session_id,
                "seq": 1,
                "payload": checkpoint,
            },
        )


class NoCheckpointTests(ResumeTestBase):
    def test_no_checkpoint_starts_at_beginning(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        sink = RecordingSink()

        session = self.make_session(store, sink)

        self.assertFalse(session.has_checkpoint)
        self.assertFalse(session.awaiting_choice)
        self.assertTrue(session.choice_made)
        self.assertIsNotNone(session.navigation)
        self.assertEqual(session.current_segment_id, "seg-a")
        self.assertEqual(session.position_frames, 0)
        self.assertEqual(session.offset_ms, 0)
        self.assertEqual(sink.data, b"")

        emitted = session.step()
        self.assertEqual(emitted, 400)
        self.assertEqual(
            bytes(sink.data),
            self.pcm_a[: 400 * self.frame_size],
        )


class ReopenAndContinueTests(ResumeTestBase):
    def test_finish_then_reopen_continue_exact_position(self) -> None:
        store = self.make_store()
        sink_before = RecordingSink()
        first = self.make_session(store, sink_before)

        self.assertTrue(first.go_next())
        self.assertEqual(first.current_segment_id, "seg-b")
        for _ in range(5):
            self.assertEqual(first.step(), 400)
        self.assertEqual(first.position_frames, 2000)
        self.assertEqual(first.offset_ms, 250)

        # Finish through the existing button/identity/event handling.
        self.assertTrue(first.handle_button(ButtonEvent("finish", SHORT)))
        self.assertTrue(first.is_exited)
        saved = store.get_checkpoint(CHILD_ID, BOOK_ID, EDITION_ID)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["segment_id"], "seg-b")
        self.assertEqual(saved["offset_ms"], 250)
        self.assertEqual(saved["session_id"], "session-1")
        # The finish event was persisted by ProgressStore.save.
        pending = store.pending_events("session-1")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["payload"], saved)
        store.close()

        # Reopen the same SQLite file with a fresh store and session.
        reopened_store = self.make_store()
        self.addCleanup(reopened_store.close)
        sink = RecordingSink()
        factory_calls: list[dict[str, object]] = []

        def factory(**kwargs):
            factory_calls.append(kwargs)
            return NavigationController(**kwargs)

        session = self.make_session(
            reopened_store,
            sink,
            session_id="session-2",
            prefix="session-2",
            factory=factory,
        )

        # Choice is presented, but no navigation/player/audio exists yet.
        self.assertTrue(session.has_checkpoint)
        self.assertTrue(session.awaiting_choice)
        self.assertTrue(session.can_continue)
        self.assertEqual(session.choices, (CHOICE_CONTINUE, CHOICE_START_OVER))
        self.assertIsNone(session.navigation)
        self.assertEqual(factory_calls, [])
        self.assertEqual(sink.data, b"")
        self.assertEqual(session.step(), 0)
        self.assertFalse(
            session.handle_button(ButtonEvent("next", SHORT))
        )
        self.assertFalse(
            session.handle_button(ButtonEvent("finish", SHORT))
        )
        self.assertEqual(factory_calls, [])
        self.assertEqual(sink.data, b"")

        navigation = session.continue_reading()

        self.assertIs(navigation, session.navigation)
        self.assertEqual(len(factory_calls), 1)
        self.assertEqual(factory_calls[0]["initial_segment_id"], "seg-b")
        self.assertFalse(session.awaiting_choice)
        self.assertEqual(session.selected_choice, CHOICE_CONTINUE)
        self.assertEqual(session.current_segment_id, "seg-b")
        self.assertEqual(session.position_frames, 2000)
        self.assertEqual(session.offset_ms, 250)
        self.assertEqual(session.played_frames, 0)
        self.assertEqual(sink.data, b"")

        # The very first emitted bytes after resume are the saved position.
        self.assertEqual(session.step(), 400)
        expected_start = 2000 * self.frame_size
        expected_end = (2000 + 400) * self.frame_size
        self.assertEqual(bytes(sink.data), self.pcm_b[expected_start:expected_end])
        self.assertEqual(session.position_frames, 2400)
        self.assertEqual(session.offset_ms, 300)

        # Finish from the resumed session updates the same checkpoint key.
        self.assertTrue(session.finish())
        updated = reopened_store.get_checkpoint(CHILD_ID, BOOK_ID, EDITION_ID)
        self.assertEqual(updated["segment_id"], "seg-b")
        self.assertEqual(updated["offset_ms"], 300)
        self.assertEqual(updated["session_id"], "session-2")


class StartOverTests(ResumeTestBase):
    def test_start_over_ignores_saved_position_and_starts_first_segment(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        self.seed_checkpoint(store, segment_id="seg-b", offset_ms=250)
        sink = RecordingSink()
        factory_calls: list[dict[str, object]] = []

        def factory(**kwargs):
            factory_calls.append(kwargs)
            return NavigationController(**kwargs)

        session = self.make_session(store, sink, factory=factory)
        self.assertTrue(session.awaiting_choice)
        self.assertEqual(factory_calls, [])
        self.assertEqual(sink.data, b"")

        navigation = session.start_over()

        self.assertIs(navigation, session.navigation)
        self.assertEqual(len(factory_calls), 1)
        self.assertEqual(factory_calls[0]["initial_segment_id"], "seg-a")
        self.assertFalse(session.awaiting_choice)
        self.assertEqual(session.selected_choice, CHOICE_START_OVER)
        self.assertEqual(session.current_segment_id, "seg-a")
        self.assertEqual(session.position_frames, 0)
        self.assertEqual(session.offset_ms, 0)
        self.assertEqual(sink.data, b"")

        self.assertEqual(session.step(), 400)
        self.assertEqual(bytes(sink.data), self.pcm_a[: 400 * self.frame_size])

    def test_choose_token_start_over(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        self.seed_checkpoint(store, segment_id="seg-b", offset_ms=250)
        sink = RecordingSink()
        session = self.make_session(store, sink)
        session.choose("start over")
        self.assertEqual(session.current_segment_id, "seg-a")
        self.assertEqual(session.position_frames, 0)


class InvalidCheckpointTests(ResumeTestBase):
    def test_stale_segment_rejected_and_explicit_restart_allowed(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        self.seed_checkpoint(store, segment_id="stale-segment", offset_ms=0)
        sink = RecordingSink()
        factory_calls: list[dict[str, object]] = []

        def factory(**kwargs):
            factory_calls.append(kwargs)
            return NavigationController(**kwargs)

        session = self.make_session(store, sink, factory=factory)

        self.assertTrue(session.has_checkpoint)
        self.assertTrue(session.awaiting_choice)
        self.assertFalse(session.can_continue)
        self.assertIsNotNone(session.resume_error)
        self.assertEqual(session.choices, (CHOICE_START_OVER,))
        self.assertIsNone(session.navigation)
        self.assertEqual(factory_calls, [])
        self.assertEqual(sink.data, b"")

        with self.assertRaises(InvalidResumeCheckpointError) as caught:
            session.continue_reading()
        self.assertEqual(caught.exception.reason, "stale_segment")
        self.assertIsNone(session.navigation)
        self.assertTrue(session.awaiting_choice)
        self.assertEqual(factory_calls, [])
        self.assertEqual(sink.data, b"")

        # Explicit restart is still available and starts at the beginning.
        session.start_over()
        self.assertEqual(len(factory_calls), 1)
        self.assertEqual(session.current_segment_id, "seg-a")
        self.assertEqual(session.position_frames, 0)
        self.assertEqual(session.step(), 400)
        self.assertEqual(bytes(sink.data), self.pcm_a[: 400 * self.frame_size])

    def test_offset_beyond_duration_rejected_and_restart_allowed(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        # seg-a is 8000 frames at 8000 Hz = 1000 ms; 1001 ms is out of range.
        self.seed_checkpoint(store, segment_id="seg-a", offset_ms=1001)
        sink = RecordingSink()
        factory_calls: list[dict[str, object]] = []

        def factory(**kwargs):
            factory_calls.append(kwargs)
            return NavigationController(**kwargs)

        session = self.make_session(store, sink, factory=factory)

        self.assertTrue(session.has_checkpoint)
        self.assertFalse(session.can_continue)
        self.assertEqual(session.choices, (CHOICE_START_OVER,))
        self.assertIsNone(session.navigation)

        with self.assertRaises(InvalidResumeCheckpointError) as caught:
            session.choose("continue")
        self.assertEqual(caught.exception.reason, "offset_out_of_range")
        self.assertIsNone(session.navigation)
        self.assertEqual(factory_calls, [])
        self.assertEqual(sink.data, b"")

        session.restart()
        self.assertEqual(len(factory_calls), 1)
        self.assertEqual(session.current_segment_id, "seg-a")
        self.assertEqual(session.position_frames, 0)
        self.assertEqual(session.step(), 400)
        self.assertEqual(bytes(sink.data), self.pcm_a[: 400 * self.frame_size])

    def test_resume_offset_is_converted_and_bounded_to_audio_duration(self) -> None:
        # 1000 frames at 44100 Hz is ~22.676 ms; round(duration_ms) == 23.
        # That saved millisecond value converts to slightly beyond the final
        # frame and must be bounded to total_frames, not rejected or overshot.
        short_wav, short_pcm = make_wav(1000, frame_rate=44100)
        store = self.make_store()
        self.addCleanup(store.close)
        self.seed_checkpoint(store, segment_id="short", offset_ms=23)
        sink = RecordingSink()

        session = self.make_session(
            store,
            sink,
            segment_ids=("short",),
            wav_sources={"short": short_wav},
        )

        self.assertTrue(session.can_continue)
        self.assertEqual(session.resume_plan["offset_frames"], 1000)
        session.continue_reading()
        self.assertEqual(session.current_segment_id, "short")
        self.assertEqual(session.total_frames, 1000)
        self.assertEqual(session.position_frames, 1000)
        self.assertTrue(session.player.is_finished)
        self.assertEqual(session.step(), 0)
        self.assertEqual(sink.data, b"")


class StoreOwnershipTests(ResumeTestBase):
    def test_close_does_not_close_shared_progress_store(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        close_calls: list[bool] = []
        original_close = store.close

        def tracking_close() -> None:
            close_calls.append(True)
            original_close()

        store.close = tracking_close  # type: ignore[method-assign]

        first_sink = RecordingSink()
        second_sink = RecordingSink()
        first = self.make_session(store, first_sink)
        second = self.make_session(
            store,
            second_sink,
            session_id="session-2",
            prefix="session-2",
        )

        with first:
            self.assertEqual(first.step(), 400)
        self.assertEqual(close_calls, [])

        # Closing one session must leave the shared store and the other
        # session fully usable.
        self.assertEqual(second.step(), 400)
        self.assertEqual(
            bytes(second_sink.data), self.pcm_a[: 400 * self.frame_size]
        )
        self.assertTrue(second.finish())
        saved = store.get_checkpoint(CHILD_ID, BOOK_ID, EDITION_ID)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["session_id"], "session-2")
        self.assertEqual(close_calls, [])

        second.close()
        self.assertEqual(close_calls, [])
        self.assertEqual(
            store.get_checkpoint(CHILD_ID, BOOK_ID, EDITION_ID)["session_id"],
            "session-2",
        )


class ClosedSessionTests(ResumeTestBase):
    def test_close_rejects_all_operations_without_audio_or_persistence(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        sink = RecordingSink()
        factory_calls: list[dict[str, object]] = []
        close_calls: list[bool] = []

        def factory(**kwargs):
            factory_calls.append(kwargs)
            navigation = NavigationController(**kwargs)
            navigation.close = lambda: close_calls.append(True)
            return navigation

        session = self.make_session(store, sink, factory=factory)
        self.assertIsNotNone(session.navigation)
        self.assertFalse(session.is_closed)
        self.assertEqual(len(factory_calls), 1)

        session.close()
        self.assertTrue(session.is_closed)
        self.assertTrue(session.closed)
        # Closing is idempotent and only closes session-owned navigation.
        session.close()
        self.assertEqual(close_calls, [True])

        operations = (
            ("step", session.step),
            ("pause", session.pause),
            ("resume", session.resume),
            ("toggle_pause", session.toggle_pause),
            ("go_previous", session.go_previous),
            ("go_next", session.go_next),
            ("finish", session.finish),
            (
                "handle_button",
                lambda: session.handle_button(ButtonEvent("finish", SHORT)),
            ),
            ("continue", session.continue_reading),
            ("start_over", session.start_over),
            ("choose", lambda: session.choose("start over")),
        )
        for name, operation in operations:
            with self.subTest(operation=name):
                with self.assertRaises(SessionStateError):
                    operation()

        self.assertEqual(len(factory_calls), 1)
        self.assertEqual(sink.data, b"")
        self.assertIsNone(store.get_checkpoint(CHILD_ID, BOOK_ID, EDITION_ID))
        self.assertEqual(store.pending_events("session-1"), [])

    def test_close_before_choice_blocks_navigation_and_keeps_store_open(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        self.seed_checkpoint(store, segment_id="seg-b", offset_ms=250)
        sink = RecordingSink()
        factory_calls: list[dict[str, object]] = []

        def factory(**kwargs):
            factory_calls.append(kwargs)
            return NavigationController(**kwargs)

        session = self.make_session(store, sink, factory=factory)
        self.assertTrue(session.awaiting_choice)
        self.assertIsNone(session.navigation)

        session.close()
        session.close()

        operations = (
            ("continue", session.continue_reading),
            ("start_over", session.start_over),
            ("choose_continue", lambda: session.choose("continue")),
            ("choose_start_over", lambda: session.choose("start over")),
            ("resume", session.resume),
            ("step", session.step),
            ("finish", session.finish),
            (
                "handle_button",
                lambda: session.handle_button(ButtonEvent("finish", SHORT)),
            ),
        )
        for name, operation in operations:
            with self.subTest(operation=name):
                with self.assertRaises(SessionStateError):
                    operation()

        self.assertEqual(factory_calls, [])
        self.assertIsNone(session.navigation)
        self.assertEqual(sink.data, b"")
        saved = store.get_checkpoint(CHILD_ID, BOOK_ID, EDITION_ID)
        self.assertEqual(saved["session_id"], "old-session")
        self.assertEqual(saved["segment_id"], "seg-b")
        self.assertEqual(saved["offset_ms"], 250)
        self.assertEqual(store.pending_events("session-1"), [])

        # The injected store is shared, not session-owned: it remains usable.
        store.ack("seed-child-1-book-1-edition-1-seg-b-250")
        self.assertEqual(store.pending_events(CHILD_ID), [])


class IdentityScopeTests(ResumeTestBase):
    def test_checkpoint_is_not_shared_across_identity_dimensions(self) -> None:
        store = self.make_store()
        self.addCleanup(store.close)
        self.seed_checkpoint(store, segment_id="seg-b", offset_ms=250)

        mismatches = (
            {"child_id": "child-2"},
            {"book_id": "book-2"},
            {"edition_id": "edition-2"},
        )
        for index, override in enumerate(mismatches):
            with self.subTest(override=override):
                sink = RecordingSink()
                session = self.make_session(
                    store,
                    sink,
                    session_id=f"other-session-{index}",
                    prefix=f"other-{index}",
                    identity_overrides=override,
                )
                self.assertFalse(session.has_checkpoint)
                self.assertFalse(session.awaiting_choice)
                self.assertIsNotNone(session.navigation)
                self.assertEqual(session.current_segment_id, "seg-a")
                self.assertEqual(session.position_frames, 0)
                self.assertEqual(sink.data, b"")

        # The original identity's checkpoint is still untouched.
        original = store.get_checkpoint(CHILD_ID, BOOK_ID, EDITION_ID)
        self.assertIsNotNone(original)
        self.assertEqual(original["segment_id"], "seg-b")
        self.assertEqual(original["offset_ms"], 250)


if __name__ == "__main__":
    unittest.main()
