"""Owned narration output and ALSA reader assembly tests."""

import os
import unittest
from dataclasses import replace
from unittest.mock import Mock

from device.reader.host import NarrationOutput, make_alsa_reader_factory, play_source_prompt
from device.reader.speech.sherpa_tts import PcmSpeech
import test_reader_runtime
from test_reading_question_flow import PackInstaller, build_pack_zip, make_pcm_and_wav, segment


class NarrationHostTests(unittest.TestCase):
    def fixture(self):
        fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        return fixture

    def test_format_validation_and_lifecycle(self):
        output = Mock()
        output.write.side_effect = len
        factory = Mock(return_value=output)
        sink = NarrationOutput("test", factory)
        with self.assertRaises(ValueError):
            sink.validate_format(16000, 1, 1)
        sink.validate_format(16000, 1, 2)
        sink.validate_format(16000, 1, 2)
        with self.assertRaises(ValueError):
            sink.validate_format(22050, 1, 2)
        self.assertEqual(sink.write(b"\x01\x00"), 2)
        sink.pause_output()
        sink.resume_output()
        sink.close()
        factory.assert_called_once_with(sample_rate=16000, channels=1, device="test")
        output.pause.assert_called_once()
        output.resume.assert_called_once()
        output.close.assert_called_once()

    def test_reader_owns_output(self):
        fixture = self.fixture()
        output = Mock()
        output.write.side_effect = len
        fixture.runtime.reader_factory = make_alsa_reader_factory(library_root=fixture.library,
            sqlite_path=fixture.root / "progress.sqlite3", device="test", output_factory=lambda **kw: output,
            chunk_frames=100)
        self.assertEqual(fixture.runtime.scan(fixture.uids[0]), "opened")
        fixture.runtime.step()
        fixture.runtime.modes.pause()
        fixture.runtime.modes.resume()
        fixture.runtime.close_book()
        self.assertTrue(output.write.called)
        self.assertTrue(output.pause.called)
        self.assertTrue(output.resume.called)
        output.close.assert_called_once()

    def test_task_checkpoints_are_independent(self):
        fixture = self.fixture()
        output = Mock()
        output.write.side_effect = len
        factory = make_alsa_reader_factory(library_root=fixture.library,
            sqlite_path=fixture.root / "progress.sqlite3", device="test", output_factory=lambda **kw: output,
            chunk_frames=100)
        fixture.runtime.scan(fixture.uids[0])
        free = fixture.runtime.access.binding
        family = replace(free, family_delivery_id="delivery")
        school = replace(free, assignment_id="assignment")
        reader = factory(family)
        self.assertFalse(reader.awaiting_choice)
        reader.step()
        reader.finish()
        reader.close()
        for binding in (free, school):
            reader = factory(binding)
            self.assertFalse(reader.awaiting_choice)
            reader.close()
        reader = factory(family)
        self.assertTrue(reader.awaiting_choice)
        reader.close()

    def test_source_prompt_uses_configured_voice_and_releases_output(self):
        tts, output = Mock(), Mock()
        tts.synthesize.return_value = PcmSpeech(16000, b"\x01\x00" * 3000)
        factory = Mock(return_value=output)
        play_source_prompt(tts, "家庭计划", device="test", output_factory=factory)
        tts.synthesize.assert_called_once_with("家庭计划")
        factory.assert_called_once_with(sample_rate=16000, channels=1, device="test")
        output.close.assert_called_once()
        output.reset_mock()
        output.write.side_effect = OSError("device disconnected")
        with self.assertRaises(OSError):
            play_source_prompt(tts, "家庭计划", device="test", output_factory=factory)
        output.abort.assert_called_once()

    @unittest.skipUnless(os.environ.get("BESIDE_ALSA_NULL") == "1", "ALSA null required")
    def test_alsa_null(self):
        fixture = self.fixture()
        library = fixture.root / "real-library"
        library.mkdir()
        _, wav = make_pcm_and_wav(frames=48000, rate=16000)
        segments = [segment(s["segmentId"], asset="audio/book.wav", start_ms=i * 400,
            end_ms=(i + 1) * 400, text=s["text"], page=s["page"]) for i, s in enumerate(fixture.sample["segments"])]
        pack = build_pack_zip(fixture.root, book_id=fixture.books[0], edition_id=fixture.sample["editionId"],
            revision=1, assets=[("audio/book.wav", wav, 3000)], segments=segments, zip_name="real.zip")
        PackInstaller(library).install(pack)
        fixture.runtime.reader_factory = make_alsa_reader_factory(library_root=library,
            sqlite_path=fixture.root / "progress.sqlite3", device="null", chunk_frames=100)
        fixture.runtime.scan(fixture.uids[0])
        fixture.runtime.step()
        fixture.runtime.modes.pause()
        fixture.runtime.modes.resume()
        while not fixture.runtime.modes.finished:
            fixture.runtime.step()
        fixture.runtime.close_book()
