"""Opt-in K1 test with generated questions, real Zipformer and ALSA null."""

from array import array
import os
from pathlib import Path
import tempfile
import time
import unittest
import wave

from lab.voice.child_story import BOOK_ID, EDITION_ID, prepare_child_story
from device.reader.adapters.alsa_output import AlsaPcmOutput
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.prepared_voice import DEFAULT_PREPARED_VOICE_ID, make_prepared_answer_player
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from device.reader.speech.endpoint import EndpointConfig, SpeechEndpoint
from device.reader.speech.zipformer_stream import ZipformerStream


def question_chunks(path, index):
    """Convert a four-second generated stereo take to bounded 16 kHz input."""
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()) != (2, 2, 48000, 576000):
            raise ValueError("expected the 12-second stereo question take")
        wav.setpos(index * 4 * 48000)
        samples = array("h", wav.readframes(4 * 48000))
    mono = [sum(samples[i:i + 6]) // 6 for i in range(0, len(samples), 6)]
    peak = max(abs(v) for v in mono)
    if not peak:
        raise ValueError("silent question take")
    pcm = array("h", (max(-32768, min(32767, round(v * 12000 / peak))) for v in mono)).tobytes()
    pcm += b"\0" * 64000
    for offset in range(0, len(pcm), 3200):
        yield pcm[offset:offset + 3200]


@unittest.skipUnless(all(os.environ.get(k) for k in
    ("BESIDE_PRIVATE_POND_PACK", "BESIDE_K1_ZIPFORMER", "BESIDE_PRIVATE_QUESTIONS")),
    "K1 model and private generated audio required")
class K1VoiceTests(unittest.TestCase):
    def test_real_recognition_answers_and_null_playback(self):
        class Microphone:
            def __init__(self, index):
                self.index = index

            def chunks(self, *, cancel=None):
                yield from question_chunks(os.environ["BESIDE_PRIVATE_QUESTIONS"], self.index)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pack = PackInstaller(root / "library").install(os.environ["BESIDE_PRIVATE_POND_PACK"])
            rate, channels, knowledge = prepare_child_story(pack)
            pending = PendingQuestionStore(":memory:")
            self.addCleanup(pending.close)
            binding = UploadBinding("test-child", BOOK_ID, EDITION_ID, 1, "test-profile", "test-pack")
            with ZipformerStream(os.environ["BESIDE_K1_ZIPFORMER"]) as recognizer, \
                 AlsaPcmOutput(sample_rate=rate, channels=channels, device="null") as body, \
                 OfflineReader(library_root=root / "library", book_id=BOOK_ID, edition_id=EDITION_ID,
                    pack_revision=1, child_id="test-child", session_id="test-session",
                    sqlite_path=root / "progress.sqlite3", sink=body.write) as reader:
                for index in range(3):
                    segment = reader.current_segment_id
                    reader.step()
                    position = reader.position_frames
                    expected = next(e["answer"] for e in knowledge(segment) if e["segmentId"] == segment)
                    player = make_prepared_answer_player(reader, voice_id=DEFAULT_PREPARED_VOICE_ID, device="null")
                    started = time.monotonic()
                    result = handle_spoken_question(reader, recognizer, Microphone(index),
                        event_id=f"real-asr-{index}", pending_store=pending, upload_binding=binding,
                        knowledge_entries=knowledge(segment), play_answer=player,
                        endpoint_factory=lambda: SpeechEndpoint(EndpointConfig(silence_ms=1200)))
                    self.assertEqual(result.playback_status, "played", result.capture.question.text)
                    self.assertEqual(result.flow.answer, expected)
                    print(f"generated turn {index + 1}: {result.capture.question.text}; "
                          f"offline processing {round((time.monotonic() - started) * 1000)} ms")
                    self.assertEqual(reader.position_frames, position)
                    self.assertTrue(reader.is_playing)
                    while reader.is_playing:
                        reader.step()
                    if index < 2:
                        self.assertTrue(reader.go_next())
                self.assertTrue(reader.is_finished)


if __name__ == "__main__":
    unittest.main()
