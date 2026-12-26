"""Tests for R13-03 segment playback navigation."""

from __future__ import annotations

import io
import shutil
import struct
import unittest
import uuid
import wave
from pathlib import Path

from device.reader.adapters.buttons import ButtonEvent, LONG, SHORT
from device.reader.player.navigation import (
    NavigationController,
    PlaybackNavigationController,
)
from device.reader.player.playback import InvalidWavError, SPEED_LEVELS
from device.reader.storage.progress import ProgressStore


def make_wav(frames: int, marker: int = 1, rate: int = 1000) -> bytes:
    """Return a mono 16-bit PCM WAV with a distinct pattern per segment."""
    samples = [
        marker * 2000 + (index % 1000) - 500
        for index in range(frames)
    ]
    pcm = struct.pack(f"<{frames}h", *samples)
    target = io.BytesIO()
    with wave.open(target, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(pcm)
    return target.getvalue()


def wav_pcm(data: bytes) -> bytes:
    with wave.open(io.BytesIO(data), "rb") as wav_file:
        return wav_file.readframes(wav_file.getnframes())


class RecordingSink:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    @property
    def data(self) -> bytes:
        return b"".join(self.chunks)

    def write(self, pcm: bytes) -> int:
        self.chunks.append(bytes(pcm))
        return len(pcm)

    def __call__(self, pcm: bytes) -> int:
        return self.write(pcm)


class FlakyProgressStore(ProgressStore):
    """Real SQLite store that fails the next save on demand."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self.fail_next_save = False

    def save(self, checkpoint, event) -> None:
        if self.fail_next_save:
            self.fail_next_save = False
            raise RuntimeError("injected persistence failure")
        return super().save(checkpoint, event)


class NavigationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        # Create a fresh temporary directory beside the tests so the real
        # SQLite file stays writable under confined Windows test sandboxes.
        self.temp_dir = (
            Path(__file__).resolve().parent / f"r1303_{uuid.uuid4().hex}"
        )
        self.temp_dir.mkdir()
        self.db_path = self.temp_dir / "progress.sqlite3"
        self.store = ProgressStore(self.db_path)

    def tearDown(self) -> None:
        self.store.close()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def identity(self) -> dict[str, str]:
        return {
            "child_id": "child-1",
            "book_id": "book-1",
            "edition_id": "edition-1",
            "session_id": "session-1",
        }

    def make_controller(
        self,
        segment_ids,
        wavs,
        *,
        sink=None,
        store=None,
        prov=None,
        chunk_frames=10,
        **kwargs,
    ):
        sink = sink if sink is not None else RecordingSink()
        store = store if store is not None else self.store
        if prov is None:
            event_ids = iter(["evt-1", "evt-2", "evt-3", "evt-4"])
            sequences = iter([1, 2, 3, 4])
            event_id_provider = lambda: next(event_ids)
            sequence_provider = lambda: next(sequences)
        else:
            event_id_provider, sequence_provider = prov
        controller = NavigationController(
            segment_ids,
            wavs,
            sink,
            **self.identity(),
            progress_store=store,
            event_id_provider=event_id_provider,
            sequence_provider=sequence_provider,
            chunk_frames=chunk_frames,
            **kwargs,
        )
        return controller, sink

    def test_boundaries_clamp_without_restarting(self) -> None:
        wav_a = make_wav(50, 1)
        wav_b = make_wav(30, 2)
        pcm_a = wav_pcm(wav_a)
        pcm_c = wav_pcm(wav_a)
        controller, sink = self.make_controller(
            ("a", "b"), [wav_a, wav_b], chunk_frames=10
        )

        self.assertEqual(controller.current_segment_id, "a")
        self.assertEqual(controller.step(), 10)
        self.assertEqual(sink.data, pcm_a[:20])
        position = controller.position_frames
        elapsed = controller.elapsed_seconds

        # Previous on the first segment is a no-op and must not restart.
        self.assertFalse(controller.handle_button(ButtonEvent("previous", SHORT)))
        self.assertEqual(controller.current_segment_id, "a")
        self.assertEqual(controller.position_frames, position)
        self.assertEqual(controller.elapsed_seconds, elapsed)
        self.assertEqual(controller.step(), 10)
        self.assertEqual(sink.data, pcm_a[:40])

        # Switching to the adjacent segment starts it from frame zero.
        self.assertTrue(controller.handle_button(ButtonEvent("next", SHORT)))
        self.assertEqual(controller.current_segment_id, "b")
        self.assertEqual(controller.position_frames, 0)
        self.assertAlmostEqual(controller.elapsed_seconds, 0.02)
        self.assertEqual(controller.step(), 10)
        self.assertEqual(sink.data[-20:], wav_pcm(wav_b)[:20])

        # Next on the last segment clamps without restarting it.
        position = controller.position_frames
        elapsed = controller.elapsed_seconds
        self.assertFalse(controller.handle_button(ButtonEvent("next", SHORT)))
        self.assertEqual(controller.current_segment_id, "b")
        self.assertEqual(controller.position_frames, position)
        self.assertEqual(controller.elapsed_seconds, elapsed)
        self.assertEqual(controller.step(), 10)
        self.assertEqual(sink.data[-20:], wav_pcm(wav_b)[20:40])

        # Single-segment controllers clamp on both sides.
        single, single_sink = self.make_controller(("only",), [wav_a])
        self.assertEqual(single.step(), 10)
        before = len(single_sink.data)
        self.assertFalse(single.handle_button(ButtonEvent("previous", SHORT)))
        self.assertFalse(single.handle_button(ButtonEvent("next", SHORT)))
        self.assertEqual(single.position_frames, 10)
        self.assertEqual(len(single_sink.data), before)

    def test_switching_pause_and_cumulative_elapsed(self) -> None:
        wav_a = make_wav(50, 1)
        wav_b = make_wav(50, 2)
        wav_c = make_wav(50, 3)
        controller, sink = self.make_controller(
            ("a", "b", "c"), [wav_a, wav_b, wav_c], chunk_frames=10
        )

        # 20 frames / 1000 Hz = 20 ms on segment a.
        self.assertEqual(controller.step(), 10)
        self.assertEqual(controller.step(), 10)
        self.assertAlmostEqual(controller.elapsed_seconds, 0.02)

        # Short listen pauses; paused steps emit nothing and add no time.
        self.assertTrue(controller.handle_button(ButtonEvent("listen", SHORT)))
        self.assertTrue(controller.is_paused)
        bytes_before_pause = sink.data
        self.assertEqual(controller.step(), 0)
        self.assertEqual(sink.data, bytes_before_pause)
        self.assertAlmostEqual(controller.elapsed_seconds, 0.02)

        # Pause is preserved across a segment switch.
        self.assertTrue(controller.handle_button(ButtonEvent("next", SHORT)))
        self.assertEqual(controller.current_segment_id, "b")
        self.assertEqual(controller.position_frames, 0)
        self.assertTrue(controller.is_paused)
        self.assertEqual(controller.step(), 0)
        self.assertEqual(sink.data, bytes_before_pause)
        self.assertAlmostEqual(controller.elapsed_seconds, 0.02)

        # Resume and play 10 more ms on segment b.
        self.assertTrue(controller.handle_button(ButtonEvent("listen", SHORT)))
        self.assertTrue(controller.is_playing)
        self.assertEqual(controller.step(), 10)
        self.assertAlmostEqual(controller.elapsed_seconds, 0.03)

        # Explicit pause API also survives switching to segment c.
        self.assertTrue(controller.pause())
        self.assertTrue(controller.handle_button(ButtonEvent("next", SHORT)))
        self.assertEqual(controller.current_segment_id, "c")
        self.assertTrue(controller.is_paused)
        self.assertEqual(controller.step(), 0)
        self.assertAlmostEqual(controller.elapsed_seconds, 0.03)

        self.assertTrue(controller.resume())
        self.assertEqual(controller.step(), 10)
        self.assertEqual(controller.step(), 10)
        self.assertAlmostEqual(controller.elapsed_seconds, 0.05)

        # Previous switches back to the beginning of the adjacent segment.
        self.assertTrue(controller.handle_button(ButtonEvent("previous", SHORT)))
        self.assertEqual(controller.current_segment_id, "b")
        self.assertEqual(controller.position_frames, 0)
        self.assertFalse(controller.is_paused)
        self.assertTrue(controller.handle_button(ButtonEvent("previous", SHORT)))
        self.assertEqual(controller.current_segment_id, "a")
        self.assertEqual(controller.position_frames, 0)

        # Output belongs to the right segments and starts at frame zero.
        expected = (
            wav_pcm(wav_a)[:40]
            + wav_pcm(wav_b)[:20]
            + wav_pcm(wav_c)[:40]
        )
        self.assertEqual(sink.data, expected)

    def test_finish_saves_checkpoint_and_event_and_reopens(self) -> None:
        wav_a = make_wav(30, 1)
        wav_b = make_wav(30, 2)
        calls = {"event_id": 0, "seq": 0}
        event_ids = iter(["evt-finish"])
        sequences = iter([7])

        def next_event_id():
            calls["event_id"] += 1
            return next(event_ids)

        def next_seq():
            calls["seq"] += 1
            return next(sequences)

        controller, sink = self.make_controller(
            ("a", "b"),
            [wav_a, wav_b],
            chunk_frames=5,
            prov=(next_event_id, next_seq),
        )

        self.assertEqual(controller.step(), 5)
        self.assertTrue(controller.handle_button(ButtonEvent("next", SHORT)))
        self.assertEqual(controller.step(), 5)
        self.assertEqual(controller.step(), 5)
        self.assertEqual(controller.step(), 5)
        self.assertEqual(controller.current_segment_id, "b")
        self.assertEqual(controller.offset_ms, 15)
        self.assertAlmostEqual(controller.elapsed_seconds, 0.02)

        self.assertTrue(controller.handle_button(ButtonEvent("finish", SHORT)))
        self.assertTrue(controller.is_exited)
        self.assertTrue(controller.exited)
        self.assertFalse(controller.is_playing)
        self.assertEqual(calls, {"event_id": 1, "seq": 1})

        # No further output or state changes after exit.
        output_at_exit = sink.data
        self.assertEqual(controller.step(), 0)
        self.assertEqual(sink.data, output_at_exit)
        for event in (
            ButtonEvent("next", SHORT),
            ButtonEvent("previous", SHORT),
            ButtonEvent("listen", SHORT),
            ButtonEvent("finish", SHORT),
        ):
            self.assertFalse(controller.handle_button(event))
        self.assertEqual(sink.data, output_at_exit)
        self.assertEqual(controller.current_segment_id, "b")
        self.assertEqual(controller.offset_ms, 15)
        self.assertEqual(calls, {"event_id": 1, "seq": 1})

        # Reopen a fresh store from the real SQLite file.
        reopened = ProgressStore(self.db_path)
        try:
            checkpoint = reopened.get_checkpoint(
                "child-1", "book-1", "edition-1"
            )
            self.assertEqual(
                checkpoint,
                {
                    "child_id": "child-1",
                    "book_id": "book-1",
                    "edition_id": "edition-1",
                    "session_id": "session-1",
                    "segment_id": "b",
                    "offset_ms": 15,
                },
            )
            events = reopened.pending_events("session-1")
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["event_id"], "evt-finish")
            self.assertEqual(events[0]["session_id"], "session-1")
            self.assertEqual(events[0]["seq"], 7)
            self.assertEqual(events[0]["payload"]["segment_id"], "b")
            self.assertEqual(events[0]["payload"]["offset_ms"], 15)
        finally:
            reopened.close()

    def test_persistence_failure_leaves_state_intact_and_retryable(self) -> None:
        flaky = FlakyProgressStore(self.db_path)
        try:
            event_ids = iter(["evt-retry"])
            sequences = iter([1])
            controller, sink = self.make_controller(
                ("a", "b"),
                [make_wav(30, 1), make_wav(30, 2)],
                store=flaky,
                chunk_frames=5,
                prov=(lambda: next(event_ids), lambda: next(sequences)),
            )

            self.assertTrue(controller.handle_button(ButtonEvent("next", SHORT)))
            self.assertEqual(controller.step(), 5)
            self.assertEqual(controller.step(), 5)
            self.assertEqual(controller.position_frames, 10)
            flaky.fail_next_save = True

            with self.assertRaises(RuntimeError):
                controller.handle_button(ButtonEvent("finish", SHORT))

            # Exit flag, playback position, segment, and store stay untouched.
            self.assertFalse(controller.is_exited)
            self.assertEqual(controller.current_segment_id, "b")
            self.assertEqual(controller.position_frames, 10)
            self.assertTrue(controller.is_playing)
            self.assertIsNone(
                flaky.get_checkpoint("child-1", "book-1", "edition-1")
            )
            self.assertEqual(flaky.pending_events("session-1"), [])

            # Playback can continue and finish can be retried.
            self.assertEqual(controller.step(), 5)
            self.assertEqual(controller.position_frames, 15)
            self.assertTrue(controller.handle_button(ButtonEvent("finish", SHORT)))
            self.assertTrue(controller.is_exited)

            reopened = ProgressStore(self.db_path)
            try:
                checkpoint = reopened.get_checkpoint(
                    "child-1", "book-1", "edition-1"
                )
                self.assertEqual(checkpoint["segment_id"], "b")
                self.assertEqual(checkpoint["offset_ms"], 15)
                events = reopened.pending_events("session-1")
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["event_id"], "evt-retry")
                self.assertEqual(events[0]["seq"], 1)
            finally:
                reopened.close()
        finally:
            flaky.close()

    def test_invalid_events_and_inputs_are_handled_safely(self) -> None:
        wav_a = make_wav(30, 1)
        wav_b = make_wav(30, 2)
        calls = {"count": 0}

        def event_ids():
            calls["count"] += 1
            return "evt"

        controller, sink = self.make_controller(
            ("a", "b"),
            {"a": wav_a, "b": wav_b},
            chunk_frames=5,
            prov=(event_ids, iter([1])),
        )

        class HostileEvent:
            @property
            def key(self):
                raise RuntimeError("broken event")

            @property
            def kind(self):
                raise RuntimeError("broken event")

        before = sink.data
        malformed = (
            None,
            object(),
            "next",
            {"key": "next"},
            {"key": "next", "kind": "unknown"},
            HostileEvent(),
            ButtonEvent("finish", LONG),
            ButtonEvent("question", SHORT),
            ButtonEvent("unknown", SHORT),
            ButtonEvent(123, SHORT),
        )
        for event in malformed:
            self.assertFalse(controller.handle_button(event))
        self.assertEqual(sink.data, before)
        self.assertEqual(controller.current_segment_id, "a")
        self.assertFalse(controller.is_exited)
        self.assertEqual(calls["count"], 0)
        self.assertIsNone(
            self.store.get_checkpoint("child-1", "book-1", "edition-1")
        )

        # Long previous/next are valid speed controls: they adjust the speed
        # without moving the position, emitting output, or persisting events.
        original_speed = controller.speed
        original_index = SPEED_LEVELS.index(original_speed)
        self.assertGreater(original_index, 0)
        self.assertTrue(controller.handle_button(ButtonEvent("previous", LONG)))
        self.assertEqual(controller.speed, SPEED_LEVELS[original_index - 1])
        self.assertEqual(controller.current_segment_id, "a")
        self.assertEqual(controller.position_frames, 0)
        self.assertEqual(sink.data, before)
        self.assertFalse(controller.is_exited)
        self.assertEqual(calls["count"], 0)
        self.assertTrue(controller.handle_button(ButtonEvent("next", LONG)))
        self.assertEqual(controller.speed, original_speed)
        self.assertEqual(controller.current_segment_id, "a")
        self.assertEqual(controller.position_frames, 0)
        self.assertEqual(sink.data, before)
        self.assertFalse(controller.is_exited)
        self.assertEqual(calls["count"], 0)
        self.assertIsNone(
            self.store.get_checkpoint("child-1", "book-1", "edition-1")
        )

        with self.assertRaises(ValueError):
            self.make_controller(("a", "a"), [wav_a, wav_b])
        with self.assertRaises(ValueError):
            self.make_controller((), [])
        with self.assertRaises(TypeError):
            self.make_controller(("a", 2), [wav_a, wav_b])
        with self.assertRaises(ValueError):
            self.make_controller(("a", "b"), [wav_a])
        with self.assertRaises(ValueError):
            self.make_controller(("a", "b"), {"a": wav_a})
        with self.assertRaises(ValueError):
            self.make_controller(("a", "b"), {"a": wav_a, "b": wav_b, "c": wav_a})
        with self.assertRaises(InvalidWavError):
            self.make_controller(("a",), [b"not a wav"])
        with self.assertRaises((TypeError, ValueError)):
            NavigationController(
                ("a",),
                [wav_a],
                RecordingSink(),
                child_id="",
                book_id="book",
                edition_id="edition",
                session_id="session",
                progress_store=self.store,
                event_id_provider=lambda: "evt",
                sequence_provider=lambda: 1,
            )
        with self.assertRaises(TypeError):
            NavigationController(
                ("a",),
                [wav_a],
                RecordingSink(),
                **self.identity(),
                event_id_provider=lambda: "evt",
                sequence_provider=lambda: 1,
            )

    def test_mapping_sources_identity_object_and_initial_segment(self) -> None:
        wav_a = make_wav(20, 1)
        wav_b = make_wav(20, 2)

        class Identity:
            child_id = "child-1"
            book_id = "book-1"
            edition_id = "edition-1"
            session_id = "session-1"

        sink = RecordingSink()
        controller = PlaybackNavigationController(
            segment_ids=("a", "b"),
            wav_sources={"b": wav_b, "a": wav_a},
            sink=sink,
            identity=Identity(),
            store=self.store,
            event_id_provider=iter(["evt-1"]),
            sequence_provider=iter([1]),
            chunk_frames=5,
            start_segment_id="b",
        )
        self.assertIsInstance(controller, NavigationController)
        self.assertEqual(controller.current_segment_id, "b")
        self.assertEqual(controller.step(), 5)
        self.assertEqual(sink.data, wav_pcm(wav_b)[:10])
        self.assertTrue(controller.handle_button(ButtonEvent("finish", SHORT)))
        checkpoint = self.store.get_checkpoint(
            "child-1", "book-1", "edition-1"
        )
        self.assertEqual(checkpoint["segment_id"], "b")
        self.assertEqual(checkpoint["offset_ms"], 5)


if __name__ == "__main__":
    unittest.main()
