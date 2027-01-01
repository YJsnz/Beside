"""Private electronic manuscript import validates edition, rights and audio ranges."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import wave

from content.storypack.importers.licensed_draft import import_draft


class LicensedDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.audio = self.root / "voice.wav"
        with wave.open(str(self.audio), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(64000))
        self.data = {"bookId": "book", "editionId": "edition-1", "authorization": {
            "reference": "permit-1", "uses": ["text_import", "audio_import"], "expiresAt": "2035-01-01T00:00:00Z"},
            "audio": {"path": "voice.wav", "sha256": hashlib.sha256(self.audio.read_bytes()).hexdigest()},
            "segments": [{"id": "s1", "page": 1, "text": "第一段。", "startMs": 0, "endMs": 900},
                         {"id": "s2", "page": 2, "text": "第二段。", "startMs": 1000, "endMs": 1900}]}

    def run_import(self, data=None, edition="edition-1"):
        manifest = self.root / "source.json"
        manifest.write_text(json.dumps(data or self.data, ensure_ascii=False), encoding="utf8")
        return import_draft(manifest, self.root / "draft", expected_edition=edition)

    def test_import_preserves_scope_and_segment_alignment(self):
        result = self.run_import()
        self.assertEqual(result["status"], "private_draft")
        self.assertEqual(result["segments"], self.data["segments"])
        self.assertEqual((self.root / "draft/audio/narration.wav").read_bytes(), self.audio.read_bytes())
        with self.assertRaises(FileExistsError):
            self.run_import()

    def test_rejects_wrong_edition_rights_ranges_and_digest(self):
        with self.assertRaises(ValueError):
            self.run_import(edition="other")
        for field, value in (("uses", ["text_import"]), ("expiresAt", "2000-01-01T00:00:00Z")):
            data = json.loads(json.dumps(self.data)); data["authorization"][field] = value
            with self.assertRaises(ValueError):
                self.run_import(data)
        data = json.loads(json.dumps(self.data)); data["segments"][1]["startMs"] = 800
        with self.assertRaises(ValueError):
            self.run_import(data)
        data = json.loads(json.dumps(self.data)); data["segments"][1]["endMs"] = 2001
        with self.assertRaises(ValueError):
            self.run_import(data)
        data = json.loads(json.dumps(self.data)); data["audio"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.run_import(data)
        data = json.loads(json.dumps(self.data)); data["audio"]["path"] = "../voice.wav"
        with self.assertRaises(ValueError):
            self.run_import(data)
        self.assertFalse((self.root / "draft").exists())
