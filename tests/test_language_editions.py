from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from device.reader.planner.language_editions import LanguageEdition, LanguageSwitch
from test_reading_question_flow import OfflineReader, PackInstaller, build_pack_zip, make_pcm_and_wav, segment


class LanguageTests(unittest.TestCase):
    def test_offline_switch_and_resume_separate_editions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "library"
            library.mkdir()
            _, wav = make_pcm_and_wav(frames=1000, rate=1000)
            editions = []
            for edition, language, words in (("zh-ed", "zh-CN", "纸船来了。"), ("en-ed", "en-US", "The boat came.")):
                base = build_pack_zip(root, book_id="book", edition_id=edition, revision=1,
                    assets=[("audio/book.wav", wav, 1000)], zip_name=edition + ".zip", segments=[
                        segment("first", asset="audio/book.wav", start_ms=0, end_ms=400, text=words),
                        segment("second", asset="audio/book.wav", start_ms=400, end_ms=800, text=words)])
                translated = root / (edition + "-language.zip")
                with zipfile.ZipFile(base) as src, zipfile.ZipFile(translated, "w") as dest:
                    for name in src.namelist():
                        data = src.read(name)
                        if name == "manifest.json":
                            manifest = json.loads(data)
                            manifest["language"] = language
                            data = json.dumps(manifest).encode()
                            editions.append(LanguageEdition.from_manifest(manifest))
                        dest.writestr(name, data)
                PackInstaller(library).install(translated)
            count = [0]
            def factory(edition):
                count[0] += 1
                return OfflineReader(library_root=library, book_id=edition.book_id, edition_id=edition.edition_id,
                    pack_revision=edition.revision, child_id="child", session_id=f"session-{count[0]}",
                    sqlite_path=root / "progress.sqlite3", sink=lambda data: None, chunk_frames=100)
            with patch("socket.getaddrinfo", side_effect=AssertionError("network forbidden")):
                reader = factory(editions[0])
                switch = LanguageSwitch(reader, editions, authorize=lambda e: True, open_reader=factory)
                try:
                    reader.go_next()
                    reader.step()
                    position = reader.position_frames
                    english = switch.switch("en-US")
                    self.assertEqual(english.current_segment_id, "first")
                    english.step()
                    chinese = switch.switch("zh-CN")
                    chinese.continue_reading()
                    self.assertEqual(chinese.current_segment_id, "second")
                    self.assertEqual(chinese.position_frames, position)
                finally:
                    if switch.reader is not None:
                        switch.reader.close()
