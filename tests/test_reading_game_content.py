import json
from pathlib import Path
import tempfile
import unittest
import wave

from content.knowledge.reading_game import load_game, render_game


class ReadingGameContentTests(unittest.TestCase):
    def test_content_and_rendered_prompts(self):
        game = load_game()
        self.assertGreaterEqual(len(game["questions"]), 3)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "audio"
            assets = render_game(game, out, lambda text: (16000, b"\x01\x00" * len(text)))
            self.assertEqual(len(assets), len(game["questions"]) * 3)
            for asset in assets:
                with wave.open(str(out / asset["path"])) as audio:
                    self.assertEqual(audio.getframerate(), 16000)
                    self.assertGreater(audio.getnframes(), 0)
            self.assertEqual(len(json.loads((out / "manifest.json").read_text(encoding="utf-8"))["assets"]),
                             len(assets))

    def test_reject_wrong_page_or_unknown_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "game.json"
            for field, value in (("page", 2), ("accepted", ["unknown"]), ("evidence", "无关内容。")):
                game = load_game()
                game["questions"][0][field] = value
                path.write_text(json.dumps(game, ensure_ascii=False), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_game(path)
