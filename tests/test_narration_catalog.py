import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
import wave

from content.storypack.compiler import build_sample
from content.storypack.editor.narration_catalog import load_catalog, preview, segment_wav


class NarrationCatalogTests(unittest.TestCase):
    def test_independent_previews_and_mismatched_anchors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = build_sample.load_script()
            manifest = build_sample.build_manifest(script, build_sample.DEFAULT_RESOURCES)
            modes = ("basic", "detail", "thinking")
            for mode in modes:
                dest = root / mode
                shutil.copytree(build_sample.DEFAULT_RESOURCES, dest)
                m = dict(manifest, editionId="edition-"+mode, title=mode)
                (dest / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf8")
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps({"version": 1, "bookId": manifest["bookId"], "sourceEditionId": "source",
                "revision": 1, "modes": {m: m+"/manifest.json" for m in modes}}), encoding="utf8")
            self.assertEqual([preview(catalog, m)["title"] for m in modes], list(modes))
            with wave.open(io.BytesIO(segment_wav(catalog, "thinking", "seg-001")), "rb") as audio:
                self.assertGreater(audio.getnframes(), 0)
            target = root / "detail" / "manifest.json"
            m = json.loads(target.read_text(encoding="utf8"))
            m["segments"][0]["page"] = 2
            target.write_text(json.dumps(m, ensure_ascii=False), encoding="utf8")
            with self.assertRaises(ValueError):
                load_catalog(catalog)
            m["segments"][0]["page"] = 1
            m["editionId"] = "edition-basic"
            target.write_text(json.dumps(m, ensure_ascii=False), encoding="utf8")
            with self.assertRaises(ValueError):
                load_catalog(catalog)
            m["editionId"] = "edition-detail"
            target.write_text(json.dumps(m, ensure_ascii=False), encoding="utf8")
            (root / "detail" / "audio" / "seg-001.wav").unlink()
            with self.assertRaises(ValueError):
                load_catalog(catalog)
