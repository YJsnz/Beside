"""Validator for the formal StoryPack manifest, version 1.

The format is specified in ``content/storypack/format.md``. This module uses
only the Python 3.10 standard library and performs no network, git, or write
operations. File verification, when requested, only reads asset files below a
caller-supplied pack root.

Validation is a format and consistency check. It does not grant permission,
clear rights, certify provenance, or act as a security sandbox.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

__all__ = [
    "MANIFEST_VERSION",
    "ManifestValidationError",
    "main",
    "validate_manifest",
    "validate_manifest_file",
]

MANIFEST_VERSION = 1

_TOP_LEVEL_FIELDS = (
    "manifestVersion",
    "bookId",
    "editionId",
    "packRevision",
    "language",
    "narrationId",
    "title",
    "rights",
    "sources",
    "assets",
    "segments",
)

_RIGHTS_FIELDS = ("scope", "expiresAt", "reviewReference")
_SOURCE_FIELDS = ("id", "provenance")
_SEGMENT_FIELDS = ("segmentId", "page", "chapterId", "text", "audio", "sourceId")
_AUDIO_FIELDS = ("asset", "startMs", "endMs")

_SHA256_RE = re.compile(r"[0-9a-f]{64}")

# RFC 3339 timestamp with a mandatory timezone. Fractional seconds are allowed
# up to nanosecond precision but are not needed for calendar validation.
_RFC3339_RE = re.compile(
    r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})"
    r"T(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})"
    r"(?:\.(?P<fraction>[0-9]{1,9}))?"
    r"(?P<zone>Z|[+-][0-9]{2}:[0-9]{2})"
)

_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)

_READ_CHUNK_SIZE = 1024 * 1024


class ManifestValidationError(ValueError):
    """Raised when one or more StoryPack manifest rules are violated.

    ``errors`` is a list of human-readable strings. Each starts with the JSON
    field path at which the problem was found (for example
    ``segments[0].audio.endMs``). All structural errors found in one pass are
    reported together; file errors are appended when file verification is on.
    """

    def __init__(self, errors):
        self.errors = list(errors)
        details = "\n".join(f"- {error}" for error in self.errors)
        super().__init__(
            f"invalid StoryPack manifest ({len(self.errors)} error(s)):\n{details}"
        )


class _Context:
    """Facts collected while validating that are needed for reference checks."""

    __slots__ = ("source_ids", "asset_paths", "asset_records", "asset_entries")

    def __init__(self):
        self.source_ids = set()
        self.asset_paths = set()
        # First structurally readable record for each safe asset path.
        self.asset_records = {}
        # Every (label, record, safe_path) in declaration order, for file checks.
        self.asset_entries = []


def _join(path, field):
    return field if not path else f"{path}.{field}"


def _is_int(value):
    # bool is a subclass of int in Python, but is not a JSON number.
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonblank_str(value):
    return isinstance(value, str) and value.strip() != ""


def _check_fields(obj, path, required, errors, optional=()):
    """Check closed-object fields and required keys, recording all problems."""
    allowed = set(required) | set(optional)
    for key in obj:
        if not isinstance(key, str):
            errors.append(
                f"{path or 'manifest'}: object keys must be strings (got {key!r})"
            )
            continue
        if key not in allowed:
            errors.append(f"{_join(path, key)}: unknown field")
    for key in required:
        if key not in obj:
            errors.append(f"{_join(path, key)}: required field is missing")


def _check_nonblank_str(obj, key, path, errors):
    """Return a valid non-blank string field, or None after recording an error."""
    if key not in obj:
        return None
    value = obj[key]
    if not _is_nonblank_str(value):
        errors.append(f"{_join(path, key)}: expected a non-blank string")
        return None
    return value


def _unsafe_path_reason(path):
    """Return why ``path`` is lexically unsafe, or None when it is safe."""
    for character in path:
        # Cc covers NUL and C0/C1 controls. Cs covers lone surrogates, which
        # cannot be represented as filesystem names.
        if unicodedata.category(character) in ("Cc", "Cs"):
            return "must not contain control characters or surrogate code points"
    if "\\" in path:
        return "must not contain a backslash"
    if ":" in path:
        return "must not contain ':'"
    for character in '<>"|?*':
        if character in path:
            return f"must not contain {character!r}"
    if path.startswith("/"):
        return "must be relative and must not start with '/'"
    if path.endswith("/"):
        return "must not end with '/'"
    for component in path.split("/"):
        if component == "":
            return "must not contain empty path components"
        if component == ".":
            return "must not contain '.' components"
        if component == "..":
            return "must not contain '..' traversal components"
        if component.endswith(".") or component.endswith(" "):
            return f"component {component!r} must not end with a dot or space"
        stem = component.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            return f"component {component!r} is a reserved Windows device name"
    return None


def _check_safe_path(value, label, errors):
    """Validate a safe relative POSIX path and return it, or None on failure."""
    if not isinstance(value, str) or value.strip() == "":
        errors.append(f"{label}: expected a non-blank string")
        return None
    reason = _unsafe_path_reason(value)
    if reason is not None:
        errors.append(f"{label}: unsafe relative path ({reason})")
        return None
    return value


def _is_rfc3339_timestamp(value):
    """Validate UTC or numeric-offset RFC 3339 syntax and calendar values."""
    if not isinstance(value, str):
        return False
    match = _RFC3339_RE.fullmatch(value)
    if match is None:
        return False
    try:
        datetime(
            int(match.group("year")),
            int(match.group("month")),
            int(match.group("day")),
            int(match.group("hour")),
            int(match.group("minute")),
            int(match.group("second")),
        )
    except ValueError:
        return False
    zone = match.group("zone")
    if zone != "Z":
        offset_hours = int(zone[1:3])
        offset_minutes = int(zone[4:6])
        if offset_hours > 23 or offset_minutes > 59:
            return False
    return True


def _validate_rights(manifest, errors):
    if "rights" not in manifest:
        return
    rights = manifest["rights"]
    if not isinstance(rights, dict):
        errors.append("rights: expected an object")
        return
    _check_fields(rights, "rights", _RIGHTS_FIELDS, errors)
    _check_nonblank_str(rights, "scope", "rights", errors)
    if "expiresAt" in rights and not _is_rfc3339_timestamp(rights["expiresAt"]):
        errors.append(
            "rights.expiresAt: expected an RFC 3339 timestamp with a timezone, "
            "for example 2030-12-31T23:59:59Z"
        )
    _check_nonblank_str(rights, "reviewReference", "rights", errors)


def _validate_sources(manifest, ctx, errors):
    if "sources" not in manifest:
        return
    sources = manifest["sources"]
    if not isinstance(sources, list):
        errors.append("sources: expected a list")
        return
    if not sources:
        errors.append("sources: must contain at least one source")
    for index, raw_source in enumerate(sources):
        label = f"sources[{index}]"
        if not isinstance(raw_source, dict):
            errors.append(f"{label}: expected an object")
            continue
        _check_fields(raw_source, label, _SOURCE_FIELDS, errors)
        source_id = _check_nonblank_str(raw_source, "id", label, errors)
        if source_id is not None:
            if source_id in ctx.source_ids:
                errors.append(f"{label}.id: duplicate source id {source_id!r}")
            else:
                ctx.source_ids.add(source_id)
        _check_nonblank_str(raw_source, "provenance", label, errors)


def _validate_assets(manifest, ctx, errors):
    if "assets" not in manifest:
        return
    assets = manifest["assets"]
    if not isinstance(assets, list):
        errors.append("assets: expected a list")
        return
    if not assets:
        errors.append("assets: must contain at least one asset")
    for index, raw_asset in enumerate(assets):
        label = f"assets[{index}]"
        if not isinstance(raw_asset, dict):
            errors.append(f"{label}: expected an object")
            continue
        _check_fields(
            raw_asset,
            label,
            ("path", "size", "sha256"),
            errors,
            optional=("durationMs",),
        )

        if "path" in raw_asset:
            asset_path = _check_safe_path(
                raw_asset["path"], f"{label}.path", errors
            )
            if asset_path is not None:
                if asset_path in ctx.asset_paths:
                    errors.append(
                        f"{label}.path: duplicate asset path {asset_path!r}"
                    )
                else:
                    ctx.asset_paths.add(asset_path)
                ctx.asset_records.setdefault(asset_path, raw_asset)
                ctx.asset_entries.append((label, raw_asset, asset_path))

        if "size" in raw_asset:
            size = raw_asset["size"]
            if not (_is_int(size) and size >= 0):
                errors.append(
                    f"{label}.size: expected a non-negative integer number of bytes"
                )

        if "sha256" in raw_asset:
            sha256 = raw_asset["sha256"]
            if not (isinstance(sha256, str) and _SHA256_RE.fullmatch(sha256)):
                errors.append(
                    f"{label}.sha256: expected 64 lowercase hexadecimal "
                    "characters (SHA-256)"
                )

        if "durationMs" in raw_asset:
            duration_ms = raw_asset["durationMs"]
            if not (_is_int(duration_ms) and duration_ms > 0):
                errors.append(
                    f"{label}.durationMs: expected a positive integer (milliseconds)"
                )


def _validate_audio(value, label, ctx, errors):
    """Validate a segment's audio object.

    Returns ``(asset_path, start_ms, end_ms, interval_ok)``. Any component that
    failed validation is returned as None (or False for ``interval_ok``).
    """
    if not isinstance(value, dict):
        errors.append(f"{label}: expected an object")
        return None, None, None, False

    _check_fields(value, label, _AUDIO_FIELDS, errors)

    asset_path = None
    if "asset" in value:
        asset_path = _check_safe_path(value["asset"], f"{label}.asset", errors)
        if asset_path is not None and asset_path not in ctx.asset_paths:
            errors.append(f"{label}.asset: references unknown asset {asset_path!r}")

    start_ms = None
    if "startMs" in value:
        raw_start = value["startMs"]
        if _is_int(raw_start) and raw_start >= 0:
            start_ms = raw_start
        else:
            errors.append(
                f"{label}.startMs: expected a non-negative integer (milliseconds)"
            )

    end_ms = None
    if "endMs" in value:
        raw_end = value["endMs"]
        if _is_int(raw_end) and raw_end >= 0:
            end_ms = raw_end
        else:
            errors.append(
                f"{label}.endMs: expected a non-negative integer (milliseconds)"
            )

    interval_ok = False
    if start_ms is not None and end_ms is not None:
        if end_ms <= start_ms:
            errors.append(
                f"{label}.endMs: must be greater than startMs "
                "(audio interval must be non-empty)"
            )
        else:
            interval_ok = True

    # durationMs is declared on the referenced asset, not on the segment.
    if asset_path is not None and asset_path in ctx.asset_records:
        target_asset = ctx.asset_records[asset_path]
        if "durationMs" not in target_asset:
            errors.append(
                f"{label}.asset: referenced audio asset {asset_path!r} "
                "must declare durationMs"
            )
        else:
            duration_ms = target_asset["durationMs"]
            if (
                _is_int(duration_ms)
                and duration_ms > 0
                and interval_ok
                and end_ms > duration_ms
            ):
                errors.append(
                    f"{label}.endMs: {end_ms} ms exceeds declared durationMs "
                    f"{duration_ms} of audio asset {asset_path!r}"
                )

    return asset_path, start_ms, end_ms, interval_ok


def _validate_segments(manifest, ctx, errors):
    if "segments" not in manifest:
        return
    segments = manifest["segments"]
    if not isinstance(segments, list):
        errors.append("segments: expected a list")
        return
    if not segments:
        errors.append("segments: must contain at least one segment")

    seen_segment_ids = set()
    seen_chapters = set()
    previous_page = None
    previous_chapter = None
    # (chapterId, audio asset path) -> largest endMs seen so far in that
    # chapter for that asset.
    max_end_by_chapter_asset = {}

    for index, raw_segment in enumerate(segments):
        label = f"segments[{index}]"
        if not isinstance(raw_segment, dict):
            errors.append(f"{label}: expected an object")
            continue

        _check_fields(raw_segment, label, _SEGMENT_FIELDS, errors)

        segment_id = _check_nonblank_str(
            raw_segment, "segmentId", label, errors
        )
        if segment_id is not None:
            if segment_id in seen_segment_ids:
                errors.append(
                    f"{label}.segmentId: duplicate segment id {segment_id!r}"
                )
            else:
                seen_segment_ids.add(segment_id)

        page = None
        if "page" in raw_segment:
            raw_page = raw_segment["page"]
            if _is_int(raw_page) and raw_page >= 1:
                page = raw_page
            else:
                errors.append(f"{label}.page: expected a positive integer")

        chapter_id = _check_nonblank_str(
            raw_segment, "chapterId", label, errors
        )
        _check_nonblank_str(raw_segment, "text", label, errors)

        source_id = _check_nonblank_str(raw_segment, "sourceId", label, errors)
        if source_id is not None and source_id not in ctx.source_ids:
            errors.append(
                f"{label}.sourceId: references unknown source {source_id!r}"
            )

        audio_asset = None
        start_ms = None
        end_ms = None
        interval_ok = False
        if "audio" in raw_segment:
            audio_asset, start_ms, end_ms, interval_ok = _validate_audio(
                raw_segment["audio"], f"{label}.audio", ctx, errors
            )

        # Rule 1: reading order is array order and page numbers are
        # non-decreasing.
        if page is not None:
            if previous_page is not None and page < previous_page:
                errors.append(
                    f"{label}.page: page {page} is out of order; pages must be "
                    f"non-decreasing (previous segment page was {previous_page})"
                )
            previous_page = page

        # Rule 2: all segments of a chapter form one contiguous run.
        if chapter_id is not None and chapter_id != previous_chapter:
            if chapter_id in seen_chapters:
                errors.append(
                    f"{label}.chapterId: chapter {chapter_id!r} is out of order; "
                    "segments for a chapter must be contiguous"
                )
            previous_chapter = chapter_id
            seen_chapters.add(chapter_id)

        # Rule 3: within one chapter, intervals on the same audio asset are
        # ordered and non-overlapping. Touching intervals and gaps are allowed.
        if interval_ok and chapter_id is not None and audio_asset is not None:
            key = (chapter_id, audio_asset)
            previous_end = max_end_by_chapter_asset.get(key)
            if previous_end is not None and start_ms < previous_end:
                errors.append(
                    f"{label}.audio.startMs: {start_ms} ms overlaps or precedes "
                    f"earlier audio in chapter {chapter_id!r} for asset "
                    f"{audio_asset!r} (previous intervals end at "
                    f"{previous_end} ms)"
                )
            if previous_end is None or end_ms > previous_end:
                max_end_by_chapter_asset[key] = end_ms


def _validate_structure(manifest):
    """Validate everything that does not require reading asset files."""
    errors = []
    ctx = _Context()

    if not isinstance(manifest, dict):
        errors.append("manifest: expected a JSON object")
        return errors, ctx

    _check_fields(manifest, "", _TOP_LEVEL_FIELDS, errors)

    if "manifestVersion" in manifest:
        version = manifest["manifestVersion"]
        if not (_is_int(version) and version == MANIFEST_VERSION):
            errors.append(
                f"manifestVersion: expected integer {MANIFEST_VERSION} "
                f"(got {version!r})"
            )

    for field in ("bookId", "editionId", "language", "narrationId", "title"):
        _check_nonblank_str(manifest, field, "", errors)

    if "packRevision" in manifest:
        revision = manifest["packRevision"]
        if not (_is_int(revision) and revision >= 1):
            errors.append(
                f"packRevision: expected a positive integer (got {revision!r})"
            )

    _validate_rights(manifest, errors)
    _validate_sources(manifest, ctx, errors)
    _validate_assets(manifest, ctx, errors)
    _validate_segments(manifest, ctx, errors)

    return errors, ctx


def _verify_asset_files(root, asset_entries, errors):
    """Compare declared asset metadata with files below ``root``.

    Every candidate is lexically safe by construction. Before reading, its
    fully resolved path must still be inside the resolved pack root, which
    rejects traversal through symlinks/junctions. Only regular files are read.
    """
    if root is None:
        errors.append("root: required when verify_files is enabled")
        return
    if isinstance(root, str) and root == "":
        errors.append("root: expected a non-empty directory path")
        return

    try:
        root_path = Path(root)
    except (TypeError, ValueError):
        errors.append("root: expected a filesystem path (str or os.PathLike)")
        return

    try:
        root_resolved = root_path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        errors.append(
            f"root: cannot resolve pack root {str(root_path)!r}: {exc}"
        )
        return

    if not root_resolved.is_dir():
        errors.append(
            f"root: pack root {str(root_resolved)!r} is not a directory"
        )
        return

    for label, raw_asset, relative_path in asset_entries:
        candidate = root_resolved.joinpath(*relative_path.split("/"))
        try:
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError:
            errors.append(
                f"{label}.path: file not found under pack root: "
                f"{relative_path!r}"
            )
            continue
        except (OSError, RuntimeError) as exc:
            errors.append(
                f"{label}.path: cannot resolve asset file "
                f"{relative_path!r}: {exc}"
            )
            continue

        if not resolved.is_relative_to(root_resolved):
            errors.append(
                f"{label}.path: resolved asset path escapes pack root: "
                f"{relative_path!r}"
            )
            continue

        if resolved == root_resolved or not resolved.is_file():
            errors.append(
                f"{label}.path: asset target is not a regular file: "
                f"{relative_path!r}"
            )
            continue

        hasher = hashlib.sha256()
        actual_size = 0
        try:
            with resolved.open("rb") as handle:
                while True:
                    chunk = handle.read(_READ_CHUNK_SIZE)
                    if not chunk:
                        break
                    actual_size += len(chunk)
                    hasher.update(chunk)
        except OSError as exc:
            errors.append(
                f"{label}.path: cannot read asset file "
                f"{relative_path!r}: {exc}"
            )
            continue

        declared_size = raw_asset.get("size")
        if (
            _is_int(declared_size)
            and declared_size >= 0
            and actual_size != declared_size
        ):
            errors.append(
                f"{label}.path: actual size {actual_size} bytes does not match "
                f"declared size {declared_size} for {relative_path!r}"
            )

        declared_sha256 = raw_asset.get("sha256")
        if (
            isinstance(declared_sha256, str)
            and _SHA256_RE.fullmatch(declared_sha256)
        ):
            actual_sha256 = hasher.hexdigest()
            if actual_sha256 != declared_sha256:
                errors.append(
                    f"{label}.sha256: actual SHA-256 {actual_sha256} does not "
                    f"match declared sha256 {declared_sha256!r} for "
                    f"{relative_path!r}"
                )


def validate_manifest(manifest, root=None, *, verify_files=None):
    """Validate a parsed StoryPack manifest and return it unchanged on success.

    Parameters
    ----------
    manifest:
        Parsed JSON value. It must be an object (``dict``) matching
        ``content/storypack/format.md``.
    root:
        Optional pack root directory. Used only when file verification is
        enabled. Relative paths in the manifest are resolved below this root.
    verify_files:
        ``None`` (default) verifies asset size and SHA-256 whenever ``root`` is
        supplied and skips file access otherwise. ``True`` requires ``root``
        and always reads the declared asset files. ``False`` never reads asset
        files, even if ``root`` is supplied.

    Raises
    ------
    ManifestValidationError
        If any schema, reference, ordering, timing, path, or requested file
        check fails. ``exc.errors`` contains every error found in this call.
    """
    if verify_files is not None and not isinstance(verify_files, bool):
        raise TypeError("verify_files must be a bool or None")

    errors, ctx = _validate_structure(manifest)

    if verify_files is None:
        should_verify_files = root is not None
    else:
        should_verify_files = verify_files

    if should_verify_files:
        _verify_asset_files(root, ctx.asset_entries, errors)

    if errors:
        raise ManifestValidationError(errors)
    return manifest


def _no_duplicate_object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key {key!r}")
        result[key] = value
    return result


def _reject_json_constant(token):
    raise ValueError(f"non-standard JSON constant {token!r}")


def validate_manifest_file(path, root=None, *, verify_files=None):
    """Load a UTF-8 JSON manifest file and validate it.

    Duplicate JSON object keys and non-standard constants (``NaN``,
    ``Infinity``) are rejected before structural validation. ``root`` and
    ``verify_files`` have the same meaning as in :func:`validate_manifest`.
    """
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ManifestValidationError(
            [f"manifest file: cannot read {str(path)!r}: {exc}"]
        ) from exc

    try:
        manifest = json.loads(
            text,
            object_pairs_hook=_no_duplicate_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, RecursionError) as exc:
        raise ManifestValidationError(
            [f"manifest file: invalid JSON: {exc}"]
        ) from exc

    return validate_manifest(manifest, root=root, verify_files=verify_files)


def main(argv=None):
    """Command-line entry point; returns a process exit code (0 or 1)."""
    parser = argparse.ArgumentParser(
        description="Validate a formal StoryPack manifest (manifestVersion 1)."
    )
    parser.add_argument("manifest", help="path to the manifest JSON file")
    parser.add_argument(
        "--root",
        default=None,
        help="pack root directory; supplying it also verifies asset files",
    )
    parser.add_argument(
        "--verify-files",
        action="store_true",
        help="verify declared asset size and SHA-256 against --root",
    )
    args = parser.parse_args(argv)

    verify_files = True if (args.verify_files or args.root is not None) else None
    try:
        validate_manifest_file(
            args.manifest, root=args.root, verify_files=verify_files
        )
    except ManifestValidationError as exc:
        for error in exc.errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"valid: {args.manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
