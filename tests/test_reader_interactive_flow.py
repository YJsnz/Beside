"""DEV-04 integration tests: interactive rounds in the real OfflineReader."""

from __future__ import annotations

import asyncio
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

from device.reader.dialogue.followup import (  # noqa: E402
    FollowupAnswer,
    FollowupStatus,
    ReviewedBranch,
)
from device.reader.dialogue.interactive_round import (  # noqa: E402
    InteractiveRoundState,
    InteractiveRoundStateError,
)
from device.reader.library.installer import PackInstaller  # noqa: E402
from device.reader.session.offline_reader import (  # noqa: E402
    NoActiveQuestionError,
    OfflineReader,
    SessionStateError,
)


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
        "narrationId": "narration-dev04",
        "title": "DEV-04 Synthetic Pack",
        "rights": {
            "scope": "test",
            "expiresAt": "2030-12-31T23:59:59Z",
            "reviewReference": "dev04-test",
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
    book_id: str = "book-dev04",
    edition_id: str = "edition-1",
    version: str = "1",
) -> dict:
    return {
        "book_id": book_id,
        "edition_id": edition_id,
        "version": version,
        "draft_id": draft_id,
        "insertion_paragraph_id": paragraph_id,
        "question": question,
        "published": True,
    }


class ReaderInteractiveFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.gettempdir()) / f"dev04-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True, exist_ok=False)
        self.addCleanup(shutil.rmtree, self.root, True)
        self.library = self.root / "library"
        self.library.mkdir()
        self.db_path = self.root / "progress.sqlite3"
        self.pcm, wav = make_pcm_and_wav(frames=300, rate=1000)
        build_pack_zip(
            self.root,
            book_id="book-dev04",
            edition_id="edition-1",
            revision=1,
            assets=[("audio/book.wav", wav, 300)],
            segments=[
                segment(
                    "seg-1",
                    asset="audio/book.wav",
                    start_ms=0,
                    end_ms=150,
                    page=1,
                ),
                segment(
                    "seg-2",
                    asset="audio/book.wav",
                    start_ms=150,
                    end_ms=300,
                    page=2,
                ),
            ],
        )
        PackInstaller(self.library).install(self.root / "pack.zip")

        self.question = make_question(
            "seg-1",
            draft_id="draft-1",
            question="What did you notice?",
        )
        self.branch = ReviewedBranch(
            "Reviewed local branch.", ("ref-local",)
        )
        self.allowed = ("ref-online", "ref-local")

    def make_reader(
        self,
        *,
        child_id: str = "child-a",
        session_id: str = "sess-a",
        speak=None,
        published_questions=None,
        chunks=None,
    ) -> OfflineReader:
        state = {"event": 0, "seq": 0}

        def next_event_id():
            state["event"] += 1
            return f"evt-{session_id}-{state['event']}"

        def next_sequence():
            state["seq"] += 1
            return state["seq"]

        if chunks is None:
            chunks = []
        if speak is None:
            speak = lambda _text: None
        reader = OfflineReader(
            library_root=self.library,
            book_id="book-dev04",
            edition_id="edition-1",
            pack_revision=1,
            child_id=child_id,
            session_id=session_id,
            sqlite_path=self.db_path,
            sink=chunks.append,
            event_id_provider=next_event_id,
            sequence_provider=next_sequence,
            chunk_frames=64,
            speak=speak,
            published_questions=published_questions,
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

    def reader_with_active_question(self, **kwargs) -> tuple[OfflineReader, list[str]]:
        spoken: list[str] = []
        reader = self.make_reader(
            speak=spoken.append,
            published_questions=[self.question],
            **kwargs,
        )
        self.drain_segment(reader)
        self.assertTrue(reader.is_question_active)
        self.assertEqual(spoken, ["What did you notice?"])
        return reader, spoken

    async def test_success_plays_online_branch_then_restores_and_continues(self):
        reader, _spoken = self.reader_with_active_question()
        requests: list[tuple[object, str]] = []
        played: list[str] = []

        async def request(token, recognized_text):
            requests.append((token, recognized_text))
            await asyncio.sleep(0)
            return FollowupAnswer(
                "Online branch answer.",
                ("ref-online",),
                token=token,
            )

        async def play(text):
            await asyncio.sleep(0)
            played.append(text)

        result = await reader.answer_active_question(
            "I noticed a lantern",
            request=request,
            local_branch=self.branch,
            allowed_references=self.allowed,
            play=play,
            timeout=1.0,
        )

        self.assertIs(result.state, InteractiveRoundState.COMPLETED)
        self.assertTrue(result.succeeded)
        self.assertIs(result.status, FollowupStatus.ONLINE)
        self.assertEqual(result.text, "Online branch answer.")
        self.assertEqual(result.citations, ("ref-online",))
        self.assertTrue(result.played)
        self.assertTrue(result.restored)
        self.assertEqual(result.token.book_version, "book-dev04::edition-1::1")
        self.assertEqual(result.token.session_id, "sess-a")
        self.assertEqual(result.token.question_token, "draft-1")
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0][1], "I noticed a lantern")
        self.assertEqual(requests[0][0], result.token)
        self.assertEqual(played, ["Online branch answer."])

        self.assertFalse(reader.is_question_active)
        self.assertIsNone(reader.active_interactive_round)
        self.assertFalse(reader.is_paused)
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-2")
        self.assertGreater(self.drain_segment(reader), 0)

    async def test_timeout_plays_reviewed_local_branch_then_restores(self):
        reader, _spoken = self.reader_with_active_question()
        started = asyncio.Event()
        cancelled = asyncio.Event()
        played: list[str] = []

        async def hanging_request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        result = await reader.answer_active_question(
            "unanswered text",
            request=hanging_request,
            local_branch=self.branch,
            allowed_references=self.allowed,
            play=played.append,
            timeout=0.01,
        )

        self.assertIs(result.state, InteractiveRoundState.COMPLETED)
        self.assertTrue(result.status is FollowupStatus.LOCAL_FALLBACK)
        self.assertEqual(result.text, self.branch.text)
        self.assertEqual(result.citations, self.branch.citations)
        self.assertEqual(result.reason, "timeout")
        self.assertTrue(result.played)
        self.assertTrue(result.restored)
        self.assertTrue(started.is_set())
        self.assertTrue(cancelled.is_set())
        self.assertEqual(played, [self.branch.text])

        self.assertFalse(reader.is_question_active)
        self.assertIsNone(reader.active_interactive_round)
        self.assertFalse(reader.is_paused)
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-2")

    async def test_skip_cancels_in_flight_without_playing_and_restores_body(self):
        reader, _spoken = self.reader_with_active_question()
        started = asyncio.Event()
        cancelled = asyncio.Event()
        played: list[str] = []

        async def hanging_request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        task = asyncio.create_task(
            reader.answer_active_question(
                "skip me",
                request=hanging_request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=played.append,
                timeout=5.0,
            )
        )
        await asyncio.wait_for(started.wait(), 1.0)
        self.assertIsNotNone(reader.active_interactive_round)
        self.assertTrue(reader.is_answering_question)

        self.assertTrue(reader.skip_question())
        self.assertEqual(played, [])
        self.assertFalse(reader.is_question_active)
        self.assertFalse(reader.is_paused)

        result = await asyncio.wait_for(task, 1.0)
        self.assertIs(result.state, InteractiveRoundState.SKIPPED)
        self.assertIs(result.status, FollowupStatus.SKIPPED)
        self.assertFalse(result.played)
        self.assertTrue(result.restored)
        self.assertEqual(played, [])
        self.assertTrue(cancelled.is_set())
        self.assertIsNone(reader.active_interactive_round)
        self.assertFalse(reader.skip_question())
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-2")

    async def test_switch_child_invalidates_late_result_without_restoring_old(self):
        reader, _spoken = self.reader_with_active_question()
        started = asyncio.Event()
        release = asyncio.Event()
        played: list[str] = []

        async def late_request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                # Ignore cancellation and deliver a late online answer.
                await release.wait()
            return FollowupAnswer(
                "Late online answer.",
                ("ref-online",),
                token=token,
            )

        old_session = reader.session
        task = asyncio.create_task(
            reader.answer_active_question(
                "late switch",
                request=late_request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=played.append,
                timeout=5.0,
            )
        )
        await asyncio.wait_for(started.wait(), 1.0)

        new_session = reader.switch_child("child-b", "sess-b")
        self.assertEqual(reader.child_id, "child-b")
        self.assertEqual(reader.session_id, "sess-b")
        self.assertIs(reader.session, new_session)
        self.assertIsNot(reader.session, old_session)
        self.assertFalse(reader.is_question_active)
        self.assertIsNone(reader.active_interactive_round)
        self.assertFalse(old_session.is_playing)
        self.assertEqual(played, [])

        release.set()
        result = await asyncio.wait_for(task, 1.0)
        self.assertIs(result.state, InteractiveRoundState.INVALIDATED)
        self.assertFalse(result.played)
        self.assertFalse(result.restored)
        self.assertEqual(played, [])
        self.assertIsNone(reader.active_interactive_round)
        self.assertEqual(reader.session_id, "sess-b")
        self.assertFalse(reader.is_question_active)
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertEqual(reader.position_frames, 0)

    async def test_finish_invalidates_in_flight_late_result_without_restore(self):
        reader, _spoken = self.reader_with_active_question()
        started = asyncio.Event()
        release = asyncio.Event()
        played: list[str] = []
        old_session = reader.session

        async def late_request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
            return FollowupAnswer(
                "Late after finish.",
                ("ref-online",),
                token=token,
            )

        task = asyncio.create_task(
            reader.answer_active_question(
                "finish late",
                request=late_request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=played.append,
                timeout=5.0,
            )
        )
        await asyncio.wait_for(started.wait(), 1.0)

        self.assertTrue(reader.finish())
        self.assertTrue(reader.is_exited)
        self.assertFalse(reader.is_question_active)
        self.assertIsNone(reader.active_interactive_round)
        self.assertFalse(old_session.is_playing)
        self.assertEqual(played, [])

        release.set()
        result = await asyncio.wait_for(task, 1.0)
        self.assertIs(result.state, InteractiveRoundState.INVALIDATED)
        self.assertFalse(result.played)
        self.assertFalse(result.restored)
        self.assertEqual(played, [])
        self.assertFalse(reader.is_question_active)

    async def test_close_invalidates_in_flight_result_without_restore(self):
        reader, _spoken = self.reader_with_active_question()
        started = asyncio.Event()
        release = asyncio.Event()
        played: list[str] = []

        async def late_request(token, recognized_text):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
            return FollowupAnswer(
                "Late after close.",
                ("ref-online",),
                token=token,
            )

        task = asyncio.create_task(
            reader.answer_active_question(
                "close late",
                request=late_request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=played.append,
                timeout=5.0,
            )
        )
        await asyncio.wait_for(started.wait(), 1.0)

        reader.close()
        self.assertTrue(reader.closed)
        self.assertFalse(reader.is_question_active)
        self.assertIsNone(reader.active_interactive_round)
        self.assertEqual(played, [])

        release.set()
        result = await asyncio.wait_for(task, 1.0)
        self.assertIs(result.state, InteractiveRoundState.INVALIDATED)
        self.assertFalse(result.played)
        self.assertFalse(result.restored)
        self.assertEqual(played, [])

    async def test_duplicate_answer_does_not_request_or_play_twice(self):
        reader, _spoken = self.reader_with_active_question()
        started = asyncio.Event()
        release = asyncio.Event()
        requests: list[str] = []
        played: list[str] = []

        async def request(token, recognized_text):
            requests.append(recognized_text)
            started.set()
            await release.wait()
            return FollowupAnswer(
                "Only answer.",
                ("ref-online",),
                token=token,
            )

        first = asyncio.create_task(
            reader.answer_question(
                "first answer",
                request=request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=played.append,
                timeout=1.0,
            )
        )
        await asyncio.wait_for(started.wait(), 1.0)

        with self.assertRaises(InteractiveRoundStateError):
            await reader.answer_question(
                "duplicate while running",
                request=request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=played.append,
                timeout=1.0,
            )
        self.assertEqual(requests, ["first answer"])
        self.assertEqual(played, [])

        release.set()
        result = await asyncio.wait_for(first, 1.0)
        self.assertIs(result.state, InteractiveRoundState.COMPLETED)
        self.assertEqual(result.text, "Only answer.")
        self.assertEqual(requests, ["first answer"])
        self.assertEqual(played, ["Only answer."])

        with self.assertRaises(NoActiveQuestionError):
            await reader.answer_question(
                "duplicate after completion",
                request=request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=played.append,
                timeout=1.0,
            )
        self.assertEqual(requests, ["first answer"])
        self.assertEqual(played, ["Only answer."])
        self.assertFalse(reader.is_question_active)

    async def test_playback_exception_propagates_and_body_is_restored(self):
        reader, _spoken = self.reader_with_active_question()
        played: list[str] = []
        failure = RuntimeError("branch playback failed")

        async def request(token, recognized_text):
            return FollowupAnswer(
                "Online before failure.",
                ("ref-online",),
                token=token,
            )

        async def failing_play(text):
            played.append(text)
            await asyncio.sleep(0)
            raise failure

        with self.assertRaises(RuntimeError) as caught:
            await reader.answer_active_question(
                "fail playback",
                request=request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=failing_play,
                timeout=1.0,
            )

        self.assertIs(caught.exception, failure)
        self.assertEqual(played, ["Online before failure."])
        self.assertIsNone(reader.active_interactive_round)
        self.assertFalse(reader.is_question_active)
        self.assertFalse(reader.is_paused)
        self.assertTrue(reader.go_next())
        self.assertEqual(reader.current_segment_id, "seg-2")

    async def test_no_active_question_raises_state_compatible_error(self):
        reader = self.make_reader(published_questions=[])

        async def request(token, recognized_text):
            raise AssertionError("request must not be called")

        with self.assertRaises(NoActiveQuestionError):
            await reader.answer_active_question(
                "no question",
                request=request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=lambda _text: None,
            )
        with self.assertRaises(SessionStateError):
            await reader.answer_question(
                "still no question",
                request=request,
                local_branch=self.branch,
                allowed_references=self.allowed,
                play=lambda _text: None,
            )
        self.assertFalse(reader.is_question_active)
        self.assertTrue(reader.step() > 0)


if __name__ == "__main__":
    unittest.main()
