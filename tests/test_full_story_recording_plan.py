import json
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
import wave

from content.storypack.compiler.build_prepared_pack import build_prepared_pack, BuildError
from device.reader.dialogue.prepared_answer_player import PreparedAnswerError, PreparedAnswerPlayer
from device.reader.dialogue.prepared_pack import load_prepared_answers
from device.reader.dialogue.prepared_voice import make_prepared_answer_player
from device.reader.dialogue.dynamic_client import DynamicAnswerClient
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import UploadBinding, handle_reading_question
from content.knowledge.reader_sample import load_internal_sample
from device.reader.library.installer import PackInstaller
from device.reader.session.offline_reader import OfflineReader
from device.reader.session.reading_modes import ReadingModes
from device.reader.runtime import BookAccess, ReaderRuntime
from device.reader.session.card_registry import CardRegistry
from lab.voice.prepare_full_story import prepare
from test_spoken_question import Recognizer, Microphone, endpoint
from test_question_sync import FakeResponse


class FullStoryPlanTests(unittest.TestCase):
    def test_follow_edition_preserves_story_and_answer_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = prepare(root / "plan", rights_scope="internal test", expires_at="2035-12-31T23:59:59Z", mode="follow")
            records = json.loads((plan / "recording-list.json").read_text(encoding="utf-8"))
            knowledge = json.loads((plan / "knowledge.json").read_text(encoding="utf-8"))
            original = load_internal_sample()
            script = json.loads((plan / "story.json").read_text(encoding="utf-8"))
            self.assertEqual("".join(s["text"] for s in script["segments"]),
                             "".join(s["text"] for s in original["segments"]))
            self.assertEqual(len(script["segments"]), 12)
            resources = root / "recordings"
            for item in records:
                path = resources / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                with wave.open(str(path), "wb") as audio:
                    audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    audio.writeframes(b"\x01\x00" * 1600)
            output = root / "story.zip"
            build_prepared_pack(plan / "story.json", plan / "answers.json", resources, output,
                voice_id="approved-storyteller-reference-v1", review_reference="synthetic-test")
            installed = PackInstaller(root / "library").install(output)
            reader = OfflineReader(library_root=root / "library", book_id=installed.book_id,
                edition_id=installed.edition_id, pack_revision=1, child_id="child", session_id="session",
                sqlite_path=root / "progress.db", sink=lambda pcm: None, chunk_frames=1000)
            try:
                modes = ReadingModes(reader, mode="follow")
                prompts = []
                while not modes.finished:
                    modes.step()
                    if modes.prompt is not None:
                        prompt = modes.prompt
                        prompts.append(prompt.text)
                        self.assertEqual(modes.submit_follow_text(prompt, prompt.text), "matched_text")
                self.assertEqual(prompts, [s["text"] for s in script["segments"]])
                with closing(PendingQuestionStore(":memory:")) as store:
                    binding = UploadBinding("child", installed.book_id, installed.edition_id, 1, "profile", "pack")
                    flow = handle_reading_question(reader, event_id="q", question=knowledge[0]["questions"][0],
                        pending_store=store, upload_binding=binding, knowledge_entries=knowledge)
                    self.assertEqual(flow.answer, knowledge[0]["answer"])
            finally:
                reader.close()

    def test_recording_plan_import_and_earlier_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = prepare(root / "plan", rights_scope="internal test", expires_at="2035-12-31T23:59:59Z")
            records = json.loads((plan / "recording-list.json").read_text(encoding="utf-8"))
            resources = root / "recordings"
            for item in records:
                path = resources / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                with wave.open(str(path), "wb") as audio:
                    audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    audio.writeframes(b"\x01\x00" * 1600)
            output = root / "story.zip"
            build_prepared_pack(plan / "story.json", plan / "answers.json", resources, output,
                voice_id="approved-storyteller-reference-v1", review_reference="synthetic-test")
            installer = PackInstaller(root / "library")
            installed = installer.install(output)
            reader = OfflineReader(library_root=root / "library", book_id=installed.book_id,
                edition_id=installed.edition_id, pack_revision=1, child_id="test-child", session_id="test-session",
                sqlite_path=root / "progress.db", sink=lambda pcm: None, chunk_frames=1000)
            try:
                while reader.current_segment_id != "pond-6":
                    if reader.is_finished:
                        self.assertTrue(reader.go_next())
                    else:
                        self.assertGreater(reader.step(), 0)
                self.assertEqual(reader.current_segment_id, "pond-6")
                answers = load_prepared_answers(reader.installed_pack, voice_id="approved-storyteller-reference-v1")
                chunks = []

                class Output:
                    def __init__(self, **kwargs): pass
                    def write(self, chunk): chunks.append(chunk)
                    def close(self): pass
                    def abort(self): pass

                player = PreparedAnswerPlayer(reader.installed_pack.root, answers,
                    voice_id="approved-storyteller-reference-v1", is_current=lambda flow: True, output_factory=Output)
                store = PendingQuestionStore(":memory:")
                try:
                    story = load_internal_sample()
                    binding = UploadBinding("test-child", installed.book_id, installed.edition_id, 1, "profile", "pack")
                    flow = handle_reading_question(reader, event_id="question", question=story["entries"][0]["questions"][0],
                        pending_store=store, upload_binding=binding, knowledge_entries=story["entries"])
                    self.assertTrue(flow.is_answered)
                    player(flow)
                    registry = CardRegistry()
                    registry.register(b"book", "book", installed.book_id)
                    runtime = ReaderRuntime(registry, authorize_child=lambda child: child == "test-child",
                        resolve_access=lambda child, book: BookAccess(binding, tuple(story["entries"])),
                        reader_factory=lambda b: reader, pending_store=store,
                        answer_player_factory=lambda modes: make_prepared_answer_player(modes, output_factory=Output))
                    runtime.select_child("test-child")
                    runtime.scan(b"book")
                    before = len(chunks)
                    runtime.ask(Recognizer(story["entries"][0]["questions"][0]), Microphone(),
                        event_id="local", endpoint_factory=endpoint)
                    self.assertGreater(len(chunks), before)

                    def transport(method, url, headers, body, timeout):
                        return FakeResponse(body=json.dumps({"status": "answered", "text": records[6]["text"],
                            "citations": ["pond-1"], "elapsed_ms": 20}, ensure_ascii=False))

                    client = DynamicAnswerClient("https://example.invalid", lambda: "test-token", transport=transport)
                    before = len(chunks)
                    result = runtime.ask(Recognizer("请给我讲讲刚才的故事"), Microphone(), event_id="dynamic",
                        endpoint_factory=endpoint, dynamic_client=client)
                    self.assertTrue(result.flow.is_answered)
                    self.assertGreater(len(chunks), before)
                    runtime.answer_player_factory = lambda modes: make_prepared_answer_player(modes, voice_id="wrong",
                                                                                              output_factory=Output)
                    with self.assertRaises(PreparedAnswerError):
                        runtime.ask(Recognizer("问题"), Microphone(), event_id="wrong", endpoint_factory=endpoint)
                    runtime.close()
                finally:
                    store.close()
                self.assertTrue(chunks)
            finally:
                reader.close()

    def test_refuses_overwrite_and_missing_rights(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan"
            with self.assertRaises(ValueError):
                prepare(path, rights_scope="", expires_at="2035")
            prepare(path, rights_scope="test", expires_at="2035-12-31T23:59:59Z")
            with self.assertRaises(FileExistsError):
                prepare(path, rights_scope="test", expires_at="2035-12-31T23:59:59Z")
