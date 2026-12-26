"""Build the formal StoryPack v1 sample pack for P03-02.

The compiler reads the original three-page sample script (``sample.json`` by
default) and the referenced local WAV resources, computes each asset's SHA-256,
byte size and real duration from the WAV data, and emits a validator-conforming
``manifest.json`` plus a deterministic ZIP package.

Only the Python standard library is used. The script does not access the
network or version-control tools.

Default layout (relative to this file, which lives at
``content/storypack/compiler/build_sample.py``)::

    content/storypack/compiler/sample.json                    input script
    content/storypack/compiler/resources/                     input resource root
    content/storypack/compiler/resources/audio/seg-001.wav    audio resources
    build/storypack/pond-paper-boat-sample.zip                default output path

Audio paths in the script are safe relative paths (for example
``seg-001.wav``); they are resolved from the resource root following the pack
layout ``audio/<relative path>`` and packaged at that same path inside the ZIP,
next to ``manifest.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import sys
import unicodedata
import uuid
import wave
import zipfile
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "AudioInfo",
    "BuildError",
    "DEFAULT_OUTPUT",
    "DEFAULT_RESOURCES",
    "DEFAULT_SCRIPT",
    "build_manifest",
    "build_sample",
    "compile_sample",
    "inspect_wav",
    "load_script",
    "main",
]

_COMPILER_DIR = Path(__file__).resolve().parent
_STORYPACK_DIR = _COMPILER_DIR.parent
_REPO_ROOT = _STORYPACK_DIR.parent.parent

DEFAULT_SCRIPT = _COMPILER_DIR / "sample.json"
DEFAULT_RESOURCES = _COMPILER_DIR / "resources"
DEFAULT_OUTPUT = _REPO_ROOT / "build" / "storypack" / "pond-paper-boat-sample.zip"

_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)


class BuildError(Exception):
    """Raised when the script, an audio input, or the output cannot be built."""


@dataclass(frozen=True)
class AudioInfo:
    """Metadata computed from an input WAV file."""

    size: int
    sha256: str
    duration_ms: int
    frames: int
    sample_rate: int


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _nonblank_str(value, label):
    if not isinstance(value, str) or value.strip() == "":
        raise BuildError(f"{label}: expected a non-blank string")
    return value


def _no_duplicate_object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key {key!r}")
        result[key] = value
    return result


def _reject_json_constant(token):
    raise ValueError(f"non-standard JSON constant {token!r}")


def load_script(script_path=DEFAULT_SCRIPT):
    """Load a sample script as strict UTF-8 JSON."""
    path = Path(script_path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise BuildError(f"cannot read script {str(path)!r}: {exc}") from exc

    try:
        script = json.loads(
            text,
            object_pairs_hook=_no_duplicate_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, RecursionError) as exc:
        raise BuildError(f"invalid script JSON {str(path)!r}: {exc}") from exc

    if not isinstance(script, dict):
        raise BuildError(f"script {str(path)!r}: expected a JSON object")
    return script


def _parse_wav_bytes(raw, label):
    """Validate PCM WAV bytes and return computed metadata."""
    if len(raw) < 12:
        raise BuildError(f"{label}: invalid WAV (file is too short)")
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise BuildError(f"{label}: invalid WAV (missing RIFF/WAVE header)")

    riff_end = int.from_bytes(raw[4:8], "little") + 8
    if riff_end != len(raw):
        raise BuildError(
            f"{label}: invalid or truncated WAV "
            f"(RIFF declares {riff_end} bytes, file has {len(raw)} bytes)"
        )

    position = 12
    saw_fmt = False
    data_size = None
    while position < len(raw):
        if position + 8 > len(raw):
            raise BuildError(f"{label}: invalid WAV (truncated chunk header)")
        chunk_id = raw[position : position + 4]
        chunk_size = int.from_bytes(raw[position + 4 : position + 8], "little")
        chunk_start = position + 8
        chunk_end = chunk_start + chunk_size
        if chunk_end > len(raw):
            raise BuildError(
                f"{label}: invalid or truncated WAV ({chunk_id!r} chunk "
                "exceeds the file)"
            )
        if chunk_id == b"fmt ":
            if saw_fmt:
                raise BuildError(f"{label}: invalid WAV (duplicate fmt chunk)")
            if chunk_size < 16:
                raise BuildError(f"{label}: invalid WAV (short fmt chunk)")
            saw_fmt = True
        elif chunk_id == b"data":
            if data_size is not None:
                raise BuildError(f"{label}: invalid WAV (duplicate data chunk)")
            data_size = chunk_size
        position = chunk_end + (chunk_size & 1)
        if position > len(raw):
            raise BuildError(f"{label}: invalid WAV (missing chunk padding)")

    if not saw_fmt or data_size is None:
        raise BuildError(f"{label}: invalid WAV (missing fmt or data chunk)")
    if data_size == 0:
        raise BuildError(f"{label}: invalid WAV (audio data is empty)")

    try:
        with wave.open(io.BytesIO(raw), "rb") as reader:
            comptype = reader.getcomptype()
            channels = reader.getnchannels()
            sampwidth = reader.getsampwidth()
            framerate = reader.getframerate()
            nframes = reader.getnframes()
            if comptype != "NONE":
                raise BuildError(
                    f"{label}: unsupported WAV compression {comptype!r}; "
                    "PCM WAV is required"
                )
            if channels <= 0 or sampwidth <= 0 or framerate <= 0 or nframes <= 0:
                raise BuildError(f"{label}: invalid WAV (empty audio parameters)")
            frame_size = channels * sampwidth
            if nframes * frame_size != data_size:
                raise BuildError(
                    f"{label}: invalid WAV (frame count does not match data chunk)"
                )
            frames = reader.readframes(nframes)
    except BuildError:
        raise
    except (wave.Error, EOFError, OSError, ValueError) as exc:
        raise BuildError(f"{label}: invalid or unsupported WAV: {exc}") from exc

    if len(frames) != nframes * frame_size:
        raise BuildError(f"{label}: invalid or truncated WAV (incomplete audio data)")

    # Floor to whole milliseconds so the declared duration never exceeds the
    # real audio. The reader maps durationMs back to frames with
    # round(durationMs * sampleRate / 1000); flooring keeps that mapping within
    # the WAV's real frame count, including at low sample rates.
    duration_ms = (nframes * 1000) // framerate
    if duration_ms <= 0:
        raise BuildError(
            f"{label}: audio duration is shorter than 1 ms and cannot be "
            "declared safely"
        )
    mapped_frames = (duration_ms * framerate + 500) // 1000
    if mapped_frames > nframes:
        raise BuildError(
            f"{label}: declared duration {duration_ms} ms maps to "
            f"{mapped_frames} frames, exceeding the real {nframes} frames"
        )

    return AudioInfo(
        size=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        duration_ms=duration_ms,
        frames=nframes,
        sample_rate=framerate,
    )


def inspect_wav(path):
    """Read a WAV file from disk and return its computed :class:`AudioInfo`."""
    source = Path(path)
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise BuildError(f"cannot read audio {str(source)!r}: {exc}") from exc
    return _parse_wav_bytes(raw, str(source))


def _safe_audio_relative(value, label):
    """Validate an audio path relative to the resource directory."""
    if not isinstance(value, str) or value.strip() == "":
        raise BuildError(f"{label}: expected a non-blank relative path")
    for character in value:
        if unicodedata.category(character) in ("Cc", "Cs"):
            raise BuildError(
                f"{label}: must not contain control characters or surrogates"
            )
    if "\\" in value:
        raise BuildError(f"{label}: must use '/' separators, not backslashes")
    if ":" in value:
        raise BuildError(f"{label}: must be a relative path without ':'")
    for character in '<>"|?*':
        if character in value:
            raise BuildError(f"{label}: must not contain {character!r}")
    if value.startswith("/"):
        raise BuildError(f"{label}: must be relative and must not start with '/'")
    if value.endswith("/"):
        raise BuildError(f"{label}: must not end with '/'")
    for component in value.split("/"):
        if component == "":
            raise BuildError(f"{label}: must not contain empty path components")
        if component in (".", ".."):
            raise BuildError(f"{label}: must not contain '.' or '..' components")
        if component.endswith(".") or component.endswith(" "):
            raise BuildError(
                f"{label}: component {component!r} must not end with a dot or space"
            )
        stem = component.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise BuildError(
                f"{label}: component {component!r} is a reserved Windows name"
            )
    return value


def _pack_audio_path(relative_audio):
    """Return the pack-relative asset path for a script audio path."""
    if relative_audio.startswith("audio/"):
        return relative_audio
    return "audio/" + relative_audio


def _load_audio_resource(resources_resolved, relative_path):
    label = f"audio {relative_path!r}"
    asset_path = _pack_audio_path(relative_path)
    candidate_paths = [asset_path]
    if relative_path != asset_path:
        candidate_paths.append(relative_path)

    resolved = None
    for candidate_relative in candidate_paths:
        candidate = resources_resolved.joinpath(*candidate_relative.split("/"))
        try:
            candidate_resolved = candidate.resolve(strict=True)
        except FileNotFoundError:
            continue
        except (OSError, RuntimeError, ValueError) as exc:
            raise BuildError(f"cannot resolve {label}: {exc}") from exc

        if not candidate_resolved.is_relative_to(resources_resolved):
            raise BuildError(f"{label}: resolves outside the resource directory")
        if not candidate_resolved.is_file():
            raise BuildError(f"{label}: input is not a regular file")
        resolved = candidate_resolved
        break

    if resolved is None:
        raise BuildError(
            f"missing audio input {relative_path!r} under resource directory "
            f"{str(resources_resolved)!r} (expected {asset_path!r})"
        )

    try:
        raw = resolved.read_bytes()
    except OSError as exc:
        raise BuildError(f"cannot read {label}: {exc}") from exc
    return _parse_wav_bytes(raw, label), raw


def _load_validator():
    """Load the provided formal v1 validator when it is available."""
    validator_path = _STORYPACK_DIR / "validator" / "manifest.py"
    if not validator_path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location(
            "_storypack_formal_manifest_validator", validator_path
        )
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:  # pragma: no cover - environment failure path
        raise BuildError(f"cannot load formal validator: {exc}") from exc
    return module.validate_manifest


def _prepare_pack(script, resources_dir):
    """Validate the script and resources; return (manifest, asset entries)."""
    if not isinstance(script, dict):
        raise BuildError("script: expected a JSON object")

    metadata = {}
    for field in ("title", "bookId", "editionId", "language", "narrationId"):
        metadata[field] = _nonblank_str(script.get(field), field)
    pack_revision = script.get("packRevision")
    if not (_is_int(pack_revision) and pack_revision >= 1):
        raise BuildError("packRevision: expected a positive integer")

    raw_rights = script.get("rights")
    if not isinstance(raw_rights, dict):
        raise BuildError("rights: expected an object")
    rights = {}
    for field in ("scope", "expiresAt", "reviewReference"):
        rights[field] = _nonblank_str(
            raw_rights.get(field), f"rights.{field}"
        )

    raw_sources = script.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise BuildError("sources: expected a non-empty list")
    source_ids = set()
    sources = []
    for index, raw_source in enumerate(raw_sources):
        label = f"sources[{index}]"
        if not isinstance(raw_source, dict):
            raise BuildError(f"{label}: expected an object")
        source_id = _nonblank_str(raw_source.get("id"), f"{label}.id")
        if source_id in source_ids:
            raise BuildError(f"{label}.id: duplicate source id {source_id!r}")
        source_ids.add(source_id)
        provenance = _nonblank_str(
            raw_source.get("provenance"), f"{label}.provenance"
        )
        sources.append({"id": source_id, "provenance": provenance})

    resources = Path(resources_dir)
    try:
        resources_resolved = resources.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise BuildError(
            f"cannot resolve resource directory {str(resources)!r}: {exc}"
        ) from exc
    if not resources_resolved.is_dir():
        raise BuildError(
            f"resource directory {str(resources_resolved)!r} is not a directory"
        )

    raw_segments = script.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        raise BuildError("segments: expected a non-empty list")

    audio_cache = {}
    segments = []
    seen_segment_ids = set()
    seen_chapters = set()
    previous_page = None
    previous_chapter = None
    max_end_by_chapter_asset = {}

    for index, raw_segment in enumerate(raw_segments):
        label = f"segments[{index}]"
        if not isinstance(raw_segment, dict):
            raise BuildError(f"{label}: expected an object")

        segment_id = _nonblank_str(
            raw_segment.get("segmentId"), f"{label}.segmentId"
        )
        if segment_id in seen_segment_ids:
            raise BuildError(
                f"{label}.segmentId: duplicate segment id {segment_id!r}"
            )
        seen_segment_ids.add(segment_id)

        page = raw_segment.get("page")
        if not (_is_int(page) and page >= 1):
            raise BuildError(f"{label}.page: expected a positive integer")
        if previous_page is not None and page < previous_page:
            raise BuildError(
                f"{label}.page: pages must be non-decreasing "
                f"(previous segment page was {previous_page})"
            )
        previous_page = page

        chapter_id = _nonblank_str(
            raw_segment.get("chapterId"), f"{label}.chapterId"
        )
        if chapter_id != previous_chapter:
            if chapter_id in seen_chapters:
                raise BuildError(
                    f"{label}.chapterId: chapter {chapter_id!r} must be "
                    "contiguous"
                )
            seen_chapters.add(chapter_id)
            previous_chapter = chapter_id

        text = _nonblank_str(raw_segment.get("text"), f"{label}.text")
        source_id = _nonblank_str(
            raw_segment.get("sourceId"), f"{label}.sourceId"
        )
        if source_id not in source_ids:
            raise BuildError(
                f"{label}.sourceId: references unknown source {source_id!r}"
            )

        raw_audio = raw_segment.get("audio")
        start_raw = None
        end_raw = None
        if isinstance(raw_audio, str):
            relative_audio = _safe_audio_relative(raw_audio, f"{label}.audio")
        elif isinstance(raw_audio, dict):
            key = None
            for candidate_key in ("asset", "file", "path"):
                if candidate_key in raw_audio:
                    if key is not None:
                        raise BuildError(
                            f"{label}.audio: specify only one of "
                            "'asset', 'file', or 'path'"
                        )
                    key = candidate_key
            if key is None:
                raise BuildError(
                    f"{label}.audio: missing audio path ('asset', 'file', or 'path')"
                )
            relative_audio = _safe_audio_relative(
                raw_audio[key], f"{label}.audio.{key}"
            )
            allowed_audio_keys = {key, "startMs", "endMs"}
            for unknown_key in raw_audio:
                if unknown_key not in allowed_audio_keys:
                    raise BuildError(
                        f"{label}.audio: unknown field {unknown_key!r}"
                    )
            start_raw = raw_audio.get("startMs", 0)
            end_raw = raw_audio.get("endMs")
        else:
            raise BuildError(
                f"{label}.audio: expected a relative path string or an object"
            )

        if relative_audio not in audio_cache:
            audio_cache[relative_audio] = _load_audio_resource(
                resources_resolved, relative_audio
            )
        audio_info, _raw_audio_bytes = audio_cache[relative_audio]
        asset_path = _pack_audio_path(relative_audio)

        if start_raw is None:
            start_raw = 0
        if not (_is_int(start_raw) and start_raw >= 0):
            raise BuildError(
                f"{label}.audio.startMs: expected a non-negative integer"
            )
        if end_raw is None:
            end_raw = audio_info.duration_ms
        if not (_is_int(end_raw) and end_raw > start_raw):
            raise BuildError(
                f"{label}.audio.endMs: expected an integer greater than startMs"
            )
        if end_raw > audio_info.duration_ms:
            raise BuildError(
                f"{label}.audio.endMs: {end_raw} ms exceeds audio duration "
                f"{audio_info.duration_ms} ms for {relative_audio!r}"
            )

        chapter_asset_key = (chapter_id, asset_path)
        previous_end = max_end_by_chapter_asset.get(chapter_asset_key)
        if previous_end is not None and start_raw < previous_end:
            raise BuildError(
                f"{label}.audio.startMs: {start_raw} ms overlaps earlier audio "
                f"in chapter {chapter_id!r} for {asset_path!r}"
            )
        if previous_end is None or end_raw > previous_end:
            max_end_by_chapter_asset[chapter_asset_key] = end_raw

        segments.append(
            {
                "segmentId": segment_id,
                "page": page,
                "chapterId": chapter_id,
                "text": text,
                "audio": {
                    "asset": asset_path,
                    "startMs": start_raw,
                    "endMs": end_raw,
                },
                "sourceId": source_id,
            }
        )

    assets = []
    asset_entries = []
    for relative_audio in sorted(audio_cache, key=_pack_audio_path):
        audio_info, raw_audio_bytes = audio_cache[relative_audio]
        asset_path = _pack_audio_path(relative_audio)
        assets.append(
            {
                "path": asset_path,
                "size": audio_info.size,
                "sha256": audio_info.sha256,
                "durationMs": audio_info.duration_ms,
            }
        )
        asset_entries.append((asset_path, raw_audio_bytes))

    manifest = {
        "manifestVersion": 1,
        "bookId": metadata["bookId"],
        "editionId": metadata["editionId"],
        "packRevision": pack_revision,
        "language": metadata["language"],
        "narrationId": metadata["narrationId"],
        "title": metadata["title"],
        "rights": rights,
        "sources": sources,
        "assets": assets,
        "segments": segments,
    }

    validate_formal = _load_validator()
    if validate_formal is not None:
        try:
            validate_formal(manifest)
        except Exception as exc:
            raise BuildError(
                f"generated manifest failed formal v1 validation: {exc}"
            ) from exc

    return manifest, asset_entries


def build_manifest(script, resources_dir):
    """Return the formal v1 manifest dict for a parsed script and resources."""
    manifest, _asset_entries = _prepare_pack(script, resources_dir)
    return manifest


def _manifest_bytes(manifest):
    text = json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False)
    return (text + "\n").encode("utf-8")


def _zip_bytes(manifest, asset_entries):
    manifest_data = _manifest_bytes(manifest)
    entries = [("manifest.json", manifest_data)]
    entries.extend(sorted(asset_entries, key=lambda item: item[0]))

    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for name, data in entries:
            info = zipfile.ZipInfo(name, date_time=_ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(
                info,
                data,
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=9,
            )
    return buffer.getvalue()


def _atomic_write(output_path, data):
    output = Path(output_path)
    if output.exists() and output.is_dir():
        raise BuildError(
            f"output path {str(output)!r} is a directory; expected a ZIP file path"
        )

    parent = output.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BuildError(
            f"cannot create output directory {str(parent)!r}: {exc}"
        ) from exc

    temp_path = parent / f".{output.name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(temp_path, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, output)
        temp_path = None
    except OSError as exc:
        raise BuildError(f"cannot write output {str(output)!r}: {exc}") from exc
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass


def build_sample(
    script_path=DEFAULT_SCRIPT,
    resources_dir=DEFAULT_RESOURCES,
    output_path=DEFAULT_OUTPUT,
):
    """Build the pack and atomically write the deterministic ZIP to output_path.

    All script parsing, audio reading, hashing and packaging complete before the
    output path is touched. On any failure an existing output file is left
    unchanged.
    """
    script = load_script(script_path)
    manifest, asset_entries = _prepare_pack(script, resources_dir)
    pack_bytes = _zip_bytes(manifest, asset_entries)
    _atomic_write(output_path, pack_bytes)
    return Path(output_path)


# Convenient alias with a compile-oriented name.
compile_sample = build_sample


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Compile the original three-page StoryPack v1 sample script into a "
            "deterministic ZIP containing manifest.json and audio assets."
        )
    )
    parser.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="optional positional [RESOURCES [OUTPUT]]",
    )
    parser.add_argument(
        "--script",
        "--sample",
        "--sample-script",
        dest="script",
        default=None,
        help=f"sample script JSON (default: {DEFAULT_SCRIPT})",
    )
    parser.add_argument(
        "--resources",
        "--resource-dir",
        "--audio-dir",
        "--assets-dir",
        "--input-dir",
        "--input",
        "-i",
        dest="resources",
        default=None,
        help=f"input audio resource directory (default: {DEFAULT_RESOURCES})",
    )
    parser.add_argument(
        "--output",
        "--out",
        "--output-path",
        "-o",
        dest="output",
        default=None,
        help=f"output ZIP path (default: {DEFAULT_OUTPUT})",
    )
    args = parser.parse_args(argv)

    positions = list(args.paths)
    resources = args.resources
    output = args.output
    if len(positions) > 2:
        parser.error("too many positional arguments; expected [RESOURCES [OUTPUT]]")
    if len(positions) == 2:
        if resources is not None or output is not None:
            parser.error(
                "two positional arguments cannot be combined with --resources "
                "or --output"
            )
        resources, output = positions
    elif len(positions) == 1:
        if resources is None:
            resources = positions[0]
        elif output is None:
            output = positions[0]
        else:
            parser.error("unexpected positional argument")

    script_path = args.script if args.script is not None else DEFAULT_SCRIPT
    resources_dir = resources if resources is not None else DEFAULT_RESOURCES
    output_path = output if output is not None else DEFAULT_OUTPUT

    try:
        built = build_sample(
            script_path=script_path,
            resources_dir=resources_dir,
            output_path=output_path,
        )
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"built: {built}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
