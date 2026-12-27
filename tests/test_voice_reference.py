"""Validate the approved synthetic reference without opening an audio device."""

import hashlib
import json
from pathlib import Path
import unittest
import wave

REFERENCE = Path(__file__).resolve().parents[1] / "lab/voice/reference"


class VoiceReferenceTests(unittest.TestCase):
    def test_manifest_matches_audio(self):
        manifest = json.loads((REFERENCE / "approved-storyteller.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["audio"], "approved-storyteller.wav")
        self.assertEqual(manifest["text"], "你好呀，今天我们一起读故事吧。你看，小船在河面上轻轻摇。")
        audio = REFERENCE / manifest["audio"]
        self.assertEqual(hashlib.sha256(audio.read_bytes()).hexdigest(), manifest["sha256"])
        with wave.open(str(audio), "rb") as wav:
            self.assertEqual(wav.getframerate(), manifest["sampleRate"])
            self.assertEqual(wav.getnchannels(), manifest["channels"])
            self.assertEqual(wav.getsampwidth(), manifest["sampleWidth"])
            self.assertEqual(wav.getnframes(), manifest["frames"])
            self.assertEqual(wav.getcomptype(), "NONE")


if __name__ == "__main__":
    unittest.main()
