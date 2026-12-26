#!/usr/bin/env python3
"""Controlled R15-03 CLI harness for persistence across a power cycle.

This script deliberately does not reboot, power off, or otherwise touch real
hardware.  An external operator/controller is expected to:

1. Run ``prepare DB [BOOT_ID_FILE]`` on a fresh path.  It commits to a new
   SQLite database:
   * an in-progress checkpoint for the original child/book/edition/session
     at the synthetic later segment (250 ms) plus its checkpoint event
     (seq 1), and
   * a finished-session marker event (seq 2) for a separate finished session
     and a separate child/book/edition checkpoint, leaving the original
     checkpoint untouched and in progress for resume.
   It records the current Linux boot_id durably in a separate file, prints
   ``READY`` and flushes stdout, then idles without further writes.
2. Remove power / reboot after observing ``READY``.
3. Run ``verify DB [BOOT_ID_FILE]`` after the machine is back.  Verification
   requires that the Linux boot_id changed, reopens the database, checks that
   the original in-progress checkpoint and pending event identities/count are
   unchanged, and checks that the finished marker still belongs to the
   separate finished session and separate checkpoint.  It then reopens the
   original in-progress session through the real ``ReadingResumeSession``
   with generated PCM WAV data and a fake sink, confirms that merely reopening
   emits no new event, audio, or playback duration before a resume choice and
   never opens or plays the separate finished session, resumes the exact
   segment/offset, and prints ``PASS``.  Any failure prints an error to stderr
   and exits nonzero.

Limitation: the device reader and ``ProgressStore`` have no finished-session
domain API (no dedicated finished-session record/operation).  The finished
marker is therefore persisted only as a committed event with a ``finished``
payload for a separate finished session, alongside a separate
child/book/edition checkpoint, while the original session stays in progress.

BOOT_ID_FILE defaults to ``<DB>.boot_id``.  On Linux the current boot_id comes
from ``/proc/sys/kernel/random/boot_id`` and is mandatory; the environment
override is never consulted on Linux.  On non-Linux test hosts only, the
environment variable ``R1503_BOOT_ID`` may stand in when that file is absent.

Only Python's standard library and the existing device reader modules are
used.  There are no network, git, hardware, or automatic power operations.
"""

from __future__ import annotations

import argparse
import io
import itertools
import os
import struct
import sys
import time
import wave
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.session.resume import ReadingResumeSession
from device.reader.storage.progress import ProgressStore

# Shared synthetic fixture constants (used identically by prepare and verify).
FRAME_RATE = 8000
FRAMES_PER_SEGMENT = 8000  # 1 second of 16-bit mono PCM per segment
BYTES_PER_FRAME = 2
CHUNK_FRAMES = 512
SEGMENT_IDS = ("seg-1", "seg-2", "seg-3")
LATER_SEGMENT_ID = "seg-3"
CHECKPOINT_OFFSET_MS = 250
# round(250 * 8000 / 1000); exact so no rounding ambiguity during resume.
CHECKPOINT_OFFSET_FRAMES = 2000

CHILD_ID = "r1503-child"
BOOK_ID = "r1503-book"
EDITION_ID = "r1503-edition"
SESSION_ID = "r1503-session"
VERIFY_SESSION_ID = "r1503-verify-session"

# The finished marker belongs to a completely separate session and checkpoint
# so the original session/checkpoint above remains in progress for resume.
FINISHED_CHILD_ID = "r1503-finished-child"
FINISHED_BOOK_ID = "r1503-finished-book"
FINISHED_EDITION_ID = "r1503-finished-edition"
FINISHED_SESSION_ID = "r1503-finished-session"

CHECKPOINT_EVENT_ID = "r1503-event-checkpoint-1"
FINISHED_EVENT_ID = "r1503-event-finished-2"
EXPECTED_PENDING_IDS = (CHECKPOINT_EVENT_ID, FINISHED_EVENT_ID)

BOOT_ID_PROC = Path("/proc/sys/kernel/random/boot_id")
BOOT_ID_ENV = "R1503_BOOT_ID"


class HarnessError(Exception):
    """A controlled harness assertion or setup failure."""


def _check(condition: object, message: str) -> None:
    if not condition:
        raise HarnessError(message)


def default_boot_id_file(db_path: Path) -> Path:
    return Path(str(db_path) + ".boot_id")


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(
        os.path.abspath(right)
    )


def _fsync_file(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        if os.name != "nt":
            raise
        return
    try:
        os.fsync(descriptor)
    except OSError:
        if os.name != "nt":
            raise
    finally:
        os.close(descriptor)


def _fsync_dir(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def read_current_boot_id() -> str:
    """Return the current boot_id, preferring the Linux kernel source.

    On Linux the kernel boot_id is mandatory and the environment override is
    never consulted.  Only non-Linux test hosts may use the override when the
    proc file is unavailable.
    """
    try:
        value = BOOT_ID_PROC.read_text(encoding="ascii").strip()
    except OSError as exc:
        if _is_linux():
            raise HarnessError(
                f"cannot read mandatory Linux boot_id from {BOOT_ID_PROC}: "
                f"{exc}"
            ) from exc
        override = os.environ.get(BOOT_ID_ENV, "").strip()
        if override:
            return override.lower()
        raise HarnessError(
            f"cannot read Linux boot_id from {BOOT_ID_PROC}: {exc}; "
            f"on a non-Linux test host set {BOOT_ID_ENV}"
        ) from exc
    if not value:
        raise HarnessError(f"Linux boot_id at {BOOT_ID_PROC} is empty")
    return value.lower()


def _read_boot_id_file(path: Path) -> str:
    if not path.is_file():
        raise HarnessError(f"boot_id file does not exist: {path}")
    try:
        value = path.read_text(encoding="utf-8").strip().lower()
    except OSError as exc:
        raise HarnessError(f"cannot read boot_id file {path}: {exc}") from exc
    if not value:
        raise HarnessError(f"boot_id file is empty: {path}")
    return value


def _write_boot_id_durable(path: Path, boot_id: str) -> None:
    _check(not path.is_dir(), f"boot_id file path is a directory: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(
        f".{path.name}.tmp-{os.getpid()}-{time.monotonic_ns()}"
    )
    payload = (boot_id.strip().lower() + "\n").encode("utf-8")
    try:
        with open(temporary, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_dir(path.parent)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _make_wav(seed: int) -> tuple[bytes, bytes]:
    """Return distinct generated ``(wav_bytes, pcm_bytes)`` for one segment."""
    samples = [
        ((seed * 4001 + index * 17) % 60000) - 30000
        for index in range(FRAMES_PER_SEGMENT)
    ]
    pcm = struct.pack(f"<{len(samples)}h", *samples)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(BYTES_PER_FRAME)
        wav_file.setframerate(FRAME_RATE)
        wav_file.writeframes(pcm)
    return buffer.getvalue(), pcm


def _generated_wavs() -> tuple[dict[str, bytes], dict[str, bytes]]:
    wavs: dict[str, bytes] = {}
    pcm: dict[str, bytes] = {}
    for number, segment_id in enumerate(SEGMENT_IDS, start=1):
        wav_bytes, pcm_bytes = _make_wav(number)
        wavs[segment_id] = wav_bytes
        pcm[segment_id] = pcm_bytes
    return wavs, pcm


class FakeSink:
    """A sink that records accepted PCM chunks without touching hardware."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, pcm: bytes) -> int:
        self.chunks.append(bytes(pcm))
        return len(pcm)

    @property
    def data(self) -> bytes:
        return b"".join(self.chunks)


def _synthetic_checkpoint() -> dict[str, Any]:
    return {
        "child_id": CHILD_ID,
        "book_id": BOOK_ID,
        "edition_id": EDITION_ID,
        "session_id": SESSION_ID,
        "segment_id": LATER_SEGMENT_ID,
        "offset_ms": CHECKPOINT_OFFSET_MS,
    }


def _synthetic_finished_checkpoint() -> dict[str, Any]:
    return {
        "child_id": FINISHED_CHILD_ID,
        "book_id": FINISHED_BOOK_ID,
        "edition_id": FINISHED_EDITION_ID,
        "session_id": FINISHED_SESSION_ID,
        "segment_id": LATER_SEGMENT_ID,
        "offset_ms": CHECKPOINT_OFFSET_MS,
    }


def _prepare_database(db_path: Path, boot_id_file: Path) -> int:
    if os.path.lexists(os.fspath(db_path)):
        raise HarnessError(f"refusing to use existing database path: {db_path}")
    if os.path.lexists(os.fspath(boot_id_file)) and os.path.isdir(
        boot_id_file
    ):
        raise HarnessError(f"boot_id file path is a directory: {boot_id_file}")

    # Read before creating files so an unsupported host fails cleanly.
    boot_id = read_current_boot_id()

    db_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint = _synthetic_checkpoint()
    finished_checkpoint = _synthetic_finished_checkpoint()
    _check(
        finished_checkpoint != checkpoint,
        "finished-session checkpoint must be separate from the in-progress one",
    )
    checkpoint_event = {
        "event_id": CHECKPOINT_EVENT_ID,
        "session_id": SESSION_ID,
        "seq": 1,
        "payload": dict(checkpoint),
    }
    # Limitation: the existing ProgressStore/domain has no finished-session
    # API, so record the finished marker as a second committed event (seq 2)
    # for a separate finished session and a separate child/book/edition
    # checkpoint.  The original checkpoint remains in progress for resume.
    finished_payload = {
        "event": "session_finished",
        "status": "finished",
        "finished": True,
        "child_id": FINISHED_CHILD_ID,
        "book_id": FINISHED_BOOK_ID,
        "edition_id": FINISHED_EDITION_ID,
        "session_id": FINISHED_SESSION_ID,
        "segment_id": LATER_SEGMENT_ID,
        "offset_ms": CHECKPOINT_OFFSET_MS,
    }
    finished_event = {
        "event_id": FINISHED_EVENT_ID,
        "session_id": FINISHED_SESSION_ID,
        "seq": 2,
        "payload": finished_payload,
    }

    store = ProgressStore(db_path)
    try:
        store.save(checkpoint, checkpoint_event)
        store.save(finished_checkpoint, finished_event)
    finally:
        store.close()

    # Make the committed SQLite file durable before advertising readiness.
    _check(db_path.is_file(), f"database was not created: {db_path}")
    _fsync_file(db_path)
    _fsync_dir(db_path.parent)

    # The separate boot_id file is written, fsynced and atomically renamed
    # (with its directory fsynced) before READY is printed.
    _write_boot_id_durable(boot_id_file, boot_id)

    print("READY", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


def _verify_database(db_path: Path, boot_id_file: Path) -> int:
    recorded_boot_id = _read_boot_id_file(boot_id_file)
    current_boot_id = read_current_boot_id()
    if current_boot_id == recorded_boot_id:
        raise HarnessError(
            "boot_id is unchanged from prepare; a reboot/power cycle has "
            "not occurred"
        )
    _check(
        db_path.is_file(),
        f"database does not exist or is not a file: {db_path}",
    )

    expected_checkpoint = _synthetic_checkpoint()
    expected_finished_checkpoint = _synthetic_finished_checkpoint()
    store = ProgressStore(db_path)
    try:
        checkpoint_before = store.get_checkpoint(
            CHILD_ID, BOOK_ID, EDITION_ID
        )
        _check(
            checkpoint_before == expected_checkpoint,
            "in-progress checkpoint changed after reopen: "
            f"{checkpoint_before!r}",
        )
        finished_checkpoint_before = store.get_checkpoint(
            FINISHED_CHILD_ID, FINISHED_BOOK_ID, FINISHED_EDITION_ID
        )
        _check(
            finished_checkpoint_before == expected_finished_checkpoint,
            "finished-session checkpoint changed after reopen: "
            f"{finished_checkpoint_before!r}",
        )
        _check(
            finished_checkpoint_before != checkpoint_before,
            "finished marker checkpoint is not separate from the "
            "in-progress checkpoint",
        )

        pending_before = store.pending_events()
        pending_count_before = len(pending_before)
        actual_ids = {event.get("event_id") for event in pending_before}
        _check(
            pending_count_before == len(EXPECTED_PENDING_IDS)
            and actual_ids == set(EXPECTED_PENDING_IDS),
            "pending event IDs/count changed after reopen: "
            f"{sorted(actual_ids, key=repr)!r} ({pending_count_before} events)",
        )
        # ProgressStore.pending_events() sorts by session_id, seq, so the
        # expected events can arrive in either order.  Look them up by ID and
        # validate each event's own identity, sequence number, and payload.
        events_by_id = {
            event.get("event_id"): event for event in pending_before
        }
        checkpoint_event = events_by_id[CHECKPOINT_EVENT_ID]
        _check(
            checkpoint_event.get("session_id") == SESSION_ID
            and checkpoint_event.get("seq") == 1,
            "in-progress checkpoint event identity/sequence changed after "
            "reopen",
        )
        checkpoint_payload = checkpoint_event.get("payload")
        _check(
            isinstance(checkpoint_payload, dict)
            and checkpoint_payload.get("child_id") == CHILD_ID
            and checkpoint_payload.get("book_id") == BOOK_ID
            and checkpoint_payload.get("edition_id") == EDITION_ID
            and checkpoint_payload.get("session_id") == SESSION_ID,
            "in-progress checkpoint event payload was not preserved",
        )
        finished_event = events_by_id[FINISHED_EVENT_ID]
        finished_payload = finished_event.get("payload")
        _check(
            finished_event.get("session_id") == FINISHED_SESSION_ID
            and finished_event.get("seq") == 2
            and isinstance(finished_payload, dict)
            and finished_payload.get("finished") is True
            and finished_payload.get("session_id") == FINISHED_SESSION_ID
            and finished_payload.get("child_id") == FINISHED_CHILD_ID
            and finished_payload.get("book_id") == FINISHED_BOOK_ID
            and finished_payload.get("edition_id") == FINISHED_EDITION_ID,
            "finished-session marker event was not preserved for the separate "
            "finished session",
        )

        # Only the original in-progress session/checkpoint is reopened and
        # resumed.  The separate finished session is verified solely through
        # its persisted marker event/checkpoint and is never opened or played.
        wavs, pcm = _generated_wavs()
        sink = FakeSink()
        event_numbers = itertools.count(1)
        sequence_numbers = itertools.count(1)
        session = ReadingResumeSession(
            SEGMENT_IDS,
            wavs,
            sink,
            child_id=CHILD_ID,
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            session_id=VERIFY_SESSION_ID,
            progress_store=store,
            event_id_provider=lambda: (
                f"r1503-verify-event-{next(event_numbers)}"
            ),
            sequence_provider=lambda: next(sequence_numbers),
            chunk_frames=CHUNK_FRAMES,
        )
        try:
            _check(
                session.awaiting_choice,
                "reopened session did not wait for a resume choice",
            )
            _check(
                session.can_continue,
                "reopened session rejected the stored checkpoint",
            )
            _check(
                session.navigation is None and session.player is None,
                "navigation/player was created before the resume choice",
            )
            _check(
                not sink.chunks,
                "audio was emitted before the resume choice",
            )
            _check(
                session.elapsed_seconds == 0.0
                and session.total_elapsed_seconds == 0.0,
                "reopened session reported duration before playing",
            )
            _check(
                session.saved_checkpoint == expected_checkpoint,
                "session saw a checkpoint different from the stored one",
            )
            pending_open = store.pending_events()
            _check(
                len(pending_open) == pending_count_before
                and pending_open == pending_before,
                "session open changed pending event count or contents",
            )
            _check(
                store.get_checkpoint(CHILD_ID, BOOK_ID, EDITION_ID)
                == checkpoint_before,
                "session open changed the in-progress checkpoint",
            )
            _check(
                store.get_checkpoint(
                    FINISHED_CHILD_ID,
                    FINISHED_BOOK_ID,
                    FINISHED_EDITION_ID,
                )
                == finished_checkpoint_before,
                "session open changed the finished-session checkpoint",
            )

            navigation = session.continue_reading()
            _check(
                session.navigation is navigation and session.choice == "continue",
                "continue_reading did not select continue",
            )
            _check(
                session.current_segment_id == LATER_SEGMENT_ID,
                f"resumed segment {session.current_segment_id!r} != "
                f"{LATER_SEGMENT_ID!r}",
            )
            _check(
                session.current_index == SEGMENT_IDS.index(LATER_SEGMENT_ID),
                "resumed segment index does not match the later segment",
            )
            _check(
                session.position_frames == CHECKPOINT_OFFSET_FRAMES,
                f"resumed frame offset {session.position_frames} != "
                f"{CHECKPOINT_OFFSET_FRAMES}",
            )
            _check(
                session.offset_ms == CHECKPOINT_OFFSET_MS,
                f"resumed offset {session.offset_ms}ms != "
                f"{CHECKPOINT_OFFSET_MS}ms",
            )
            _check(
                session.player.start_offset_frames
                == CHECKPOINT_OFFSET_FRAMES,
                "player did not start at the exact saved frame offset",
            )
            _check(
                not sink.chunks,
                "audio was emitted merely by resuming/opening the session",
            )
            _check(
                session.elapsed_seconds == 0.0
                and session.total_elapsed_seconds == 0.0,
                "resume carried duration from before the checkpoint or from "
                "the separate finished session",
            )

            emitted_total = 0
            for _ in range(100000):
                emitted = session.step()
                if emitted == 0:
                    break
                emitted_total += emitted
            else:  # pragma: no cover - guard against a runaway player
                raise HarnessError("resumed playback did not stop")

            expected_tail_frames = (
                FRAMES_PER_SEGMENT - CHECKPOINT_OFFSET_FRAMES
            )
            _check(
                emitted_total == expected_tail_frames,
                f"emitted {emitted_total} frames, expected "
                f"{expected_tail_frames} remaining frames",
            )
            _check(session.is_finished, "resumed playback did not finish")
            _check(
                session.played_frames == expected_tail_frames,
                "played frame count does not match the resumed tail",
            )
            _check(
                session.position_frames == FRAMES_PER_SEGMENT,
                "playback did not end at the end of the saved segment",
            )
            expected_tail = pcm[LATER_SEGMENT_ID][
                CHECKPOINT_OFFSET_FRAMES * BYTES_PER_FRAME :
            ]
            _check(
                sink.data == expected_tail,
                "fake sink audio does not match the exact resumed tail",
            )
            expected_seconds = expected_tail_frames / FRAME_RATE
            _check(
                abs(session.elapsed_seconds - expected_seconds) < 1e-9
                and abs(session.total_elapsed_seconds - expected_seconds)
                < 1e-9,
                "elapsed duration includes audio from before the checkpoint "
                "or from the separate finished session",
            )
            _check(
                abs(
                    session.duration_seconds
                    - FRAMES_PER_SEGMENT / FRAME_RATE
                )
                < 1e-9,
                "resumed segment duration is wrong",
            )
        finally:
            session.close()

        # Reopening and resuming must not persist any new event or move the
        # in-progress checkpoint (verification never calls finish()).
        pending_after = store.pending_events()
        checkpoint_after = store.get_checkpoint(
            CHILD_ID, BOOK_ID, EDITION_ID
        )
        finished_checkpoint_after = store.get_checkpoint(
            FINISHED_CHILD_ID, FINISHED_BOOK_ID, FINISHED_EDITION_ID
        )
        _check(
            len(pending_after) == pending_count_before
            and pending_after == pending_before,
            "reopen/resume changed the pending event count or contents",
        )
        _check(
            checkpoint_after == checkpoint_before,
            "reopen/resume modified the in-progress checkpoint",
        )
        _check(
            finished_checkpoint_after == finished_checkpoint_before,
            "reopen/resume modified the finished-session checkpoint",
        )
    finally:
        store.close()

    print("PASS", flush=True)
    return 0


def _resolve_paths(args: argparse.Namespace) -> tuple[Path, Path]:
    if args.db is not None and args.db_option is not None:
        _check(
            _same_path(args.db, args.db_option),
            "conflicting DB paths supplied",
        )
    db_path: Optional[Path] = (
        args.db if args.db is not None else args.db_option
    )
    if db_path is None:
        raise HarnessError("a DB path is required")

    if args.boot_id_file is not None and args.boot_id_file_option is not None:
        _check(
            _same_path(args.boot_id_file, args.boot_id_file_option),
            "conflicting boot_id file paths supplied",
        )
    boot_id_file: Optional[Path] = (
        args.boot_id_file
        if args.boot_id_file is not None
        else args.boot_id_file_option
    )
    if boot_id_file is None:
        boot_id_file = default_boot_id_file(db_path)
    _check(
        not _same_path(db_path, boot_id_file),
        "DB path and boot_id file must be separate files",
    )
    return db_path, boot_id_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="power_resume.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Controlled R15-03 SQLite/ReadingResumeSession power-cycle "
            "harness.\n"
            "No automatic reboot, power-off, hardware, network, or git "
            "operation is performed."
        ),
        epilog=(
            "examples:\n"
            "  python tests/hardware/power_resume.py prepare /tmp/r1503.sqlite\n"
            "  python tests/hardware/power_resume.py verify  /tmp/r1503.sqlite\n"
            "\n"
            "  prepare DB [BOOT_ID_FILE]  create fresh DB with in-progress\n"
            "                             checkpoint at seg-3/250ms + checkpoint\n"
            "                             event seq 1 and a separate finished-\n"
            "                             session marker event seq 2 under a\n"
            "                             separate child/book/edition checkpoint,\n"
            "                             durably record boot_id, print READY, wait\n"
            "  verify  DB [BOOT_ID_FILE]  require changed boot_id, validate both\n"
            "                             checkpoints and unchanged pending\n"
            "                             events, reopen/resume only the original\n"
            "                             in-progress session with generated WAV\n"
            "                             and fake sink, print PASS or exit nonzero\n"
            "\n"
            "Limitation: no finished-session domain API exists, so the finished\n"
            "marker is persisted as a committed event for a separate finished\n"
            "session/checkpoint while the original session remains in progress.\n"
            "\n"
            "BOOT_ID_FILE defaults to <DB>.boot_id (separate from DB).\n"
            "Linux boot_id is read from /proc/sys/kernel/random/boot_id and is\n"
            f"mandatory; {BOOT_ID_ENV} is never used on Linux. On non-Linux test\n"
            f"hosts only, {BOOT_ID_ENV} can supply a simulated boot_id when\n"
            "/proc is unavailable.\n"
            "Stop prepare externally (interrupt/power loss) after READY."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("prepare", "create DB and wait for external power loss"),
        ("verify", "verify persistence after a changed boot_id"),
    ):
        sub = subparsers.add_parser(
            name,
            help=help_text,
            description=help_text,
        )
        sub.add_argument(
            "db",
            nargs="?",
            type=Path,
            help="path to the SQLite database",
        )
        sub.add_argument(
            "boot_id_file",
            nargs="?",
            type=Path,
            help="separate boot_id file (default: <DB>.boot_id)",
        )
        sub.add_argument(
            "--db",
            dest="db_option",
            type=Path,
            default=None,
            help="alternative form of the DB path",
        )
        sub.add_argument(
            "--boot-id-file",
            dest="boot_id_file_option",
            type=Path,
            default=None,
            help="alternative form of the boot_id file path",
        )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        db_path, boot_id_file = _resolve_paths(args)
        if args.command == "prepare":
            return _prepare_database(db_path, boot_id_file)
        if args.command == "verify":
            return _verify_database(db_path, boot_id_file)
        raise HarnessError(f"unknown command: {args.command!r}")
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
