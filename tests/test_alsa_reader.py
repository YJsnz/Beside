"""Exercise output lifecycle through the installed-pack reading session."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from device.reader.adapters.alsa_output import AlsaPcmOutput
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader, main
from test_offline_reader import build_pack_zip, make_pcm_and_wav, segment
from test_reader_scheduled_flow import make_question


class LifecycleSink:
    def __init__(self):
        self.events = []
        self.paused = False

    def validate_format(self, rate, channels, width):
        if (rate, channels, width) != (1000, 1, 2):
            raise ValueError("format")

    def write(self, data):
        if self.paused:
            raise RuntimeError("write while paused")
        self.events.append("write")
        return len(data)

    def pause_output(self):
        self.events.append("pause")
        self.paused = True

    def resume_output(self):
        self.events.append("resume")
        self.paused = False


class AlsaReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        _, wav = make_pcm_and_wav(frames=1000, rate=1000)
        pack = build_pack_zip(self.root, assets=[("audio/book.wav", wav, 1000)], segments=[
            segment("seg-1", asset="audio/book.wav", start_ms=0, end_ms=400),
            segment("seg-2", asset="audio/book.wav", start_ms=400, end_ms=800, page=2),
        ])
        self.library = self.root / "library"
        PackInstaller(self.library).install(pack)
        self.counter = 0

    def reader(self, sink, **kwargs):
        def event_id():
            return f"evt-{self.counter}"

        def sequence():
            self.counter += 1
            return self.counter

        return OfflineReader(library_root=self.library, book_id="book-dev01",
                             edition_id="edition-1", pack_revision=1,
                             child_id="child", session_id="session", sqlite_path=self.root / "progress.db",
                             sink=sink, event_id_provider=event_id, sequence_provider=sequence, chunk_frames=20, **kwargs)

    def test_pause_resume_switch_and_finish_manage_output(self):
        sink = LifecycleSink()
        with self.reader(sink) as reader:
            self.assertEqual(reader.step(), 20)
            self.assertTrue(reader.press("listen"))
            self.assertEqual(reader.step(), 0)
            self.assertTrue(reader.go_next())
            self.assertTrue(reader.is_paused)
            self.assertTrue(reader.press("listen"))
            self.assertEqual(reader.step(), 20)
            self.assertTrue(reader.finish())
        self.assertEqual(sink.events, ["resume", "write", "pause", "resume", "write", "pause"])

    def test_switch_while_playing_drains_before_new_segment(self):
        sink = LifecycleSink()
        with self.reader(sink) as reader:
            reader.step()
            reader.go_next()
            reader.step()
        self.assertEqual(sink.events, ["resume", "write", "pause", "resume", "write", "pause"])

    def test_mismatched_alsa_format_is_rejected_before_open(self):
        factory = Mock()
        with AlsaPcmOutput(sample_rate=22050, process_factory=factory) as sink:
            with self.assertRaisesRegex(ValueError, "WAV format"):
                self.reader(sink)
        factory.assert_not_called()

    def test_scheduled_question_drains_before_prompt(self):
        sink = LifecycleSink()
        def speak(_question):
            self.assertTrue(sink.paused)
            sink.events.append("question")

        question = make_question("seg-1", draft_id="d1", question="Where?", book_id="book-dev01")
        with self.reader(sink, speak=speak, published_questions=[question]) as reader:
            while reader.step():
                pass
            self.assertTrue(reader.is_question_active)
            self.assertEqual(sink.events[-2:], ["pause", "question"])
            self.assertTrue(reader.skip_question())
            self.assertTrue(reader.go_next())
            reader.step()
            self.assertEqual(sink.events[-1], "write")

    def test_cli_rejects_mixed_output_modes(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(["--library-root", str(self.library), "--book-id", "book-dev01",
                  "--edition-id", "edition-1", "--pack-revision", "1", "--child-id", "child",
                  "--alsa-device", "test", "--output-sim"])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
