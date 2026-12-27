"""Verify authenticated pack preparation with synthetic StoryPack assets."""

import hashlib
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from content.storypack.compiler.build_sample import build_sample
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.library.free_prepare import FreePackPreparer
from device.reader.library.installer import PackInstaller


class FreePrepareTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        archive = self.root / "sample.zip"
        build_sample(output_path=archive)
        with zipfile.ZipFile(archive) as z:
            self.raw = z.read("manifest.json")
            manifest = json.loads(self.raw)
            self.blobs = {hashlib.sha256(z.read(a["path"])).hexdigest(): z.read(a["path"])
                          for a in manifest["assets"]}
        self.binding = UploadBinding("child", manifest["bookId"], manifest["editionId"],
                                     manifest["packRevision"], "profile", "pack")
        self.voice = manifest["narrationId"]
        self.fetches, self.downloads, self.revoked = 0, [], False
        self.installer = PackInstaller(self.root / "library")

    def preparer(self):
        owner = self
        class Manifest:
            def fetch_manifest_bytes(self, pack, profile, assignment):
                owner.fetches += 1
                if owner.revoked:
                    raise PermissionError("revoked")
                return owner.raw
        class Assets:
            def download_asset(self, pack, profile, assignment, digest, size, cache, **options):
                owner.downloads.append(digest)
                data = owner.blobs[digest]
                assert len(data) == size
                (cache / (digest + ".asset")).write_bytes(data)
        return FreePackPreparer(Manifest(), Assets(), self.installer, self.root / "cache",
                                voice_id=self.voice, temp_dir=self.root)

    def test_install_reauthorize_and_reuse(self):
        preparer = self.preparer()
        pack = preparer.prepare(self.binding)
        self.assertEqual(pack.book_id, self.binding.book_id)
        self.assertEqual(self.fetches, 2)
        count = len(self.downloads)
        self.assertGreater(count, 0)
        self.assertEqual(len(set(self.downloads)), count)
        preparer.prepare(self.binding)
        self.assertEqual(len(self.downloads), count)
        self.assertEqual(self.fetches, 3)

    def test_revocation_before_install_and_voice_mismatch(self):
        preparer = self.preparer()
        preparer.voice_id = "wrong"
        with self.assertRaises(ValueError):
            preparer.prepare(self.binding)
        self.assertEqual(self.downloads, [])
        preparer.voice_id = self.voice
        original = preparer.assets.download_asset
        def revoke(*args, **kwargs):
            original(*args, **kwargs)
            self.revoked = True
        preparer.assets.download_asset = revoke
        with self.assertRaises(PermissionError):
            preparer.prepare(self.binding)
        self.assertIsNone(self.installer.get_installed(self.binding.book_id, self.binding.edition_id,
                                                       self.binding.pack_revision, verify=True))

    def test_family_and_class_use_the_same_source_for_every_request(self):
        calls = []
        owner = self
        class Manifest:
            def fetch_manifest_bytes(self, *args, **kwargs):
                calls.append(("manifest", args, kwargs))
                return owner.raw
        class Assets:
            def download_asset(self, *args, **kwargs):
                calls.append(("asset", args[:3], kwargs))
                (args[5] / (args[3] + ".asset")).write_bytes(owner.blobs[args[3]])
        preparer = FreePackPreparer(Manifest(), Assets(), self.installer, self.root / "cache",
                                    voice_id=self.voice, temp_dir=self.root)
        preparer.prepare(replace(self.binding, family_delivery_id="family"))
        self.assertTrue(all(call[1][2] is None for call in calls))
        self.assertTrue(all(call[2]["delivery_id"] == "family" for call in calls))
        self.assertTrue(all(not call[2]["free_reading"] for call in calls if call[0] == "asset"))
        calls.clear()
        preparer.installer = PackInstaller(self.root / "class-library")
        preparer.prepare(replace(self.binding, assignment_id="class"))
        self.assertTrue(all(call[1] == ("pack", "profile", "class") for call in calls))
        self.assertTrue(all("delivery_id" not in call[2] for call in calls))
        self.assertTrue(all(not call[2]["free_reading"] for call in calls if call[0] == "asset"))


if __name__ == "__main__":
    unittest.main()
