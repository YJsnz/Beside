"""NFC protocol through full story and spontaneous questions with simulated I/O."""

from contextlib import closing
import json
from pathlib import Path
import random
import tempfile
import unittest

from content.knowledge.reader_sample import load_internal_sample
from contracts.reader_context import source_sentences
from device.reader.adapters import pn532
from device.reader.dialogue.dynamic_client import DynamicAnswerClient
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.dialogue.spoken_question import handle_spoken_question
from device.reader.session.card_registry import CardRegistry
from device.reader.session.reading_modes import ReadingModes
from device.reader.sync.https_client import NetworkError
from test_reading_question_flow import OfflineReader, PackInstaller, build_pack_zip, make_pcm_and_wav, segment
from test_spoken_question import Recognizer, Microphone, endpoint
from test_question_sync import FakeResponse


class NfcTransport:
    """Return PN532 wire frames, including ACK, through the actual driver parser."""

    def __init__(self):
        self.frames = []

    def open(self, *args): return 1
    def close(self, fd): pass

    def write(self, fd, data):
        command = data[6]
        payload = {0x02: b"\x32\x01\x06\x07", 0x14: b"", 0x32: b"",
                   0x4A: b"\x01\x01\x00\x04\x08\x04\x01\x02\x03\x04"}[command]
        body = bytes((0xD5, command + 1)) + payload
        frame = b"\x00\x00\xff" + bytes((len(body), -len(body) & 255)) + body + bytes((-sum(body) & 255, 0))
        self.frames.extend((pn532.ACK, (b"\x01" + frame).ljust(41, b"\x00")))
        return len(data)

    def read(self, fd, size): return self.frames.pop(0)


class OfflineAnswer:
    def ask(self, *args):
        raise NetworkError("simulated offline")


class FullStoryTests(unittest.TestCase):
    def test_scan_read_ask_resume_and_offline(self):
        for seed in (3, 17, 29):
            with self.subTest(seed=seed):
                self.run_story(seed)

    def run_story(self, seed):
        sample = load_internal_sample()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "library"
            library.mkdir()
            _, wav = make_pcm_and_wav(frames=3000, rate=1000)
            segments = [segment(s["segmentId"], asset="audio/book.wav", start_ms=i * 400,
                end_ms=(i + 1) * 400, text=s["text"], page=s["page"]) for i, s in enumerate(sample["segments"])]
            pack = build_pack_zip(root, book_id=sample["bookId"], edition_id=sample["editionId"], revision=1,
                assets=[("audio/book.wav", wav, 3000)], segments=segments)
            PackInstaller(library).install(pack)
            registry = CardRegistry()
            registry.register(b"\x01\x02\x03\x04", "book", sample["bookId"])
            nfc = pn532.Reader(transport=NfcTransport())
            try:
                book = registry.resolve(nfc.poll()).object_id
            finally:
                nfc.close()
            self.assertEqual(book, sample["bookId"])
            binding = UploadBinding("child-test", book, sample["editionId"], 1, "profile-test", "pack-test")
            with closing(PendingQuestionStore(":memory:")) as pending:
                with closing(OfflineReader(library_root=library, book_id=book, edition_id=sample["editionId"],
                        pack_revision=1, child_id="child-test", session_id="session-test",
                        sqlite_path=root / "progress.sqlite3", sink=lambda data: None, chunk_frames=100)) as reader:
                    modes = ReadingModes(reader)
                    target = random.Random(seed).randint(1, len(segments) - 2)
                    turns = []
                    while not modes.finished:
                        emitted = modes.step()
                        if not emitted or reader.current_index != target or turns:
                            continue
                        entry = next(e for e in sample["entries"] if e["segmentId"] == reader.current_segment_id)
                        before = (reader.current_segment_id, reader.position_frames)
                        def play(flow):
                            self.assertTrue(modes.is_paused)
                            turns.append(flow.answer)
                        result = handle_spoken_question(modes, Recognizer(entry["questions"][0]), Microphone(),
                            event_id="known", pending_store=pending, upload_binding=binding,
                            knowledge_entries=sample["entries"], endpoint_factory=endpoint, play_answer=play)
                        self.assertTrue(result.flow.is_answered)
                        self.assertEqual(before, (reader.current_segment_id, reader.position_frames))
                        def transport(method, url, headers, body, timeout):
                            request = json.loads(body)
                            sid = request["segment_id"]
                            text = next(s["text"] for s in segments if s["segmentId"] == sid)
                            return FakeResponse(body=json.dumps({"status": "answered", "text": source_sentences(text)[0],
                                "citations": [sid], "elapsed_ms": 10}, ensure_ascii=False))
                        dynamic = DynamicAnswerClient("https://example.invalid", lambda: "test-token", transport=transport)
                        answer = []
                        result = handle_spoken_question(modes, Recognizer("请解释这一段的内容"), Microphone(),
                            event_id="dynamic", pending_store=pending, upload_binding=binding,
                            knowledge_entries=sample["entries"], endpoint_factory=endpoint,
                            dynamic_client=dynamic, play_answer=lambda flow: answer.append(flow.answer))
                        self.assertTrue(result.flow.is_answered)
                        self.assertEqual(len(answer), 1)
                        self.assertEqual(before, (reader.current_segment_id, reader.position_frames))
                        offline = handle_spoken_question(modes, Recognizer("纸船是谁做的胶水"), Microphone(),
                            event_id="offline", pending_store=pending, upload_binding=binding,
                            knowledge_entries=sample["entries"], endpoint_factory=endpoint, dynamic_client=OfflineAnswer())
                        self.assertTrue(offline.flow.is_pending)
                        self.assertIsNotNone(pending.get("offline"))
                    self.assertEqual(len(turns), 1)
                    self.assertEqual(set(reader.coverage), {s["segmentId"] for s in segments})
                    self.assertEqual(reader.current_segment_id, segments[-1]["segmentId"])
                    self.assertEqual(reader.reading_facts["question_count"], 3)
