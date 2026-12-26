"""DEV-02 integration tests: scheduled questions in the real OfflineReader."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import struct
import sys
import tempfile
import unittest
import uuid
import wave
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.adapters.buttons import ButtonEvent  # noqa: E402
from device.reader.dialogue.scheduled_questions import (  # noqa: E402
    EditionMismatchError,
    ParagraphOutOfBoundsError,
    UnpublishedQuestionError,
)
from device.reader.library.installer import PackInstaller  # noqa: E402
from device.reader.session.offline_reader import OfflineReader  # noqa: E402


def make_pcm_and_wav(
    frames: int = 300,
    rate: int = 1000,
    channels: int = 1,
    sample_width: int = 2,
) -> tuple[bytes, bytes]:
    pcm = bytearray()
    for index in range(frames):
        value = ((index * 37) % 20000) - 10000
        for _channel in range(channels):
            if sample_width == 1:
                pcm.extend(struct.pack("<B", (value + 128) & 0xFF))
            elif sample_width == 2:
                pcm.extend(struct.pack("<h", value))
            elif sample_width == 3:
                pcm.extend(int(value).to_bytes(3, "little", signed=True))
            elif sample_width == 4:
                pcm.extend(struct.pack("<i", value))
            else:
                raise ValueError("unsupported test sample width")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(sample_width)
        wav_file.setframerate(rate)
        wav_file.writeframes(bytes(pcm))
    return bytes(pcm), output.getvalue()


def build_pack_zip(
    directory: Path,
    *,
    book_id: str,
    edition_id: str,
    revision: int,
    assets: list[tuple[str, bytes, int]],
    segments: list[dict],
    zip_name: str = "pack.zip",
) -> Path:
    manifest = {
        "manifestVersion": 1,
        "bookId": book_id,
        "editionId": edition_id,
        "packRevision": revision,
        "language": "en",
        "narrationId": "narration-dev02",
        "title": "DEV-02 Synthetic Pack",
        "rights": {
            "scope": "test",
            "expiresAt": "2030-12-31T23:59:59Z",
            "reviewReference": "dev02-test",
        },
        "sources": [{"id": "source-1", "provenance": "synthetic"}],
        "assets": [
            {
                "path": path,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "durationMs": duration_ms,
            }
            for path, data, duration_ms in assets
        ],
        "segments": segments,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=True).encode("utf-8")
    zip_path = directory / zip_name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", manifest_bytes)
        for path, data, _duration_ms in assets:
            archive.writestr(path, data)
    return zip_path


def segment(
    segment_id: str,
    *,
    asset: str,
    start_ms: int,
    end_ms: int,
    page: int = 1,
    chapter: str = "chapter-1",
) -> dict:
    return {
        "segmentId": segment_id,
        "page": page,
        "chapterId": chapter,
        "text": f"text for {segment_id}",
        "audio": {"asset": asset, "startMs": start_ms, "endMs": end_ms},
        "sourceId": "source-1",
    }


def make_question(
    paragraph_id: str,
    *,
    draft_id: str,
    question: str,
    book_id: str = "book-dev02",
    edition_id: str = "edition-1",
    version: str = "1",
    published: bool = True,
) -> dict:
    return {
        "book_id": book_id,
        "edition_id": edition_id,
        "version": version,
        "draft_id": draft_id,
        "insertion_paragraph_id": paragraph_id,
        "question": question,
        "published": published,
    }


class ReaderScheduledFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.gettempdir()) / f"dev02-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.library = self.root / "library"
        self.library.mkdir()
        self.db_path = self.root / "progress.sqlite3"

    def install_three_segment_pack(
        self, *, frames: int = 300, segment_ms: int = 100
    ) -> bytes:
        pcm, wav = make_pcm_and_wav(frames=frames, rate=1000)
        segments = []
        for index in range(3):
            start = index * segment_ms
            end = start + segment_ms
            if end > frames:
                break
            segments.append(
                segment(
                    f"seg-{index + 1}",
                    asset="audio/book.wav",
                    start_ms=start,
                    end_ms=end,
                    page=index + 1,
                )
            )
        build_pack_zip(
            self.root,
            book_id="book-dev02",
            edition_id="edition-1",
            revision=1,
            assets=[("audio/book.wav", wav, frames)],
            segments=segments,
        )
        PackInstaller(self.library).install(self.root / "pack.zip")
        return pcm

    def install_two_segment_pack(self, *, frames: int = 200) -> bytes:
        pcm, wav = make_pcm_and_wav(frames=frames, rate=1000)
        half = frames // 2
        build_pack_zip(
            self.root,
            book_id="book-dev02",
            edition_id="edition-1",
            revision=1,
            assets=[("audio/book.wav", wav, frames)],
            segments=[
                segment(
                    "seg-1",
                    asset="audio/book.wav",
                    start_ms=0,
                    end_ms=half,
                    page=1,
                ),
                segment(
                    "seg-2",
                    asset="audio/book.wav",
                    start_ms=half,
                    end_ms=frames,
                    page=2,
                ),
            ],
            zip_name="pack-two.zip",
        )
        PackInstaller(self.library).install(self.root / "pack-two.zip")
        return pcm

    def provider_pair(self, event_prefix: str = ""):
        state = {"event": 0, "seq": 0}

        def next_event_id():
            state["event"] += 1
            return f"evt-{event_prefix}-{state['event']}"

        def next_sequence():
            state["seq"] += 1
            return state["seq"]

        return next_event_id, next_sequence

    def make_reader(
        self,
        *,
        child_id: str = "child-a",
        session_id: str = "sess-a",
        speak=None,
        published_questions=None,
        chunks=None,
        sink=None,
        chunk_frames: int = 64,
        db_path: Path | None = None,
        **extra,
    ) -> OfflineReader:
        if sink is None:
            if chunks is None:
                chunks = []
            sink = chunks.append
        event_provider, sequence_provider = self.provider_pair(session_id)
        reader = OfflineReader(
            library_root=self.library,
            book_id="book-dev02",
            edition_id="edition-1",
            pack_revision=1,
            child_id=child_id,
            session_id=session_id,
            sqlite_path=db_path or self.db_path,
            sink=sink,
            event_id_provider=event_provider,
            sequence_provider=sequence_provider,
            chunk_frames=chunk_frames,
            speak=speak,
            published_questions=published_questions,
            **extra,
        )
        self.addCleanup(reader.close)
        return reader

    @staticmethod
    def drain_segment(reader: OfflineReader) -> int:
        total = 0
        while True:
            emitted = reader.step()
            if emitted <= 0:
                break
            total += emitted
        return total

    def test_full_cross_segment_flow_skips_and_handles_last_segment(self):
        pcm = self.install_three_segment_pack()
        chunks: list[bytes] = []
        spoken: list[str] = []
        questions = [
            make_question("seg-1", draft_id="d1", question="Question one?"),
            make_question("seg-2", draft_id="d2", question="Question two?"),
            make_question("seg-3", draft_id="d3", question="Question three?"),
        ]
        reader = self.make_reader(
            speak=spoken.append,
            published_questions=questions,
            chunks=chunks,
        )
        self.assertEqual(reader.version, "1")
        self.assertEqual(len(reader.published_questions), 3)
        self.assertEqual(reader.scheduler.session_token, "sess-a")
        self.assertEqual(reader.scheduler.book_id, "book-dev02")
        self.assertEqual(reader.scheduler.version, "1")
        self.assertFalse(reader.is_question_active)

        # Segment one completes and triggers its question before switching.
        self.drain_segment(reader)
        self.assertEqual(spoken, ["Question one?"])
        self.assertTrue(reader.is_question_active)
        self.assertIsNotNone(reader.active_question)
        self.assertEqual(reader.active_question.draft_id, "d1")
        self.assertTrue(reader.is_paused)
        self.assertFalse(reader.is_playing)
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertEqual(reader.position_frames, 100)

        # Paused on the question: repeats do not advance or re-trigger.
        before_chunks = len(chunks)
        for _ in range(3):
            self.assertEqual(reader.step(), 0)
        self.assertEqual(len(chunks), before_chunks)
        self.assertEqual(spoken, ["Question one?"])
        self.assertFalse(reader.go_next())
        self.assertFalse(reader.go_previous())
        self.assertFalse(reader.pause())
        self.assertFalse(reader.resume())
        self.assertFalse(reader.toggle_pause())
        self.assertEqual(reader.current_segment_id, "seg-1")

        self.assertTrue(reader.skip_question())
        self.assertFalse(reader.skip_question())
        self.assertFalse(reader.is_question_active)
        self.assertFalse(reader.is_paused)
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-2")
        self.assertTrue(reader.is_playing)

        self.drain_segment(reader)
        self.assertEqual(spoken, ["Question one?", "Question two?"])
        self.assertEqual(reader.current_segment_id, "seg-2")
        self.assertTrue(reader.is_paused)
        self.assertEqual(reader.position_frames, 100)
        self.assertTrue(reader.skip_question())
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-3")

        # The final segment triggers its question the same way.
        self.drain_segment(reader)
        self.assertEqual(
            spoken,
            ["Question one?", "Question two?", "Question three?"],
        )
        self.assertEqual(reader.active_question.draft_id, "d3")
        self.assertEqual(reader.current_segment_id, "seg-3")
        self.assertTrue(reader.is_paused)
        self.assertEqual(reader.step(), 0)
        self.assertFalse(reader.go_next())
        self.assertEqual(spoken[-1], "Question three?")
        self.assertTrue(reader.skip_question())
        self.assertFalse(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-3")

        self.assertEqual(b"".join(chunks), pcm[: 300 * 2])
        self.assertTrue(reader.finish())
        self.assertTrue(reader.is_exited)
        self.assertFalse(reader.is_question_active)
        self.assertFalse(reader.skip_question())
        saved = reader.progress_store.get_checkpoint(
            "child-a", "book-dev02", "edition-1"
        )
        self.assertEqual(saved["session_id"], "sess-a")
        self.assertEqual(saved["segment_id"], "seg-3")
        self.assertEqual(saved["offset_ms"], 100)

    def test_duplicate_boundary_and_reread_do_not_retrigger(self):
        self.install_two_segment_pack()
        spoken: list[str] = []
        question = make_question(
            "seg-1", draft_id="d1", question="Only once?"
        )
        reader = self.make_reader(
            speak=spoken.append,
            published_questions=[question],
        )
        self.drain_segment(reader)
        self.assertEqual(spoken, ["Only once?"])
        self.assertTrue(reader.is_question_active)

        # Duplicate boundary while active is rejected without speaking.
        active_duplicate = reader.scheduler.on_paragraph_boundary(
            book_id="book-dev02",
            edition_id="edition-1",
            version="1",
            paragraph_id="seg-1",
            session_token=reader.session_id,
        )
        self.assertFalse(active_duplicate)
        self.assertEqual(active_duplicate.reason, "question_active")
        self.assertEqual(spoken, ["Only once?"])

        self.assertTrue(reader.skip_question())
        consumed = reader.scheduler.on_paragraph_boundary(
            book_id="book-dev02",
            edition_id="edition-1",
            version="1",
            paragraph_id="seg-1",
            session_token=reader.session_id,
        )
        self.assertFalse(consumed)
        self.assertEqual(consumed.reason, "duplicate_boundary")
        self.assertEqual(len(spoken), 1)

        # Move to seg-2, then go back and replay seg-1: still no retrigger.
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-2")
        self.drain_segment(reader)
        self.assertTrue(reader.go_previous())
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.drain_segment(reader)
        self.assertEqual(reader.step(), 0)
        self.assertEqual(spoken, ["Only once?"])
        self.assertFalse(reader.is_question_active)

    def test_resume_checkpoint_mid_segment_triggers_only_after_completion(self):
        self.install_two_segment_pack(frames=400)
        spoken1: list[str] = []
        chunks1: list[bytes] = []
        first = self.make_reader(
            child_id="kid-resume",
            session_id="sess-first",
            chunks=chunks1,
            chunk_frames=100,
        )
        self.assertEqual(first.step(), 100)
        self.assertEqual(first.current_segment_id, "seg-1")
        self.assertEqual(first.position_frames, 100)
        self.assertTrue(first.finish())
        first.close()

        spoken2: list[str] = []
        chunks2: list[bytes] = []
        questions = [
            make_question("seg-1", draft_id="d1", question="Resumed one?"),
            make_question("seg-2", draft_id="d2", question="Resumed two?"),
        ]
        resumed = self.make_reader(
            child_id="kid-resume",
            session_id="sess-second",
            speak=spoken2.append,
            published_questions=questions,
            chunks=chunks2,
            chunk_frames=100,
        )
        self.assertTrue(resumed.awaiting_choice)
        self.assertFalse(resumed.is_question_active)
        self.assertEqual(spoken2, [])
        self.assertEqual(chunks2, [])
        resumed.continue_reading()
        self.assertEqual(resumed.current_segment_id, "seg-1")
        self.assertEqual(resumed.position_frames, 100)
        self.assertEqual(spoken2, [])

        self.drain_segment(resumed)
        self.assertEqual(spoken2, ["Resumed one?"])
        self.assertTrue(resumed.is_question_active)
        self.assertEqual(resumed.position_frames, 200)
        self.assertTrue(resumed.skip_question())
        self.assertTrue(resumed.go_next())
        self.drain_segment(resumed)
        self.assertEqual(spoken2, ["Resumed one?", "Resumed two?"])
        self.assertTrue(resumed.skip_question())

    def test_validates_version_segment_and_published_state(self):
        self.install_two_segment_pack()
        sink: list[bytes] = []
        spoken: list[str] = []
        invalid_cases = [
            (
                make_question(
                    "seg-1",
                    draft_id="bad-version",
                    question="Wrong version?",
                    version="2",
                ),
                EditionMismatchError,
            ),
            (
                make_question(
                    "seg-1",
                    draft_id="bad-edition",
                    question="Wrong edition?",
                    edition_id="edition-2",
                ),
                EditionMismatchError,
            ),
            (
                make_question(
                    "seg-1",
                    draft_id="unpublished",
                    question="Draft?",
                    published=False,
                ),
                UnpublishedQuestionError,
            ),
            (
                make_question(
                    "seg-missing",
                    draft_id="bad-segment",
                    question="Nowhere?",
                ),
                ParagraphOutOfBoundsError,
            ),
        ]
        for index, (payload, error) in enumerate(invalid_cases):
            with self.subTest(error=error.__name__, index=index):
                with self.assertRaises(error):
                    self.make_reader(
                        session_id=f"invalid-{index}",
                        speak=spoken.append,
                        published_questions=[payload],
                        chunks=sink,
                    )
        self.assertEqual(spoken, [])
        self.assertEqual(sink, [])

        # Later validated intake uses the same checks and remains atomic.
        reader = self.make_reader(
            session_id="valid-intake",
            speak=spoken.append,
            chunks=sink,
        )
        self.assertIsNotNone(reader.scheduler)
        self.assertEqual(reader.published_questions, ())
        with self.assertRaises(EditionMismatchError):
            reader.receive_published(
                make_question(
                    "seg-1",
                    draft_id="late-bad",
                    question="Late wrong version?",
                    version="99",
                )
            )
        self.assertEqual(reader.published_questions, ())
        added = reader.receive_published(
            make_question(
                "seg-1", draft_id="late-ok", question="Late valid?"
            )
        )
        self.assertEqual(len(added), 1)
        self.assertEqual(len(reader.published_questions), 1)
        self.assertIsNotNone(reader.scheduler)

    def test_exit_and_close_cancel_active_question(self):
        self.install_three_segment_pack()
        spoken: list[str] = []
        question = make_question(
            "seg-1", draft_id="d1", question="Cancel on exit?"
        )
        reader = self.make_reader(
            child_id="exit-child",
            session_id="exit-session",
            speak=spoken.append,
            published_questions=[question],
        )
        self.drain_segment(reader)
        self.assertTrue(reader.is_question_active)
        self.assertEqual(spoken, ["Cancel on exit?"])
        self.assertTrue(reader.finish())
        self.assertTrue(reader.is_exited)
        self.assertFalse(reader.is_question_active)
        self.assertIsNone(reader.active_question)
        self.assertFalse(reader.skip_question())
        self.assertEqual(reader.step(), 0)
        self.assertEqual(spoken, ["Cancel on exit?"])

        # Closing while a question is active also cancels without resuming.
        closed_spoken: list[str] = []
        closing = self.make_reader(
            child_id="close-child",
            session_id="close-session",
            speak=closed_spoken.append,
            published_questions=[question],
        )
        self.drain_segment(closing)
        self.assertTrue(closing.is_question_active)
        closing.close()
        self.assertTrue(closing.closed)
        self.assertFalse(closing.is_question_active)
        self.assertIsNone(closing.active_question)
        self.assertFalse(closing.is_paused)

        # A short finish button cancels an active question as well.
        button_spoken: list[str] = []
        button_reader = self.make_reader(
            child_id="button-child",
            session_id="button-session",
            speak=button_spoken.append,
            published_questions=[question],
        )
        self.drain_segment(button_reader)
        self.assertTrue(button_reader.is_question_active)
        self.assertTrue(
            button_reader.handle_button(ButtonEvent("finish", "short"))
        )
        self.assertTrue(button_reader.is_exited)
        self.assertFalse(button_reader.is_question_active)

    def test_switch_child_binds_active_session_and_cancels_old_question(self):
        self.install_two_segment_pack()
        spoken: list[str] = []
        question = make_question(
            "seg-1", draft_id="d1", question="Bound to session?"
        )
        reader = self.make_reader(
            child_id="child-a",
            session_id="session-old",
            speak=spoken.append,
            published_questions=[question],
        )
        self.drain_segment(reader)
        self.assertTrue(reader.is_question_active)
        self.assertEqual(reader.scheduler.session_token, "session-old")

        reader.switch_child("child-b", "session-new")
        self.assertEqual(reader.child_id, "child-b")
        self.assertEqual(reader.session_id, "session-new")
        self.assertFalse(reader.is_question_active)
        self.assertIsNone(reader.active_question)
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertEqual(reader.position_frames, 0)
        self.assertEqual(reader.scheduler.session_token, "session-new")
        self.assertEqual(len(reader.published_questions), 1)

        # Old session's boundary is stale; the new session has its own round.
        stale = reader.scheduler.on_paragraph_boundary(
            book_id="book-dev02",
            edition_id="edition-1",
            version="1",
            paragraph_id="seg-1",
            session_token="session-old",
        )
        self.assertFalse(stale)
        self.assertEqual(stale.reason, "stale_session")
        self.drain_segment(reader)
        self.assertEqual(
            spoken, ["Bound to session?", "Bound to session?"]
        )
        self.assertTrue(reader.is_question_active)
        self.assertTrue(reader.skip_question())

    def test_speech_and_sink_errors_propagate_safely(self):
        self.install_two_segment_pack()
        chunks: list[bytes] = []
        failure = RuntimeError("speech backend failed")
        spoken: list[str] = []

        def failing_speak(question: str) -> None:
            spoken.append(question)
            raise failure

        reader = self.make_reader(
            child_id="error-child",
            session_id="error-session",
            speak=failing_speak,
            published_questions=[
                make_question(
                    "seg-1", draft_id="d1", question="Failing speech?"
                )
            ],
            chunks=chunks,
            chunk_frames=50,
        )
        with self.assertRaises(RuntimeError) as caught:
            self.drain_segment(reader)
        self.assertIs(caught.exception, failure)
        self.assertEqual(spoken, ["Failing speech?"])
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertEqual(reader.position_frames, 100)
        self.assertFalse(reader.is_question_active)
        self.assertFalse(reader.is_paused)
        self.assertFalse(reader.is_playing)
        self.assertEqual(len(b"".join(chunks)), 100 * 2)
        # The boundary was consumed: retrying does not speak again and the
        # reader remains usable for the next segment.
        self.assertEqual(reader.step(), 0)
        self.assertEqual(spoken, ["Failing speech?"])
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-2")

        # A sink error is not swallowed and leaves the chunk retryable.
        sink_chunks: list[bytes] = []
        sink_should_fail = [True]

        def flaky_sink(pcm: bytes) -> None:
            if sink_should_fail[0]:
                raise OSError("output device failed")
            sink_chunks.append(pcm)

        retry_spoken: list[str] = []
        retry = self.make_reader(
            child_id="sink-child",
            session_id="sink-session",
            speak=retry_spoken.append,
            published_questions=[
                make_question(
                    "seg-1", draft_id="d1", question="After sink failure?"
                )
            ],
            sink=flaky_sink,
            chunk_frames=50,
        )
        with self.assertRaises(OSError):
            retry.step()
        self.assertEqual(retry_spoken, [])
        self.assertEqual(retry.position_frames, 0)
        self.assertFalse(retry.is_question_active)
        sink_should_fail[0] = False
        self.drain_segment(retry)
        self.assertEqual(retry_spoken, ["After sink failure?"])
        self.assertEqual(retry.position_frames, 100)
        self.assertTrue(retry.skip_question())
        self.assertEqual(len(b"".join(sink_chunks)), 100 * 2)
        self.assertEqual(retry.step(), 0)


if __name__ == "__main__":
    unittest.main()
