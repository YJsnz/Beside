"""Tests for R13-02 offline spoken speed prompts."""

from __future__ import annotations

import io
import struct
import unittest
import wave
from pathlib import Path
from unittest import mock

from device.reader.adapters.buttons import LONG, SHORT, ButtonEvent
from device.reader.player import speed_prompt
from device.reader.player.navigation import NavigationController
from device.reader.player.playback import InvalidWavError, SPEED_LEVELS
from device.reader.player.speed_prompt import (
    PROMPTS_DIR,
    PROMPT_FILES,
    SpeedPromptPlayer,
)
from device.reader.storage.progress import ProgressStore


def make_wav(frames: list[bytes]) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(8000)
        wav_file.writeframes(b"".join(frames))
    return buffer.getvalue()


def make_silence_wav() -> bytes:
    return make_wav([struct.pack("<h", 0), struct.pack("<h", 100)])


class RecordingSink:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def __call__(self, chunk: bytes):
        self.chunks.append(chunk)
        return len(chunk)


class SpeedPromptTests(unittest.TestCase):
    def test_four_real_prompt_wavs_are_nonempty_pcm(self) -> None:
        self.assertEqual(set(SPEED_LEVELS), set(PROMPT_FILES))
        played: list[bytes] = []
        prompt = SpeedPromptPlayer(played.append)

        for speed in SPEED_LEVELS:
            with self.subTest(speed=speed):
                result = prompt(speed)
                self.assertIsNone(result)
                self.assertEqual(len(played), list(SPEED_LEVELS).index(speed) + 1)
                data = played[-1]
                self.assertIsInstance(data, bytes)
                self.assertGreater(len(data), 44)

                path = PROMPTS_DIR / PROMPT_FILES[speed]
                self.assertTrue(path.is_file())
                self.assertEqual(data, path.read_bytes())

                with wave.open(io.BytesIO(data), "rb") as wav_file:
                    self.assertEqual(wav_file.getcomptype(), "NONE")
                    self.assertGreater(wav_file.getnchannels(), 0)
                    self.assertGreater(wav_file.getsampwidth(), 0)
                    self.assertGreater(wav_file.getframerate(), 0)
                    frame_size = (
                        wav_file.getnchannels() * wav_file.getsampwidth()
                    )
                    self.assertGreater(wav_file.getnframes(), 0)
                    pcm = wav_file.readframes(wav_file.getnframes())
                self.assertGreater(len(pcm), 0)
                self.assertEqual(len(pcm) % frame_size, 0)

        self.assertEqual(len(set(played)), len(SPEED_LEVELS))
        self.assertEqual(prompt.play_wav, played.append)
        self.assertEqual(prompt.prompts_dir, PROMPTS_DIR)

    def test_accepts_integer_one_and_returns_play_wav_result(self) -> None:
        sentinel = object()
        played: list[bytes] = []

        def play_wav(data: bytes):
            played.append(data)
            return sentinel

        prompt = SpeedPromptPlayer(play_wav)
        self.assertIs(prompt(1), sentinel)
        self.assertEqual(len(played), 1)
        self.assertEqual(
            played[0], (PROMPTS_DIR / "speed_100.wav").read_bytes()
        )

    def test_callback_only_fires_when_navigation_speed_changes(self) -> None:
        played: list[bytes] = []
        prompt = SpeedPromptPlayer(played.append)
        wav = make_silence_wav()

        nav = NavigationController(
            ["seg-a", "seg-b"],
            [wav, wav],
            RecordingSink(),
            child_id="child",
            book_id="book",
            edition_id="edition",
            session_id="session",
            progress_store=ProgressStore(":memory:"),
            event_id_provider=lambda: "event-1",
            sequence_provider=lambda: 1,
            speed_callback=prompt,
        )
        # Construction and non-speed buttons never announce the speed.
        self.assertEqual(played, [])
        self.assertTrue(nav.handle_button(ButtonEvent("next", SHORT)))
        self.assertTrue(nav.handle_button(ButtonEvent("previous", SHORT)))
        self.assertTrue(nav.handle_button(ButtonEvent("listen", SHORT)))
        self.assertTrue(nav.handle_button(ButtonEvent("listen", SHORT)))
        self.assertEqual(played, [])

        # Each actual level change announces exactly one matching prompt.
        self.assertTrue(nav.handle_button(ButtonEvent("next", LONG)))
        self.assertEqual(nav.speed, 1.25)
        self.assertEqual(
            played, [(PROMPTS_DIR / "speed_125.wav").read_bytes()]
        )

        # Same-level set_speed and non-long buttons are silent.
        self.assertFalse(nav.set_speed(1.25))
        nav.handle_button(ButtonEvent("next", SHORT))
        self.assertEqual(len(played), 1)

        # Reaching the maximum via long next announces 1.5 once, then clamps.
        self.assertTrue(nav.handle_button(ButtonEvent("next", LONG)))
        self.assertEqual(nav.speed, 1.5)
        self.assertEqual(
            played[-1], (PROMPTS_DIR / "speed_150.wav").read_bytes()
        )
        count = len(played)
        self.assertFalse(nav.handle_button(ButtonEvent("next", LONG)))
        self.assertEqual(len(played), count)
        self.assertEqual(nav.speed, 1.5)

        # Stepping back down announces each intermediate level.
        self.assertTrue(nav.handle_button(ButtonEvent("previous", LONG)))
        self.assertEqual(nav.speed, 1.25)
        self.assertEqual(
            played[-1], (PROMPTS_DIR / "speed_125.wav").read_bytes()
        )
        self.assertTrue(nav.handle_button(ButtonEvent("previous", LONG)))
        self.assertEqual(
            played[-1], (PROMPTS_DIR / "speed_100.wav").read_bytes()
        )
        self.assertTrue(nav.handle_button(ButtonEvent("previous", LONG)))
        self.assertEqual(nav.speed, 0.75)
        self.assertEqual(
            played[-1], (PROMPTS_DIR / "speed_075.wav").read_bytes()
        )
        count = len(played)
        self.assertFalse(nav.handle_button(ButtonEvent("previous", LONG)))
        self.assertEqual(len(played), count)
        self.assertEqual(nav.speed, 0.75)

    def test_invalid_speed_raises_before_reading_or_playing(self) -> None:
        played: list[bytes] = []
        prompt = SpeedPromptPlayer(played.append)

        for speed in (0.5, 2.0, 0.0, -1.0, float("nan"), float("inf")):
            with self.subTest(speed=speed):
                with self.assertRaises(ValueError):
                    prompt(speed)
        for speed in ("1.5", True, False, None, [1.5], object()):
            with self.subTest(speed=speed):
                with self.assertRaises(TypeError):
                    prompt(speed)
        self.assertEqual(played, [])

    def test_invalid_or_missing_resource_is_rejected_and_not_played(self) -> None:
        played: list[bytes] = []
        prompt = SpeedPromptPlayer(played.append)

        zero_frame = io.BytesIO()
        with wave.open(zero_frame, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(8000)
            wav_file.writeframes(b"")

        valid = make_silence_wav()
        invalid_resources = (
            b"",
            b"not a wav file",
            zero_frame.getvalue(),
            valid[:-2],
            valid[:12],
        )
        for data in invalid_resources:
            with self.subTest(size=len(data)):
                with mock.patch.object(
                    Path, "read_bytes", return_value=data
                ):
                    with self.assertRaises(InvalidWavError):
                        prompt(1.5)
        self.assertEqual(played, [])

        missing = SpeedPromptPlayer(
            played.append, PROMPTS_DIR / "definitely-missing-directory"
        )
        with self.assertRaises(FileNotFoundError):
            missing(1.0)
        self.assertEqual(played, [])

    def test_output_failure_propagates_unchanged(self) -> None:
        error = RuntimeError("speaker offline")
        calls: list[bytes] = []

        def failing_play_wav(data: bytes):
            calls.append(data)
            raise error

        prompt = SpeedPromptPlayer(failing_play_wav)
        with self.assertRaises(RuntimeError) as caught:
            prompt(1.25)
        self.assertIs(caught.exception, error)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            calls[0], (PROMPTS_DIR / "speed_125.wav").read_bytes()
        )

    def test_navigation_propagates_callback_output_failure(self) -> None:
        error = OSError("audio device failure")
        calls: list[bytes] = []

        def failing_play_wav(data: bytes):
            calls.append(data)
            raise error

        prompt = SpeedPromptPlayer(failing_play_wav)
        nav = NavigationController(
            ["seg-a"],
            [make_silence_wav()],
            RecordingSink(),
            child_id="child",
            book_id="book",
            edition_id="edition",
            session_id="session",
            progress_store=ProgressStore(":memory:"),
            event_id_provider=lambda: "event-1",
            sequence_provider=lambda: 1,
            speed_callback=prompt,
        )
        with self.assertRaises(OSError) as caught:
            nav.handle_button(ButtonEvent("next", LONG))
        self.assertIs(caught.exception, error)
        self.assertEqual(len(calls), 1)

    def test_constructor_validation_and_directory_aliases(self) -> None:
        with self.assertRaises(TypeError):
            SpeedPromptPlayer(None)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            SpeedPromptPlayer(lambda data: None, prompts_dir=123)

        played: list[bytes] = []
        prompt = SpeedPromptPlayer(
            played.append, prompt_dir=PROMPTS_DIR
        )
        prompt(0.75)
        self.assertEqual(
            played, [(PROMPTS_DIR / "speed_075.wav").read_bytes()]
        )
        with self.assertRaises(ValueError):
            SpeedPromptPlayer(
                played.append,
                prompts_dir=PROMPTS_DIR,
                directory=PROMPTS_DIR / "other",
            )
        self.assertEqual(speed_prompt.PROMPT_FILES[1.0], "speed_100.wav")


if __name__ == "__main__":
    unittest.main()
