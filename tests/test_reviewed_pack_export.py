"""Exercise reviewed export with synthetic structural fixtures."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest
import zipfile

from content.storypack.compiler.build_prepared_pack import build_prepared_pack
from content.storypack.compiler.build_sample import BuildError
from content.storypack.exporter.reviewed_pack import export_reviewed_pack
from device.reader.dialogue.prepared_pack import load_prepared_answers
from device.reader.library.installer import PackInstaller

ROOT = Path(__file__).resolve().parents[1]
PLANS = ROOT / "lab/voice/plans"


class ReviewedExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.script = json.loads((PLANS / "pond-child-story.json").read_text(encoding="utf-8"))
        self.plan = json.loads((PLANS / "pond-child-answers.json").read_text(encoding="utf-8"))
        self.script["narrationId"] = self.plan["voiceId"] = "test-voice"
        self.script_path, self.plan_path = self.root / "story.json", self.root / "plan.json"
        self.script_path.write_text(json.dumps(self.script), encoding="utf-8")
        self.write_plan()
        resources = self.root / "resources"
        (resources / "audio/answers").mkdir(parents=True)
        for number in range(1, 4):
            source = ROOT / f"content/storypack/compiler/resources/audio/seg-{number:03}.wav"
            shutil.copyfile(source, resources / f"audio/seg-{number:03}.wav")
            shutil.copyfile(source, resources / f"audio/answers/answer-{number:03}.wav")
        package = self.root / "source.zip"
        build_prepared_pack(self.script_path, self.plan_path, resources, package,
                            voice_id="test-voice", review_reference="test-review")
        self.pack = PackInstaller(self.root / "library").install(package)
        self.output = self.root / "export.zip"

    def write_plan(self):
        self.plan_path.write_text(json.dumps(self.plan), encoding="utf-8")

    def export(self, revision=2):
        export_reviewed_pack(self.pack.root, self.plan_path, self.output,
                             review_reference="test-knowledge-review", revision=revision)

    def test_export_install_and_reviewed_index(self):
        self.export()
        with zipfile.ZipFile(self.output) as archive:
            index = json.loads(archive.read("reviewed-knowledge.json"))
            self.assertEqual(index["packRevision"], 2)
            self.assertEqual(index["entries"][1]["quote"], self.plan["entries"][1]["quote"])
            self.assertEqual(index["entries"][1]["reviewReference"], "test-knowledge-review")
            self.assertNotIn(".installed.json", archive.namelist())
        installed = PackInstaller(self.root / "export-library").install(self.output)
        self.assertEqual(installed.pack_revision, 2)
        self.assertEqual(len(load_prepared_answers(installed, voice_id="test-voice")), 6)

    def test_bad_evidence_audio_and_identity_block_export(self):
        original = json.dumps(self.plan)
        for field, value in (("quote", "不存在的原文"), ("audio", "answers/missing.wav"),
                             ("segmentId", "missing"), ("questions", [""])):
            self.plan = json.loads(original)
            self.plan["entries"][0][field] = value
            self.write_plan()
            with self.subTest(field=field), self.assertRaises(BuildError):
                self.export()
            self.assertFalse(self.output.exists())
        self.plan = json.loads(original)
        self.plan["voiceId"] = "other"
        self.write_plan()
        with self.assertRaises(BuildError):
            self.export()

    def test_corruption_missing_revision_and_existing_output(self):
        with self.assertRaises(BuildError):
            self.export(revision=1)
        self.output.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            self.export()
        self.assertEqual(self.output.read_bytes(), b"existing")
        (self.pack.root / "audio/seg-001.wav").write_bytes(b"corrupt")
        with self.assertRaises(BuildError):
            self.export()
        (self.pack.root / "audio/seg-001.wav").unlink()
        with self.assertRaises(BuildError):
            self.export()


if __name__ == "__main__":
    unittest.main()
