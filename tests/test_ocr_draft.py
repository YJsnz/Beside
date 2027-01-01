"""Local OCR retains source anchors and supports explicit human correction."""

import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageDraw, ImageFont
from content.storypack.editor.ocr_draft import generate, review
from content.storypack.importers import photo_draft


class OcrDraftTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.photos = self.root / "photos"
        photo_draft.initialize(self.photos, book_id="book", edition_id="edition",
                               authorization_reference="permit", pages=2)
        self.image = self.root / "page.png"
        page = Image.new("RGB", (800, 180), "white")
        ImageDraw.Draw(page).text((30, 40), "The little boat", font=ImageFont.load_default(size=48), fill="black")
        page.save(self.image)
        photo_draft.capture(self.photos, 1, self.image)
        photo_draft.capture(self.photos, 2, self.image)

    def test_review_preserves_original_and_resets_approval(self):
        def engine(_):
            return [([[1, 1], [20, 1], [20, 10], [1, 10]], "原文", .9)], 0
        output = self.root / "review"
        draft = generate(self.photos, output, engine=engine)
        first = draft["pages"][0]
        self.assertEqual(first["sha256"], hashlib.sha256(self.image.read_bytes()).hexdigest())
        block = review(output, "p1-r1-b1", correction="校正", question="写了什么？", approve=True)
        self.assertEqual((block["original"], block["answer"]), ("原文", "校正"))
        self.assertTrue(block["questionReviewed"])
        block = review(output, "p1-r1-b1", correction="再次校正")
        self.assertFalse(block["reviewed"])
        self.assertFalse(block["questionReviewed"])
        with self.assertRaises(ValueError):
            review(output, "missing", approve=True)

    def test_missing_or_changed_source_is_rejected(self):
        stored = next((self.photos / "images").iterdir())
        stored.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            generate(self.photos, self.root / "review", engine=lambda _: ([], 0))
        self.assertFalse((self.root / "review").exists())

    @unittest.skipUnless(importlib.util.find_spec("rapidocr_onnxruntime"), "RapidOCR not installed")
    def test_real_local_ocr(self):
        draft = generate(self.photos, self.root / "real")
        text = " ".join(b["original"] for b in draft["pages"][0]["blocks"])
        self.assertIn("boat", text.lower())
        self.assertTrue(draft["pages"][0]["blocks"][0]["box"])
