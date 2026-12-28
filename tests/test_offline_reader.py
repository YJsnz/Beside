"""Tests for the DEV-01 offline reading entry point."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
import wave
import zipfile
from pathlib import Path
from unittest import mock

from device.reader.adapters.buttons import ButtonEvent
from device.reader.library.installer import PackInstaller, PackValidationError
from device.reader.session.offline_reader import (
    CorruptPackError,
    InvalidSegmentError,
    OfflinePackNotFoundError,
    OfflineReader,
    OfflineReaderError,
    UnsupportedAudioError,
    ms_to_frames,
)
from device.reader.storage.progress import ProgressStore


REPO_ROOT = Path(__file__).resolve().parents[1]


def make_pcm_and_wav(
    frames: int = 1000,
    rate: int = 1000,
    channels: int = 1,
    sample_width: int = 2,
) -> tuple[bytes, bytes]:
    """Create deterministic PCM bytes and a matching PCM WAV container."""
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
    book_id: str = "book-dev01",
    edition_id: str = "edition-1",
    revision: int = 1,
    assets: list[tuple[str, bytes, int]],
    segments: list[dict],
    zip_name: str = "pack.zip",
) -> Path:
    """Write a formal StoryPack v1 ZIP accepted by PackInstaller."""
    manifest = {
        "manifestVersion": 1,
        "bookId": book_id,
        "editionId": edition_id,
        "packRevision": revision,
        "language": "en",
        "narrationId": "narration-dev01",
        "title": "DEV-01 Synthetic Pack",
        "rights": {
            "scope": "test",
            "expiresAt": "2030-12-31T23:59:59Z",
            "reviewReference": "dev01-test",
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


class OfflineReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        # Explicit temporary uuid4 directory as requested.
        self.root = Path(tempfile.gettempdir()) / f"dev01-{uuid.uuid4().hex}"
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
        book_id: str = "book-dev01",
        edition_id: str = "edition-1",
        revision: int = 1,
        zip_name: str = "pack.zip",
    ):
        zip_path = build_pack_zip(
            self.root,
            book_id=book_id,
            edition_id=edition_id,
            revision=revision,
            assets=assets,
            segments=segments,
            zip_name=zip_name,
        )
        installer = PackInstaller(self.library)
        return installer.install(zip_path)

    def provider_pair(self):
        state = {"event": 0, "seq": 0}

        def next_event_id():
            state["event"] += 1
            return f"evt-{state['event']}"

        def next_sequence():
            state["seq"] += 1
            return state["seq"]

        return next_event_id, next_sequence

    def test_selected_segments_are_played_in_book_order(self):
        _, wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(assets=[("audio/book.wav", wav, 1000)], segments=[
            segment("seg-1", asset="audio/book.wav", start_ms=0, end_ms=200),
            segment("seg-2", asset="audio/book.wav", start_ms=200, end_ms=400),
            segment("seg-3", asset="audio/book.wav", start_ms=400, end_ms=600)])
        args = dict(library_root=self.library, book_id="book-dev01", edition_id="edition-1",
                    pack_revision=1, child_id="child-a", session_id="selected", sqlite_path=self.db_path,
                    sink=lambda pcm: None)
        reader = OfflineReader(**args, selected_segment_ids=["seg-3", "seg-1"])
        self.addCleanup(reader.close)
        self.assertEqual(reader.segment_ids, ("seg-1", "seg-3"))
        while reader.step():
            pass
        self.assertNotIn("seg-2", reader.coverage)
        with self.assertRaises(ValueError):
            OfflineReader(**dict(args, session_id="invalid"), selected_segment_ids=["unknown"])

    # ------------------------------------------------------------------
    # Frame slicing, initial playback, short buttons, pause, finish/save
    # ------------------------------------------------------------------
    def test_frame_exact_slicing_initial_playback_pause_buttons_and_save(self):
        pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(
            assets=[("audio/book.wav", wav, 1000)],
            segments=[
                segment("seg-1", asset="audio/book.wav", start_ms=100, end_ms=300),
                segment(
                    "seg-2",
                    asset="audio/book.wav",
                    start_ms=400,
                    end_ms=650,
                    page=2,
                    chapter="chapter-2",
                ),
            ],
        )
        chunks: list[bytes] = []
        event_provider, sequence_provider = self.provider_pair()
        reader = OfflineReader(
            library_root=self.library,
            book_id="book-dev01",
            edition_id="edition-1",
            pack_revision=1,
            child_id="child-a",
            session_id="session-1",
            sqlite_path=self.db_path,
            sink=chunks.append,
            event_id_provider=event_provider,
            sequence_provider=sequence_provider,
            chunk_frames=64,
        )
        self.addCleanup(reader.close)
        self.assertFalse(reader.awaiting_choice)
        self.assertEqual(reader.segment_ids, ("seg-1", "seg-2"))
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertEqual(reader.identity["child_id"], "child-a")
        self.assertEqual(reader.identity["session_id"], "session-1")
        self.assertEqual(ms_to_frames(100, 1000), 100)

        # Initial playback emits exactly frames [100, 300) of the source PCM.
        while reader.step():
            pass
        self.assertEqual(b"".join(chunks), pcm[100 * 2 : 300 * 2])
        self.assertEqual(reader.position_frames, 200)

        # Short next/previous switch segments at their exact sliced content.
        chunks.clear()
        self.assertTrue(reader.handle_button(ButtonEvent("next", "short")))
        self.assertEqual(reader.current_segment_id, "seg-2")
        while reader.step():
            pass
        self.assertEqual(b"".join(chunks), pcm[400 * 2 : 650 * 2])
        self.assertEqual(reader.position_ms, 250)

        chunks.clear()
        self.assertTrue(reader.handle_button(ButtonEvent("previous", "short")))
        self.assertEqual(reader.current_segment_id, "seg-1")
        self.assertEqual(reader.position_frames, 0)
        self.assertEqual(reader.step(), 64)
        self.assertEqual(b"".join(chunks), pcm[100 * 2 : 164 * 2])

        # Short listen pauses and resumes without emitting while paused.
        chunks.clear()
        self.assertTrue(reader.handle_button(ButtonEvent("listen", "short")))
        self.assertTrue(reader.is_paused)
        self.assertEqual(reader.step(), 0)
        self.assertEqual(chunks, [])
        self.assertTrue(reader.handle_button(ButtonEvent("listen", "short")))
        self.assertTrue(reader.is_playing)
        self.assertEqual(reader.step(), 64)
        self.assertEqual(b"".join(chunks), pcm[164 * 2 : 228 * 2])

        # Short finish saves the checkpoint + event under the exact identity.
        self.assertTrue(reader.handle_button(ButtonEvent("finish", "short")))
        self.assertTrue(reader.is_exited)
        checkpoint = reader.progress_store.get_checkpoint(
            "child-a", "book-dev01", "edition-1"
        )
        self.assertIsNotNone(checkpoint)
        self.assertEqual(checkpoint["child_id"], "child-a")
        self.assertEqual(checkpoint["book_id"], "book-dev01")
        self.assertEqual(checkpoint["edition_id"], "edition-1")
        self.assertEqual(checkpoint["session_id"], "session-1")
        self.assertEqual(checkpoint["segment_id"], "seg-1")
        self.assertEqual(checkpoint["offset_ms"], 128)

        events = reader.progress_store.pending_events("session-1")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_id"], "evt-1")
        self.assertEqual(events[0]["seq"], 1)
        self.assertEqual(events[0]["payload"], checkpoint)

        # Exited session cannot emit audio or accept further buttons.
        before = list(chunks)
        self.assertEqual(reader.step(), 0)
        self.assertFalse(reader.handle_button(ButtonEvent("next", "short")))
        self.assertFalse(reader.finish())
        self.assertEqual(chunks, before)

    # ------------------------------------------------------------------
    # Reopen / resume / start over
    # ------------------------------------------------------------------
    def test_reopen_continue_and_start_over_resume_at_exact_frame(self):
        pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(
            assets=[("audio/a.wav", wav, 1000)],
            segments=[
                segment("s1", asset="audio/a.wav", start_ms=0, end_ms=400),
                segment(
                    "s2",
                    asset="audio/a.wav",
                    start_ms=400,
                    end_ms=800,
                    page=2,
                    chapter="chapter-2",
                ),
            ],
        )
        chunks1: list[bytes] = []
        r1 = OfflineReader(
            library_root=self.library,
            book_id="book-dev01",
            edition_id="edition-1",
            pack_revision=1,
            child_id="kid-1",
            session_id="sess-a",
            sqlite_path=self.db_path,
            sink=chunks1.append,
            event_id_provider=lambda: "event-a",
            sequence_provider=lambda: 1,
            chunk_frames=100,
        )
        self.assertEqual(r1.step(), 100)
        self.assertEqual(r1.step(), 100)
        self.assertEqual(r1.position_frames, 200)
        self.assertTrue(r1.finish())
        r1.close()

        saved = ProgressStore(self.db_path).get_checkpoint(
            "kid-1", "book-dev01", "edition-1"
        )
        self.assertEqual(saved["session_id"], "sess-a")
        self.assertEqual(saved["segment_id"], "s1")
        self.assertEqual(saved["offset_ms"], 200)

        # Reopening sees the checkpoint and emits no audio until a choice.
        chunks2: list[bytes] = []
        r2 = OfflineReader(
            library_root=self.library,
            book_id="book-dev01",
            edition_id="edition-1",
            pack_revision=1,
            child_id="kid-1",
            session_id="sess-b",
            sqlite_path=self.db_path,
            sink=chunks2.append,
            event_id_provider=lambda: "event-b",
            sequence_provider=lambda: 1,
            chunk_frames=100,
        )
        self.addCleanup(r2.close)
        self.assertTrue(r2.awaiting_choice)
        self.assertTrue(r2.can_continue)
        self.assertEqual(chunks2, [])
        self.assertIn("continue", r2.choices)
        self.assertIn("start_over", r2.choices)

        r2.continue_reading()
        self.assertFalse(r2.awaiting_choice)
        self.assertEqual(r2.current_segment_id, "s1")
        self.assertEqual(r2.position_frames, 200)
        self.assertEqual(r2.step(), 100)
        self.assertEqual(
            b"".join(chunks2),
            pcm[200 * 2 : 300 * 2],
        )
        self.assertTrue(r2.finish())
        saved2 = r2.progress_store.get_checkpoint(
            "kid-1", "book-dev01", "edition-1"
        )
        self.assertEqual(saved2["session_id"], "sess-b")
        self.assertEqual(saved2["offset_ms"], 300)

        # Start over ignores the checkpoint and starts at segment 1 frame 0.
        chunks3: list[bytes] = []
        r3 = OfflineReader(
            library_root=self.library,
            book_id="book-dev01",
            edition_id="edition-1",
            pack_revision=1,
            child_id="kid-1",
            session_id="sess-c",
            sqlite_path=self.db_path,
            sink=chunks3.append,
            event_id_provider=lambda: "event-c",
            sequence_provider=lambda: 1,
            chunk_frames=100,
        )
        self.addCleanup(r3.close)
        self.assertTrue(r3.awaiting_choice)
        r3.start_over()
        self.assertEqual(r3.current_segment_id, "s1")
        self.assertEqual(r3.position_frames, 0)
        self.assertEqual(r3.step(), 100)
        self.assertEqual(b"".join(chunks3), pcm[0:200])
        self.assertTrue(r3.finish())

    # ------------------------------------------------------------------
    # Corrupt packs and unsupported inputs
    # ------------------------------------------------------------------
    def test_corrupt_installed_pack_is_rejected_before_audio(self):
        _pcm, wav = make_pcm_and_wav(frames=500, rate=1000)
        pack = self.install_pack(
            assets=[("audio/a.wav", wav, 500)],
            segments=[segment("s1", asset="audio/a.wav", start_ms=0, end_ms=200)],
        )
        (pack.root / "audio" / "a.wav").write_bytes(b"corrupted asset")
        chunks: list[bytes] = []
        with self.assertRaises((OfflinePackNotFoundError, CorruptPackError)):
            OfflineReader(
                library_root=self.library,
                book_id="book-dev01",
                edition_id="edition-1",
                pack_revision=1,
                child_id="kid",
                session_id="sess",
                sqlite_path=self.db_path,
                sink=chunks.append,
            )
        self.assertEqual(chunks, [])

    def test_non_wav_asset_and_out_of_range_segment_are_rejected(self):
        # Non-WAV asset: the pack manifest/hash is valid, but the reader must
        # reject the unsupported audio format.
        self.install_pack(
            assets=[("audio/notwav.wav", b"not a wav file", 1000)],
            segments=[
                segment("s1", asset="audio/notwav.wav", start_ms=0, end_ms=200)
            ],
            book_id="bad-audio-book",
            zip_name="bad-audio.zip",
        )
        with self.assertRaises(UnsupportedAudioError):
            OfflineReader(
                library_root=self.library,
                book_id="bad-audio-book",
                edition_id="edition-1",
                pack_revision=1,
                child_id="kid",
                session_id="sess-bad-audio",
                sqlite_path=self.db_path,
                sink=lambda _pcm: None,
            )

        # Segment claims 2000ms of a 1000ms WAV; declared durationMs is 5000ms
        # so the manifest validator accepts it, while the reader must reject it.
        _pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(
            assets=[("audio/short.wav", wav, 5000)],
            segments=[
                segment("s1", asset="audio/short.wav", start_ms=0, end_ms=2000)
            ],
            book_id="bad-range-book",
            zip_name="bad-range.zip",
        )
        with self.assertRaises(InvalidSegmentError):
            OfflineReader(
                library_root=self.library,
                book_id="bad-range-book",
                edition_id="edition-1",
                pack_revision=1,
                child_id="kid",
                session_id="sess-bad-range",
                sqlite_path=self.db_path,
                sink=lambda _pcm: None,
            )

    def test_corrupt_zip_is_rejected_by_installer(self):
        bad_zip = self.root / "broken.zip"
        bad_zip.write_bytes(b"not a zip archive")
        with self.assertRaises(PackValidationError):
            PackInstaller(self.library).install(bad_zip)

    # ------------------------------------------------------------------
    # Identity isolation across exit and child switching
    # ------------------------------------------------------------------
    def test_switch_child_and_exit_never_cross_identities(self):
        _pcm, wav = make_pcm_and_wav(frames=1000, rate=1000)
        self.install_pack(
            assets=[("audio/a.wav", wav, 1000)],
            segments=[
                segment("s1", asset="audio/a.wav", start_ms=0, end_ms=400),
                segment(
                    "s2",
                    asset="audio/a.wav",
                    start_ms=400,
                    end_ms=800,
                    page=2,
                    chapter="chapter-2",
                ),
            ],
        )
        event_provider, sequence_provider = self.provider_pair()
        reader = OfflineReader(
            library_root=self.library,
            book_id="book-dev01",
            edition_id="edition-1",
            pack_revision=1,
            child_id="child-a",
            session_id="sess-a1",
            sqlite_path=self.db_path,
            sink=lambda _pcm: None,
            event_id_provider=event_provider,
            sequence_provider=sequence_provider,
            chunk_frames=100,
        )
        self.addCleanup(reader.close)
        self.assertEqual(reader.step(), 100)
        self.assertTrue(reader.finish())
        old_session = reader.session
        save_a = reader.progress_store.get_checkpoint(
            "child-a", "book-dev01", "edition-1"
        )
        self.assertEqual(save_a["session_id"], "sess-a1")
        self.assertEqual(save_a["offset_ms"], 100)

        # Switch to child B: A remains saved under A only.
        reader.switch_child("child-b", "sess-b1")
        self.assertTrue(old_session.is_closed)
        self.assertEqual(reader.child_id, "child-b")
        self.assertEqual(reader.session_id, "sess-b1")
        self.assertFalse(reader.awaiting_choice)
        self.assertEqual(reader.current_segment_id, "s1")
        self.assertEqual(reader.position_frames, 0)
        self.assertEqual(reader.step(), 100)

        # Switching while B is active saves B under B before opening A again.
        reader.switch_child("child-a", "sess-a2")
        save_b = reader.progress_store.get_checkpoint(
            "child-b", "book-dev01", "edition-1"
        )
        self.assertEqual(save_b["child_id"], "child-b")
        self.assertEqual(save_b["session_id"], "sess-b1")
        self.assertEqual(save_b["offset_ms"], 100)
        save_a_again = reader.progress_store.get_checkpoint(
            "child-a", "book-dev01", "edition-1"
        )
        self.assertEqual(save_a_again["child_id"], "child-a")
        self.assertEqual(save_a_again["session_id"], "sess-a1")
        self.assertEqual(save_a_again["offset_ms"], 100)
        # A's saved checkpoint is offered for resume under A's new session.
        self.assertTrue(reader.awaiting_choice)
        reader.continue_reading()
        self.assertEqual(reader.position_frames, 100)
        self.assertEqual(reader.step(), 100)
        self.assertTrue(reader.finish())

        events_a = reader.progress_store.pending_events("sess-a1")
        events_a2 = reader.progress_store.pending_events("sess-a2")
        events_b = reader.progress_store.pending_events("sess-b1")
        self.assertTrue(events_a and events_a2 and events_b)
        for event in events_a + events_a2:
            self.assertEqual(event["payload"]["child_id"], "child-a")
            self.assertEqual(event["payload"]["book_id"], "book-dev01")
        for event in events_b:
            self.assertEqual(event["payload"]["child_id"], "child-b")
            self.assertEqual(event["payload"]["book_id"], "book-dev01")
        event_ids = {e["event_id"] for e in events_a + events_a2 + events_b}
        self.assertEqual(len(event_ids), len(events_a) + len(events_a2) + len(events_b))

    # ------------------------------------------------------------------
    # No network dependency
    # ------------------------------------------------------------------
    def test_full_flow_makes_no_network_requests(self):
        _pcm, wav = make_pcm_and_wav(frames=500, rate=1000)
        self.install_pack(
            assets=[("audio/a.wav", wav, 500)],
            segments=[segment("s1", asset="audio/a.wav", start_ms=0, end_ms=200)],
        )
        chunks: list[bytes] = []
        with mock.patch.object(
            socket, "socket", side_effect=AssertionError("network used")
        ), mock.patch.object(
            socket, "create_connection", side_effect=AssertionError("network used")
        ):
            reader = OfflineReader(
                library_root=self.library,
                book_id="book-dev01",
                edition_id="edition-1",
                pack_revision=1,
                child_id="offline-kid",
                session_id="offline-sess",
                sqlite_path=self.db_path,
                sink=chunks.append,
                chunk_frames=50,
            )
            while not reader.is_finished:
                if reader.step() == 0:
                    break
            self.assertTrue(reader.finish())
            saved = reader.progress_store.get_checkpoint(
                "offline-kid", "book-dev01", "edition-1"
            )
            self.assertEqual(saved["session_id"], "offline-sess")
            reader.close()
        self.assertGreater(len(b"".join(chunks)), 0)

    # ------------------------------------------------------------------
    # CLI: real session consumes audio, persists, and resumes cross-process
    # ------------------------------------------------------------------
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "device.reader.session.offline_reader",
                *args,
            ],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_cli_consumes_audio_saves_and_resumes_in_another_process(self):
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
        out1 = self.root / "out1.pcm"
        result1 = self.run_cli(
            "--library-root",
            str(self.library),
            "--book-id",
            "book-dev01",
            "--edition-id",
            "edition-1",
            "--pack-revision",
            "1",
            "--child-id",
            "cli-child",
            "--session-id",
            "cli-session-1",
            "--sqlite",
            str(self.db_path),
            "--keys",
            "listen,listen,next,listen,listen,finish",
            "--chunk-frames",
            "100",
            "--output",
            str(out1),
        )
        self.assertEqual(result1.returncode, 0, result1.stderr)
        summary1 = json.loads(result1.stdout.strip().splitlines()[-1])
        self.assertEqual(summary1["child_id"], "cli-child")
        self.assertEqual(summary1["session_id"], "cli-session-1")
        self.assertGreater(summary1["bytes_written"], 0)
        output_bytes1 = out1.read_bytes()
        self.assertEqual(len(output_bytes1), summary1["bytes_written"])
        expected1 = pcm[0:200 * 2] + pcm[400 * 2 : 600 * 2]
        self.assertEqual(output_bytes1, expected1)
        store = ProgressStore(self.db_path)
        saved1 = store.get_checkpoint("cli-child", "book-dev01", "edition-1")
        self.assertEqual(saved1["session_id"], "cli-session-1")
        self.assertEqual(saved1["segment_id"], "seg-2")
        self.assertEqual(saved1["offset_ms"], 200)
        self.assertTrue(store.pending_events("cli-session-1"))

        # A second OS process reopens the same SQLite store and continues at
        # the exact saved frame.
        out2 = self.root / "out2.pcm"
        result2 = self.run_cli(
            "--library-root",
            str(self.library),
            "--book-id",
            "book-dev01",
            "--edition-id",
            "edition-1",
            "--pack-revision",
            "1",
            "--child-id",
            "cli-child",
            "--session-id",
            "cli-session-2",
            "--sqlite",
            str(self.db_path),
            "--choice",
            "continue",
            "--keys",
            "listen",
            "--chunk-frames",
            "100",
            "--output",
            str(out2),
        )
        self.assertEqual(result2.returncode, 0, result2.stderr)
        summary2 = json.loads(result2.stdout.strip().splitlines()[-1])
        self.assertEqual(summary2["session_id"], "cli-session-2")
        self.assertGreater(summary2["bytes_written"], 0)
        self.assertEqual(
            out2.read_bytes(),
            pcm[600 * 2 : 700 * 2],
        )
        saved2 = store.get_checkpoint("cli-child", "book-dev01", "edition-1")
        self.assertEqual(saved2["session_id"], "cli-session-2")
        self.assertEqual(saved2["segment_id"], "seg-2")
        self.assertEqual(saved2["offset_ms"], 300)
        self.assertTrue(store.pending_events("cli-session-2"))

    def test_cli_rejects_corrupt_pack_without_output(self):
        _pcm, wav = make_pcm_and_wav(frames=500, rate=1000)
        pack = self.install_pack(
            assets=[("audio/a.wav", wav, 500)],
            segments=[segment("s1", asset="audio/a.wav", start_ms=0, end_ms=200)],
        )
        (pack.root / "audio" / "a.wav").write_bytes(b"broken")
        out_path = self.root / "corrupt-out.pcm"
        result = self.run_cli(
            "--library-root",
            str(self.library),
            "--book-id",
            "book-dev01",
            "--edition-id",
            "edition-1",
            "--pack-revision",
            "1",
            "--child-id",
            "cli-child",
            "--sqlite",
            str(self.db_path),
            "--output",
            str(out_path),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("error:", result.stderr)
        self.assertFalse(out_path.exists() and out_path.stat().st_size > 0)


if __name__ == "__main__":
    unittest.main()
