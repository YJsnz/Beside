import unittest
from contextlib import closing
from pathlib import Path
import tempfile

from device.reader.location.correction import LocationCorrection
from device.reader.location.reference_index import BookVersion, PageReference, ReferenceIndex
from device.reader.location.stable_locator import LocationDecision, StableLocator
from test_reading_question_flow import OfflineReader, PackInstaller, build_pack_zip, make_pcm_and_wav, segment


class Reader:
    book_id, edition_id, pack_revision = "b", "e", 1
    manifest = {"segments": [{"segmentId": s} for s in ("a", "b", "c")]}

    def __init__(self):
        self.index, self.is_playing = 0, True

    @property
    def current_segment_id(self): return ("a", "b", "c")[self.index]
    def pause(self): self.is_playing = False
    def resume(self): self.is_playing = True
    def go_next(self):
        if self.index == 2: return False
        self.index += 1
        return True
    def go_previous(self):
        if self.index == 0: return False
        self.index -= 1
        return True


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        self.version = BookVersion("b", "e", 1)
        self.refs = [PageReference(i, i, n, (s,)) for i, n, s in ((1, 0, "a"), (2, 255, "b"), (3, 65535, "c"))]
        self.locator = StableLocator(ReferenceIndex(self.version, self.refs), self.version, current=self.refs[0])
        self.reader = Reader()
        self.correction = LocationCorrection(self.reader, self.locator, self.version)

    def test_uncertain_does_not_move_and_manual_preserves_play_state(self):
        self.assertFalse(self.correction.apply_decision(LocationDecision("low_confidence")))
        self.assertEqual(self.reader.current_segment_id, "a")
        self.assertTrue(self.correction.apply(self.refs[2]))
        self.assertEqual(self.reader.current_segment_id, "c")
        self.assertTrue(self.reader.is_playing)
        self.reader.pause()
        self.correction.apply(self.refs[0])
        self.assertFalse(self.reader.is_playing)
        self.assertEqual(self.locator.current, self.refs[0])

    def test_version_and_target_checked_before_moving(self):
        self.reader.pack_revision = 2
        with self.assertRaises(ValueError):
            self.correction.apply(self.refs[1])
        self.assertEqual(self.reader.current_segment_id, "a")
        self.reader.pack_revision = 1
        with self.assertRaises(ValueError):
            self.correction.apply(self.refs[1], segment_id="c")

    def test_offline_reader_correction_preserves_pause(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "library"
            library.mkdir()
            _, wav = make_pcm_and_wav(frames=1000, rate=1000)
            pack = build_pack_zip(root, book_id="b", edition_id="e", revision=1,
                assets=[("audio/book.wav", wav, 1000)], segments=[
                    segment(s, asset="audio/book.wav", start_ms=i * 300, end_ms=(i + 1) * 300, text=s)
                    for i, s in enumerate(("a", "b", "c"))])
            PackInstaller(library).install(pack)
            with closing(OfflineReader(library_root=library, book_id="b", edition_id="e", pack_revision=1,
                    child_id="child", session_id="session", sqlite_path=root / "progress.sqlite3",
                    sink=lambda data: None)) as reader:
                reader.pause()
                correction = LocationCorrection(reader, self.locator, self.version)
                correction.apply(self.refs[2])
                self.assertEqual(reader.current_segment_id, "c")
                self.assertTrue(reader.is_paused)
                self.assertEqual(reader.coverage, {})
