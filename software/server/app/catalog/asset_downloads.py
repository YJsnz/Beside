"""PACK-03 authorized content-addressed StoryPack asset retrieval.

This module contains the trusted asset-store and byte-range primitives used by
the asset download HTTP route.  It never accepts a filesystem path from a
client: the requested digest is validated as lowercase SHA-256 and is resolved
only against the flat, trusted store directory named by ``BESIDE_ASSET_STORE``.
An asset is served only after the authorized canonical manifest explicitly
lists its digest, and the opened regular file is verified for size and digest
on the same handle before streaming.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
from pathlib import Path

_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_RANGE_RE = re.compile(r"bytes=([0-9]+)-([0-9]*)\Z", re.ASCII)
_READ_CHUNK_SIZE = 1024 * 1024
MAX_RANGE_HEADER_LENGTH = 128


class AssetDownloadError(Exception):
    """Base class for sanitized asset download failures."""


class InvalidAssetInput(AssetDownloadError, ValueError):
    """Raised when a digest or bounded header is malformed."""


class AssetNotFound(AssetDownloadError):
    """Raised when the digest is not authorized by the canonical manifest."""


class AssetStoreUnavailable(AssetDownloadError):
    """Raised when the trusted store or a stored asset is missing or corrupt."""


class RangeNotSatisfiable(AssetDownloadError):
    """Raised when a requested single byte range cannot be satisfied."""

    def __init__(self, size: int):
        super().__init__("requested range is not satisfiable")
        self.size = size


def valid_sha256(value) -> bool:
    """Return True only for a 64-character lowercase hexadecimal digest."""
    return type(value) is str and _SHA256_RE.fullmatch(value) is not None


def _reject_constant(value):
    raise ValueError("non-standard JSON constant")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def authorized_asset_size(manifest_bytes, digest) -> int:
    """Return the declared size of ``digest`` in an authorized manifest.

    Raises ``AssetNotFound`` when the digest is not explicitly listed as an
    asset in the canonical manifest, and ``AssetStoreUnavailable`` when the
    stored manifest or matching asset metadata is malformed.
    """
    if not valid_sha256(digest):
        raise InvalidAssetInput("invalid asset digest")
    if isinstance(manifest_bytes, memoryview):
        raw = manifest_bytes.tobytes()
    elif isinstance(manifest_bytes, (bytes, bytearray)):
        raw = bytes(manifest_bytes)
    else:
        raise AssetStoreUnavailable("stored manifest is invalid")

    try:
        parsed = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise AssetStoreUnavailable("stored manifest is invalid") from exc
    if type(parsed) is not dict:
        raise AssetStoreUnavailable("stored manifest is invalid")

    if "assets" not in parsed:
        raise AssetNotFound("asset digest is not listed in the manifest")
    assets = parsed["assets"]
    if type(assets) is not list:
        raise AssetStoreUnavailable("stored manifest assets are invalid")

    sizes = []
    for asset in assets:
        if type(asset) is not dict:
            raise AssetStoreUnavailable("stored manifest asset is invalid")
        if asset.get("sha256") == digest:
            size = asset.get("size")
            if type(size) is not int or isinstance(size, bool) or size < 0:
                raise AssetStoreUnavailable(
                    "stored manifest asset size is invalid"
                )
            sizes.append(size)

    if not sizes:
        raise AssetNotFound("asset digest is not listed in the manifest")
    if any(size != sizes[0] for size in sizes):
        raise AssetStoreUnavailable("stored manifest asset metadata conflicts")
    return sizes[0]


def parse_range_header(header, size):
    """Parse one single bytes range against ``size``.

    ``None`` means a full representation.  ``start-end`` and ``start-`` are
    supported.  Multipart, suffix, malformed, reversed, and out-of-bounds
    ranges raise ``RangeNotSatisfiable``.
    """
    if type(size) is not int or isinstance(size, bool) or size < 0:
        raise AssetStoreUnavailable("asset size is invalid")
    if header is None:
        return None
    if type(header) is not str:
        raise RangeNotSatisfiable(size)
    if len(header) > MAX_RANGE_HEADER_LENGTH:
        raise InvalidAssetInput("range header is too long")
    match = _RANGE_RE.fullmatch(header)
    if match is None:
        raise RangeNotSatisfiable(size)

    start_text, end_text = match.groups()
    start = int(start_text)
    if start >= size:
        raise RangeNotSatisfiable(size)
    if end_text == "":
        return start, size - 1

    end = int(end_text)
    if end < start or end >= size:
        raise RangeNotSatisfiable(size)
    return start, end


def _resolve_store_root() -> Path:
    raw = os.environ.get("BESIDE_ASSET_STORE")
    if type(raw) is not str or not raw.strip():
        raise AssetStoreUnavailable("asset store is unavailable")
    try:
        root = Path(raw).resolve(strict=True)
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        raise AssetStoreUnavailable("asset store is unavailable") from exc
    if not root.is_dir():
        raise AssetStoreUnavailable("asset store is unavailable")
    return root


def _close_handle_quietly(handle) -> None:
    try:
        handle.close()
    except Exception:
        pass


def open_verified_asset(digest, expected_size):
    """Open, verify, and return a binary handle for one stored asset.

    The store filename is the validated digest under the trusted store root.
    The final path component is rejected if it is a symlink or non-regular
    file, and ``O_NOFOLLOW`` is used where supported.  Size and SHA-256 are
    verified by reading the already-opened handle, which is rewound and
    returned for streaming from that same handle.
    """
    if not valid_sha256(digest):
        raise InvalidAssetInput("invalid asset digest")
    if (
        type(expected_size) is not int
        or isinstance(expected_size, bool)
        or expected_size < 0
    ):
        raise AssetStoreUnavailable("asset size is invalid")

    root = _resolve_store_root()
    target = root / digest

    try:
        info_before = target.lstat()
    except OSError as exc:
        raise AssetStoreUnavailable("asset is unavailable") from exc
    if stat.S_ISLNK(info_before.st_mode) or not stat.S_ISREG(info_before.st_mode):
        raise AssetStoreUnavailable("asset is not a regular file")

    flags = os.O_RDONLY
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(str(target), flags)
    except OSError as exc:
        raise AssetStoreUnavailable("asset is unavailable") from exc

    handle = None
    try:
        try:
            info_after = os.fstat(fd)
        except OSError as exc:
            raise AssetStoreUnavailable("asset is unavailable") from exc
        if not stat.S_ISREG(info_after.st_mode):
            raise AssetStoreUnavailable("asset is not a regular file")
        if (
            info_after.st_dev != info_before.st_dev
            or info_after.st_ino != info_before.st_ino
        ):
            raise AssetStoreUnavailable("asset changed while opening")
        if info_after.st_size != expected_size:
            raise AssetStoreUnavailable("asset size does not match manifest")

        try:
            handle = os.fdopen(fd, "rb")
        except Exception as exc:
            raise AssetStoreUnavailable("asset is unavailable") from exc
        fd = -1

        try:
            hasher = hashlib.sha256()
            actual_size = 0
            while True:
                chunk = handle.read(_READ_CHUNK_SIZE)
                if not chunk:
                    break
                actual_size += len(chunk)
                if actual_size > expected_size:
                    raise AssetStoreUnavailable(
                        "asset size does not match manifest"
                    )
                hasher.update(chunk)
            if actual_size != expected_size:
                raise AssetStoreUnavailable("asset size does not match manifest")
            if not hmac.compare_digest(hasher.hexdigest(), digest):
                raise AssetStoreUnavailable(
                    "asset digest does not match manifest"
                )
            handle.seek(0)
            return handle
        except AssetDownloadError:
            _close_handle_quietly(handle)
            raise
        except OSError as exc:
            _close_handle_quietly(handle)
            raise AssetStoreUnavailable("asset is unavailable") from exc
        except Exception as exc:
            _close_handle_quietly(handle)
            raise AssetStoreUnavailable("asset is unavailable") from exc
    finally:
        if fd != -1:
            try:
                os.close(fd)
            except OSError:
                pass
