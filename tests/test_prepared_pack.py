"""Install a real StoryPack with an optional prepared-answer index."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

from content.storypack.compiler.build_sample import build_sample
from device.reader.dialogue.prepared_answer_player import PreparedAnswerError, PreparedAnswerPlayer
from device.reader.dialogue.prepared_pack import INDEX_PATH, load_prepared_answers
from device.reader.library.installer import PackInstaller


class PreparedPackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        original = self.root / "original.zip"
        build_sample(output_path=original)
        with zipfile.ZipFile(original) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(files["manifest.json"])
        self.index = {"version": 1, "bookId": manifest["bookId"], "editionId": manifest["editionId"],
                      "packRevision": manifest["packRevision"], "voiceId": "test-voice", "entries": [
                          {"segmentId": "seg-002", "text": "纸船漂向荷叶旁边。",
                           "asset": "audio/seg-002.wav", "reviewReference": "test-review"}]}
        raw = json.dumps(self.index, ensure_ascii=False).encode()
        manifest["assets"].append({"path": INDEX_PATH, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        files[INDEX_PATH] = raw
        files["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode()
        package = self.root / "indexed.zip"
        with zipfile.ZipFile(package, "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        self.pack = PackInstaller(self.root / "library").install(package)

    def changed_index(self, index):
        raw = json.dumps(index, ensure_ascii=False).encode()
        (self.pack.root / INDEX_PATH).write_bytes(raw)
        manifest = json.loads(json.dumps(self.pack.manifest))
        asset = next(item for item in manifest["assets"] if item["path"] == INDEX_PATH)
        asset.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        return replace(self.pack, manifest=manifest)

    def test_install_load_and_play(self):
        records = load_prepared_answers(self.pack, voice_id="test-voice")
        self.assertEqual(len(records), 1)
        output = Mock()
        player = PreparedAnswerPlayer(self.pack.root, records, voice_id="test-voice",
                                      is_current=lambda _: True, output_factory=Mock(return_value=output))
        flow = SimpleNamespace(is_answered=True, book_id=self.pack.book_id, edition_id=self.pack.edition_id,
                               pack_revision=self.pack.pack_revision, segment_id="seg-002", answer="纸船漂向荷叶旁边。")
        player(flow)
        output.write.assert_called()
        output.close.assert_called_once()

    def test_wrong_voice_and_modified_index(self):
        with self.assertRaises(PreparedAnswerError):
            load_prepared_answers(self.pack, voice_id="other")
        (self.pack.root / INDEX_PATH).write_bytes(b"tampered")
        with self.assertRaises(PreparedAnswerError):
            load_prepared_answers(self.pack, voice_id="test-voice")

    def test_invalid_entries_and_identity(self):
        for field, value in (("segmentId", "missing"), ("asset", "../audio.wav"),
                             ("asset", "audio/missing.wav"), ("reviewReference", "")):
            index = json.loads(json.dumps(self.index))
            index["entries"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(PreparedAnswerError):
                load_prepared_answers(self.changed_index(index), voice_id="test-voice")
        for field, value in (("editionId", "other"), ("packRevision", True), ("version", True)):
            index = json.loads(json.dumps(self.index))
            index[field] = value
            with self.subTest(field=field), self.assertRaises(PreparedAnswerError):
                load_prepared_answers(self.changed_index(index), voice_id="test-voice")

    def test_duplicate_entry_rejected(self):
        self.index["entries"] *= 2
        with self.assertRaises(PreparedAnswerError):
            load_prepared_answers(self.changed_index(self.index), voice_id="test-voice")


if __name__ == "__main__":
    unittest.main()
