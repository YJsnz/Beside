"""R15-02 verification: checkpoints are isolated by child/book/edition.

These tests exercise the real ``ReadingResumeSession``,
``NavigationController``, and SQLite-backed ``ProgressStore`` together.  Audio
is generated in-memory as real PCM WAV data, and a fake sink records every
chunk that reaches the output boundary.
"""

from __future__ import annotations

import io
import itertools
import os
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.player.navigation import NavigationController
from device.reader.session.resume import (
    InvalidResumeCheckpointError,
    ReadingResumeSession,
)
from device.reader.storage.progress import ProgressStore

FRAME_RATE = 8000
FRAMES_PER_SEGMENT = 8000  # one second of 16-bit mono PCM
BYTES_PER_FRAME = 2
SEGMENT_IDS = ("seg-1", "seg-2", "seg-3")
SEED_SEGMENT = "seg-3"
SEED_OFFSET_MS = 500  # exactly 4000 frames at 8000 Hz
SEED_OFFSET_FRAMES = 4000
CHUNK_FRAMES = 512


class FakeSink:
    """A sink that records accepted PCM chunks without touching hardware."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, pcm: bytes) -> int:
        self.chunks.append(bytes(pcm))
        return len(pcm)

    @property
    def data(self) -> bytes:
        return b"".join(self.chunks)


def make_wav(seed: int) -> tuple[bytes, bytes]:
    """Return distinct generated ``(wav_bytes, pcm_bytes)`` for one segment."""
    samples = [
        ((seed * 4001 + index * 17) % 60000) - 30000
        for index in range(FRAMES_PER_SEGMENT)
    ]
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(BYTES_PER_FRAME)
        wav_file.setframerate(FRAME_RATE)
        wav_file.writeframes(pcm)
    return buffer.getvalue(), pcm


def make_providers(tag: str):
    """Return fresh, deterministic event-id and sequence providers."""
    event_numbers = itertools.count(1)
    sequence_numbers = itertools.count(1)

    def next_event_id() -> str:
        return f"event-{tag}-{next(event_numbers)}"

    def next_sequence() -> int:
        return next(sequence_numbers)

    return next_event_id, next_sequence


def seed_checkpoint(
    store: ProgressStore,
    *,
    child_id: str,
    book_id: str,
    edition_id: str,
    segment_id: str,
    offset_ms: int,
    session_id: str = "seed-session",
    event_id: str = "seed-event",
    seq: int = 1,
) -> dict:
    checkpoint = {
        "child_id": child_id,
        "book_id": book_id,
        "edition_id": edition_id,
        "session_id": session_id,
        "segment_id": segment_id,
        "offset_ms": offset_ms,
    }
    event = {
        "event_id": event_id,
        "session_id": session_id,
        "seq": seq,
        "payload": dict(checkpoint),
    }
    store.save(checkpoint, event)
    return checkpoint


class MaliciousStore:
    """Wraps a real store but returns an attacker-chosen checkpoint result."""

    def __init__(self, real_store: ProgressStore, result: object) -> None:
        self._real_store = real_store
        self._result = result
        self.calls: list[tuple[str, str, str]] = []

    def get_checkpoint(self, child_id: str, book_id: str, edition_id: str):
        self.calls.append((child_id, book_id, edition_id))
        if isinstance(self._result, dict):
            return dict(self._result)
        return self._result

    def save(self, checkpoint, event) -> None:
        self._real_store.save(checkpoint, event)


class CheckpointIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        # Keep the SQLite file next to the tests so the test works even when
        # the process-wide temporary directory is read-only or unavailable.
        fd, database_path = tempfile.mkstemp(
            dir=ROOT / "tests", prefix="checkpoint_isolation_", suffix=".sqlite"
        )
        os.close(fd)
        self.db_path = Path(database_path)
        self.store = ProgressStore(self.db_path)
        self.addCleanup(self._remove_database_files)
        self.addCleanup(self.store.close)

        self.wavs: dict[str, bytes] = {}
        self.pcm: dict[str, bytes] = {}
        for number, segment_id in enumerate(SEGMENT_IDS, start=1):
            wav_bytes, pcm_bytes = make_wav(number)
            self.wavs[segment_id] = wav_bytes
            self.pcm[segment_id] = pcm_bytes

    def _remove_database_files(self) -> None:
        for suffix in ("", "-journal", "-wal", "-shm"):
            candidate = Path(str(self.db_path) + suffix)
            try:
                candidate.unlink()
            except FileNotFoundError:
                pass

    def open_session(
        self,
        *,
        store=None,
        sink: FakeSink,
        child_id: str,
        book_id: str,
        edition_id: str,
        session_id: str,
        tag: str,
        chunk_frames: int = CHUNK_FRAMES,
    ) -> ReadingResumeSession:
        event_id_provider, sequence_provider = make_providers(tag)
        return ReadingResumeSession(
            SEGMENT_IDS,
            self.wavs,
            sink,
            child_id=child_id,
            book_id=book_id,
            edition_id=edition_id,
            session_id=session_id,
            progress_store=self.store if store is None else store,
            event_id_provider=event_id_provider,
            sequence_provider=sequence_provider,
            chunk_frames=chunk_frames,
        )

    def play_to_finish(self, session: ReadingResumeSession) -> int:
        total = 0
        for _ in range(1000):
            emitted = session.step()
            if emitted == 0:
                break
            total += emitted
        else:  # pragma: no cover - guards against an accidental infinite loop
            self.fail("session did not stop emitting audio")
        self.assertTrue(session.is_finished)
        return total

    def seed_original(self) -> dict:
        return seed_checkpoint(
            self.store,
            child_id="child-A",
            book_id="book-A",
            edition_id="edition-A",
            segment_id=SEED_SEGMENT,
            offset_ms=SEED_OFFSET_MS,
        )

    def test_changed_identity_starts_fresh_and_saves_isolated_checkpoint(self):
        original = self.seed_original()
        variants = [
            ("child", "child-B", "book-A", "edition-A"),
            ("book", "child-A", "book-B", "edition-A"),
            ("edition", "child-A", "book-A", "edition-B"),
        ]

        for label, child_id, book_id, edition_id in variants:
            with self.subTest(changed=label):
                sink = FakeSink()
                session = self.open_session(
                    sink=sink,
                    child_id=child_id,
                    book_id=book_id,
                    edition_id=edition_id,
                    session_id=f"session-{label}",
                    tag=label,
                )
                self.addCleanup(session.close)

                # No checkpoint exists for this exact identity key, so the
                # session starts immediately at segment one, frame zero.
                self.assertFalse(session.has_checkpoint)
                self.assertIsNone(session.saved_checkpoint)
                self.assertFalse(session.awaiting_choice)
                self.assertFalse(session.can_continue)
                self.assertFalse(session.resume_available)
                self.assertEqual(session.choices, ())
                self.assertIsInstance(session.navigation, NavigationController)
                self.assertEqual(session.current_segment_id, SEGMENT_IDS[0])
                self.assertEqual(session.current_index, 0)
                self.assertEqual(session.position_frames, 0)
                self.assertEqual(session.offset_ms, 0)
                self.assertTrue(session.is_playing)
                self.assertEqual(sink.chunks, [])

                played = self.play_to_finish(session)
                self.assertEqual(played, FRAMES_PER_SEGMENT)
                self.assertEqual(session.played_frames, FRAMES_PER_SEGMENT)
                self.assertEqual(sink.data, self.pcm[SEGMENT_IDS[0]])
                for chunk in sink.chunks[:-1]:
                    self.assertEqual(
                        len(chunk), CHUNK_FRAMES * BYTES_PER_FRAME
                    )

                self.assertTrue(session.finish())
                saved = self.store.get_checkpoint(
                    child_id, book_id, edition_id
                )
                self.assertEqual(
                    saved,
                    {
                        "child_id": child_id,
                        "book_id": book_id,
                        "edition_id": edition_id,
                        "session_id": f"session-{label}",
                        "segment_id": SEGMENT_IDS[0],
                        "offset_ms": 1000,
                    },
                )

                # Saving under another identity must never disturb the seed row.
                self.assertEqual(
                    self.store.get_checkpoint(
                        "child-A", "book-A", "edition-A"
                    ),
                    original,
                )

        self.assertEqual(
            self.store.get_checkpoint("child-A", "book-A", "edition-A"),
            original,
        )

    def test_reopen_original_resumes_after_other_identities_save(self):
        original = self.seed_original()

        # Changed identities each create and finish their own checkpoint.
        for label, child_id, book_id, edition_id in [
            ("child", "child-B", "book-A", "edition-A"),
            ("book", "child-A", "book-B", "edition-A"),
            ("edition", "child-A", "book-A", "edition-B"),
        ]:
            sink = FakeSink()
            changed = self.open_session(
                sink=sink,
                child_id=child_id,
                book_id=book_id,
                edition_id=edition_id,
                session_id=f"session-{label}",
                tag=label,
            )
            self.addCleanup(changed.close)
            self.play_to_finish(changed)
            self.assertTrue(changed.finish())
            self.assertEqual(
                self.store.get_checkpoint(
                    "child-A", "book-A", "edition-A"
                ),
                original,
            )

        # Reopen through a brand-new SQLite store instance to prove that the
        # original row persisted untouched and drives the resume choice.
        reopened_store = ProgressStore(self.db_path)
        self.addCleanup(reopened_store.close)
        sink = FakeSink()
        resumed = self.open_session(
            store=reopened_store,
            sink=sink,
            child_id="child-A",
            book_id="book-A",
            edition_id="edition-A",
            session_id="session-original-reopen",
            tag="original-reopen",
        )
        self.addCleanup(resumed.close)

        self.assertTrue(resumed.awaiting_choice)
        self.assertTrue(resumed.can_continue)
        self.assertEqual(resumed.choices, ("continue", "start_over"))
        self.assertEqual(resumed.saved_checkpoint, original)
        self.assertIsNone(resumed.navigation)
        self.assertIsNone(resumed.current_segment_id)
        self.assertIsNone(resumed.current_index)
        self.assertIsNone(resumed.player)
        self.assertEqual(resumed.resume_error, None)
        self.assertEqual(
            resumed.resume_plan,
            {
                "segment_id": SEED_SEGMENT,
                "offset_ms": SEED_OFFSET_MS,
                "offset_frames": SEED_OFFSET_FRAMES,
                "frame_rate": FRAME_RATE,
                "total_frames": FRAMES_PER_SEGMENT,
            },
        )

        # Nothing is emitted or constructed before the explicit choice.
        self.assertEqual(resumed.step(), 0)
        self.assertEqual(sink.chunks, [])
        self.assertIsNone(resumed.navigation)

        navigation = resumed.continue_reading()
        self.assertIsInstance(navigation, NavigationController)
        self.assertIs(resumed.navigation, navigation)
        self.assertEqual(resumed.choice, "continue")
        self.assertEqual(resumed.current_segment_id, SEED_SEGMENT)
        self.assertEqual(resumed.current_index, SEGMENT_IDS.index(SEED_SEGMENT))
        self.assertEqual(resumed.position_frames, SEED_OFFSET_FRAMES)
        self.assertEqual(resumed.offset_ms, SEED_OFFSET_MS)
        self.assertEqual(resumed.player.start_offset_frames, SEED_OFFSET_FRAMES)
        self.assertEqual(sink.chunks, [])

        played = self.play_to_finish(resumed)
        self.assertEqual(played, FRAMES_PER_SEGMENT - SEED_OFFSET_FRAMES)
        expected_tail = self.pcm[SEED_SEGMENT][
            SEED_OFFSET_FRAMES * BYTES_PER_FRAME:
        ]
        self.assertEqual(sink.data, expected_tail)
        self.assertEqual(
            resumed.played_frames, FRAMES_PER_SEGMENT - SEED_OFFSET_FRAMES
        )
        self.assertEqual(resumed.position_frames, FRAMES_PER_SEGMENT)
        self.assertAlmostEqual(resumed.elapsed_seconds, 0.5)

        # The original stored checkpoint remains the untouched seed snapshot.
        self.assertEqual(
            reopened_store.get_checkpoint("child-A", "book-A", "edition-A"),
            original,
        )

    def test_malicious_mismatched_store_result_cannot_be_resumed(self):
        original = self.seed_original()

        for label, child_id, book_id, edition_id in [
            ("child", "child-B", "book-A", "edition-A"),
            ("book", "child-A", "book-B", "edition-A"),
            ("edition", "child-A", "book-A", "edition-B"),
        ]:
            with self.subTest(mismatched=label):
                # A compromised/buggy store ignores the requested key and
                # hands back the original child's checkpoint.
                malicious = MaliciousStore(self.store, original)
                sink = FakeSink()
                session = self.open_session(
                    store=malicious,
                    sink=sink,
                    child_id=child_id,
                    book_id=book_id,
                    edition_id=edition_id,
                    session_id=f"malicious-{label}",
                    tag=f"malicious-{label}",
                )
                self.addCleanup(session.close)

                self.assertEqual(
                    malicious.calls,
                    [(child_id, book_id, edition_id)],
                )
                self.assertTrue(session.awaiting_choice)
                self.assertFalse(session.can_continue)
                self.assertFalse(session.resume_available)
                self.assertIsNotNone(session.resume_error)
                self.assertEqual(session.resume_error.reason, "identity_mismatch")
                self.assertIsNone(session.resume_plan)
                self.assertEqual(session.choices, ("start_over",))
                self.assertIsNone(session.navigation)
                self.assertIsNone(session.player)
                self.assertEqual(session.state, "awaiting_choice")

                # Resuming the foreign checkpoint is rejected without building
                # a player, consuming the checkpoint, or emitting audio.
                with self.assertRaises(InvalidResumeCheckpointError) as caught:
                    session.continue_reading()
                self.assertEqual(caught.exception.reason, "identity_mismatch")
                self.assertIsNone(session.navigation)
                self.assertEqual(sink.chunks, [])
                self.assertEqual(session.step(), 0)
                self.assertFalse(session.finish())
                self.assertEqual(sink.chunks, [])

                # The rejected identity still has no checkpoint of its own.
                self.assertIsNone(
                    self.store.get_checkpoint(child_id, book_id, edition_id)
                )
                self.assertEqual(
                    self.store.get_checkpoint(
                        "child-A", "book-A", "edition-A"
                    ),
                    original,
                )

                # Explicit start-over is the only allowed resolution and
                # begins at the first segment with zero offset.
                navigation = session.start_over()
                self.assertIsInstance(navigation, NavigationController)
                self.assertEqual(session.choice, "start_over")
                self.assertEqual(session.current_segment_id, SEGMENT_IDS[0])
                self.assertEqual(session.position_frames, 0)
                self.assertEqual(session.offset_ms, 0)
                self.play_to_finish(session)
                self.assertEqual(sink.data, self.pcm[SEGMENT_IDS[0]])
                self.assertTrue(session.finish())
                saved = self.store.get_checkpoint(child_id, book_id, edition_id)
                self.assertIsNotNone(saved)
                self.assertEqual(saved["child_id"], child_id)
                self.assertEqual(saved["book_id"], book_id)
                self.assertEqual(saved["edition_id"], edition_id)
                self.assertEqual(saved["segment_id"], SEGMENT_IDS[0])
                self.assertEqual(
                    self.store.get_checkpoint(
                        "child-A", "book-A", "edition-A"
                    ),
                    original,
                )

        # Switching back to the legitimate store still resumes original A.
        sink = FakeSink()
        legit_original = self.open_session(
            sink=sink,
            child_id="child-A",
            book_id="book-A",
            edition_id="edition-A",
            session_id="session-original-after-malicious",
            tag="original-after-malicious",
        )
        self.addCleanup(legit_original.close)
        self.assertTrue(legit_original.awaiting_choice)
        self.assertTrue(legit_original.can_continue)
        self.assertEqual(legit_original.choices, ("continue", "start_over"))
        legit_original.continue_reading()
        self.assertEqual(legit_original.current_segment_id, SEED_SEGMENT)
        self.assertEqual(legit_original.position_frames, SEED_OFFSET_FRAMES)
        self.assertEqual(legit_original.offset_ms, SEED_OFFSET_MS)
        self.assertEqual(sink.chunks, [])
        self.play_to_finish(legit_original)
        self.assertEqual(
            sink.data,
            self.pcm[SEED_SEGMENT][SEED_OFFSET_FRAMES * BYTES_PER_FRAME:],
        )

    def test_malicious_invalid_checkpoint_results_cannot_be_resumed(self):
        original = self.seed_original()
        base = dict(original)
        cases = {
            "missing_field": {
                key: value
                for key, value in base.items()
                if key != "offset_ms"
            },
            "negative_offset": {**base, "offset_ms": -1},
            "bool_offset": {**base, "offset_ms": True},
            "stale_segment": {**base, "segment_id": "seg-missing"},
            "offset_out_of_range": {**base, "offset_ms": 1001},
        }
        expected_reasons = {
            "missing_field": "malformed_checkpoint",
            "negative_offset": "invalid_offset",
            "bool_offset": "invalid_offset",
            "stale_segment": "stale_segment",
            "offset_out_of_range": "offset_out_of_range",
        }

        for case_name, bad_checkpoint in cases.items():
            with self.subTest(case=case_name):
                malicious = MaliciousStore(self.store, bad_checkpoint)
                sink = FakeSink()
                session = self.open_session(
                    store=malicious,
                    sink=sink,
                    child_id="child-A",
                    book_id="book-A",
                    edition_id="edition-A",
                    session_id=f"malicious-invalid-{case_name}",
                    tag=f"malicious-invalid-{case_name}",
                )
                self.addCleanup(session.close)

                self.assertTrue(session.awaiting_choice)
                self.assertFalse(session.can_continue)
                self.assertEqual(
                    session.resume_error.reason,
                    expected_reasons[case_name],
                )
                self.assertEqual(session.choices, ("start_over",))
                with self.assertRaises(InvalidResumeCheckpointError) as caught:
                    session.choose("continue")
                self.assertEqual(
                    caught.exception.reason,
                    expected_reasons[case_name],
                )
                self.assertIsNone(session.navigation)
                self.assertEqual(sink.chunks, [])
                self.assertEqual(session.step(), 0)

                session.start_over()
                self.assertEqual(session.current_segment_id, SEGMENT_IDS[0])
                self.assertEqual(session.position_frames, 0)
                self.play_to_finish(session)
                self.assertEqual(sink.data, self.pcm[SEGMENT_IDS[0]])
                self.assertEqual(
                    self.store.get_checkpoint(
                        "child-A", "book-A", "edition-A"
                    ),
                    original,
                )

    def test_switching_back_between_identities_uses_each_checkpoint(self):
        original = self.seed_original()

        # Child B reads only part of segment one and saves its own checkpoint.
        sink_b = FakeSink()
        session_b = self.open_session(
            sink=sink_b,
            child_id="child-B",
            book_id="book-A",
            edition_id="edition-A",
            session_id="session-child-B-first",
            tag="child-B-first",
        )
        self.addCleanup(session_b.close)
        self.assertFalse(session_b.awaiting_choice)
        self.assertEqual(session_b.current_segment_id, SEGMENT_IDS[0])
        self.assertEqual(session_b.step(), CHUNK_FRAMES)
        self.assertEqual(session_b.step(), CHUNK_FRAMES)
        self.assertEqual(session_b.position_frames, 2 * CHUNK_FRAMES)
        self.assertEqual(session_b.offset_ms, 128)
        self.assertTrue(session_b.finish())
        child_b_checkpoint = {
            "child_id": "child-B",
            "book_id": "book-A",
            "edition_id": "edition-A",
            "session_id": "session-child-B-first",
            "segment_id": SEGMENT_IDS[0],
            "offset_ms": 128,
        }
        self.assertEqual(
            self.store.get_checkpoint("child-B", "book-A", "edition-A"),
            child_b_checkpoint,
        )
        self.assertEqual(
            self.store.get_checkpoint("child-A", "book-A", "edition-A"),
            original,
        )

        # Switch back to original child A: it must still resume its own later
        # segment/offset, not child B's checkpoint.
        sink_a = FakeSink()
        session_a = self.open_session(
            sink=sink_a,
            child_id="child-A",
            book_id="book-A",
            edition_id="edition-A",
            session_id="session-child-A-second",
            tag="child-A-second",
        )
        self.addCleanup(session_a.close)
        self.assertTrue(session_a.awaiting_choice)
        self.assertEqual(session_a.saved_checkpoint, original)
        self.assertEqual(
            session_a.resume_plan["segment_id"], SEED_SEGMENT
        )
        self.assertEqual(
            session_a.resume_plan["offset_frames"], SEED_OFFSET_FRAMES
        )
        session_a.continue_reading()
        self.assertEqual(session_a.current_segment_id, SEED_SEGMENT)
        self.assertEqual(session_a.position_frames, SEED_OFFSET_FRAMES)
        self.assertEqual(session_a.offset_ms, SEED_OFFSET_MS)
        self.play_to_finish(session_a)
        self.assertEqual(
            sink_a.data,
            self.pcm[SEED_SEGMENT][SEED_OFFSET_FRAMES * BYTES_PER_FRAME:],
        )

        # Switch forward to child B again: its own saved partial position is
        # awaiting a choice and resumes exactly there.
        sink_b2 = FakeSink()
        session_b2 = self.open_session(
            sink=sink_b2,
            child_id="child-B",
            book_id="book-A",
            edition_id="edition-A",
            session_id="session-child-B-second",
            tag="child-B-second",
        )
        self.addCleanup(session_b2.close)
        self.assertTrue(session_b2.awaiting_choice)
        self.assertTrue(session_b2.can_continue)
        self.assertEqual(
            session_b2.saved_checkpoint, child_b_checkpoint
        )
        session_b2.choose("continue")
        self.assertEqual(session_b2.current_segment_id, SEGMENT_IDS[0])
        self.assertEqual(session_b2.position_frames, 2 * CHUNK_FRAMES)
        self.assertEqual(session_b2.offset_ms, 128)
        self.assertEqual(sink_b2.chunks, [])
        self.play_to_finish(session_b2)
        self.assertEqual(
            sink_b2.data,
            self.pcm[SEGMENT_IDS[0]][2 * CHUNK_FRAMES * BYTES_PER_FRAME:],
        )
        self.assertEqual(
            self.store.get_checkpoint("child-A", "book-A", "edition-A"),
            original,
        )


if __name__ == "__main__":
    unittest.main()
