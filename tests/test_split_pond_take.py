import tempfile
from pathlib import Path
import unittest
import wave

from lab.voice.split_pond_take import prepare, split_take


class SplitPondTakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def take(self, name, seconds):
        path = self.root / name
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00" * (seconds * 8000))
        return path

    def test_split_all_frames_and_refuse_overwrite(self):
        story, answers = self.take("story.wav", 16), self.take("answers.wav", 12)
        out = prepare(story, answers, self.root / "resources")
        expected = {"audio/seg-001.wav": 5000, "audio/seg-002.wav": 5750,
                    "audio/seg-003.wav": 5250, "answers/answer-001.wav": 3800,
                    "answers/answer-002.wav": 4000, "answers/answer-003.wav": 4200}
        for name, duration in expected.items():
            with wave.open(str(out / name)) as wav:
                self.assertEqual(wav.getnframes(), duration * 8)
        with self.assertRaises(FileExistsError):
            prepare(story, answers, out)

    def test_invalid_boundaries_do_not_create_output(self):
        story, answers = self.take("story.wav", 16), self.take("answers.wav", 11)
        with self.assertRaises(ValueError):
            split_take(story, (0, 500, 400), ["a", "b"])
        with self.assertRaises(ValueError):
            prepare(story, answers, self.root / "resources")
        self.assertFalse((self.root / "resources").exists())


if __name__ == "__main__":
    unittest.main()
