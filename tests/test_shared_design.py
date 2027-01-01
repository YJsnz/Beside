"""Shared visual source is synchronized and each app owns its image resources."""

from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SharedDesignTests(unittest.TestCase):
    def test_sync_and_local_resources(self):
        subprocess.run([sys.executable, "-B", "software/shared/sync_design.py", "--check"], cwd=ROOT, check=True)
        for role, images in (("parent", ("boy", "girl", "family")), ("teacher", ("boy", "teacher"))):
            app = ROOT / f"software/{role}/entry/src/main"
            wrapper = (app / "ets/features/design/ReadingCharacter.ets").read_text(encoding="utf8")
            self.assertIn("CharacterFrame", wrapper)
            for image in images:
                self.assertIn(f"app.media.character_{image}", wrapper)
                self.assertTrue((app / f"resources/base/media/character_{image}.png").is_file())
            for file in (app / "ets/features/design").glob("*.ets"):
                self.assertNotIn("a_HarmonyOS", file.read_text(encoding="utf8"))
