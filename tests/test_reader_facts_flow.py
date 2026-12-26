"""End-to-end tests for reading-facts accounting through OfflineReader."""

from __future__ import annotations

import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from device.reader.library.installer import PackInstaller
from device.reader.player.playback import PlaybackSinkError
from device.reader.session.offline_reader import OfflineReader

try:
    from tests.test_offline_reader import build_pack_zip, make_pcm_and_wav, segment
except ImportError:  # pragma: no cover - unittest discover from tests/
    from test_offline_reader import build_pack_zip, make_pcm_and_wav, segment


class FlakySink:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.fail_kind = None

    def __call__(self, pcm: bytes):
        if self.fail_kind == "raise":
            self.fail_kind = None
            raise RuntimeError("sink failed")
        if self.fail_kind == "short":
            self.fail_kind = None
            return len(pcm) - 1
        self.chunks.append(pcm)
        return None


class ReaderFactsFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.gettempdir()) / f"dev06-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.library = self.root / "library"
        self.library.mkdir()
        self.db_path = self.root / "progress.sqlite3"

    def install_pack(
        self,
        *,
        assets: list[tuple[str, bytes, int]],
        segments: list[dict],
        book_id: str = "book-dev06",
        edition_id: str = "edition-1",
        revision: int = 1,
    ):
        zip_path = build_pack_zip(
            self.root,
            book_id=book_id,
            edition_id=edition_id,
            revision=revision,
            assets=assets,
            segments=segments,
            zip_name="pack.zip",
        )
        return PackInstaller(self.library).install(zip_path)

    def make_reader(self, **kwargs):
        reader = OfflineReader(
            library_root=self.library,
            book_id="book-dev06",
            edition_id="edition-1",
            pack_revision=1,
            child_id="child-a",
            session_id="session-a",
            sqlite_path=self.db_path,
            **kwargs,
        )
        self.addCleanup(reader.close)
        return reader

    def install_two_segments(self):
        pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(
            assets=[("audio/book.wav", wav, 1000)],
            segments=[
                segment("seg-1", asset="audio/book.wav", start_ms=0, end_ms=400),
                segment(
                    "seg-2",
                    asset="audio/book.wav",
                    start_ms=400,
                    end_ms=800,
                    page=2,
                    chapter="chapter-2",
                ),
            ],
        )
        return pcm, wav

    def test_playback_pause_replay_and_navigation_jumps(self) -> None:
        self.install_two_segments()
        chunks: list[bytes] = []
        reader = self.make_reader(sink=chunks.append, chunk_frames=50)

        self.assertEqual(
            reader.facts,
            {
                "effective_ms": 0,
                "repeated_source_ms": 0,
                "unique_source_ms": 0,
                "question_count": 0,
            },
        )

        self.assertEqual(reader.step(), 50)
        self.assertEqual(
            reader.facts,
            {
                "effective_ms": 50,
                "repeated_source_ms": 0,
                "unique_source_ms": 50,
                "question_count": 0,
            },
        )

        self.assertTrue(reader.pause())
        self.assertEqual(reader.step(), 0)
        self.assertEqual(reader.facts["effective_ms"], 50)
        self.assertEqual(reader.facts["unique_source_ms"], 50)

        self.assertTrue(reader.resume())
        self.assertEqual(reader.step(), 50)
        self.assertEqual(reader.facts["effective_ms"], 100)
        self.assertEqual(reader.facts["unique_source_ms"], 100)

        before_jump = reader.facts
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-2")
        self.assertEqual(reader.facts, before_jump)

        self.assertEqual(reader.step(), 50)
        self.assertEqual(reader.facts["effective_ms"], 150)
        self.assertEqual(reader.facts["unique_source_ms"], 150)

        before_previous = reader.facts
        self.assertTrue(reader.go_previous())
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertEqual(reader.facts, before_previous)

        # Replaying seg-1 from the start counts as repeated source time.
        self.assertEqual(reader.step(), 50)
        self.assertEqual(
            reader.facts,
            {
                "effective_ms": 200,
                "repeated_source_ms": 50,
                "unique_source_ms": 150,
                "question_count": 0,
            },
        )

        self.assertTrue(reader.finish())
        after_exit = reader.facts
        self.assertEqual(reader.step(), 0)
        self.assertEqual(reader.facts, after_exit)

    def test_small_chunks_and_speed_accumulate_fractional_ms(self) -> None:
        pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(
            assets=[("audio/book.wav", wav, 1000)],
            segments=[
                segment("seg-1", asset="audio/book.wav", start_ms=0, end_ms=400)
            ],
        )
        chunks: list[bytes] = []
        reader = self.make_reader(sink=chunks.append, chunk_frames=7)

        self.assertTrue(reader.navigation.set_speed(1.5))
        self.assertEqual(reader.step(), 7)
        # 7 output frames at 1.5x advance 42 quarter-frames == 10.5 source ms.
        self.assertEqual(reader.player.source_position_q4, 42)
        self.assertEqual(
            reader.facts,
            {
                "effective_ms": 7,
                "repeated_source_ms": 0,
                "unique_source_ms": 10,
                "question_count": 0,
            },
        )

        # The second chunk continues from 42 to 84 q4; the two fractional
        # source intervals total exactly 21 ms even though each is 10.5 ms.
        self.assertEqual(reader.step(), 7)
        self.assertEqual(reader.player.source_position_q4, 84)
        self.assertEqual(
            reader.facts,
            {
                "effective_ms": 14,
                "repeated_source_ms": 0,
                "unique_source_ms": 21,
                "question_count": 0,
            },
        )

        before_speed_change = reader.player.source_position_q4
        self.assertTrue(reader.navigation.set_speed(0.75))
        self.assertEqual(reader.player.source_position_q4, before_speed_change)
        self.assertEqual(reader.step(), 7)
        # 7 output frames at 0.75x advance 21 q4 == 5.25 source ms.
        self.assertEqual(reader.player.source_position_q4, 105)
        self.assertEqual(
            reader.facts,
            {
                "effective_ms": 21,
                "repeated_source_ms": 0,
                "unique_source_ms": 26,
                "question_count": 0,
            },
        )
        self.assertEqual(len(chunks), 3)

    def test_failed_sink_is_not_counted_and_retry_counts_once(self) -> None:
        self.install_two_segments()
        sink = FlakySink()
        reader = self.make_reader(sink=sink, chunk_frames=50)

        self.assertEqual(reader.step(), 50)
        self.assertEqual(reader.facts["effective_ms"], 50)
        self.assertEqual(reader.facts["unique_source_ms"], 50)
        self.assertEqual(len(sink.chunks), 1)

        sink.fail_kind = "raise"
        with self.assertRaises(RuntimeError):
            reader.step()
        self.assertEqual(reader.facts["effective_ms"], 50)
        self.assertEqual(reader.facts["unique_source_ms"], 50)
        self.assertEqual(reader.position_frames, 50)
        self.assertEqual(len(sink.chunks), 1)

        self.assertEqual(reader.step(), 50)
        self.assertEqual(reader.facts["effective_ms"], 100)
        self.assertEqual(reader.facts["unique_source_ms"], 100)
        self.assertEqual(len(sink.chunks), 2)

        sink.fail_kind = "short"
        with self.assertRaises(PlaybackSinkError):
            reader.step()
        self.assertEqual(reader.facts["effective_ms"], 100)
        self.assertEqual(reader.facts["unique_source_ms"], 100)
        self.assertEqual(reader.position_frames, 100)
        self.assertEqual(len(sink.chunks), 2)

        self.assertEqual(reader.step(), 50)
        self.assertEqual(reader.facts["effective_ms"], 150)
        self.assertEqual(reader.facts["unique_source_ms"], 150)
        self.assertEqual(len(sink.chunks), 3)

    def test_child_questions_dedup_snapshot_reset_and_switch_child(self) -> None:
        self.install_two_segments()
        reader = self.make_reader(sink=lambda _pcm: None, chunk_frames=50)

        reader.record_child_question("q-1")
        reader.record_child_question("q-1")
        reader.record_child_question("q-2")
        self.assertEqual(reader.facts["question_count"], 2)

        snapshot = reader.facts
        snapshot["question_count"] = 99
        snapshot["effective_ms"] = 999
        self.assertEqual(reader.facts["question_count"], 2)
        self.assertEqual(reader.facts["effective_ms"], 0)
        self.assertIsNot(reader.facts, reader.facts)

        for bad_id in ("", "   ", None, 1, True):
            with self.subTest(event_id=bad_id):
                with self.assertRaises(ValueError):
                    reader.record_child_question(bad_id)
        self.assertEqual(reader.facts["question_count"], 2)

        self.assertEqual(reader.step(), 50)
        self.assertEqual(reader.facts["effective_ms"], 50)
        self.assertEqual(reader.facts["unique_source_ms"], 50)
        self.assertEqual(reader.facts["question_count"], 2)

        reader.switch_child("child-b", "session-b")
        self.assertEqual(
            reader.facts,
            {
                "effective_ms": 0,
                "repeated_source_ms": 0,
                "unique_source_ms": 0,
                "question_count": 0,
            },
        )
        self.assertEqual(reader.step(), 50)
        self.assertEqual(reader.facts["effective_ms"], 50)
        self.assertEqual(reader.facts["unique_source_ms"], 50)
        self.assertEqual(reader.facts["question_count"], 0)

        self.assertTrue(reader.finish())
        after_exit = reader.facts
        self.assertEqual(reader.step(), 0)
        reader.record_child_question("q-after-exit")
        self.assertEqual(reader.facts, after_exit)

    def test_active_question_prompt_is_not_counted(self) -> None:
        pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(
            assets=[("audio/book.wav", wav, 1000)],
            segments=[
                segment("seg-1", asset="audio/book.wav", start_ms=0, end_ms=100),
                segment(
                    "seg-2",
                    asset="audio/book.wav",
                    start_ms=100,
                    end_ms=200,
                    page=2,
                    chapter="chapter-2",
                ),
            ],
        )
        spoken: list[str] = []
        published = [
            {
                "book_id": "book-dev06",
                "edition_id": "edition-1",
                "version": "1",
                "draft_id": "draft-1",
                "insertion_paragraph_id": "seg-1",
                "question": "What happened?",
                "published": True,
            }
        ]
        reader = self.make_reader(
            sink=lambda _pcm: None,
            chunk_frames=30,
            speak=spoken.append,
            published_questions=published,
        )

        self.assertEqual(reader.step(), 30)
        self.assertEqual(reader.step(), 30)
        self.assertEqual(reader.step(), 30)
        self.assertEqual(reader.facts["effective_ms"], 90)
        self.assertEqual(reader.facts["unique_source_ms"], 90)

        # Final 10 frames complete seg-1, then the boundary prompt triggers.
        self.assertEqual(reader.step(), 10)
        self.assertTrue(reader.is_question_active)
        self.assertEqual(spoken, ["What happened?"])
        self.assertEqual(
            reader.facts,
            {
                "effective_ms": 100,
                "repeated_source_ms": 0,
                "unique_source_ms": 100,
                "question_count": 0,
            },
        )

        while_prompted = reader.facts
        self.assertEqual(reader.step(), 0)
        self.assertEqual(reader.facts, while_prompted)

        self.assertTrue(reader.skip_question())
        self.assertFalse(reader.is_question_active)
        before_jump = reader.facts
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.facts, before_jump)
        self.assertEqual(reader.step(), 30)
        self.assertEqual(reader.facts["effective_ms"], 130)
        self.assertEqual(reader.facts["unique_source_ms"], 130)


if __name__ == "__main__":
    unittest.main()
