"""Tests for the isolated, frame-based WAV playback controller.

The WAV fixtures are real in-memory RIFF/WAVE files built with ``wave``.  The
sink is an in-memory fake, and button events are local duck-typed objects; no
real audio device, button adapter, hardware, or network is touched.
"""

from __future__ import annotations

import io
import sys
import time
import unittest
import wave
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from device.reader.player.playback import (  # noqa: E402
    InvalidWavError,
    PlaybackController,
    PlaybackError,
    PlaybackSinkError,
    PlaybackState,
)
from device.reader.adapters.buttons import ButtonEvent  # noqa: E402


@dataclass(frozen=True)
class FakeButtonEvent:
    """Duck-typed stand-in for ``device.reader.adapters.buttons.ButtonEvent``."""

    key: str
    action: str


class FakeSink:
    """Collects complete PCM chunks and can simulate sink failures."""

    def __init__(
        self,
        *,
        fail_on_call: int | None = None,
        failure: BaseException | None = None,
        short_on_call: int | None = None,
        invalid_return_on_call: int | None = None,
        invalid_return: object = None,
    ) -> None:
        self.chunks: list[bytes] = []
        self.calls = 0
        self._fail_on_call = fail_on_call
        self._failure = failure or RuntimeError("sink failure")
        self._short_on_call = short_on_call
        self._invalid_return_on_call = invalid_return_on_call
        self._invalid_return = invalid_return

    def write(self, data: bytes) -> object:
        self.calls += 1
        if self.calls == self._fail_on_call:
            raise self._failure
        if self.calls == self._short_on_call:
            # Deliberately reject the chunk without recording any output.
            return max(0, len(data) - 1)
        if self.calls == self._invalid_return_on_call:
            return self._invalid_return
        self.chunks.append(bytes(data))
        return len(data)

    @property
    def pcm(self) -> bytes:
        return b"".join(self.chunks)

    @property
    def sizes(self) -> list[int]:
        return [len(chunk) for chunk in self.chunks]


def make_pcm(
    frame_count: int, *, channels: int = 1, sample_width: int = 2
) -> bytes:
    """Build deterministic PCM frames with easily distinguishable frame bytes."""
    if sample_width != 2:
        raise ValueError("test helper only builds 16-bit PCM")
    sample_count = frame_count * channels
    return b"".join(
        value.to_bytes(2, "little", signed=True)
        for value in range(1, sample_count + 1)
    )


def make_wav(
    pcm: bytes,
    *,
    channels: int = 1,
    sample_width: int = 2,
    frame_rate: int = 8000,
) -> bytes:
    """Create a real in-memory PCM WAV file containing ``pcm``."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(sample_width)
        writer.setframerate(frame_rate)
        writer.writeframes(pcm)
    return buffer.getvalue()


class PlaybackSequenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rate = 8000
        self.pcm = make_pcm(12)
        self.wav = make_wav(self.pcm, frame_rate=self.rate)

    def test_pause_resume_emits_exact_pcm_sequence_without_duplicates(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=3)

        player.start(offset_frames=2)
        self.assertEqual(player.state, PlaybackState.PLAYING)
        self.assertEqual(player.position_frames, 2)
        self.assertEqual(player.played_frames, 0)
        self.assertEqual(player.remaining_frames, 10)

        self.assertEqual(player.step(), 3)
        self.assertEqual(sink.chunks[-1], self.pcm[2 * 2 : 5 * 2])
        self.assertEqual(player.position_frames, 5)
        self.assertEqual(player.played_frames, 3)
        self.assertAlmostEqual(player.elapsed_seconds, 3 / self.rate)

        # A short listen press pauses; stepping while paused emits nothing.
        self.assertTrue(player.handle_button(FakeButtonEvent("listen", "short")))
        self.assertTrue(player.is_paused)
        paused_snapshot = (
            player.step(),
            player.position_frames,
            player.played_frames,
            sink.calls,
        )
        self.assertEqual(paused_snapshot, (0, 5, 3, 1))
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 1)

        # The same press resumes at the preserved frame position.
        self.assertTrue(player.handle_button(FakeButtonEvent("listen", "short")))
        self.assertTrue(player.is_playing)
        self.assertEqual(player.step(), 3)
        self.assertEqual(sink.chunks[-1], self.pcm[5 * 2 : 8 * 2])
        self.assertEqual(player.position_frames, 8)
        self.assertEqual(player.played_frames, 6)

        # Pause again, step repeatedly, then resume and play to the end.
        self.assertTrue(player.handle_button(FakeButtonEvent("listen", "short")))
        self.assertEqual(player.step(), 0)
        self.assertEqual(player.step(), 0)
        self.assertTrue(player.handle_button(FakeButtonEvent("listen", "short")))
        self.assertEqual(player.step(), 3)
        self.assertEqual(sink.chunks[-1], self.pcm[8 * 2 : 11 * 2])
        self.assertEqual(player.step(), 1)
        self.assertEqual(sink.chunks[-1], self.pcm[11 * 2 : 12 * 2])

        self.assertTrue(player.is_finished)
        self.assertEqual(player.position_frames, 12)
        self.assertEqual(player.played_frames, 10)
        self.assertEqual(player.remaining_frames, 0)
        self.assertAlmostEqual(player.elapsed_seconds, 10 / self.rate)
        self.assertEqual(sink.calls, 4)
        self.assertEqual(sink.sizes, [6, 6, 6, 2])
        self.assertEqual(sink.pcm, self.pcm[2 * 2 :])
        self.assertTrue(all(size <= 3 * 2 for size in sink.sizes))

        # Ending is clean and idempotent; finished playback ignores buttons.
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 4)
        self.assertFalse(player.handle_button(FakeButtonEvent("listen", "short")))
        self.assertEqual(player.state, PlaybackState.FINISHED)

    def test_constructor_can_start_at_offset_frames(self) -> None:
        sink = FakeSink()
        player = PlaybackController(
            self.wav, sink, chunk_frames=5, offset_frames=10
        )

        self.assertTrue(player.is_playing)
        self.assertEqual(player.position_frames, 10)
        self.assertEqual(player.start_offset_frames, 10)
        self.assertEqual(player.played_frames, 0)
        self.assertEqual(player.elapsed_seconds, 0)

        # Only the two remaining frames are emitted, even though chunk is five.
        self.assertEqual(player.step(), 2)
        self.assertEqual(sink.chunks, [self.pcm[10 * 2 :]])
        self.assertTrue(player.is_finished)
        self.assertEqual(player.played_frames, 2)

    def test_chunks_are_whole_multichannel_frames(self) -> None:
        pcm = make_pcm(5, channels=2, sample_width=2)
        wav = make_wav(
            pcm, channels=2, sample_width=2, frame_rate=16000
        )
        sink = FakeSink()
        player = PlaybackController(
            wav, sink, chunk_frames=2, offset_frames=1
        )

        self.assertEqual(player.channels, 2)
        self.assertEqual(player.frame_size, 4)
        self.assertEqual(player.total_frames, 5)

        self.assertEqual(player.step(), 2)
        self.assertEqual(sink.chunks[0], pcm[1 * 4 : 3 * 4])
        self.assertEqual(len(sink.chunks[0]), 2 * 4)
        self.assertEqual(player.position_frames, 3)

        self.assertEqual(player.step(), 2)
        self.assertEqual(sink.pcm, pcm[1 * 4 :])
        self.assertTrue(player.is_finished)
        self.assertEqual(player.played_frames, 4)
        self.assertAlmostEqual(player.elapsed_seconds, 4 / 16000)

    def test_start_at_total_frames_is_immediately_finished(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=3)

        player.start(offset_frames=12)

        self.assertTrue(player.is_finished)
        self.assertEqual(player.position_frames, 12)
        self.assertEqual(player.played_frames, 0)
        self.assertEqual(player.remaining_frames, 0)
        self.assertEqual(player.elapsed_seconds, 0)
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 0)
        self.assertFalse(player.handle_button(FakeButtonEvent("listen", "short")))

    def test_step_and_buttons_before_start_are_noops(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=2)

        self.assertTrue(player.is_ready)
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 0)
        self.assertFalse(player.pause())
        self.assertFalse(player.resume())
        self.assertFalse(player.handle_button(FakeButtonEvent("listen", "short")))
        self.assertEqual(player.state, PlaybackState.READY)

    def test_restart_resets_run_counters_and_repositions(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=2)
        player.start(offset_frames=8)
        self.assertEqual(player.step(), 2)
        self.assertEqual(player.step(), 2)
        self.assertTrue(player.is_finished)
        self.assertEqual(player.played_frames, 4)

        player.start(offset_frames=3)

        self.assertTrue(player.is_playing)
        self.assertEqual(player.position_frames, 3)
        self.assertEqual(player.start_offset_frames, 3)
        self.assertEqual(player.played_frames, 0)
        self.assertEqual(player.elapsed_seconds, 0)
        self.assertEqual(player.step(), 2)
        self.assertEqual(sink.chunks[-1], self.pcm[3 * 2 : 5 * 2])
        self.assertEqual(player.played_frames, 2)

    def test_final_short_chunk_and_large_chunk_boundary(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=99)
        player.start(offset_frames=11)

        self.assertEqual(player.step(), 1)
        self.assertEqual(sink.chunks, [self.pcm[11 * 2 :]])
        self.assertTrue(player.is_finished)
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 1)


class PauseAndButtonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rate = 1000
        self.pcm = make_pcm(20)
        self.wav = make_wav(self.pcm, frame_rate=self.rate)

    def test_paused_time_is_not_counted_in_elapsed_or_position(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=4)
        player.start(offset_frames=2)

        self.assertEqual(player.step(), 4)
        self.assertEqual(player.position_frames, 6)
        self.assertEqual(player.played_frames, 4)
        self.assertAlmostEqual(player.elapsed_seconds, 4 / self.rate)

        self.assertTrue(player.pause())
        before = (
            player.position_frames,
            player.played_frames,
            player.elapsed_seconds,
            sink.calls,
        )

        # Wall-clock time passes, and the loop keeps stepping, while paused.
        time.sleep(0.01)
        for _ in range(3):
            self.assertEqual(player.step(), 0)
        self.assertEqual(
            (
                player.position_frames,
                player.played_frames,
                player.elapsed_seconds,
                sink.calls,
            ),
            before,
        )

        # A short listen press resumes; only newly emitted frames add media time.
        self.assertTrue(player.handle_button(FakeButtonEvent("listen", "short")))
        self.assertTrue(player.is_playing)
        self.assertEqual(player.step(), 4)
        self.assertEqual(player.position_frames, 10)
        self.assertEqual(player.played_frames, 8)
        self.assertAlmostEqual(player.elapsed_seconds, 8 / self.rate)
        self.assertNotAlmostEqual(player.elapsed_seconds, 0.01 + 4 / self.rate)

    def test_paused_interval_without_button_keeps_counters_frozen(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=4)
        player.start()
        self.assertEqual(player.step(), 4)

        self.assertTrue(player.pause())
        before = (
            player.position_frames,
            player.played_frames,
            player.elapsed_seconds,
            sink.calls,
        )
        time.sleep(0.01)
        for _ in range(5):
            self.assertEqual(player.step(), 0)
        self.assertEqual(
            (
                player.position_frames,
                player.played_frames,
                player.elapsed_seconds,
                sink.calls,
            ),
            before,
        )
        self.assertTrue(player.resume())
        self.assertEqual(player.step(), 4)
        self.assertEqual(player.position_frames, 8)
        self.assertEqual(player.played_frames, 8)
        self.assertAlmostEqual(player.elapsed_seconds, 8 / self.rate)

    def test_explicit_pause_resume_are_idempotent(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=4)
        player.start()

        self.assertTrue(player.pause())
        self.assertFalse(player.pause())
        self.assertTrue(player.is_paused)
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 0)

        self.assertTrue(player.resume())
        self.assertFalse(player.resume())
        self.assertTrue(player.is_playing)
        self.assertEqual(player.step(), 4)
        self.assertEqual(sink.calls, 1)

    def test_other_keys_long_presses_and_malformed_events_ignored(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=3)
        player.start()
        self.assertEqual(player.step(), 3)

        ignored_events = [
            FakeButtonEvent("other", "short"),
            FakeButtonEvent("listen", "long"),
            FakeButtonEvent("listen", "double"),
            FakeButtonEvent("other", "long"),
            None,
            object(),
            {"key": "other", "action": "short"},
            {"key": "listen", "action": "long"},
            SimpleNamespace(key="listen", long=True),
            SimpleNamespace(key="listen", short=False),
        ]
        for event in ignored_events:
            with self.subTest(event=event):
                self.assertFalse(player.handle_button(event))
                self.assertTrue(player.is_playing)

        # Playback continues from the exact next frame after all ignored events.
        self.assertEqual(player.step(), 3)
        self.assertEqual(sink.chunks[0], self.pcm[0:3 * 2])
        self.assertEqual(sink.chunks[1], self.pcm[3 * 2 : 6 * 2])
        self.assertEqual(player.position_frames, 6)
        self.assertEqual(player.played_frames, 6)

    def test_duck_typed_short_listen_event_shapes(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink)

        class Button(Enum):
            LISTEN = "listen"

        class Press(Enum):
            SHORT = "short"

        player.start()
        # button / press fields
        self.assertTrue(
            player.handle_button(SimpleNamespace(button="listen", press="short"))
        )
        self.assertTrue(player.is_paused)

        # mapping fields, case-insensitive, alternate short token
        self.assertTrue(
            player.handle_button({"key": "LISTEN", "action": "short_press"})
        )
        self.assertTrue(player.is_playing)

        # enum values via name / kind fields
        self.assertTrue(
            player.handle_button(
                SimpleNamespace(name=Button.LISTEN, kind=Press.SHORT)
            )
        )
        self.assertTrue(player.is_paused)

        # explicit short flag without an action field
        self.assertTrue(
            player.handle_button(SimpleNamespace(button="listen", short=True))
        )
        self.assertTrue(player.is_playing)

        # explicit non-long flag without an action field
        self.assertTrue(
            player.handle_button(SimpleNamespace(key="listen", long=False))
        )
        self.assertTrue(player.is_paused)

        # A long press never resumes a paused player.
        self.assertFalse(
            player.handle_button(FakeButtonEvent("listen", "long"))
        )
        self.assertTrue(player.is_paused)

        # The aliases behave identically.
        self.assertTrue(player.handle_button_event(FakeButtonEvent("listen", "short")))
        self.assertTrue(player.is_playing)

    def test_short_listen_at_finished_is_ignored(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=50)
        player.start(offset_frames=18)
        self.assertEqual(player.step(), 2)
        self.assertTrue(player.is_finished)

        self.assertFalse(player.handle_button(FakeButtonEvent("listen", "short")))
        self.assertTrue(player.is_finished)
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 1)


class RealButtonEventIntegrationTests(unittest.TestCase):
    def test_short_listen_button_event_pauses_resumes_and_counts_frames(self) -> None:
        rate = 1000
        pcm = make_pcm(20)
        wav = make_wav(pcm, frame_rate=rate)
        sink = FakeSink()
        player = PlaybackController(wav, sink, chunk_frames=4)
        start_offset = 2
        player.start(offset_frames=start_offset)

        self.assertEqual(player.step(), 4)
        self.assertEqual(player.position_frames, 6)
        self.assertEqual(player.played_frames, 4)
        self.assertAlmostEqual(player.elapsed_seconds, 4 / rate)

        self.assertTrue(player.handle_button(ButtonEvent(key="listen", kind="short")))
        self.assertTrue(player.is_paused)
        paused_position = player.position_frames
        paused_played = player.played_frames
        paused_elapsed = player.elapsed_seconds
        paused_sink_calls = sink.calls
        paused_pcm = sink.pcm

        for _ in range(3):
            self.assertEqual(player.step(), 0)
        self.assertEqual(player.position_frames, paused_position)
        self.assertEqual(player.played_frames, paused_played)
        self.assertEqual(player.elapsed_seconds, paused_elapsed)
        self.assertEqual(sink.calls, paused_sink_calls)
        self.assertEqual(sink.pcm, paused_pcm)
        self.assertEqual(paused_played, 4)

        self.assertTrue(player.handle_button(ButtonEvent(key="listen", kind="short")))
        self.assertTrue(player.is_playing)
        self.assertEqual(player.step(), 4)

        self.assertEqual(sink.chunks[-1], pcm[6 * 2 : 10 * 2])
        self.assertEqual(sink.pcm, pcm[start_offset * 2 : 10 * 2])
        self.assertEqual(player.position_frames, 10)
        self.assertEqual(player.played_frames, 8)
        self.assertAlmostEqual(player.elapsed_seconds, 8 / rate)


class ValidationAndFailureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pcm = make_pcm(9)
        self.wav = make_wav(self.pcm)

    def test_invalid_constructor_arguments_are_rejected(self) -> None:
        for bad_chunk in (0, -1, -10):
            with self.subTest(chunk_frames=bad_chunk):
                with self.assertRaises(ValueError):
                    PlaybackController(self.wav, FakeSink(), chunk_frames=bad_chunk)

        for bad_chunk in (True, 1.5, "4", None):
            with self.subTest(chunk_frames=bad_chunk):
                with self.assertRaises(TypeError):
                    PlaybackController(self.wav, FakeSink(), chunk_frames=bad_chunk)

        for bad_sink in (None, object(), 42):
            with self.subTest(sink=bad_sink):
                with self.assertRaises(TypeError):
                    PlaybackController(self.wav, bad_sink)

        with self.assertRaises(ValueError):
            PlaybackController(self.wav, FakeSink(), offset_frames=-1)
        with self.assertRaises(ValueError):
            PlaybackController(self.wav, FakeSink(), offset_frames=10)
        with self.assertRaises(TypeError):
            PlaybackController(self.wav, FakeSink(), offset_frames=True)

    def test_invalid_wav_input_is_rejected(self) -> None:
        for bad_wav in (b"", b"not a RIFF/WAVE file"):
            with self.subTest(wav=bad_wav):
                with self.assertRaises(InvalidWavError) as raised:
                    PlaybackController(bad_wav, FakeSink())
                self.assertIsInstance(raised.exception, ValueError)
                self.assertIsInstance(raised.exception, PlaybackError)

        for bad_source in (None, 123, io.StringIO("RIFF")):
            with self.subTest(source=bad_source):
                with self.assertRaises(TypeError):
                    PlaybackController(bad_source, FakeSink())

        # A real WAV whose data chunk is shorter than its header declares.
        with self.assertRaises(InvalidWavError):
            PlaybackController(self.wav[:-4], FakeSink())

    def test_invalid_start_offsets_are_rejected_without_state_change(self) -> None:
        sink = FakeSink()
        player = PlaybackController(self.wav, sink, chunk_frames=2)
        player.start(offset_frames=1)
        self.assertEqual(player.step(), 2)
        before = (
            player.state,
            player.position_frames,
            player.played_frames,
            player.start_offset_frames,
        )

        for bad_offset in (-1, 10, 99):
            with self.subTest(offset_frames=bad_offset):
                with self.assertRaises(ValueError):
                    player.start(bad_offset)
        for bad_offset in (True, 1.5, "3", None):
            with self.subTest(offset_frames=bad_offset):
                with self.assertRaises(TypeError):
                    player.start(bad_offset)

        self.assertEqual(
            (
                player.state,
                player.position_frames,
                player.played_frames,
                player.start_offset_frames,
            ),
            before,
        )
        self.assertEqual(player.step(), 2)
        self.assertEqual(sink.chunks[-1], self.pcm[3 * 2 : 5 * 2])

    def test_zero_frame_wav_starts_and_finishes_cleanly(self) -> None:
        wav = make_wav(b"")
        sink = FakeSink()
        player = PlaybackController(wav, sink, chunk_frames=4)

        self.assertEqual(player.total_frames, 0)
        self.assertEqual(player.duration_seconds, 0)
        self.assertTrue(player.is_ready)
        self.assertEqual(player.step(), 0)

        player.start()
        self.assertTrue(player.is_finished)
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 0)
        self.assertFalse(player.handle_button(FakeButtonEvent("listen", "short")))

    def test_sink_exception_preserves_position_and_retries_exact_chunk(self) -> None:
        sink = FakeSink(fail_on_call=2, failure=OSError("output unplugged"))
        player = PlaybackController(self.wav, sink, chunk_frames=3)
        player.start(offset_frames=1)

        self.assertEqual(player.step(), 3)  # frames 1, 2, 3
        before = (
            player.state,
            player.position_frames,
            player.played_frames,
            player.elapsed_seconds,
            player.remaining_frames,
        )
        self.assertEqual(before[1:4], (4, 3, 3 / 8000))

        with self.assertRaises(OSError) as raised:
            player.step()
        self.assertIn("output unplugged", str(raised.exception))
        self.assertEqual(
            (
                player.state,
                player.position_frames,
                player.played_frames,
                player.elapsed_seconds,
                player.remaining_frames,
            ),
            before,
        )
        self.assertFalse(player.is_finished)
        self.assertEqual(sink.calls, 2)
        self.assertEqual(len(sink.chunks), 1)

        # Retrying emits the failed chunk unchanged, then continues to the end.
        self.assertEqual(player.step(), 3)  # frames 4, 5, 6
        self.assertEqual(player.step(), 2)  # frames 7, 8
        self.assertTrue(player.is_finished)
        self.assertEqual(player.position_frames, 9)
        self.assertEqual(player.played_frames, 8)
        self.assertEqual(player.start_offset_frames, 1)
        self.assertEqual(sink.pcm, self.pcm[1 * 2 :])
        self.assertEqual(sink.sizes, [6, 6, 4])

    def test_sink_failure_on_final_chunk_does_not_finish_early(self) -> None:
        pcm = make_pcm(4)
        sink = FakeSink(fail_on_call=2, failure=RuntimeError("late failure"))
        player = PlaybackController(make_wav(pcm), sink, chunk_frames=2)
        player.start()

        self.assertEqual(player.step(), 2)
        with self.assertRaises(RuntimeError):
            player.step()

        self.assertFalse(player.is_finished)
        self.assertEqual(player.position_frames, 2)
        self.assertEqual(player.played_frames, 2)
        self.assertTrue(player.is_playing)

        self.assertEqual(player.step(), 2)
        self.assertTrue(player.is_finished)
        self.assertEqual(player.position_frames, 4)
        self.assertEqual(player.played_frames, 4)
        self.assertEqual(sink.pcm, pcm)

    def test_short_sink_write_raises_without_advancing(self) -> None:
        sink = FakeSink(short_on_call=1)
        player = PlaybackController(self.wav, sink, chunk_frames=4)
        player.start()

        with self.assertRaises(PlaybackSinkError) as raised:
            player.step()

        self.assertIsInstance(raised.exception, PlaybackError)
        self.assertIsInstance(raised.exception, RuntimeError)
        self.assertEqual(player.position_frames, 0)
        self.assertEqual(player.played_frames, 0)
        self.assertEqual(player.elapsed_seconds, 0)
        self.assertTrue(player.is_playing)
        self.assertFalse(player.is_finished)
        self.assertEqual(sink.chunks, [])
        self.assertEqual(sink.calls, 1)

        # The rejected chunk is retried in full on the next step.
        self.assertEqual(player.step(), 4)
        self.assertEqual(sink.pcm, self.pcm[: 4 * 2])
        self.assertEqual(player.position_frames, 4)
        self.assertEqual(player.played_frames, 4)

    def test_malformed_sink_return_raises_without_advancing(self) -> None:
        sink = FakeSink(invalid_return_on_call=1, invalid_return=True)
        player = PlaybackController(self.wav, sink, chunk_frames=3)
        player.start()

        with self.assertRaises(PlaybackSinkError):
            player.step()

        self.assertEqual(player.position_frames, 0)
        self.assertEqual(player.played_frames, 0)
        self.assertTrue(player.is_playing)
        self.assertEqual(sink.chunks, [])

        self.assertEqual(player.step(), 3)
        self.assertEqual(sink.pcm, self.pcm[: 3 * 2])
        self.assertEqual(player.position_frames, 3)

    def test_callable_sink_returning_none_is_supported(self) -> None:
        chunks: list[bytes] = []

        def sink(data: bytes) -> None:
            chunks.append(bytes(data))

        pcm = make_pcm(12)
        wav = make_wav(pcm, frame_rate=8000)
        player = PlaybackController(
            wav, sink, chunk_frames=4, offset_frames=10
        )

        self.assertEqual(player.step(), 2)
        self.assertEqual(chunks, [pcm[10 * 2 :]])
        self.assertTrue(player.is_finished)
        self.assertEqual(player.played_frames, 2)
        self.assertAlmostEqual(player.elapsed_seconds, 2 / 8000)


if __name__ == "__main__":
    unittest.main()
