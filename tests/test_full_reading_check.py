"""Validate the hardware check's registration and approved answer fixtures."""

import io
from pathlib import Path
import struct
import tempfile
import threading
import unittest
import wave
import zipfile

from lab.voice.build_prepared_demo import ANSWER_START_FRAME, INTRO_ANSWER, REFERENCE, VOICE_ID, build_demo
from lab.voice.full_reading_check import BOOK_ID, full_knowledge, wait_for_book
from lab.voice.barge_in import BargeInMonitor, rms
from device.reader.dialogue.prepared_pack import load_prepared_answers
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader


class FullReadingCheckTests(unittest.TestCase):
    def test_first_scan_binds_and_opens_test_book(self):
        class FakeNfc:
            def __init__(self):
                self.cards = iter([None, b"1234"])

            def poll(self):
                return next(self.cards)

        messages = []
        self.assertEqual(wait_for_book(FakeNfc(), sleep=lambda _: None, report=messages.append), BOOK_ID)
        self.assertEqual(len(messages), 2)
        self.assertIn("打开测试书", messages[1])

    def test_timeout_without_card(self):
        class EmptyNfc:
            def poll(self):
                return None

        ticks = iter([0, 1, 2, 3])
        with self.assertRaises(TimeoutError):
            wait_for_book(EmptyNfc(), timeout=2, clock=lambda: next(ticks), sleep=lambda _: None)

    def test_transient_nfc_failure_reconnects(self):
        class RecoveringNfc:
            def __init__(self):
                self.calls = 0
                self.closed = False

            def poll(self):
                self.calls += 1
                if self.calls == 1:
                    raise OSError("temporary")
                return {2: b"1234"}[self.calls]

            def close(self):
                self.closed = True

        reader = RecoveringNfc()
        messages = []
        self.assertEqual(wait_for_book(reader, sleep=lambda _: None, report=messages.append), BOOK_ID)
        self.assertTrue(reader.closed)
        self.assertTrue(any("恢复" in message for message in messages))

    def test_two_answers_are_exact_reference_excerpts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = build_demo(root / "demo.zip", include_intro_answer=True)
            pack = PackInstaller(root / "library").install(package)
            records = load_prepared_answers(pack, voice_id=VOICE_ID)
            self.assertEqual(len(records), 2)
            self.assertEqual(records[1].text, INTRO_ANSWER)
            with wave.open(str(REFERENCE / "approved-storyteller.wav"), "rb") as source:
                expected = source.readframes(ANSWER_START_FRAME)
            with zipfile.ZipFile(package) as archive:
                with wave.open(io.BytesIO(archive.read(records[1].audio_path)), "rb") as intro:
                    self.assertEqual(intro.readframes(intro.getnframes()), expected)
            self.assertEqual({entry["answer"] for entry in full_knowledge()}, {r.text for r in records})

    def test_repeated_book_has_per_segment_answers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = build_demo(root / "demo.zip", include_intro_answer=True, repeat_count=3)
            pack = PackInstaller(root / "library").install(package)
            records = load_prepared_answers(pack, voice_id=VOICE_ID)
            self.assertEqual(len(records), 6)
            for segment in pack.manifest["segments"]:
                self.assertEqual(len([r for r in records if r.segment_id == segment["segmentId"]]), 2)
                self.assertTrue(all(e["segmentId"] == segment["segmentId"]
                                    for e in full_knowledge(segment["segmentId"])))
            with OfflineReader(library_root=root / "library", book_id=pack.book_id, edition_id=pack.edition_id,
                    pack_revision=1, child_id="test-child", session_id="test-session",
                    sqlite_path=root / "progress.sqlite3", sink=lambda data: len(data)) as reader:
                seen = []
                while True:
                    if not reader.is_playing:
                        if reader.is_finished and reader.go_next():
                            continue
                        break
                    if not seen or seen[-1] != reader.current_segment_id:
                        seen.append(reader.current_segment_id)
                    reader.step()
                self.assertEqual(seen, ["seg-001", "seg-002", "seg-003"])

    def test_monitor_ignores_baseline_and_buffers_sustained_onset(self):
        quiet = struct.pack("<h", 100) * 1600
        loud = struct.pack("<h", 2000) * 1600
        release = threading.Event()
        class Source:
            def chunks(self, *, cancel):
                yield from [quiet] * 3 + [loud, quiet, loud, loud]
                release.wait(2)
        monitor = BargeInMonitor(Source(), calibration_blocks=3, consecutive_blocks=2).start()
        try:
            self.assertTrue(monitor.triggered.wait(2))
            self.assertIsNone(monitor.error)
            self.assertEqual(monitor.threshold, 650)
            self.assertEqual(rms(loud), 2000)
            self.assertEqual([monitor.audio.get_nowait() for _ in range(3)], [quiet, loud, loud])
        finally:
            release.set()
            monitor.stop()
