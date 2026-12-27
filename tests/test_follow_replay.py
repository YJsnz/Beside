from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from device.reader.session.reading_modes import ReadingModes
from test_reading_question_flow import OfflineReader, PackInstaller, build_pack_zip, make_pcm_and_wav, segment


class ReplayTests(unittest.TestCase):
    def test_demo_replay_does_not_add_reading_time(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "library"
            library.mkdir()
            _, wav = make_pcm_and_wav(frames=1000, rate=1000)
            pack = build_pack_zip(root, book_id="b", edition_id="e", revision=1,
                assets=[("audio/book.wav", wav, 1000)], segments=[
                    segment("a", asset="audio/book.wav", start_ms=0, end_ms=400, text="纸船来了。"),
                    segment("b", asset="audio/book.wav", start_ms=400, end_ms=800, text="小禾笑了。")])
            PackInstaller(library).install(pack)
            with closing(OfflineReader(library_root=library, book_id="b", edition_id="e", pack_revision=1,
                    child_id="child", session_id="session", sqlite_path=root / "progress.sqlite3",
                    sink=lambda data: None, chunk_frames=100)) as reader:
                modes = ReadingModes(reader, mode="follow")
                while modes.prompt is None:
                    modes.step()
                old = modes.prompt
                facts = reader.reading_facts
                self.assertTrue(modes.replay_follow(old))
                self.assertEqual(modes.submit_follow(old, "纸船来了", confidence=1), "stale")
                while modes.prompt is None:
                    modes.step()
                self.assertEqual(reader.reading_facts, facts)
                self.assertEqual(modes.submit_follow(modes.prompt, "纸船来了", confidence=1), "matched")
                self.assertGreater(modes.step(), 0)
                self.assertEqual(reader.current_segment_id, "b")
