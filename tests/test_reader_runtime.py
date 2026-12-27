"""Exercise the device runtime with installed packs and simulated peripherals."""
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import Mock

from content.knowledge.reader_sample import load_internal_sample
from content.knowledge.reading_game import load_game
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.question_flow import UploadBinding
from device.reader.runtime import BookAccess, ReaderRuntime
from device.reader.session.card_registry import CardRegistry
from device.reader.session.reading_game import ReadingGame
from test_reading_question_flow import OfflineReader, PackInstaller, build_pack_zip, make_pcm_and_wav, segment
from test_spoken_question import Recognizer, Microphone, endpoint


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.library = self.root / "library"
        self.library.mkdir()
        self.sample = load_internal_sample()
        _, wav = make_pcm_and_wav(frames=3000, rate=1000)
        self.registry = CardRegistry()
        self.uids = [b"1234", b"5678"]
        self.books = [self.sample["bookId"], "second-book"]
        segments = [segment(s["segmentId"], asset="audio/book.wav", start_ms=i * 400,
            end_ms=(i + 1) * 400, text=s["text"], page=s["page"])
            for i, s in enumerate(self.sample["segments"])]
        for uid, book in zip(self.uids, self.books):
            pack = build_pack_zip(self.root, book_id=book, edition_id=self.sample["editionId"], revision=1,
                assets=[("audio/book.wav", wav, 3000)], segments=segments)
            PackInstaller(self.library).install(pack)
            self.registry.register(uid, "book", book)
        self.pending = PendingQuestionStore(":memory:")
        self.allowed = True
        self.cancelled = []
        self.frames = []

        def access(child, book):
            if not self.allowed:
                return None
            binding = UploadBinding(child, book, self.sample["editionId"], 1, "profile", "pack")
            return BookAccess(binding, tuple(self.sample["entries"]) if book == self.books[0] else ())

        def factory(binding):
            return OfflineReader(library_root=self.library, book_id=binding.book_id, edition_id=binding.edition_id,
                pack_revision=binding.pack_revision, child_id=binding.child_id, session_id=uuid.uuid4().hex,
                sqlite_path=self.root / "progress.sqlite3", sink=self.frames.append, chunk_frames=100)

        self.runtime = ReaderRuntime(self.registry, authorize_child=lambda c: c in ("child", "other"),
            resolve_access=access, reader_factory=factory, pending_store=self.pending,
            cancel_capture=lambda: self.cancelled.append(True))
        self.runtime.select_child("child")

    def tearDown(self):
        self.runtime.close()
        self.pending.close()
        self.temp.cleanup()

    def test_full_story_and_spoken_answer(self):
        self.assertEqual(self.runtime.scan(self.uids[0]), "opened")
        self.assertEqual(self.runtime.scan(self.uids[0]), "already_open")
        self.assertGreater(self.runtime.step(), 0)
        position = self.runtime.modes.position_frames
        answers = []
        entry = self.sample["entries"][0]
        result = self.runtime.ask(Recognizer(entry["questions"][0]), Microphone(), event_id="question",
            play_answer=lambda flow: answers.append(flow.answer), endpoint_factory=endpoint)
        self.assertTrue(result.flow.is_answered)
        self.assertEqual(len(answers), 1)
        self.assertEqual(self.runtime.modes.position_frames, position)
        while not self.runtime.modes.finished:
            self.runtime.step()
        self.assertEqual(set(self.runtime.modes.coverage), {s["segmentId"] for s in self.sample["segments"]})
        self.assertTrue(self.frames)

    def test_switch_saves_and_denies_revoked_access(self):
        self.assertEqual(self.runtime.scan(b"nope"), "unregistered")
        self.runtime.scan(self.uids[0])
        old = self.runtime.modes.reader
        self.runtime.step()
        self.assertEqual(self.runtime.scan(self.uids[1]), "opened")
        self.assertTrue(old.is_closed)
        self.assertEqual(self.runtime.scan(self.uids[0]), "choice_required")
        self.runtime.choose("continue")
        self.allowed = False
        with self.assertRaises(PermissionError):
            self.runtime.step()
        self.assertIsNone(self.runtime.modes)
        self.assertEqual(self.runtime.scan(self.uids[0]), "denied")
        with self.assertRaises(PermissionError):
            self.runtime.select_child("unknown")
        self.assertTrue(self.runtime.select_child("other"))

    def test_identity_cards_preserve_progress_and_reject_unauthorized_child(self):
        self.registry.register(b"kid1", "child", "child")
        self.registry.register(b"kid2", "child", "other")
        self.registry.register(b"deny", "child", "unknown")
        self.runtime.scan(self.uids[0])
        self.runtime.step()
        original = self.runtime.modes.reader
        self.assertEqual(self.runtime.scan(b"kid1"), "already_child")
        self.assertEqual(self.runtime.scan(b"deny"), "denied")
        self.assertIs(self.runtime.modes.reader, original)
        self.assertEqual(self.runtime.scan(b"kid2"), "child_selected")
        self.assertTrue(original.is_closed)
        self.assertIsNone(self.runtime.modes)
        self.assertEqual(self.runtime.scan(b"kid1"), "child_selected")
        self.assertEqual(self.runtime.scan(self.uids[0]), "choice_required")
        self.runtime.choose("continue")
        self.assertEqual(self.runtime.modes.child_id, "child")

    def test_revocation_during_capture_does_not_play_answer(self):
        self.runtime.scan(self.uids[0])
        self.runtime.step()
        entry = self.sample["entries"][0]
        runtime_test = self

        class RevokedRecognizer(Recognizer):
            def finish(self):
                runtime_test.allowed = False
                return super().finish()

        answers = []
        with self.assertRaises(PermissionError):
            self.runtime.ask(RevokedRecognizer(entry["questions"][0]), Microphone(), event_id="revoked",
                play_answer=lambda flow: answers.append(flow.answer), endpoint_factory=endpoint)
        self.assertEqual(answers, [])
        self.assertIsNone(self.runtime.modes)

    def test_game_card_never_switches_book_and_deduplicates(self):
        game = ReadingGame(self.registry, self.root / "game.sqlite3")
        self.runtime.game = game
        try:
            game.register(b"game", "one")
            with self.assertRaises(ValueError):
                game.register(self.uids[0], "two")
            self.runtime.scan(self.uids[0])
            while self.runtime.modes.current_segment_id != "pond-3":
                self.runtime.step()
            content = load_game()
            question = content["questions"][0]
            self.runtime.begin_game(question, book_id=content["bookId"], edition_id=content["editionId"])
            result = self.runtime.scan(b"game")
            self.assertTrue(result.correct)
            self.assertEqual(self.runtime.modes.book_id, self.books[0])
            self.assertEqual(self.runtime.scan(b"game").status, "inactive")
            self.runtime.begin_game(question, book_id=content["bookId"], edition_id=content["editionId"])
            self.assertEqual(self.runtime.scan(b"game").status, "already_answered")
            self.assertEqual(game.db.execute("SELECT count(*) FROM game_answers").fetchone()[0], 1)
            self.runtime.close_book()
            self.assertEqual(self.runtime.scan(b"game").status, "inactive")
        finally:
            game.close()
            self.runtime.game = None

    def test_published_cache_replaces_static_entries_and_clears_on_revoke(self):
        cache = Mock()
        cache.get.return_value = ()
        self.runtime.knowledge_cache = cache
        self.runtime.scan(self.uids[0])
        self.runtime.step()
        self.runtime.refresh_knowledge()
        cache.refresh.assert_called_once()
        played = []
        result = self.runtime.ask(Recognizer(self.sample["entries"][0]["questions"][0]), Microphone(),
            event_id="not-published", play_answer=played.append, endpoint_factory=endpoint)
        self.assertTrue(result.flow.is_pending)
        self.assertEqual(played, [])
        self.allowed = False
        with self.assertRaises(PermissionError):
            self.runtime.step()
        cache.invalidate.assert_called_once()
