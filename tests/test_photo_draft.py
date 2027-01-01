"""Photo import preserves originals, ordering, missing pages and retakes."""

from pathlib import Path
import tempfile
import unittest

from PIL import Image
from content.storypack.importers import photo_draft as photos


class PhotoDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.draft = self.root / "draft"
        photos.initialize(self.draft, book_id="book", edition_id="edition", authorization_reference="permit-1", pages=3)
        for name, color in (("red", "red"), ("blue", "blue"), ("green", "green")):
            Image.new("RGB", (20, 30), color).save(self.root / (name + ".png"))

    def test_order_missing_duplicate_and_retake(self):
        first = photos.capture(self.draft, 1, self.root / "red.png")
        self.assertEqual(photos.capture(self.draft, 1, self.root / "red.png"), first)
        photos.capture(self.draft, 3, self.root / "red.png")
        self.assertEqual(photos.status(self.draft)["duplicateContent"], [[1, 3]])
        self.assertEqual(photos.status(self.draft)["missing"], [2])
        photos.capture(self.draft, 3, self.root / "blue.png")
        photos.capture(self.draft, 2, self.root / "green.png")
        photos.reorder(self.draft, [3, 1, 2])
        self.assertEqual(photos.status(self.draft), {"order": [3, 1, 2], "missing": [],
                         "retaken": [3], "duplicateContent": []})
        self.assertTrue((self.draft / first["file"]).is_file())
        with self.assertRaises(ValueError):
            photos.reorder(self.draft, [1, 1, 2])

    def test_invalid_image_and_tampering(self):
        broken = self.root / "broken.png"; broken.write_bytes(b"not an image")
        with self.assertRaises(ValueError):
            photos.capture(self.draft, 1, broken)
        with self.assertRaises(ValueError):
            photos.capture(self.draft, 4, self.root / "red.png")
        entry = photos.capture(self.draft, 1, self.root / "red.png")
        (self.draft / entry["file"]).write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            photos.status(self.draft)

    def test_batch_preserves_positions_and_retries_failed_page(self):
        broken = self.root / "broken.jpg"; broken.write_bytes(b"broken")
        result = photos.import_batch(self.draft, 1, [self.root / "red.png", broken, self.root / "blue.png"])
        self.assertEqual(result, {"imported": [1, 3], "failed": [2]})
        self.assertEqual(photos.status(self.draft)["missing"], [2])
        photos.capture(self.draft, 2, self.root / "green.png")
        self.assertEqual(photos.status(self.draft)["missing"], [])
        with self.assertRaises(ValueError):
            photos.import_batch(self.draft, 3, [self.root / "red.png", broken])
