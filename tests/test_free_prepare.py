"""Verify authenticated pack preparation with synthetic StoryPack assets."""

import hashlib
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


if __name__ == "__main__":
    unittest.main()
