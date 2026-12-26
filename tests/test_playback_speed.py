"""Tests for R13-02 playback speed conversion and navigation speed controls."""

from __future__ import annotations

import io
import struct
import unittest
import wave

from device.reader.adapters.buttons import LONG, SHORT, ButtonEvent
from device.reader.player.navigation import NavigationController
from device.reader.player.playback import (
    DEFAULT_SPEED,
    PLAYBACK_SPEEDS,
    SPEED_LEVELS,
    PlaybackController,
    PlaybackSinkError,
    PlaybackState,
)
from device.reader.storage.progress import ProgressStore


def make_wav(
    frames: list[bytes],
    *,
    channels: int = 1,
    sample_width: int = 2,
    frame_rate: int = 8000,
) -> bytes:
    expected_frame_size = channels * sample_width
    pcm = bytearray()
    for frame in frames:
        if len(frame) != expected_frame_size:
            raise ValueError("frame has the wrong byte length")
        pcm.extend(frame)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(sample_width)
        wav_file.setframerate(frame_rate)
        wav_file.writeframes(bytes(pcm))
    return buffer.getvalue()


def pcm16_frames(values: list[int]) -> list[bytes]:
    return [struct.pack("<h", value) for value in values]


def pcm8_frames(values: list[int]) -> list[bytes]:
    return [bytes((value,)) for value in values]


def pcm24_frames(values: list[int]) -> list[bytes]:
    frames = []
    for value in values:
        if value < 0:
            value += 1 << 24
        frames.append(
            bytes((value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF))
        )
    return frames


def stereo16_frames(values: list[tuple[int, int]]) -> list[bytes]:
    return [struct.pack("<hh", left, right) for left, right in values]


def expected_nearest_frames(
    frames: list[bytes],
    speed: float,
    *,
    start_frame: int = 0,
) -> list[bytes]:
    speed_q4 = int(round(speed * 4))
    cursor_q4 = start_frame * 4
    total_q4 = len(frames) * 4
    output = []
    while cursor_q4 < total_q4:
        output.append(frames[cursor_q4 // 4])
        cursor_q4 += speed_q4
    return output


class RecordingSink:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.calls = 0
        self.fail_exception: BaseException | None = None
        self.return_override: object = "unset"

    def __call__(self, chunk: bytes):
        self.calls += 1
        if self.fail_exception is not None:
            raise self.fail_exception
        if self.return_override != "unset":
            return self.return_override
        self.chunks.append(chunk)
        return len(chunk)

    @property
    def data(self) -> bytes:
        return b"".join(self.chunks)


class PlaybackSpeedTests(unittest.TestCase):
    def test_speed_levels_and_defaults(self) -> None:
        self.assertEqual(SPEED_LEVELS, (0.75, 1.0, 1.25, 1.5))
        self.assertEqual(PLAYBACK_SPEEDS, SPEED_LEVELS)
        self.assertEqual(DEFAULT_SPEED, 1.0)

        frames = pcm16_frames([0, 1, 2, 3, 4, 5, 6, 7])
        wav = make_wav(frames)
        sink = RecordingSink()
        player = PlaybackController(wav, sink)
        self.assertEqual(player.speed, 1.0)
        self.assertEqual(player.playback_speed, 1.0)
        self.assertEqual(player.speed_levels, SPEED_LEVELS)

        self.assertFalse(player.set_speed(1))
        self.assertTrue(player.set_speed(1.5))
        self.assertEqual(player.speed, 1.5)
        self.assertEqual(player.playback_speed, 1.5)
        self.assertFalse(player.set_speed(1.5))

        with self.assertRaises(ValueError):
            player.set_speed(2.0)
        with self.assertRaises(ValueError):
            player.set_speed(0.5)
        with self.assertRaises(TypeError):
            player.set_speed(True)
        with self.assertRaises(TypeError):
            player.set_speed("1.5")

        constructed = PlaybackController(wav, sink, speed=1.25)
        self.assertEqual(constructed.speed, 1.25)

    def test_one_x_bytes_steps_and_counts_unchanged(self) -> None:
        frames = pcm16_frames(list(range(10)))
        raw = b"".join(frames)
        wav = make_wav(frames)
        sink = RecordingSink()
        player = PlaybackController(wav, sink, chunk_frames=3)
        player.start()

        self.assertEqual(player.state, PlaybackState.PLAYING)
        sizes = []
        while not player.is_finished:
            emitted = player.step()
            sizes.append(emitted)
        self.assertEqual(sizes, [3, 3, 3, 1])
        self.assertEqual(sink.data, raw)
        self.assertEqual(player.position_frames, 10)
        self.assertEqual(player.played_frames, 10)
        self.assertEqual(player.elapsed_seconds, 10 / 8000)
        self.assertEqual(player.state, PlaybackState.FINISHED)
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, 4)

        # Offset start is still byte-exact at 1x.
        sink2 = RecordingSink()
        offset_player = PlaybackController(wav, sink2, chunk_frames=4)
        offset_player.start(offset_frames=5)
        emitted = []
        while not offset_player.is_finished:
            emitted.append(offset_player.step())
        self.assertEqual(emitted, [4, 1])
        self.assertEqual(sink2.data, raw[5 * 2 :])
        self.assertEqual(offset_player.position_frames, 10)
        self.assertEqual(offset_player.played_frames, 5)

    def test_actual_pcm_conversion_and_counts_all_levels(self) -> None:
        for speed in SPEED_LEVELS:
            with self.subTest(speed=speed):
                frames = pcm16_frames(list(range(100, 113)))
                wav = make_wav(frames, frame_rate=1000)
                expected = expected_nearest_frames(frames, speed)
                expected_pcm = b"".join(expected)
                for chunk_frames in (1, 3, 4, 17):
                    sink = RecordingSink()
                    player = PlaybackController(
                        wav, sink, chunk_frames=chunk_frames, speed=speed
                    )
                    player.start()
                    emitted_counts = []
                    while not player.is_finished:
                        emitted = player.step()
                        emitted_counts.append(emitted)
                        self.assertLessEqual(emitted, chunk_frames)
                        self.assertEqual(
                            len(sink.chunks[-1]),
                            emitted * player.frame_size,
                        )
                    self.assertEqual(sink.data, expected_pcm)
                    self.assertEqual(sum(emitted_counts), len(expected))
                    self.assertEqual(player.played_frames, len(expected))
                    self.assertEqual(player.position_frames, len(frames))
                    self.assertEqual(
                        player.elapsed_seconds,
                        len(expected) / player.frame_rate,
                    )
                    self.assertEqual(player.state, PlaybackState.FINISHED)
                    # Output always has the fixed sink/WAV frame rate format.
                    self.assertEqual(player.frame_rate, 1000)
                    self.assertEqual(
                        len(sink.data), len(expected) * player.frame_size
                    )

    def test_supported_sample_widths_and_channels(self) -> None:
        cases = [
            (pcm8_frames([10, 20, 30, 40, 50, 60, 70]), 1, 1),
            (pcm16_frames([-1000, -500, 0, 500, 1000, 1500, 2000]), 1, 2),
            (pcm24_frames([-100000, -1, 0, 1, 100000, 200000, 300000]), 1, 3),
            (stereo16_frames([(0, 10), (20, 30), (40, 50), (60, 70), (80, 90)]), 2, 2),
        ]
        for frames, channels, sample_width in cases:
            for speed in SPEED_LEVELS:
                with self.subTest(
                    channels=channels, width=sample_width, speed=speed
                ):
                    wav = make_wav(
                        frames,
                        channels=channels,
                        sample_width=sample_width,
                        frame_rate=8000,
                    )
                    expected = b"".join(
                        expected_nearest_frames(frames, speed)
                    )
                    sink = RecordingSink()
                    player = PlaybackController(
                        wav,
                        sink,
                        chunk_frames=2,
                        speed=speed,
                    )
                    self.assertEqual(player.channels, channels)
                    self.assertEqual(player.sample_width, sample_width)
                    player.start()
                    while not player.is_finished:
                        emitted = player.step()
                        self.assertGreater(emitted, 0)
                    self.assertEqual(sink.data, expected)
                    self.assertEqual(
                        len(sink.data) % (channels * sample_width), 0
                    )
                    self.assertEqual(
                        player.played_frames,
                        len(expected) // (channels * sample_width),
                    )
                    self.assertEqual(player.position_frames, len(frames))

    def test_speed_change_midstream_preserves_absolute_position(self) -> None:
        frames = pcm16_frames(list(range(12)))
        wav = make_wav(frames)
        sink = RecordingSink()
        player = PlaybackController(wav, sink, chunk_frames=2)
        player.start()

        self.assertEqual(player.step(), 2)
        self.assertEqual(player.position_frames, 2)
        self.assertEqual(player.played_frames, 2)
        self.assertTrue(player.set_speed(1.5))
        # Changing speed must not move position, counters, or state.
        self.assertEqual(player.position_frames, 2)
        self.assertEqual(player.played_frames, 2)
        self.assertEqual(player.state, PlaybackState.PLAYING)

        self.assertEqual(player.step(), 2)
        # Cursor went 2.0 -> 5.0; emitted frames were source indices 2 and 3.
        self.assertEqual(sink.data, b"".join(frames[0:4]))
        self.assertEqual(player.position_frames, 5)
        self.assertEqual(player.played_frames, 4)

        self.assertTrue(player.set_speed(0.75))
        self.assertEqual(player.position_frames, 5)
        self.assertEqual(player.played_frames, 4)
        self.assertEqual(player.step(), 2)
        # From cursor 5.0 at 0.75x: source indices 5 and 5.
        self.assertEqual(
            sink.data,
            b"".join(frames[0:4]) + frames[5] + frames[5],
        )
        self.assertEqual(player.position_frames, 6)
        self.assertEqual(player.played_frames, 6)
        self.assertEqual(player.elapsed_seconds, 6 / player.frame_rate)

        # Paused speed changes preserve state, absolute cursor, and position.
        self.assertTrue(player.pause())
        paused_position = player.position_frames
        played_before = player.played_frames
        calls_before = sink.calls
        self.assertTrue(player.set_speed(1.25))
        self.assertTrue(player.is_paused)
        self.assertEqual(player.position_frames, paused_position)
        self.assertEqual(player.played_frames, played_before)
        self.assertEqual(player.step(), 0)
        self.assertEqual(sink.calls, calls_before)
        self.assertTrue(player.resume())
        before = player.played_frames
        self.assertEqual(player.step(), 2)
        self.assertEqual(player.played_frames, before + 2)
        # Fractional cursor 6.5 at 1.25x maps to source indices 6 and 7.
        self.assertEqual(
            sink.chunks[-1], frames[6] + frames[7]
        )
        self.assertEqual(player.position_frames, 9)

    def test_last_frame_and_finish_for_non_divisible_lengths(self) -> None:
        for total_frames in (1, 2, 3, 5, 7, 10, 11):
            frames = pcm16_frames(list(range(total_frames)))
            wav = make_wav(frames)
            for speed in SPEED_LEVELS:
                with self.subTest(frames=total_frames, speed=speed):
                    expected = expected_nearest_frames(frames, speed)
                    sink = RecordingSink()
                    player = PlaybackController(
                        wav, sink, chunk_frames=3, speed=speed
                    )
                    player.start()
                    while not player.is_finished:
                        player.step()
                    self.assertEqual(sink.data, b"".join(expected))
                    self.assertEqual(player.played_frames, len(expected))
                    self.assertEqual(player.position_frames, total_frames)
                    self.assertEqual(player.remaining_frames, 0)
                    # The final emitted frame is always a whole source frame.
                    self.assertEqual(len(sink.data) % player.frame_size, 0)

    def test_sink_failure_does_not_advance_state_or_position(self) -> None:
        frames = pcm16_frames(list(range(13)))
        wav = make_wav(frames)
        sink = RecordingSink()
        player = PlaybackController(wav, sink, chunk_frames=2, speed=1.5)
        player.start()
        self.assertEqual(player.step(), 2)
        position = player.position_frames
        played = player.played_frames
        self.assertEqual(position, 3)
        self.assertEqual(played, 2)
        sink_length = len(sink.data)
        calls = sink.calls

        error = RuntimeError("device lost")
        sink.fail_exception = error
        with self.assertRaises(RuntimeError) as caught:
            player.step()
        self.assertIs(caught.exception, error)
        self.assertEqual(sink.calls, calls + 1)
        self.assertEqual(player.position_frames, position)
        self.assertEqual(player.played_frames, played)
        self.assertEqual(player.state, PlaybackState.PLAYING)
        self.assertEqual(len(sink.data), sink_length)

        # A malformed/short sink return is also rejected without advancing.
        sink.fail_exception = None
        sink.return_override = 0
        with self.assertRaises(PlaybackSinkError):
            player.step()
        self.assertEqual(player.position_frames, position)
        self.assertEqual(player.played_frames, played)
        self.assertEqual(player.state, PlaybackState.PLAYING)
        self.assertEqual(len(sink.data), sink_length)

        sink.return_override = "unset"
        emitted = player.step()
        self.assertEqual(emitted, 2)
        self.assertEqual(player.played_frames, played + 2)
        self.assertEqual(player.position_frames, position + 3)
        while player.position_frames < len(frames) - 1:
            self.assertEqual(player.step(), 2)
        committed_position = player.position_frames
        committed_played = player.played_frames

        # Failure on the final one-frame chunk leaves the player retryable.
        sink.fail_exception = OSError("final write failed")
        with self.assertRaises(OSError):
            player.step()
        self.assertEqual(player.state, PlaybackState.PLAYING)
        self.assertEqual(player.played_frames, committed_played)
        self.assertEqual(player.position_frames, committed_position)
        self.assertFalse(player.is_finished)
        sink.fail_exception = None
        self.assertEqual(player.step(), 1)
        self.assertEqual(player.state, PlaybackState.FINISHED)
        self.assertEqual(player.position_frames, len(frames))
        self.assertEqual(
            sink.data,
            b"".join(expected_nearest_frames(frames, 1.5)),
        )


class NavigationSpeedTests(unittest.TestCase):
    def make_navigation(self, callback=None):
        frames_a = pcm16_frames(list(range(20)))
        frames_b = pcm16_frames(list(range(100, 120)))
        wav_a = make_wav(frames_a)
        wav_b = make_wav(frames_b)
        sink = RecordingSink()
        ids = iter(("event-1", "event-2", "event-3", "event-4"))
        seqs = iter((1, 2, 3, 4))
        kwargs = {}
        if callback is not None:
            kwargs["on_speed_change"] = callback
        nav = NavigationController(
            ["seg-a", "seg-b"],
            [wav_a, wav_b],
            sink,
            child_id="child",
            book_id="book",
            edition_id="edition",
            session_id="session",
            progress_store=ProgressStore(":memory:"),
            event_id_provider=lambda: next(ids),
            sequence_provider=lambda: next(seqs),
            chunk_frames=2,
            speed=1,
            **kwargs,
        )
        return nav, sink, frames_a, frames_b

    def test_long_previous_next_step_levels_and_clamp(self) -> None:
        announcements: list[float] = []
        nav, sink, _, _ = self.make_navigation(callback=announcements.append)
        self.assertEqual(nav.speed, 1.0)
        self.assertEqual(nav.playback_speed, 1.0)
        self.assertEqual(nav.position_frames, 0)

        self.assertTrue(nav.handle_button(ButtonEvent("previous", LONG)))
        self.assertEqual(nav.speed, 0.75)
        self.assertEqual(announcements, [0.75])
        self.assertEqual(nav.current_segment_id, "seg-a")
        self.assertEqual(nav.position_frames, 0)

        # Already at the minimum: no change, no callback.
        self.assertFalse(nav.handle_button(ButtonEvent("previous", LONG)))
        self.assertEqual(nav.speed, 0.75)
        self.assertEqual(announcements, [0.75])

        for expected in (1.0, 1.25, 1.5):
            self.assertTrue(nav.handle_button(ButtonEvent("next", LONG)))
            self.assertEqual(nav.speed, expected)
        self.assertEqual(announcements, [0.75, 1.0, 1.25, 1.5])

        # Already at the maximum: no change, no callback.
        self.assertFalse(nav.handle_button(ButtonEvent("next", LONG)))
        self.assertEqual(nav.speed, 1.5)
        self.assertEqual(announcements, [0.75, 1.0, 1.25, 1.5])

        # Long speed presses never switch segment or emit audio.
        self.assertEqual(nav.current_segment_id, "seg-a")
        self.assertEqual(sink.calls, 0)
        self.assertEqual(nav.position_frames, 0)

    def test_speed_change_preserves_position_segment_and_pause(self) -> None:
        announcements: list[float] = []
        nav, sink, frames_a, _ = self.make_navigation(
            callback=announcements.append
        )
        nav.set_speed(1.5)
        self.assertEqual(nav.step(), 2)
        position = nav.position_frames
        self.assertEqual(position, 3)

        nav.pause()
        self.assertTrue(nav.is_paused)
        played = nav.played_frames
        self.assertTrue(nav.handle_button(ButtonEvent("previous", LONG)))
        self.assertEqual(nav.speed, 1.25)
        self.assertEqual(nav.current_segment_id, "seg-a")
        self.assertEqual(nav.position_frames, position)
        self.assertEqual(nav.played_frames, played)
        self.assertTrue(nav.is_paused)
        self.assertEqual(nav.step(), 0)

        self.assertTrue(nav.handle_button(ButtonEvent("next", LONG)))
        self.assertEqual(nav.speed, 1.5)
        self.assertEqual(nav.position_frames, position)
        self.assertTrue(nav.is_paused)

        # Short listen still toggles pause at non-default speed.
        self.assertTrue(nav.handle_button(ButtonEvent("listen", SHORT)))
        self.assertTrue(nav.is_playing)
        continued = nav.step()
        self.assertGreater(continued, 0)
        self.assertEqual(
            sink.data,
            b"".join(expected_nearest_frames(frames_a, 1.5)[:4]),
        )
        self.assertEqual(nav.position_frames, 6)

        # Explicit set_speed announces only on change; bounds are silent.
        count = len(announcements)
        self.assertFalse(nav.set_speed(nav.speed))
        self.assertEqual(len(announcements), count)
        self.assertTrue(nav.set_speed(0.75))
        self.assertEqual(announcements[-1], 0.75)
        self.assertFalse(nav.decrease_speed())
        self.assertEqual(announcements[-1], 0.75)

    def test_speed_preserved_across_segment_switches_and_short_navigation(self) -> None:
        announcements: list[float] = []
        nav, sink, frames_a, frames_b = self.make_navigation(
            callback=announcements.append
        )
        self.assertTrue(nav.set_speed(1.25))
        self.assertEqual(announcements, [1.25])
        self.assertEqual(nav.step(), 2)
        self.assertEqual(nav.current_segment_id, "seg-a")

        # Short next still switches segments and keeps the selected speed.
        self.assertTrue(nav.handle_button(ButtonEvent("next", SHORT)))
        self.assertEqual(nav.current_segment_id, "seg-b")
        self.assertEqual(nav.current_index, 1)
        self.assertEqual(nav.position_frames, 0)
        self.assertEqual(nav.speed, 1.25)
        self.assertEqual(nav.player.speed, 1.25)
        self.assertEqual(announcements, [1.25])

        # At the segment bound, short next remains a no-op.
        self.assertFalse(nav.handle_button(ButtonEvent("next", SHORT)))
        self.assertEqual(nav.current_segment_id, "seg-b")

        nav.step()
        nav.pause()
        # Short previous switches back, preserving speed and paused state.
        self.assertTrue(nav.handle_button(ButtonEvent("previous", SHORT)))
        self.assertEqual(nav.current_segment_id, "seg-a")
        self.assertEqual(nav.current_index, 0)
        self.assertEqual(nav.speed, 1.25)
        self.assertEqual(nav.player.speed, 1.25)
        self.assertTrue(nav.is_paused)
        self.assertEqual(nav.position_frames, 0)
        # Pause state is preserved, and playback after resume uses 1.25x.
        self.assertEqual(nav.step(), 0)
        self.assertTrue(nav.handle_button(ButtonEvent("listen", SHORT)))
        self.assertTrue(nav.is_playing)
        nav.step()
        self.assertEqual(nav.position_frames, 2)
        self.assertEqual(nav.player.position_frames, 2)
        self.assertEqual(
            sink.chunks[-1],
            b"".join(expected_nearest_frames(frames_a, 1.25)[:2]),
        )

        # At the first segment, short previous remains a no-op.
        self.assertFalse(nav.handle_button(ButtonEvent("previous", SHORT)))
        self.assertEqual(nav.current_segment_id, "seg-a")

        # Long speed presses after switching still affect the active segment.
        self.assertTrue(nav.handle_button(ButtonEvent("next", LONG)))
        self.assertEqual(nav.speed, 1.5)
        self.assertEqual(nav.current_segment_id, "seg-a")
        self.assertEqual(nav.player.speed, 1.5)
        self.assertEqual(announcements, [1.25, 1.5])

        # Finish still persists progress through the existing short button.
        nav.player.start(0)
        self.assertTrue(nav.handle_button(ButtonEvent("finish", SHORT)))
        self.assertTrue(nav.is_exited)
        self.assertFalse(nav.handle_button(ButtonEvent("next", LONG)))
        self.assertEqual(nav.speed, 1.5)

    def test_speed_survives_multiple_switches_and_output_matches_level(self) -> None:
        nav, sink, _, frames_b = self.make_navigation()
        nav.set_speed(1.5)
        nav.handle_button(ButtonEvent("next", SHORT))
        self.assertEqual(sink.calls, 0)
        # seg-b is 20 frames at 1.5x -> 14 output frames (ceil(20/1.5)).
        emitted = []
        while not nav.player.is_finished:
            emitted.append(nav.step())
        self.assertEqual(sum(emitted), len(expected_nearest_frames(frames_b, 1.5)))
        self.assertEqual(sink.data, b"".join(expected_nearest_frames(frames_b, 1.5)))
        self.assertEqual(nav.speed, 1.5)
        nav.handle_button(ButtonEvent("previous", SHORT))
        self.assertEqual(nav.speed, 1.5)
        self.assertEqual(nav.player.speed, 1.5)


if __name__ == "__main__":
    unittest.main()
