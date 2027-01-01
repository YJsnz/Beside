"""Validate the original English spoken sample and its compiled resources."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import wave
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "content/storypack/compiler"))
sys.path.insert(0, str(ROOT / "content/storypack/validator"))
import build_sample
import manifest

COMPILER = ROOT / "content/storypack/compiler"


class EnglishSampleTests(unittest.TestCase):
    def test_spoken_assets_and_deterministic_pack(self):
        script = json.loads((COMPILER / "sample-en.json").read_text(encoding="utf8"))
        self.assertEqual(script["language"], "en-US")
        self.assertEqual([s["page"] for s in script["segments"]], [1, 2, 3])
        resources = COMPILER / "resources/english"
        for segment in script["segments"]:
            with wave.open(str(resources / "audio" / segment["audio"]), "rb") as wav:
                self.assertEqual(wav.getsampwidth(), 2)
                self.assertGreater(wav.getnframes(), wav.getframerate())
                self.assertTrue(any(wav.readframes(wav.getnframes())))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("a.zip", "b.zip"):
                build_sample.build_sample(script_path=COMPILER / "sample-en.json", resources_dir=resources,
                                          output_path=root / name)
            self.assertEqual(hashlib.sha256((root / "a.zip").read_bytes()).digest(),
                             hashlib.sha256((root / "b.zip").read_bytes()).digest())
            with zipfile.ZipFile(root / "a.zip") as archive:
                archive.extractall(root / "pack")
            pack = root / "pack"
            data = manifest.validate_manifest_file(pack / "manifest.json", root=pack, verify_files=True)
            self.assertEqual(data["language"], "en-US")
            self.assertEqual([s["text"] for s in data["segments"]], [s["text"] for s in script["segments"]])
            (pack / "audio/seg-002.wav").unlink()
            with self.assertRaises(manifest.ManifestValidationError):
                manifest.validate_manifest_file(pack / "manifest.json", root=pack, verify_files=True)
