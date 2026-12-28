"""DEV-01: offline reading entry point built on the installed-pack library.

``OfflineReader`` opens one explicitly selected, already installed StoryPack
revision through :class:`PackInstaller` with ``verify=True``.  Segment audio is
cut frame-accurately from the manifest's uncompressed PCM WAV assets using each
segment's ``audio.asset``, ``audio.startMs`` and ``audio.endMs``.  The resulting
per-segment WAV bytes are handed to :class:`ReadingResumeSession`, which in turn
reuses :class:`ProgressStore` and :class:`NavigationController` for resume
choices, button handling, and checkpoint/event persistence.

The module uses only Python's standard library.  It performs no network,
hardware, audio-device, or wall-clock dependent work; all PCM output goes to
the injected sink.  A small command-line front end is available with::

    python -m device.reader.session.offline_reader --help
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import uuid
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from ..adapters.buttons import ButtonEvent
from ..dialogue.followup import DEFAULT_TIMEOUT as INTERACTIVE_ROUND_TIMEOUT
from ..dialogue.followup import ReviewedBranch
from ..dialogue.interactive_round import (
    InteractiveRound,
    InteractiveRoundResult,
    InteractiveRoundState,
    InteractiveRoundStateError,
    InvalidMainQuestionError,
)
from ..dialogue.scheduled_questions import (
    BoundaryEvent,
    ScheduledQuestions,
)
from ..library.installer import PackInstaller
from ..player.navigation import NavigationController
from ..player.playback import DEFAULT_CHUNK_FRAMES
from ..storage.progress import ProgressStore
from .reading_facts import ReadingFacts
from .resume import (
    CHOICE_CONTINUE,
    CHOICE_START_OVER,
    InvalidResumeCheckpointError,
    ReadingResumeSession,
    SessionStateError,
)

__all__ = [
    "CHOICE_CONTINUE",
    "CHOICE_START_OVER",
    "CorruptPackError",
    "InteractiveRoundResult",
    "InteractiveRoundState",
    "InteractiveRoundStateError",
    "InvalidAudioError",
    "InvalidPackError",
    "InvalidResumeCheckpointError",
    "InvalidSegmentError",
    "NoActiveQuestionError",
    "OfflinePackError",
    "OfflinePackNotFoundError",
    "OfflineReader",
    "OfflineReaderError",
    "PackLoadError",
    "PackNotFoundError",
    "UnsupportedAudioError",
    "main",
    "ms_to_frames",
]


class OfflineReaderError(Exception):
    """Base error raised by the offline reader front end."""


class OfflinePackError(OfflineReaderError):
    """Base error for missing, invalid, or corrupt installed packs."""


class OfflinePackNotFoundError(OfflinePackError, LookupError):
    """Raised when the requested installed pack revision cannot be verified."""


class CorruptPackError(OfflinePackError):
    """Raised when installed pack content cannot be read or is inconsistent."""


class InvalidSegmentError(OfflineReaderError, ValueError):
    """Raised for an invalid manifest segment or out-of-range audio interval."""


class UnsupportedAudioError(OfflineReaderError, ValueError):
    """Raised when an asset is not a supported uncompressed PCM WAV."""


# Convenient aliases used by callers/tests with alternative naming.
PackNotFoundError = OfflinePackNotFoundError
PackLoadError = OfflinePackError
InvalidPackError = CorruptPackError
InvalidAudioError = UnsupportedAudioError


class NoActiveQuestionError(SessionStateError, InvalidMainQuestionError):
    """Raised when an interactive round is requested without an active question."""


_UNSET = object()


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_nonempty_string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _require_path(value: object, name: str) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise TypeError(f"{name} must be a string or path-like object")
    raw = os.fspath(value)
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{name} must be a non-empty filesystem path")
    return Path(raw)


def ms_to_frames(ms: int, frame_rate: int) -> int:
    """Convert milliseconds to an absolute PCM frame index.

    The conversion matches :mod:`device.reader.session.resume`'s millisecond to
    frame rule (``round(ms * frame_rate / 1000)``) so a saved checkpoint offset
    maps back onto the same source frame.
    """
    if not _is_int(ms) or ms < 0:
        raise ValueError("ms must be a non-negative integer")
    if not _is_int(frame_rate) or frame_rate <= 0:
        raise ValueError("frame_rate must be a positive integer")
    return round(ms * frame_rate / 1000)


@dataclass(frozen=True)
class _WavInfo:
    channels: int
    sample_width: int
    frame_rate: int
    total_frames: int
    pcm: bytes

    @property
    def frame_size(self) -> int:
        return self.channels * self.sample_width


def _decode_pcm_wav(data: bytes, label: str) -> _WavInfo:
    """Validate an uncompressed PCM WAV and decode it without losing frames."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise UnsupportedAudioError(f"{label}: WAV data must be bytes")
    data = bytes(data)
    if not data:
        raise UnsupportedAudioError(f"{label}: WAV data is empty")

    try:
        with wave.open(io.BytesIO(data), "rb") as wav_file:
            if wav_file.getcomptype() != "NONE":
                raise UnsupportedAudioError(
                    f"{label}: unsupported WAV compression "
                    f"{wav_file.getcomptype()!r}; uncompressed PCM is required"
                )
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            frame_rate = wav_file.getframerate()
            total_frames = wav_file.getnframes()
            if channels <= 0 or sample_width <= 0 or frame_rate <= 0:
                raise UnsupportedAudioError(
                    f"{label}: WAV header must have positive channels, "
                    "sample width, and frame rate"
                )
            if sample_width not in (1, 2, 3, 4):
                raise UnsupportedAudioError(
                    f"{label}: unsupported PCM sample width {sample_width} bytes"
                )
            if total_frames <= 0:
                raise UnsupportedAudioError(
                    f"{label}: WAV contains no PCM audio frames"
                )
            expected_bytes = total_frames * channels * sample_width
            pcm = wav_file.readframes(total_frames)
    except UnsupportedAudioError:
        raise
    except (wave.Error, EOFError, OSError, OverflowError, ValueError) as exc:
        raise UnsupportedAudioError(
            f"{label}: not a valid uncompressed PCM WAV: {exc}"
        ) from exc

    if len(pcm) != expected_bytes:
        raise UnsupportedAudioError(
            f"{label}: WAV PCM data is truncated: header declares "
            f"{expected_bytes} bytes but {len(pcm)} bytes are available"
        )
    return _WavInfo(
        channels=channels,
        sample_width=sample_width,
        frame_rate=frame_rate,
        total_frames=total_frames,
        pcm=pcm,
    )


def _slice_pcm_wav(info: _WavInfo, start_frame: int, end_frame: int) -> bytes:
    """Return a standalone PCM WAV containing exactly frames [start, end)."""
    frame_size = info.frame_size
    pcm = info.pcm[start_frame * frame_size : end_frame * frame_size]
    output = io.BytesIO()
    with wave.open(output, "wb") as wav_file:
        wav_file.setnchannels(info.channels)
        wav_file.setsampwidth(info.sample_width)
        wav_file.setframerate(info.frame_rate)
        wav_file.writeframes(pcm)
    return output.getvalue()


def _safe_pack_asset(root: Path, relative_path: str) -> Path:
    try:
        root_resolved = root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise CorruptPackError(f"pack root cannot be resolved: {exc}") from exc
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise InvalidSegmentError("segment audio.asset must be a non-empty string")
    parts = relative_path.split("/")
    if (
        relative_path.startswith("/")
        or relative_path.endswith("/")
        or any(part in ("", ".", "..") for part in parts)
        or "\\" in relative_path
    ):
        raise InvalidSegmentError(
            f"unsafe segment audio asset path: {relative_path!r}"
        )
    candidate = root_resolved.joinpath(*parts)
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise CorruptPackError(
            f"audio asset {relative_path!r} cannot be resolved: {exc}"
        ) from exc
    if not resolved.is_relative_to(root_resolved):
        raise CorruptPackError(
            f"audio asset {relative_path!r} escapes the pack root"
        )
    if not resolved.is_file():
        raise CorruptPackError(
            f"audio asset {relative_path!r} is not a regular file"
        )
    return resolved


def _load_verified_pack(
    installer: PackInstaller,
    book_id: str,
    edition_id: str,
    pack_revision: int,
):
    try:
        pack = installer.get_installed(
            book_id, edition_id, pack_revision, verify=True
        )
    except Exception as exc:
        raise CorruptPackError(
            f"installed pack {book_id!r}/{edition_id!r} revision "
            f"{pack_revision} could not be verified: {exc}"
        ) from exc
    if pack is None:
        raise OfflinePackNotFoundError(
            f"installed pack {book_id!r}/{edition_id!r} revision "
            f"{pack_revision} is missing or failed verify=True validation"
        )
    if (
        pack.book_id != book_id
        or pack.edition_id != edition_id
        or pack.pack_revision != pack_revision
    ):
        raise CorruptPackError(
            "verified pack identity does not match the requested pack"
        )
    return pack


def _prepare_segments(pack) -> tuple[tuple[str, ...], dict[str, bytes]]:
    """Validate manifest segments and build exact frame-sliced WAV bytes."""
    manifest = pack.manifest
    if not isinstance(manifest, Mapping):
        raise CorruptPackError("installed pack manifest is not an object")
    segments = manifest.get("segments")
    assets = manifest.get("assets")
    if not isinstance(segments, list) or not segments:
        raise CorruptPackError("installed pack manifest has no segments")
    if not isinstance(assets, list):
        raise CorruptPackError("installed pack manifest has no assets list")

    asset_duration_ms: dict[str, int] = {}
    for asset in assets:
        if not isinstance(asset, Mapping):
            raise CorruptPackError("installed pack asset entry is not an object")
        path = asset.get("path")
        if isinstance(path, str):
            duration_ms = asset.get("durationMs")
            if _is_int(duration_ms):
                asset_duration_ms[path] = duration_ms

    root = Path(pack.root)
    wav_cache: dict[str, _WavInfo] = {}
    segment_ids: list[str] = []
    seen_ids: set[str] = set()
    sliced: dict[str, bytes] = {}

    for index, segment in enumerate(segments):
        label = f"segments[{index}]"
        if not isinstance(segment, Mapping):
            raise CorruptPackError(f"{label}: expected an object")
        segment_id = segment.get("segmentId")
        if not isinstance(segment_id, str) or not segment_id.strip():
            raise InvalidSegmentError(
                f"{label}.segmentId must be a non-empty string"
            )
        if segment_id in seen_ids:
            raise InvalidSegmentError(
                f"{label}.segmentId: duplicate segment id {segment_id!r}"
            )
        seen_ids.add(segment_id)

        audio = segment.get("audio")
        if not isinstance(audio, Mapping):
            raise InvalidSegmentError(f"{label}.audio: expected an object")
        asset_path = audio.get("asset")
        if not isinstance(asset_path, str) or not asset_path.strip():
            raise InvalidSegmentError(
                f"{label}.audio.asset must be a non-empty string"
            )
        start_ms = audio.get("startMs")
        end_ms = audio.get("endMs")
        if not _is_int(start_ms) or start_ms < 0:
            raise InvalidSegmentError(
                f"{label}.audio.startMs must be a non-negative integer"
            )
        if not _is_int(end_ms) or end_ms < 0:
            raise InvalidSegmentError(
                f"{label}.audio.endMs must be a non-negative integer"
            )
        if end_ms <= start_ms:
            raise InvalidSegmentError(
                f"{label}.audio.endMs must be greater than startMs"
            )
        declared_duration = asset_duration_ms.get(asset_path)
        if declared_duration is not None and end_ms > declared_duration:
            raise InvalidSegmentError(
                f"{label}.audio.endMs {end_ms} exceeds declared durationMs "
                f"{declared_duration} for asset {asset_path!r}"
            )

        info = wav_cache.get(asset_path)
        if info is None:
            asset_file = _safe_pack_asset(root, asset_path)
            try:
                raw = asset_file.read_bytes()
            except OSError as exc:
                raise CorruptPackError(
                    f"cannot read audio asset {asset_path!r}: {exc}"
                ) from exc
            info = _decode_pcm_wav(raw, asset_path)
            wav_cache[asset_path] = info

        start_frame = ms_to_frames(start_ms, info.frame_rate)
        end_frame = ms_to_frames(end_ms, info.frame_rate)
        if (
            start_frame < 0
            or end_frame > info.total_frames
            or end_frame <= start_frame
        ):
            duration_ms = round(info.total_frames * 1000 / info.frame_rate)
            raise InvalidSegmentError(
                f"{label}.audio interval [{start_ms}, {end_ms}) ms maps to "
                f"frames [{start_frame}, {end_frame}) outside asset "
                f"{asset_path!r} with {info.total_frames} frames "
                f"(~{duration_ms} ms)"
            )

        segment_ids.append(segment_id)
        sliced[segment_id] = _slice_pcm_wav(info, start_frame, end_frame)

    if not segment_ids:
        raise CorruptPackError("installed pack manifest has no usable segments")
    return tuple(segment_ids), sliced


_SHORT_BUTTON_KINDS = frozenset(
    {
        "short",
        "short_press",
        "shortpress",
        "short_click",
        "shortclick",
        "single",
        "single_press",
        "click",
        "tap",
    }
)
_BUTTON_KEY_FIELDS = ("key", "button", "name", "control", "id", "code", "label")
_BUTTON_KIND_FIELDS = (
    "kind",
    "action",
    "press",
    "press_type",
    "press_kind",
    "type",
    "event_type",
)


def _normalise_button_token(value: object) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return None
    token = str(value).strip().lower()
    if not token:
        return None
    return token.replace("-", "_").replace(" ", "_")


def _button_event_key_kind(event: object) -> tuple[Optional[str], Optional[str]]:
    if isinstance(event, ButtonEvent):
        return (
            _normalise_button_token(event.key),
            _normalise_button_token(event.kind),
        )

    def read(names: tuple[str, ...]) -> object:
        if isinstance(event, Mapping):
            for name in names:
                try:
                    if name in event:
                        return event[name]
                except Exception:
                    return None
            return None
        for name in names:
            try:
                if hasattr(event, name):
                    return getattr(event, name)
            except Exception:
                return None
        return None

    return (
        _normalise_button_token(read(_BUTTON_KEY_FIELDS)),
        _normalise_button_token(read(_BUTTON_KIND_FIELDS)),
    )


def _has_published_questions(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, Mapping):
        return bool(value)
    if isinstance(value, (str, bytes, bytearray)):
        return True
    try:
        return len(value) > 0  # type: ignore[arg-type]
    except (TypeError, AttributeError):
        return True


class _ScheduledQuestionReaderAdapter:
    """Playback surface exposed to :class:`ScheduledQuestions`.

    The adapter preserves the real session's playing/paused state while
    treating a completed segment as resumable at the paragraph boundary.  It
    keeps the question-induced pause separate from the session's own pause
    flag so skipping a question restores exactly the previous state.
    """

    def __init__(self, reader: "OfflineReader") -> None:
        self._reader = reader
        self._question_pause = False

    def reset(self) -> None:
        self._question_pause = False

    @property
    def is_playing(self) -> bool:
        if self._question_pause:
            return False
        session = self._reader._session
        if session.is_playing:
            return True
        scheduler = self._reader._scheduler
        if scheduler is not None and scheduler.is_question_active:
            return False
        if (
            not session.is_exited
            and session.navigation is not None
            and session.current_segment_id is not None
            and session.is_finished
        ):
            return True
        return False

    @property
    def is_paused(self) -> bool:
        if self._question_pause:
            return True
        return self._reader._session.is_paused

    def pause(self) -> bool:
        self._question_pause = True
        session = self._reader._session
        if session.is_playing:
            session.pause()
        elif session.navigation is not None:
            session.navigation.suspend_output()
        return True

    def resume(self) -> bool:
        self._question_pause = False
        session = self._reader._session
        if session.is_paused:
            session.resume()
        return True


class OfflineReader:
    """Offline reading facade for one verified installed pack revision.

    Parameters are usable by keyword (common aliases such as ``library``,
    ``revision``, ``child``, ``db_path`` and ``pcm_sink`` are accepted).
    ``child_id``, ``session_id``, event id / sequence providers and the PCM
    ``sink`` are injected unchanged into :class:`ReadingResumeSession`.
    """

    def __init__(
        self,
        library_root: object = None,
        book_id: object = None,
        edition_id: object = None,
        pack_revision: object = None,
        child_id: object = None,
        session_id: object = None,
        sqlite_path: object = None,
        sink: object = None,
        *,
        progress_store: object = None,
        event_id_provider: object = None,
        sequence_provider: object = None,
        installer: object = None,
        navigation_factory: object = None,
        speak: object = None,
        published_questions: object = None,
        version: object = None,
        selected_segment_ids: object = (),
        chunk_frames: int = DEFAULT_CHUNK_FRAMES,
        **aliases: Any,
    ) -> None:
        alias_values = {
            "library": "library_root",
            "library_path": "library_root",
            "pack_root": "library_root",
            "root": "library_root",
            "book": "book_id",
            "bookId": "book_id",
            "edition": "edition_id",
            "editionId": "edition_id",
            "revision": "pack_revision",
            "rev": "pack_revision",
            "packRevision": "pack_revision",
            "child": "child_id",
            "childId": "child_id",
            "session": "session_id",
            "sessionId": "session_id",
            "sqlite": "sqlite_path",
            "db": "sqlite_path",
            "db_path": "sqlite_path",
            "database": "sqlite_path",
            "progress_db": "sqlite_path",
            "progress_path": "sqlite_path",
            "progress_db_path": "sqlite_path",
            "store_path": "sqlite_path",
            "store": "progress_store",
            "progress": "progress_store",
            "pcm_sink": "sink",
            "output": "sink",
            "out": "sink",
            "event_id_factory": "event_id_provider",
            "event_id": "event_id_provider",
            "id_provider": "event_id_provider",
            "next_event_id": "event_id_provider",
            "event_id_source": "event_id_provider",
            "event_id_generator": "event_id_provider",
            "seq_provider": "sequence_provider",
            "sequence_factory": "sequence_provider",
            "next_sequence": "sequence_provider",
            "next_seq": "sequence_provider",
            "sequence": "sequence_provider",
            "seq": "sequence_provider",
            "sequence_source": "sequence_provider",
            "sequence_generator": "sequence_provider",
            "pack_installer": "installer",
            "speak_callback": "speak",
            "question_speak": "speak",
            "tts": "speak",
            "questions": "published_questions",
            "published": "published_questions",
            "published_question": "published_questions",
            "scheduled_questions": "published_questions",
            "question_payloads": "published_questions",
            "scheduled_question_payloads": "published_questions",
            "question_records": "published_questions",
            "pack_version": "version",
        }
        explicit = {
            "library_root": library_root,
            "book_id": book_id,
            "edition_id": edition_id,
            "pack_revision": pack_revision,
            "child_id": child_id,
            "session_id": session_id,
            "sqlite_path": sqlite_path,
            "sink": sink,
            "progress_store": progress_store,
            "event_id_provider": event_id_provider,
            "sequence_provider": sequence_provider,
            "installer": installer,
            "navigation_factory": navigation_factory,
            "speak": speak,
            "published_questions": published_questions,
            "version": version,
            "chunk_frames": chunk_frames,
        }
        unknown = set(aliases) - set(alias_values)
        if unknown:
            names = ", ".join(sorted(unknown))
            raise TypeError(
                f"OfflineReader() got unexpected keyword argument(s): {names}"
            )
        for alias, target in alias_values.items():
            if alias not in aliases:
                continue
            value = aliases[alias]
            if value is None:
                continue
            current = explicit[target]
            if current is None:
                explicit[target] = value
            elif current is not value:
                # Allow equal scalar aliases; reject genuinely conflicting ones.
                if current != value:
                    raise ValueError(
                        f"conflicting arguments for {target}: "
                        f"{current!r} and {value!r}"
                    )

        library_root = explicit["library_root"]
        book_id = explicit["book_id"]
        edition_id = explicit["edition_id"]
        pack_revision = explicit["pack_revision"]
        child_id = explicit["child_id"]
        session_id = explicit["session_id"]
        sqlite_path = explicit["sqlite_path"]
        sink = explicit["sink"]
        progress_store = explicit["progress_store"]
        event_id_provider = explicit["event_id_provider"]
        sequence_provider = explicit["sequence_provider"]
        installer = explicit["installer"]
        navigation_factory = explicit["navigation_factory"]
        speak = explicit["speak"]
        published_questions = explicit["published_questions"]
        version = explicit["version"]
        chunk_frames = explicit["chunk_frames"]

        if library_root is None:
            raise ValueError("library_root is required")
        self._library_root = _require_path(library_root, "library_root")
        self._book_id = _require_nonempty_string(book_id, "book_id")
        self._edition_id = _require_nonempty_string(edition_id, "edition_id")
        if not _is_int(pack_revision) or pack_revision < 1:
            raise ValueError("pack_revision must be a positive integer")
        self._pack_revision = pack_revision
        if version is None:
            question_version = str(pack_revision)
        elif isinstance(version, str):
            if not version.strip():
                raise ValueError("version must be a non-empty string")
            question_version = version
        elif _is_int(version):
            question_version = str(version)
        else:
            raise TypeError("version must be a non-empty string or integer")
        self._version = question_version
        if speak is not None and not callable(speak):
            raise TypeError("speak must be callable or None")
        self._child_id = _require_nonempty_string(child_id, "child_id")
        self._session_id = _require_nonempty_string(session_id, "session_id")
        if sink is None:
            raise ValueError("a PCM sink is required")
        if not callable(sink) and not callable(getattr(sink, "write", None)):
            raise TypeError(
                "sink must be callable or expose a callable write(pcm) method"
            )
        self._sink = sink
        self._chunk_frames = chunk_frames
        self._navigation_factory = navigation_factory
        self._closed = False

        if installer is None:
            installer = PackInstaller(self._library_root)
        elif not callable(getattr(installer, "get_installed", None)):
            raise TypeError("installer must expose get_installed()")
        self._installer = installer

        self._pack = _load_verified_pack(
            self._installer,
            self._book_id,
            self._edition_id,
            self._pack_revision,
        )
        self._manifest = self._pack.manifest
        self._segment_ids, self._segment_wavs = _prepare_segments(self._pack)
        if selected_segment_ids:
            if (not isinstance(selected_segment_ids, (tuple, list)) or
                    not all(isinstance(s, str) for s in selected_segment_ids) or
                    len(set(selected_segment_ids)) != len(selected_segment_ids) or
                    any(s not in self._segment_ids for s in selected_segment_ids)):
                raise ValueError("invalid selected segments")
            self._segment_ids = tuple(s for s in self._segment_ids if s in selected_segment_ids)
            self._segment_wavs = {s: self._segment_wavs[s] for s in self._segment_ids}

        if progress_store is None:
            if sqlite_path is None:
                sqlite_path = self._library_root / "progress.sqlite3"
            self._store_path: Optional[Path] = _require_path(
                sqlite_path, "sqlite_path"
            )
            self._store = ProgressStore(self._store_path)
            self._owns_store = True
        else:
            if not callable(getattr(progress_store, "save", None)) or not callable(
                getattr(progress_store, "get_checkpoint", None)
            ):
                raise TypeError(
                    "progress_store must expose get_checkpoint() and save()"
                )
            self._store_path = (
                _require_path(sqlite_path, "sqlite_path")
                if sqlite_path is not None
                else None
            )
            self._store = progress_store
            self._owns_store = False

        self._event_id_provider = event_id_provider
        self._sequence_provider = sequence_provider
        self._speak = speak
        self._published_questions: list[Any] = []
        self._scheduler: Optional[ScheduledQuestions] = None
        self._scheduler_adapter: Optional[_ScheduledQuestionReaderAdapter] = None
        self._interactive_round: Optional[InteractiveRound] = None
        self._boundary_dispatched: set[tuple[str, str]] = set()
        self._facts = ReadingFacts()
        self._session = self._build_session(self._child_id, self._session_id)
        if speak is not None or _has_published_questions(published_questions):
            try:
                scheduler = self._ensure_scheduler()
                if published_questions is not None:
                    added = scheduler.receive_published(published_questions)
                    self._published_questions.extend(added)
            except BaseException:
                self._cleanup_failed_scheduler_init()
                raise

    # ------------------------------------------------------------------
    # Construction helpers and identity management
    # ------------------------------------------------------------------
    def _build_session(self, child_id: str, session_id: str) -> ReadingResumeSession:
        event_id_provider = self._event_id_provider
        sequence_provider = self._sequence_provider
        if event_id_provider is None:
            event_id_provider = lambda: uuid.uuid4().hex
        if sequence_provider is None:
            counter = [0]

            def next_sequence() -> int:
                counter[0] += 1
                return counter[0]

            sequence_provider = next_sequence

        kwargs: dict[str, Any] = {
            "segment_ids": self._segment_ids,
            "wav_sources": dict(self._segment_wavs),
            "sink": self._sink,
            "child_id": child_id,
            "book_id": self._book_id,
            "edition_id": self._edition_id,
            "session_id": session_id,
            "progress_store": self._store,
            "event_id_provider": event_id_provider,
            "sequence_provider": sequence_provider,
            "chunk_frames": self._chunk_frames,
        }
        if self._navigation_factory is not None:
            kwargs["navigation_factory"] = self._navigation_factory
        return ReadingResumeSession(**kwargs)

    # ------------------------------------------------------------------
    # Scheduled question integration (DEV-02)
    # ------------------------------------------------------------------
    def _ensure_scheduler(self) -> ScheduledQuestions:
        if self._scheduler is not None:
            return self._scheduler
        adapter = _ScheduledQuestionReaderAdapter(self)
        scheduler = ScheduledQuestions(reader=adapter, speak=self._speak)
        scheduler.open_book(
            self._book_id,
            self._edition_id,
            self._version,
            self._segment_ids,
            session_token=self._session_id,
        )
        self._scheduler_adapter = adapter
        self._scheduler = scheduler
        return scheduler

    def _cleanup_failed_scheduler_init(self) -> None:
        scheduler = self._scheduler
        adapter = self._scheduler_adapter
        self._scheduler = None
        self._scheduler_adapter = None
        if adapter is not None:
            adapter.reset()
        if scheduler is not None:
            try:
                scheduler.exit_reading()
            except Exception:
                pass
        try:
            self._session.close()
        finally:
            if self._owns_store:
                try:
                    self._store.close()
                except Exception:
                    pass
            self._closed = True

    def _rebind_scheduler(self) -> None:
        if self._interactive_round is not None:
            self._invalidate_interactive_round("switch_book")
        scheduler = self._scheduler
        if scheduler is None:
            return
        adapter = self._scheduler_adapter
        if adapter is not None:
            adapter.reset()
        scheduler.open_book(
            self._book_id,
            self._edition_id,
            self._version,
            self._segment_ids,
            session_token=self._session_id,
        )
        if self._published_questions:
            scheduler.receive_published(list(self._published_questions))

    def _exit_scheduled_questions(self) -> None:
        if self._interactive_round is not None:
            self._invalidate_interactive_round("exit")
        scheduler = self._scheduler
        adapter = self._scheduler_adapter
        if scheduler is not None:
            scheduler.exit_reading()
        if adapter is not None:
            adapter.reset()

    # ------------------------------------------------------------------
    # Interactive round integration (DEV-04)
    # ------------------------------------------------------------------
    def _invalidate_interactive_round(self, action: str) -> bool:
        round_ = self._interactive_round
        if round_ is None:
            return False
        self._interactive_round = None
        if action == "switch_person":
            round_.switch_person()
        elif action == "switch_book":
            round_.switch_book()
        elif action == "exit":
            round_.exit()
        elif action == "cancel":
            round_.cancel()
        else:
            round_.invalidate(action)
        return True

    def _restore_interactive_body(
        self,
        round_: Optional[InteractiveRound],
        question: Any,
        child_id: str,
        session_id: str,
        session_obj: ReadingResumeSession,
    ) -> None:
        if round_ is not None and self._interactive_round is round_:
            self._interactive_round = None
        elif (
            round_ is not None
            and self._interactive_round is not None
            and self._interactive_round is not round_
        ):
            return
        if self._closed:
            return
        if (
            self._child_id != child_id
            or self._session_id != session_id
            or self._session is not session_obj
            or self._session.is_exited
        ):
            return
        scheduler = self._scheduler
        if scheduler is None or scheduler.active_question is not question:
            return
        scheduler.skip()

    async def answer_active_question(
        self,
        recognized_text: Any = _UNSET,
        request: Any = _UNSET,
        local_branch: Any = _UNSET,
        allowed_references: Any = _UNSET,
        play: Any = _UNSET,
        *,
        timeout: Any = _UNSET,
        **aliases: Any,
    ) -> InteractiveRoundResult:
        """Run one interactive round for the active published main question.

        The round is bound to the reader's current book edition, session id and
        question draft token.  Successful and timeout-fallback branches are
        played to completion before the paused body is restored and reading can
        continue.  Skipping cancels the in-flight request immediately without
        playing; switching child, finishing or closing invalidates the round
        without restoring the old session.
        """
        alias_map = {
            "recognized": "recognized_text",
            "recognizedText": "recognized_text",
            "text": "recognized_text",
            "answer_text": "recognized_text",
            "transcript": "recognized_text",
            "speech": "recognized_text",
            "utterance": "recognized_text",
            "request_fn": "request",
            "request_callback": "request",
            "request_branches": "request",
            "branch_request": "request",
            "fetch_branch": "request",
            "localBranch": "local_branch",
            "branch": "local_branch",
            "local": "local_branch",
            "fallback_branch": "local_branch",
            "reviewed_branch": "local_branch",
            "allowedReferences": "allowed_references",
            "allowed_refs": "allowed_references",
            "references": "allowed_references",
            "play_callback": "play",
            "play_branch": "play",
            "play_answer": "play",
            "playback": "play",
            "speak": "play",
            "play_text": "play",
            "question_timeout": "timeout",
            "timeout_seconds": "timeout",
        }
        provided: dict[str, Any] = {
            "recognized_text": recognized_text,
            "request": request,
            "local_branch": local_branch,
            "allowed_references": allowed_references,
            "play": play,
            "timeout": timeout,
        }
        for alias, value in aliases.items():
            target = alias_map.get(alias)
            if target is None:
                names = ", ".join(sorted([alias]))
                raise TypeError(
                    "answer_active_question() got an unexpected keyword "
                    f"argument: {names}"
                )
            if provided[target] is not _UNSET:
                raise TypeError(
                    "answer_active_question() got multiple values for "
                    f"argument {target!r}"
                )
            provided[target] = value
        if provided["timeout"] is _UNSET:
            provided["timeout"] = INTERACTIVE_ROUND_TIMEOUT
        if provided["recognized_text"] is _UNSET:
            provided["recognized_text"] = None
        if provided["request"] is _UNSET:
            provided["request"] = None
        if provided["local_branch"] is _UNSET:
            provided["local_branch"] = None
        if provided["allowed_references"] is _UNSET:
            provided["allowed_references"] = None
        if provided["play"] is _UNSET:
            provided["play"] = self._speak

        self._require_reader_open()
        if self._session.is_exited:
            raise SessionStateError("the reading session has already exited")
        scheduler = self._scheduler
        question = (
            scheduler.active_question
            if scheduler is not None and scheduler.is_question_active
            else None
        )
        if question is None:
            raise NoActiveQuestionError(
                "no active published question is available for an interactive round"
            )
        if (
            question.book_id != self._book_id
            or question.edition_id != self._edition_id
            or question.version != self._version
        ):
            raise NoActiveQuestionError(
                "the active question does not belong to the current book edition"
            )

        existing = self._interactive_round
        if existing is not None:
            if existing.state in (
                InteractiveRoundState.IDLE,
                InteractiveRoundState.RUNNING,
            ):
                raise InteractiveRoundStateError(
                    "an interactive round is already active for this question"
                )
            self._interactive_round = None

        child_id = self._child_id
        session_id = self._session_id
        session_obj = self._session
        round_ref: list[Optional[InteractiveRound]] = [None]

        def restore_body() -> None:
            self._restore_interactive_body(
                round_ref[0],
                question,
                child_id,
                session_id,
                session_obj,
            )

        round_ = InteractiveRound(
            question,
            provided["recognized_text"],
            provided["request"],
            provided["local_branch"],
            provided["allowed_references"],
            provided["play"],
            restore_body,
            timeout=provided["timeout"],
            session_id=session_id,
        )
        round_ref[0] = round_
        self._interactive_round = round_
        try:
            return await round_.run()
        finally:
            if self._interactive_round is round_:
                self._interactive_round = None

    answer_question = answer_active_question
    handle_answer = answer_active_question
    handle_recognized_text = answer_active_question
    receive_recognized_text = answer_active_question
    submit_answer = answer_active_question
    respond_to_question = answer_active_question
    run_interactive_round = answer_active_question
    start_interactive_round = answer_active_question
    interactive_answer = answer_active_question

    def _question_active(self) -> bool:
        scheduler = self._scheduler
        return scheduler is not None and scheduler.is_question_active

    def _dispatch_finished_segment_boundary(self) -> None:
        scheduler = self._scheduler
        if scheduler is None or self._closed:
            return
        if scheduler.is_question_active:
            return
        session = self._session
        if session.is_exited or session.navigation is None:
            return
        if not session.is_finished:
            return
        segment_id = session.current_segment_id
        if not isinstance(segment_id, str) or not segment_id:
            return
        key = (self._session_id, segment_id)
        if key in self._boundary_dispatched:
            return
        self._boundary_dispatched.add(key)
        event = BoundaryEvent(
            paragraph_id=segment_id,
            book_id=self._book_id,
            edition_id=self._edition_id,
            version=self._version,
            session_token=self._session_id,
        )
        scheduler.on_paragraph_boundary(event)

    def _require_reader_open(self) -> None:
        if self._closed:
            raise SessionStateError("cannot use a closed offline reader")

    def _require_not_exited(self) -> None:
        self._require_reader_open()
        if self._session.is_exited or self._session.is_exited is None:
            raise SessionStateError("the reading session has already exited")

    @property
    def session(self) -> ReadingResumeSession:
        return self._session

    @property
    def reading_session(self) -> ReadingResumeSession:
        return self._session

    @property
    def resume_session(self) -> ReadingResumeSession:
        return self._session

    @property
    def reader_session(self) -> ReadingResumeSession:
        return self._session

    @property
    def progress_store(self) -> Any:
        return self._store

    @property
    def store(self) -> Any:
        return self._store

    @property
    def store_path(self) -> Optional[Path]:
        return self._store_path

    @property
    def sqlite_path(self) -> Optional[Path]:
        return self._store_path

    @property
    def library_root(self) -> Path:
        return self._library_root

    @property
    def installer(self) -> Any:
        return self._installer

    @property
    def pack(self) -> Any:
        return self._pack

    @property
    def installed_pack(self) -> Any:
        return self._pack

    @property
    def manifest(self) -> Mapping:
        return self._manifest

    @property
    def book_id(self) -> str:
        return self._book_id

    @property
    def edition_id(self) -> str:
        return self._edition_id

    @property
    def pack_revision(self) -> int:
        return self._pack_revision

    @property
    def version(self) -> str:
        return self._version

    @property
    def pack_version(self) -> str:
        return self._version

    @property
    def question_version(self) -> str:
        return self._version

    @property
    def child_id(self) -> str:
        return self._child_id

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def identity(self) -> dict[str, str]:
        return {
            "child_id": self._child_id,
            "book_id": self._book_id,
            "edition_id": self._edition_id,
            "session_id": self._session_id,
        }

    @property
    def segment_ids(self) -> tuple[str, ...]:
        return self._segment_ids

    @property
    def segment_wavs(self) -> dict[str, bytes]:
        return dict(self._segment_wavs)

    @property
    def sink(self) -> Any:
        return self._sink

    @property
    def event_id_provider(self) -> object:
        return self._event_id_provider

    @property
    def sequence_provider(self) -> object:
        return self._sequence_provider

    @property
    def scheduler(self) -> Optional[ScheduledQuestions]:
        return self._scheduler

    @property
    def question_scheduler(self) -> Optional[ScheduledQuestions]:
        return self._scheduler

    @property
    def scheduled_questions(self) -> Optional[ScheduledQuestions]:
        return self._scheduler

    @property
    def published_questions(self) -> tuple[Any, ...]:
        return tuple(self._published_questions)

    @property
    def facts(self) -> dict:
        """Return a fresh, read-only-use snapshot of reading facts."""
        return self._facts.snapshot()

    @property
    def facts_snapshot(self) -> dict:
        return self._facts.snapshot()

    @property
    def reading_facts(self) -> dict:
        return self._facts.snapshot()

    def get_facts(self, include_coverage: bool = False) -> dict:
        return self._facts.snapshot(include_coverage=include_coverage)

    @property
    def coverage(self) -> dict[str, list[tuple[int, int]]]:
        """Conservative segment-relative integer-ms coverage unions."""
        return self._facts.coverage

    @property
    def coverage_intervals(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.coverage_intervals

    @property
    def covered_intervals(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.covered_intervals

    @property
    def segment_coverage(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.segment_coverage

    @property
    def reading_coverage(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.coverage

    @property
    def coverage_ranges(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.coverage_ranges

    @property
    def covered_ranges(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.covered_ranges

    @property
    def coverage_union(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.coverage_union

    @property
    def coverage_unions(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.coverage_unions

    @property
    def coverage_by_segment(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.coverage_by_segment

    @property
    def segment_coverage_ms(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.segment_coverage_ms

    def get_coverage(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.get_coverage()

    def get_coverage_intervals(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.get_coverage_intervals()

    def coverage_snapshot(self) -> dict[str, list[tuple[int, int]]]:
        return self._facts.coverage_snapshot()

    def record_child_question(self, event_id: str) -> None:
        """Record one explicitly confirmed child question by event id."""
        self._require_reader_open()
        if self._session.is_exited:
            return
        self._facts.record_question(event_id)

    def handle_reading_question(
        self,
        event_id: object = _UNSET,
        question: object = _UNSET,
        pending_store: object = _UNSET,
        upload_binding: object = _UNSET,
        knowledge_entries: object = _UNSET,
        **aliases: Any,
    ) -> Any:
        """Run one synchronous, audio-free reading question on this session.

        Explicitly supplies ``event_id``, ``question``, ``pending_store``, an
        immutable upload binding and reviewed same-edition ``knowledge_entries``
        to :func:`device.reader.dialogue.question_flow.handle_reading_question`.
        The flow verifies the binding and the current session/segment before and
        after retrieval, using only the verified manifest segments of this
        reader.  It performs no playback, background task or network work.
        """
        from ..dialogue.question_flow import handle_reading_question as _flow

        kwargs: dict[str, Any] = dict(aliases)
        for name, value in (
            ("event_id", event_id),
            ("question", question),
            ("pending_store", pending_store),
            ("upload_binding", upload_binding),
            ("knowledge_entries", knowledge_entries),
        ):
            if value is not _UNSET:
                kwargs[name] = value
        return _flow(self, **kwargs)

    def handle_spoken_question(self, recognizer, microphone, **kwargs):
        """Capture one question and route complete turns through evidence retrieval."""
        from ..dialogue.spoken_question import handle_spoken_question

        self._require_reader_open()
        return handle_spoken_question(self, recognizer, microphone, **kwargs)

    @property
    def active_question(self) -> Optional[Any]:
        scheduler = self._scheduler
        if scheduler is None:
            return None
        return scheduler.active_question

    @property
    def current_question(self) -> Optional[Any]:
        return self.active_question

    @property
    def is_question_active(self) -> bool:
        return self._question_active()

    @property
    def question_active(self) -> bool:
        return self._question_active()

    @property
    def has_active_question(self) -> bool:
        return self._question_active()

    @property
    def awaiting_question(self) -> bool:
        return self._question_active()

    @property
    def active_interactive_round(self) -> Optional[InteractiveRound]:
        return self._interactive_round

    @property
    def interactive_round(self) -> Optional[InteractiveRound]:
        return self._interactive_round

    @property
    def is_answering_question(self) -> bool:
        round_ = self._interactive_round
        return round_ is not None and round_.state in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        )

    def __call__(self) -> ReadingResumeSession:
        """Return the active :class:`ReadingResumeSession`."""
        self._require_reader_open()
        return self._session

    # ------------------------------------------------------------------
    # Delegated session/transport API
    # ------------------------------------------------------------------
    @property
    def navigation(self) -> Any:
        return self._session.navigation

    @property
    def navigation_controller(self) -> Any:
        return self._session.navigation

    @property
    def controller(self) -> Any:
        return self._session.navigation

    @property
    def nav(self) -> Any:
        return self._session.navigation

    @property
    def player(self) -> Any:
        return self._session.player

    @property
    def playback(self) -> Any:
        return self._session.player

    @property
    def awaiting_choice(self) -> bool:
        return self._session.awaiting_choice

    @property
    def needs_choice(self) -> bool:
        return self._session.awaiting_choice

    @property
    def choice_required(self) -> bool:
        return self._session.awaiting_choice

    @property
    def has_checkpoint(self) -> bool:
        return self._session.has_checkpoint

    @property
    def can_continue(self) -> bool:
        return self._session.can_continue

    @property
    def resume_error(self) -> Optional[Exception]:
        return self._session.resume_error

    @property
    def resume_plan(self) -> Optional[dict[str, Any]]:
        return self._session.resume_plan

    @property
    def choices(self) -> tuple[str, ...]:
        return self._session.choices

    @property
    def available_choices(self) -> tuple[str, ...]:
        return self._session.choices

    @property
    def selected_choice(self) -> Optional[str]:
        return self._session.selected_choice

    @property
    def choice(self) -> Optional[str]:
        return self._session.choice

    @property
    def checkpoint(self) -> Optional[dict[str, Any]]:
        return self._session.checkpoint

    def current_checkpoint(self) -> Optional[dict[str, Any]]:
        return self._session.current_checkpoint()

    @property
    def state(self) -> Any:
        return self._session.state

    @property
    def current_segment_id(self) -> Optional[str]:
        return self._session.current_segment_id

    @property
    def segment_id(self) -> Optional[str]:
        return self._session.current_segment_id

    @property
    def current_index(self) -> Optional[int]:
        return self._session.current_index

    @property
    def segment_index(self) -> Optional[int]:
        return self._session.current_index

    @property
    def position_frames(self) -> int:
        return self._session.position_frames

    @property
    def position_ms(self) -> int:
        return self._session.position_ms

    @property
    def offset_ms(self) -> int:
        return self._session.offset_ms

    @property
    def total_frames(self) -> int:
        return self._session.total_frames

    @property
    def played_frames(self) -> int:
        return self._session.played_frames

    @property
    def total_played_frames(self) -> int:
        return self._session.total_played_frames

    @property
    def elapsed_seconds(self) -> float:
        return self._session.elapsed_seconds

    @property
    def is_playing(self) -> bool:
        if self._question_active():
            return False
        return self._session.is_playing

    @property
    def is_paused(self) -> bool:
        if self._question_active():
            return True
        return self._session.is_paused

    @property
    def is_finished(self) -> bool:
        return self._session.is_finished

    @property
    def is_exited(self) -> bool:
        return self._session.is_exited

    @property
    def exited(self) -> bool:
        return self._session.is_exited

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def closed(self) -> bool:
        return self._closed

    def choose(self, choice: object) -> Any:
        self._require_not_exited()
        return self._session.choose(choice)

    select_choice = choose
    resolve_choice = choose

    def continue_reading(self) -> Any:
        self._require_not_exited()
        return self._session.continue_reading()

    continue_session = continue_reading
    resume_reading = continue_reading
    resume_session = continue_reading

    def start_over(self) -> Any:
        self._require_not_exited()
        return self._session.start_over()

    restart = start_over
    restart_from_beginning = start_over
    start_from_beginning = start_over
    begin = start_over

    def receive_published(self, payloads: object) -> tuple[Any, ...]:
        """Validate and schedule published question records for this session."""
        self._require_reader_open()
        scheduler = self._ensure_scheduler()
        added = scheduler.receive_published(payloads)
        self._published_questions.extend(added)
        return added

    def receive_question(self, payload: object) -> tuple[Any, ...]:
        return self.receive_published(payload)

    def receive_published_questions(
        self, payloads: object
    ) -> tuple[Any, ...]:
        return self.receive_published(payloads)

    register_published = receive_published
    register_published_questions = receive_published
    schedule_questions = receive_published
    schedule_question = receive_question
    add_published_questions = receive_published

    def skip_question(self) -> bool:
        """End the active scheduled question and restore the paused body."""
        self._require_reader_open()
        round_ = self._interactive_round
        if round_ is not None:
            if round_.skip():
                return True
            if round_.state in (
                InteractiveRoundState.IDLE,
                InteractiveRoundState.RUNNING,
            ):
                # Playback of the branch has already been committed.
                return False
            self._interactive_round = None
        scheduler = self._scheduler
        if scheduler is None:
            return False
        return scheduler.skip_question()

    def cancel_interactive_round(self) -> bool:
        """Cancel the active interactive round and restore the current body."""
        self._require_reader_open()
        round_ = self._interactive_round
        if round_ is None:
            return False
        if round_.cancel():
            return True
        if round_.state in (
            InteractiveRoundState.IDLE,
            InteractiveRoundState.RUNNING,
        ):
            return False
        self._interactive_round = None
        return False

    skip = skip_question
    skip_scheduled_question = skip_question
    skip_active_question = skip_question

    def step(self, *, fact_mode="reading") -> int:
        self._require_reader_open()
        if fact_mode not in ("reading", "demo"):
            raise ValueError("fact_mode must be reading or demo")
        if self._question_active():
            return 0
        session = self._session
        if session.is_exited:
            return 0
        segment_id = session.current_segment_id
        player = session.player
        before_q4: Optional[int] = None
        frame_rate: Optional[int] = None
        if (
            isinstance(segment_id, str)
            and segment_id.strip()
            and player is not None
        ):
            candidate_rate = getattr(player, "frame_rate", None)
            if _is_int(candidate_rate) and candidate_rate > 0:
                frame_rate = candidate_rate
                try:
                    candidate_before = getattr(
                        player, "source_position_q4", None
                    )
                except Exception:
                    candidate_before = None
                if _is_int(candidate_before) and candidate_before >= 0:
                    before_q4 = candidate_before

        emitted = session.step()
        if (
            before_q4 is not None
            and frame_rate is not None
            and _is_int(emitted)
            and emitted > 0
        ):
            try:
                after_q4 = getattr(player, "source_position_q4", None)
            except Exception:
                after_q4 = None
            if _is_int(after_q4) and after_q4 > before_q4:
                self._facts.record_frames(
                    segment_id,
                    before_q4,
                    after_q4,
                    emitted,
                    frame_rate,
                    mode=fact_mode,
                )
        self._dispatch_finished_segment_boundary()
        return emitted

    def pause(self) -> bool:
        self._require_reader_open()
        if self._question_active():
            return False
        return self._session.pause()

    def resume(self) -> bool:
        self._require_reader_open()
        if self._question_active():
            return False
        return self._session.resume()

    def toggle_pause(self) -> bool:
        self._require_reader_open()
        if self._question_active():
            return False
        return self._session.toggle_pause()

    def go_previous(self) -> bool:
        self._require_reader_open()
        if self._question_active():
            return False
        self._dispatch_finished_segment_boundary()
        if self._question_active():
            return False
        return self._session.go_previous()

    def go_next(self) -> bool:
        self._require_reader_open()
        if self._question_active():
            return False
        self._dispatch_finished_segment_boundary()
        if self._question_active():
            return False
        return self._session.go_next()

    def replay_current_segment(self) -> bool:
        """Replay the current audio segment for a demonstration."""
        self._require_reader_open()
        if self._question_active() or self._session.navigation is None:
            return False
        return self._session.navigation.replay_current()

    def finish(self) -> bool:
        self._require_reader_open()
        had_round = self._invalidate_interactive_round("exit")
        result = self._session.finish()
        if result or self._session.is_exited or had_round:
            self._exit_scheduled_questions()
        return result

    save = finish
    save_progress = finish

    def handle_button(self, event: object) -> bool:
        self._require_reader_open()
        key, kind = _button_event_key_kind(event)
        short_press = kind in _SHORT_BUTTON_KINDS
        if short_press and key == "finish":
            had_round = self._invalidate_interactive_round("exit")
            result = self._session.handle_button(event)
            if result or self._session.is_exited or had_round:
                self._exit_scheduled_questions()
            return result
        if self._question_active():
            return False
        if short_press and key in ("next", "previous"):
            self._dispatch_finished_segment_boundary()
            if self._question_active():
                return False
        return self._session.handle_button(event)

    handle_button_event = handle_button
    handle_event = handle_button

    def press(self, key: str, kind: str = "short") -> bool:
        """Convenience wrapper that routes a simulated button event."""
        return self.handle_button(ButtonEvent(key=key, kind=kind))

    # ------------------------------------------------------------------
    # Switching and lifecycle
    # ------------------------------------------------------------------
    def switch_child(
        self,
        child_id: object,
        session_id: object = None,
        *,
        event_id_provider: object = None,
        sequence_provider: object = None,
    ) -> ReadingResumeSession:
        """Save/close the current session and open the new child identity.

        The old child's active progress is persisted under its own identity
        before any new session is built, so switching can never write the old
        child's checkpoint or events under the new child.
        """
        self._require_reader_open()
        new_child_id = _require_nonempty_string(child_id, "child_id")
        if session_id is None:
            new_session_id = uuid.uuid4().hex
        else:
            new_session_id = _require_nonempty_string(session_id, "session_id")

        old_session = self._session
        self._invalidate_interactive_round("switch_person")
        if old_session.navigation is not None and not old_session.is_exited:
            old_session.finish()

        new_event_provider = (
            event_id_provider
            if event_id_provider is not None
            else self._event_id_provider
        )
        new_sequence_provider = (
            sequence_provider
            if sequence_provider is not None
            else self._sequence_provider
        )
        previous_event_provider = self._event_id_provider
        previous_sequence_provider = self._sequence_provider
        self._event_id_provider = new_event_provider
        self._sequence_provider = new_sequence_provider
        try:
            new_session = self._build_session(new_child_id, new_session_id)
        except BaseException:
            self._event_id_provider = previous_event_provider
            self._sequence_provider = previous_sequence_provider
            raise

        old_session.close()
        self._child_id = new_child_id
        self._session_id = new_session_id
        self._session = new_session
        self._facts = ReadingFacts()
        self._rebind_scheduler()
        return new_session

    switch_to = switch_child
    switch = switch_child

    def close(self) -> None:
        """Close the reading session and any store owned by this reader."""
        if self._closed:
            return
        self._closed = True
        try:
            self._invalidate_interactive_round("exit")
            self._exit_scheduled_questions()
        finally:
            try:
                self._session.close()
            finally:
                if self._owns_store:
                    self._store.close()

    def __enter__(self) -> "OfflineReader":
        self._require_reader_open()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        return (
            f"OfflineReader(book_id={self._book_id!r}, "
            f"edition_id={self._edition_id!r}, "
            f"pack_revision={self._pack_revision!r}, "
            f"child_id={self._child_id!r}, session_id={self._session_id!r})"
        )


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
class _CountingSink:
    """Simulated PCM output sink that optionally writes bytes to a file."""

    def __init__(self, stream=None) -> None:
        self._stream = stream
        self.bytes_written = 0
        self.chunks = 0

    def __call__(self, pcm: bytes) -> None:
        if self._stream is not None:
            self._stream.write(pcm)
        self.bytes_written += len(pcm)
        self.chunks += 1


def _parse_key_actions(tokens: Sequence[str]) -> list[tuple[str, Any, Any]]:
    """Turn simple CLI tokens into transport/button actions."""
    actions: list[tuple[str, Any, Any]] = []
    button_keys = {"previous", "prev", "next", "question", "listen", "finish"}
    for raw in tokens:
        if raw is None:
            continue
        for piece in str(raw).replace(";", ",").split(","):
            token = piece.strip().lower().replace("-", "_")
            if not token:
                continue
            if token in ("step", "tick"):
                actions.append(("step", 1, None))
                continue
            if token.startswith("step:"):
                try:
                    count = int(token.split(":", 1)[1])
                except ValueError as exc:
                    raise ValueError(f"invalid step count in {raw!r}") from exc
                if count < 0:
                    raise ValueError(f"invalid step count in {raw!r}")
                actions.append(("step", count, None))
                continue
            if token in ("play", "drain", "play_current", "drain_segment"):
                actions.append(("drain", None, None))
                continue
            if token in ("play_all", "all", "playall"):
                actions.append(("play_all", None, None))
                continue
            if token in ("continue", "resume_continue"):
                actions.append(("choose", CHOICE_CONTINUE, None))
                continue
            if token in ("start_over", "startover", "restart"):
                actions.append(("choose", CHOICE_START_OVER, None))
                continue

            kind = "short"
            key_token = token
            if token.startswith("short:") or token.startswith("short_"):
                kind = "short"
                key_token = token.split(":", 1)[1] if ":" in token else token[6:]
            elif token.startswith("long:") or token.startswith("long_"):
                kind = "long"
                key_token = token.split(":", 1)[1] if ":" in token else token[5:]
            elif ":" in token:
                left, right = token.split(":", 1)
                if right in ("short", "long"):
                    key_token, kind = left, right
                elif left in ("short", "long"):
                    kind, key_token = left, right
                else:
                    raise ValueError(f"unknown simulated action: {raw!r}")
            else:
                for candidate in ("short_", "long_"):
                    if token.endswith("_" + candidate[:-1]):
                        key_token = token[: -len(candidate)]
                        kind = candidate[:-1]
                        break
                else:
                    if token.endswith("_short"):
                        key_token, kind = token[:-6], "short"
                    elif token.endswith("_long"):
                        key_token, kind = token[:-5], "long"

            if key_token == "prev":
                key_token = "previous"
            if key_token not in button_keys:
                raise ValueError(f"unknown simulated key/action: {raw!r}")
            actions.append(("button", key_token, kind))
    return actions


def _drain_current(reader: OfflineReader) -> int:
    total = 0
    while not reader.is_paused and not reader.is_exited:
        emitted = reader.step()
        if emitted <= 0:
            break
        total += emitted
    return total


def _play_all_segments(reader: OfflineReader) -> int:
    total = 0
    if reader.awaiting_choice:
        return 0
    while not reader.is_exited:
        total += _drain_current(reader)
        if not reader.go_next():
            break
        if reader.is_paused:
            break
    return total


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m device.reader.session.offline_reader",
        description="Run an offline reading session from an installed StoryPack.",
    )
    parser.add_argument(
        "--library-root",
        "--library",
        "--library-path",
        "--pack-library",
        "--library-dir",
        "--root",
        dest="library_root",
        help="pack library root directory",
    )
    parser.add_argument(
        "--book-id", "--book", dest="book_id", help="book identifier"
    )
    parser.add_argument(
        "--edition-id", "--edition", dest="edition_id", help="edition identifier"
    )
    parser.add_argument(
        "--pack-revision",
        "--revision",
        "--rev",
        dest="pack_revision",
        type=int,
        help="installed pack revision number",
    )
    parser.add_argument(
        "--child-id", "--child", dest="child_id", help="reader child identifier"
    )
    parser.add_argument(
        "--session-id",
        "--session",
        dest="session_id",
        help="session identifier (default: generated uuid4)",
    )
    parser.add_argument(
        "--sqlite",
        "--sqlite-path",
        "--db",
        "--db-path",
        "--progress-db",
        "--database",
        dest="sqlite_path",
        help="SQLite progress database path",
    )
    parser.add_argument(
        "--keys",
        "--buttons",
        "--presses",
        "--simulate-keys",
        "--events",
        dest="keys",
        help="comma-separated simulated keys/actions (for example: "
        "listen,listen,next,finish)",
    )
    parser.add_argument(
        "--key",
        "--button",
        "--press",
        dest="key_list",
        action="append",
        default=[],
        help="additional simulated key/action (repeatable)",
    )
    parser.add_argument(
        "--choice",
        dest="choice",
        help="resume choice when a checkpoint exists: continue or start_over",
    )
    parser.add_argument(
        "--resume",
        "--continue",
        dest="resume",
        action="store_true",
        help="continue from an existing checkpoint when available",
    )
    parser.add_argument(
        "--start-over",
        "--restart",
        dest="start_over",
        action="store_true",
        help="ignore an existing checkpoint and start from the first segment",
    )
    parser.add_argument("--alsa-device", help="play through this ALSA device instead of simulated output")
    parser.add_argument("--alsa-rate", type=int, default=22050, help="ALSA sample rate (default: %(default)s)")
    parser.add_argument("--alsa-channels", type=int, default=1, help="ALSA channel count (default: %(default)s)")
    parser.add_argument(
        "--output",
        "--out",
        "--output-file",
        "--pcm-output",
        "--sink-output",
        dest="output_path",
        help="write consumed PCM chunks to this file (simulated output sink)",
    )
    parser.add_argument(
        "--output-sim",
        "--simulate-output",
        "--sim-output",
        dest="sim_output",
        nargs="?",
        const="-",
        default=None,
        help="simulate output; optional path writes PCM, '-' only counts bytes",
    )
    parser.add_argument(
        "--chunk-frames",
        dest="chunk_frames",
        type=int,
        default=DEFAULT_CHUNK_FRAMES,
        help="frames per playback step (default: %(default)s)",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_cli_parser()
    args = parser.parse_args(argv)

    if not args.library_root:
        parser.error("--library-root is required")
    if not args.book_id:
        parser.error("--book-id is required")
    if not args.edition_id:
        parser.error("--edition-id is required")
    if args.pack_revision is None:
        parser.error("--pack-revision is required")
    if not args.child_id:
        parser.error("--child-id is required")

    session_id = args.session_id or uuid.uuid4().hex
    sqlite_path = args.sqlite_path or str(
        Path(args.library_root) / "progress.sqlite3"
    )

    if args.alsa_device is not None and (args.output_path is not None or args.sim_output is not None):
        parser.error("--alsa-device cannot be combined with simulated output")

    output_path = args.output_path
    sim_path = args.sim_output
    if output_path is None and sim_path not in (None, "-"):
        output_path = sim_path

    output_stream = None
    alsa_output = None
    sink = _CountingSink()
    reader = None
    try:
        if args.alsa_device is not None:
            from ..adapters.alsa_output import AlsaPcmOutput
            alsa_output = AlsaPcmOutput(args.alsa_rate, args.alsa_channels, args.alsa_device)
            sink = alsa_output
        elif output_path and output_path != "-":
            output_stream = open(output_path, "wb")
            sink = _CountingSink(output_stream)
        elif args.output_path == "-" or sim_path == "-":
            # Simulated output to stdout is represented by byte counting only,
            # keeping stdout available for the JSON summary.
            sink = _CountingSink()

        reader = OfflineReader(
            library_root=args.library_root,
            book_id=args.book_id,
            edition_id=args.edition_id,
            pack_revision=args.pack_revision,
            child_id=args.child_id,
            session_id=session_id,
            sqlite_path=sqlite_path,
            sink=sink,
            chunk_frames=args.chunk_frames,
        )

        if reader.awaiting_choice:
            if args.choice is not None:
                reader.choose(args.choice)
            elif args.start_over:
                reader.start_over()
            elif args.resume:
                reader.continue_reading()
            elif reader.can_continue:
                reader.continue_reading()
            else:
                reader.start_over()
        elif args.choice is not None and str(args.choice).strip().lower() in (
            "start_over",
            "startover",
            "start over",
            "restart",
        ):
            reader.start_over()

        key_tokens: list[str] = []
        if args.keys:
            key_tokens.append(args.keys)
        if args.key_list:
            key_tokens.extend(args.key_list)
        actions = _parse_key_actions(key_tokens)

        if not actions:
            _play_all_segments(reader)
        else:
            for kind, value, detail in actions:
                if reader.is_exited:
                    break
                if kind == "choose":
                    if reader.awaiting_choice:
                        reader.choose(value)
                    continue
                if kind == "step":
                    for _ in range(int(value)):
                        if reader.is_exited:
                            break
                        if reader.step() <= 0:
                            break
                    continue
                if kind == "drain":
                    _drain_current(reader)
                    continue
                if kind == "play_all":
                    _play_all_segments(reader)
                    continue
                if kind == "button":
                    # Simulate realistic playback between button presses so a
                    # real session consumes PCM before switching/pausing/saving.
                    if not reader.awaiting_choice and reader.is_playing:
                        reader.step()
                    if reader.awaiting_choice:
                        # Allow explicit continue/start over actions instead.
                        continue
                    reader.press(value, detail)

            if not reader.is_exited:
                if reader.is_playing and not reader.is_paused:
                    _drain_current(reader)

        if not reader.is_exited and not reader.awaiting_choice:
            reader.finish()

        # The store key is (child_id, book_id, edition_id); query it directly.
        checkpoint = reader.progress_store.get_checkpoint(
            reader.child_id, reader.book_id, reader.edition_id
        )
        summary = {
            "book_id": reader.book_id,
            "edition_id": reader.edition_id,
            "pack_revision": reader.pack_revision,
            "child_id": reader.child_id,
            "session_id": reader.session_id,
            "segment_id": reader.current_segment_id,
            "offset_ms": reader.offset_ms,
            "bytes_written": sink.bytes_written,
            "chunks": sink.chunks,
            "checkpoint": checkpoint,
            "exited": bool(reader.is_exited),
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass
        if alsa_output is not None:
            alsa_output.close()
        if output_stream is not None:
            try:
                output_stream.close()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
