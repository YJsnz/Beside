"""Reference provisioning is deterministic and rejects mismatched inputs."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import wave

from ops.server.provision_zipvoice_reference import PROFILE, digest, provision


def wav_bytes():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x01\x00" * 48000)
    return buffer.getvalue()


class ReferenceProvisionTests(unittest.TestCase):
    def test_pinned_inputs_and_no_overwrite(self):
        raw = wav_bytes()
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            source, sample, output = root / "source.wav", root / "sample.wav", root / "output"
            source.write_bytes(raw)
            sample.write_bytes(b"review-sample")
            clip = io.BytesIO()
            with wave.open(io.BytesIO(raw), "rb") as src, wave.open(clip, "wb") as dst:
                dst.setnchannels(1); dst.setsampwidth(2); dst.setframerate(16000)
                dst.writeframes(src.readframes(46400))
            profile = {"profileRevision": "v2", "voiceId": "voice", "sourceSha256": digest(raw),
                       "reviewSampleSha256": digest(b"review-sample"), "referenceSha256": digest(clip.getvalue()),
                       "referenceText": "测试参考。", "sampleRate": 16000, "channels": 1, "frames": 46400}
            with self.assertRaises(ValueError):
                provision(source, sample, output, dict(profile, reviewSampleSha256="0" * 64))
            self.assertFalse(output.exists())
            manifest = provision(source, sample, output, profile)
            self.assertEqual((output / "reference.wav").read_bytes(), clip.getvalue())
            self.assertEqual(json.loads((output / "reference.json").read_text(encoding="utf8")), manifest)
            with self.assertRaises(FileExistsError):
                provision(source, sample, output, profile)
            self.assertEqual(digest((output / "reference.wav").read_bytes()), profile["referenceSha256"])

    def test_repository_reference_matches_pinned_source(self):
        profile = json.loads(PROFILE.read_text(encoding="utf8"))
        source = Path("lab/voice/reference/approved-storyteller.wav")
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), profile["sourceSha256"])
        self.assertAlmostEqual(profile["frames"] / profile["sampleRate"], 2.9)
