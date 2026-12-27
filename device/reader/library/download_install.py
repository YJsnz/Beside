"""Securely bridge already-downloaded StoryPack assets to ``PackInstaller``.

This module does not perform any network access and does not download or
modify cache files.  It accepts:

* the raw manifest UTF-8 bytes obtained from the authorized manifest endpoint,
* the requested ``pack_id``,
* a trusted local asset cache directory,
* an existing :class:`installer.PackInstaller` instance, and optionally
* a caller-provided temporary directory.

The manifest bytes are parsed with the strict JSON decoder and basic manifest
validator from :mod:`pack_client`, then checked with the full StoryPack
validator used by :mod:`installer`.  Every declared asset is read from the
cache using only the digest-derived name ``<sha256>.asset``.  Each unique
cached file is verified against the declared size and SHA-256 before use and
is verified again while it is streamed into a temporary ZIP archive (so a
file that changes unexpectedly cannot be installed).  The temporary archive
contains the original manifest bytes verbatim under ``manifest.json`` and
each declared asset under its manifest-declared path.  Resource bytes are
streamed in bounded chunks and are never all held in memory.

Finally, the existing :meth:`PackInstaller.install` method performs the ZIP,
manifest, resource, conflict, storage, and atomic-publish checks.  The
temporary ZIP is removed on both success and failure, and the cache is opened
read-only.

Trust and concurrency assumptions
--------------------------------
* The manifest bytes must come from the authorized, authenticated manifest
  endpoint (for example ``PackManifestClient.fetch_manifest_bytes``).  They
  are the authority for ``bookId``, ``editionId``, ``packRevision``, asset
  paths, sizes, and SHA-256 digests; this module validates them but does not
  obtain or authenticate them itself.
* The cache directory is trusted and obeys the same **single-writer
  constraint** as :mod:`asset_download`: callers must serialize writers for
  each ``(cache_dir, sha256)`` entry.  No lock file is created or used.  The
  cache is never modified, truncated, repaired, or deleted by this module.
* Cache directories and cache asset files may not be symbolic links (and no
  path component of the cache directory may be a symbolic link).  Only
  regular files named exactly ``<sha256>.asset`` directly inside the cache
  directory are accepted.
* If ``temp_dir`` is omitted, a private file is created with
  :func:`tempfile.mkstemp` in the system temporary directory.  Callers whose
  temporary volume may be smaller than the pack should pass a trusted
  ``temp_dir`` on a volume with enough free space.  Available space for the
  temporary stored ZIP is checked when possible, and disk-full failures are
  reported as safe storage errors.  The installer separately checks space on
  its own library volume.

Exception boundaries
--------------------
Bridge-specific failures derive from :class:`DownloadInstallError`:

* :class:`InstallInputError` -- invalid manifest bytes/pack_id/temp_dir or
  installer argument.
* :class:`ManifestError` -- strict JSON or basic manifest validation failed.
* :class:`ManifestStructureError` -- full installer StoryPack validator
  rejected the manifest (also a ``PackValidationError``).
* :class:`ConflictingDigestSizeError` -- two asset paths declare the same
  SHA-256 with different sizes (also a ``ManifestError``).
* :class:`CachePathError`, :class:`CacheAssetMissingError`,
  :class:`CacheIntegrityError`, :class:`CacheAssetError` -- unsafe, missing,
  corrupt, unreadable, or mismatched cache entries.
* :class:`TempFileError`, :class:`TempStorageError`,
  :class:`TempStorageFullError`, :class:`InsufficientTempSpaceError` -- local
  temporary archive creation/write/space failures.

Errors from ``PackInstaller.install`` itself (for example
``PackConflictError``, ``PackInsufficientStorageError``, ``PackDiskFullError``,
or ``PackValidationError``) are allowed to propagate unchanged after the
temporary ZIP has been cleaned up.  Error messages never include manifest
bytes, asset contents, bearer tokens, or raw OS exception text.

Only the Python 3.10 standard library is used.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import stat
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:  # Imported as part of a package (including a namespace package).
    from . import asset_download as _asset
    from . import installer as _installer
    from . import pack_client as _pc
except ImportError:  # Imported directly with the library directory on sys.path.
    import asset_download as _asset  # type: ignore[no-redef]
    import installer as _installer  # type: ignore[no-redef]
    import pack_client as _pc  # type: ignore[no-redef]

__all__ = [
    "ASSET_SUFFIX",
    "CacheAssetError",
    "CacheAssetMissingError",
    "CacheIntegrityError",
    "CachePathError",
    "ConflictingDigestSizeError",
    "DownloadInstallBridge",
    "DownloadInstallError",
    "InstallInputError",
    "InsufficientTempSpaceError",
    "ManifestError",
    "ManifestStructureError",
    "TempFileError",
    "TempStorageError",
    "TempStorageFullError",
    "install_downloaded_pack",
    "install_downloaded_storypack",
    "install_from_cache",
    "install_pack_from_cache",
]

ASSET_SUFFIX = _asset.ASSET_SUFFIX
_CHUNK_SIZE = 64 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_ZIP_ENTRY_OVERHEAD = 512
_ZIP_FIXED_OVERHEAD = 4096


class DownloadInstallError(Exception):
    """Base class for safe errors raised by the download/install bridge."""


class InstallInputError(DownloadInstallError, _pc.RequestValidationError):
    """A bridge argument (manifest bytes, pack_id, installer, temp_dir) is invalid."""


class ManifestError(DownloadInstallError, _pc.ManifestValidationError):
    """The manifest bytes are not strict UTF-8 JSON or fail basic validation."""


class ManifestStructureError(DownloadInstallError, _installer.PackValidationError):
    """The full StoryPack validator rejected the manifest or its layout."""

    def __init__(self, message: str = "invalid StoryPack manifest", errors=None) -> None:
        _installer.PackValidationError.__init__(self, message, errors)


class ConflictingDigestSizeError(ManifestError):
    """The same asset digest is declared with two different sizes."""

    def __init__(self, message: str = "conflicting sizes for one asset digest") -> None:
        ManifestError.__init__(self, message)


class CacheAssetError(DownloadInstallError, _asset.AssetDownloadError):
    """A cached asset could not be safely read or verified."""


class CachePathError(DownloadInstallError, _asset.CachePathError):
    """A cache directory or asset cache path is unsafe or unusable."""


class CacheAssetMissingError(CacheAssetError):
    """A declared asset is missing from the cache."""


class CacheIntegrityError(CacheAssetError):
    """A cached asset's size or SHA-256 does not match the manifest."""


class TempFileError(DownloadInstallError):
    """A temporary ZIP file or directory could not be created or cleaned."""


class TempStorageError(TempFileError, _installer.PackInstallError):
    """Writing the temporary ZIP file failed."""


class TempStorageFullError(TempStorageError, _installer.PackDiskFullError):
    """Writing the temporary ZIP file encountered exhausted storage."""

    def __init__(
        self,
        message: str = "insufficient storage space for temporary ZIP file",
        *,
        required_bytes: Optional[int] = None,
        available_bytes: Optional[int] = None,
    ) -> None:
        _installer.PackStorageError.__init__(
            self,
            message,
            required_bytes=required_bytes,
            available_bytes=available_bytes,
        )


class InsufficientTempSpaceError(TempStorageError, _installer.PackInsufficientStorageError):
    """Available space on the temporary volume is below the ZIP requirement."""

    def __init__(
        self,
        message: str = "insufficient storage space for temporary ZIP file",
        *,
        required_bytes: Optional[int] = None,
        available_bytes: Optional[int] = None,
    ) -> None:
        _installer.PackStorageError.__init__(
            self,
            message,
            required_bytes=required_bytes,
            available_bytes=available_bytes,
        )


def _validate_pack_id(pack_id: Any) -> str:
    try:
        validated = _pc._validate_identifier(pack_id, "pack_id")
    except _pc.PackClientError as exc:
        raise InstallInputError(str(exc)) from None
    if validated in (".", ".."):
        raise InstallInputError("pack_id must not be '.' or '..'")
    return validated


def _validate_manifest_bytes(manifest_bytes: Any) -> bytes:
    if not isinstance(manifest_bytes, bytes):
        raise InstallInputError("manifest_bytes must be raw UTF-8 bytes")
    if not manifest_bytes:
        raise ManifestError("manifest is empty")
    if len(manifest_bytes) > _pc.MAX_MANIFEST_BYTES:
        raise InstallInputError("manifest_bytes exceeds the maximum manifest size")
    return manifest_bytes


def _parse_and_validate_manifest(
    manifest_bytes: bytes, pack_id: str
) -> Dict[str, Any]:
    try:
        manifest = _pc._decode_strict_json(manifest_bytes)
        _pc._validate_manifest(manifest, pack_id)
    except _pc.PackClientError as exc:
        raise ManifestError(str(exc)) from None
    if type(manifest) is not dict:
        raise ManifestError("manifest must be a JSON object")
    try:
        _installer._validate_manifest_structure(manifest)
    except _installer.PackValidationError as exc:
        raise ManifestStructureError(
            "invalid StoryPack manifest", getattr(exc, "errors", None)
        ) from None
    return manifest


def _validate_asset_layout(manifest: Dict[str, Any]) -> None:
    """Validate asset paths and duplicate-digest size consistency.

    ``_inspect_archive`` in the installer will reject these cases later, but
    checking them before touching the cache or building a temporary ZIP keeps
    error boundaries clear and avoids unnecessary I/O.
    """
    assets = manifest["assets"]
    seen_keys: Dict[str, str] = {}
    manifest_key = unicodedata.normalize("NFC", _installer.MANIFEST_MEMBER).casefold()
    seen_keys[manifest_key] = _installer.MANIFEST_MEMBER
    all_paths = [_installer.MANIFEST_MEMBER]
    sizes_by_digest: Dict[str, int] = {}

    for index, asset in enumerate(assets):
        try:
            path = asset["path"]
            size = asset["size"]
            digest = asset["sha256"]
        except (KeyError, TypeError):
            raise ManifestStructureError(
                "invalid StoryPack manifest",
                [f"asset {index} is missing required fields"],
            ) from None
        if not isinstance(path, str):
            raise ManifestStructureError(
                "invalid StoryPack manifest",
                [f"asset {index} has an invalid path"],
            )
        reason = _installer._unsafe_path_reason(path)
        if reason is not None:
            raise ManifestStructureError(
                "invalid StoryPack manifest",
                [f"asset path {path!r}: {reason}"],
            )
        if path == _installer.MANIFEST_MEMBER or path.startswith(
            _installer.MANIFEST_MEMBER + "/"
        ):
            raise ManifestStructureError(
                "invalid StoryPack manifest",
                [f"asset path {path!r} conflicts with the manifest member"],
            )
        key = unicodedata.normalize("NFC", path).casefold()
        if key in seen_keys:
            raise ManifestStructureError(
                "invalid StoryPack manifest",
                [
                    f"asset path {path!r} conflicts with "
                    f"{seen_keys[key]!r}"
                ],
            )
        seen_keys[key] = path
        all_paths.append(path)

        if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
            raise ManifestStructureError(
                "invalid StoryPack manifest",
                [f"asset {index} has an invalid sha256"],
            )
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ManifestStructureError(
                "invalid StoryPack manifest",
                [f"asset {index} has an invalid size"],
            )
        previous_size = sizes_by_digest.get(digest)
        if previous_size is not None and previous_size != size:
            raise ConflictingDigestSizeError(
                "manifest declares the same asset sha256 with different sizes"
            )
        sizes_by_digest[digest] = size

    # Reject file/directory prefix conflicts such as "a" and "a/b".
    file_keys = set(seen_keys)
    for path in all_paths:
        normalized = unicodedata.normalize("NFC", path).casefold()
        parts = normalized.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            if prefix in file_keys:
                raise ManifestStructureError(
                    "invalid StoryPack manifest",
                    [
                        f"asset path {path!r} conflicts with a file at "
                        f"path prefix {prefix!r}"
                    ],
                )


def _validate_cache_dir(cache_dir: Any) -> str:
    """Validate an existing trusted cache directory without creating it."""
    if not isinstance(cache_dir, (str, os.PathLike)):
        raise CachePathError("cache_dir must be a filesystem path")
    try:
        raw = os.fspath(cache_dir)
    except (TypeError, ValueError):
        raise CachePathError("cache_dir must be a filesystem path") from None
    if not isinstance(raw, str) or not raw or raw.strip() == "" or "\x00" in raw:
        raise CachePathError("cache_dir must be a non-empty local path")
    normalized_separators = raw.replace("\\", "/")
    if any(part == ".." for part in normalized_separators.split("/")):
        raise CachePathError(
            "cache_dir must not contain parent directory components"
        )

    path = os.path.abspath(raw)
    try:
        parts = Path(path).parts
    except (TypeError, ValueError):
        raise CachePathError("cache_dir is not a valid path") from None
    if not parts:
        raise CachePathError("cache_dir is not a valid path")

    current = parts[0]
    for component in parts[1:]:
        current = os.path.join(current, component)
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            raise CachePathError("cache_dir does not exist") from None
        except OSError:
            raise CachePathError("cache_dir is not accessible") from None
        if stat.S_ISLNK(info.st_mode) or os.path.islink(current):
            raise CachePathError("cache_dir must not contain symbolic links")
        if current == path:
            if not stat.S_ISDIR(info.st_mode):
                raise CachePathError("cache_dir is not a directory")
        elif not stat.S_ISDIR(info.st_mode):
            raise CachePathError("cache_dir path component is not a directory")

    if not os.path.isdir(path):
        raise CachePathError("cache_dir is not a directory")
    return path


def _cache_asset_path(cache_root: str, digest: str) -> str:
    if _SHA256_RE.fullmatch(digest) is None:
        raise CachePathError("asset digest is not a lowercase sha256")
    asset_path = os.path.join(cache_root, digest + ASSET_SUFFIX)
    if os.path.dirname(asset_path) != cache_root:
        raise CachePathError("unsafe asset cache path")
    return asset_path


def _cache_asset_info(asset_path: str, digest: str) -> os.stat_result:
    try:
        info = os.lstat(asset_path)
    except FileNotFoundError:
        raise CacheAssetMissingError(
            f"cached asset is missing for sha256 {digest}"
        ) from None
    except OSError:
        raise CacheAssetError("cached asset is not accessible") from None
    if stat.S_ISLNK(info.st_mode) or os.path.islink(asset_path):
        raise CachePathError("cached asset must not be a symbolic link")
    if not stat.S_ISREG(info.st_mode):
        raise CachePathError("cached asset must be a regular file")
    return info


def _verify_cache_asset(asset_path: str, digest: str, expected_size: int) -> None:
    """Verify one cached asset's file type, exact size, and SHA-256."""
    info = _cache_asset_info(asset_path, digest)
    if info.st_size != expected_size:
        raise CacheIntegrityError(
            f"cached asset size does not match manifest for sha256 {digest}"
        )

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(asset_path, flags)
    except OSError:
        raise CacheAssetError("failed to open cached asset") from None
    try:
        try:
            finfo = os.fstat(fd)
        except OSError:
            raise CacheAssetError("failed to inspect cached asset") from None
        if not stat.S_ISREG(finfo.st_mode):
            raise CachePathError("cached asset must be a regular file")
        if finfo.st_size != expected_size:
            raise CacheIntegrityError(
                f"cached asset size does not match manifest for sha256 {digest}"
            )
        hasher = hashlib.sha256()
        total = 0
        while True:
            try:
                chunk = os.read(fd, _CHUNK_SIZE)
            except OSError:
                raise CacheAssetError("failed to read cached asset") from None
            if not chunk:
                break
            total += len(chunk)
            if total > expected_size:
                raise CacheIntegrityError(
                    f"cached asset size does not match manifest for sha256 {digest}"
                )
            hasher.update(chunk)
        if total != expected_size:
            raise CacheIntegrityError(
                f"cached asset size does not match manifest for sha256 {digest}"
            )
        if not hmac.compare_digest(hasher.hexdigest(), digest):
            raise CacheIntegrityError(
                f"cached asset SHA-256 does not match manifest for {digest}"
            )
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _verify_cache_assets(
    cache_root: str, manifest: Dict[str, Any]
) -> Dict[str, str]:
    """Verify every unique declared digest and return ``digest -> path``."""
    unique_sizes: Dict[str, int] = {}
    for asset in manifest["assets"]:
        digest = asset["sha256"]
        size = asset["size"]
        previous_size = unique_sizes.get(digest)
        if previous_size is not None and previous_size != size:
            raise ConflictingDigestSizeError(
                "manifest declares the same asset sha256 with different sizes"
            )
        unique_sizes[digest] = size

    verified: Dict[str, str] = {}
    for digest, size in unique_sizes.items():
        asset_path = _cache_asset_path(cache_root, digest)
        _verify_cache_asset(asset_path, digest, size)
        verified[digest] = asset_path
    return verified


def _resolve_temp_dir(temp_dir: Any) -> str:
    if temp_dir is None:
        try:
            base = tempfile.gettempdir()
        except Exception:
            raise TempFileError("failed to determine a temporary directory") from None
        if not isinstance(base, str) or not base or "\x00" in base:
            raise TempFileError("failed to determine a temporary directory")
        return base
    if not isinstance(temp_dir, (str, os.PathLike)):
        raise TempFileError("temp_dir must be a filesystem path")
    try:
        raw = os.fspath(temp_dir)
    except (TypeError, ValueError):
        raise TempFileError("temp_dir must be a filesystem path") from None
    if not isinstance(raw, str) or not raw or raw.strip() == "" or "\x00" in raw:
        raise TempFileError("temp_dir must be a non-empty local path")
    path = os.path.abspath(raw)
    try:
        if not os.path.isdir(path):
            raise TempFileError("temp_dir must be an existing directory")
    except OSError:
        raise TempFileError("temp_dir is not accessible") from None
    return path


def _temp_zip_required_bytes(manifest_bytes: bytes, manifest: Dict[str, Any]) -> int:
    # ZIP_STORED keeps the archive size predictable from the verified sizes.
    total = len(manifest_bytes)
    for asset in manifest["assets"]:
        total += asset["size"]
    entries = len(manifest["assets"]) + 1
    return total + _ZIP_FIXED_OVERHEAD + _ZIP_ENTRY_OVERHEAD * entries


def _check_temp_space(
    temp_root: str, manifest_bytes: bytes, manifest: Dict[str, Any]
) -> None:
    required = _temp_zip_required_bytes(manifest_bytes, manifest)
    try:
        available = shutil.disk_usage(temp_root).free
    except OSError:
        return
    if available < required:
        raise InsufficientTempSpaceError(
            "insufficient storage space on temporary volume for ZIP file: "
            f"requires {required} bytes but only {available} bytes are available",
            required_bytes=required,
            available_bytes=available,
        )


def _map_temp_storage_error(exc: OSError) -> TempStorageError:
    if _installer._is_no_space_error(exc):
        return TempStorageFullError("insufficient storage space for temporary ZIP file")
    return TempStorageError("failed to write temporary ZIP file")


def _write_manifest_member(archive: zipfile.ZipFile, manifest_bytes: bytes) -> None:
    info = zipfile.ZipInfo(_installer.MANIFEST_MEMBER)
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = (stat.S_IFREG | 0o600) << 16
    with archive.open(info, "w") as member:
        member.write(manifest_bytes)


def _stream_asset_member(
    archive: zipfile.ZipFile,
    relative_path: str,
    asset_path: str,
    digest: str,
    expected_size: int,
) -> None:
    """Stream one cached asset into a ZIP member while re-verifying it."""
    info = zipfile.ZipInfo(relative_path)
    info.compress_type = zipfile.ZIP_STORED
    info.external_attr = (stat.S_IFREG | 0o600) << 16

    # Opening the member can hit temporary-disk OSErrors; those are mapped by
    # the caller.  Cache read failures are mapped to cache errors below.
    member = archive.open(info, "w")
    try:
        source = None
        try:
            source = open(asset_path, "rb")
        except FileNotFoundError:
            raise CacheAssetMissingError(
                f"cached asset is missing for sha256 {digest}"
            ) from None
        except OSError:
            raise CacheAssetError("failed to open cached asset") from None
        try:
            hasher = hashlib.sha256()
            total = 0
            while True:
                try:
                    chunk = source.read(_CHUNK_SIZE)
                except OSError:
                    raise CacheAssetError("failed to read cached asset") from None
                if not chunk:
                    break
                total += len(chunk)
                if total > expected_size:
                    raise CacheIntegrityError(
                        f"cached asset size does not match manifest for sha256 {digest}"
                    )
                hasher.update(chunk)
                member.write(chunk)
            if total != expected_size:
                raise CacheIntegrityError(
                    f"cached asset size does not match manifest for sha256 {digest}"
                )
            if not hmac.compare_digest(hasher.hexdigest(), digest):
                raise CacheIntegrityError(
                    f"cached asset SHA-256 does not match manifest for {digest}"
                )
        finally:
            if source is not None:
                try:
                    source.close()
                except OSError:
                    pass
    except BaseException:
        try:
            member.close()
        except Exception:
            pass
        raise
    else:
        # Propagate temporary-archive write/disk-full errors from finalizing
        # the ZIP member to the caller's OSError mapping.
        member.close()


def _write_temp_zip(fd: int, manifest_bytes: bytes, manifest: Dict[str, Any], verified: Dict[str, str]) -> None:
    try:
        handle = os.fdopen(fd, "wb")
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise TempFileError("failed to open temporary ZIP file") from None

    try:
        with handle:
            try:
                with zipfile.ZipFile(
                    handle,
                    mode="w",
                    compression=zipfile.ZIP_STORED,
                    allowZip64=True,
                ) as archive:
                    _write_manifest_member(archive, manifest_bytes)
                    for asset in manifest["assets"]:
                        digest = asset["sha256"]
                        _stream_asset_member(
                            archive,
                            asset["path"],
                            verified[digest],
                            digest,
                            asset["size"],
                        )
            except (OSError, zipfile.LargeZipFile) as exc:
                if isinstance(exc, zipfile.LargeZipFile):
                    raise TempStorageError(
                        "temporary ZIP exceeds supported archive limits"
                    ) from None
                raise _map_temp_storage_error(exc) from None
            try:
                handle.flush()
                os.fsync(handle.fileno())
            except OSError as exc:
                raise _map_temp_storage_error(exc) from None
    except DownloadInstallError:
        raise
    except OSError as exc:
        raise _map_temp_storage_error(exc) from None


def _remove_temp_file(path: Optional[str]) -> None:
    if not path:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        # Cleanup is best effort; the primary result or error is preserved.
        pass


def _create_temp_zip_file(temp_root: str) -> Tuple[int, str]:
    try:
        return tempfile.mkstemp(
            prefix="storypack-",
            suffix=".zip",
            dir=temp_root,
        )
    except OSError as exc:
        if _installer._is_no_space_error(exc):
            raise TempStorageFullError(
                "insufficient storage space for temporary ZIP file"
            ) from None
        raise TempFileError("failed to create temporary ZIP file") from None


def install_downloaded_pack(
    manifest_bytes: Any,
    pack_id: Any,
    cache_dir: Any,
    installer: Any,
    *,
    temp_dir: Any = None,
):
    """Install a downloaded StoryPack from verified cached assets.

    Args:
        manifest_bytes: Raw UTF-8 manifest bytes from the authorized manifest
            endpoint.
        pack_id: Pack identifier that was requested and must match the
            manifest identity when the manifest declares ``packId``/``pack_id``.
        cache_dir: Existing trusted local cache directory containing
            ``<sha256>.asset`` files.  It is only read, never modified.
        installer: Existing ``PackInstaller`` instance used for final
            validation, conflict detection, and atomic installation.
        temp_dir: Optional existing directory for the temporary ZIP.  When
            omitted, a private temporary file is created in the system
            temporary directory.

    Returns:
        The ``InstalledPack`` returned by ``installer.install``.  Reinstalling
        identical content returns the existing revision with
        ``reused_existing=True``.

    Raises:
        DownloadInstallError: Invalid input, invalid manifest, unsafe/missing/
            corrupt cache entry, or temporary ZIP failure.
        PackInstallError and its subclasses: Errors raised by the final
            ``PackInstaller.install`` call, including same-version conflicts.
    """
    if not callable(getattr(installer, "install", None)):
        raise InstallInputError("installer must be a PackInstaller instance")

    validated_pack_id = _validate_pack_id(pack_id)
    raw_manifest = _validate_manifest_bytes(manifest_bytes)
    manifest = _parse_and_validate_manifest(raw_manifest, validated_pack_id)
    _validate_asset_layout(manifest)

    cache_root = _validate_cache_dir(cache_dir)
    verified = _verify_cache_assets(cache_root, manifest)

    temp_root = _resolve_temp_dir(temp_dir)
    _check_temp_space(temp_root, raw_manifest, manifest)

    temp_path: Optional[str] = None
    try:
        temp_fd, temp_path = _create_temp_zip_file(temp_root)
        _write_temp_zip(temp_fd, raw_manifest, manifest, verified)
        # The installer re-validates the complete archive, verifies every
        # resource digest, detects same-version conflicts, and publishes
        # atomically without touching existing revisions on failure.
        return installer.install(temp_path)
    finally:
        _remove_temp_file(temp_path)


# Convenient descriptive aliases.
install_pack_from_cache = install_downloaded_pack
install_downloaded_storypack = install_downloaded_pack
install_from_cache = install_downloaded_pack


class DownloadInstallBridge:
    """Reusable bound wrapper around :func:`install_downloaded_pack`.

    Args:
        installer: Existing ``PackInstaller`` instance.
        temp_dir: Optional caller-provided temporary directory.
    """

    def __init__(self, installer: Any, *, temp_dir: Any = None) -> None:
        if not callable(getattr(installer, "install", None)):
            raise InstallInputError("installer must be a PackInstaller instance")
        self.installer = installer
        self.temp_dir = temp_dir

    def install(self, manifest_bytes: Any, pack_id: Any, cache_dir: Any):
        """Install one downloaded pack using this bridge's installer/temp_dir."""
        return install_downloaded_pack(
            manifest_bytes,
            pack_id,
            cache_dir,
            self.installer,
            temp_dir=self.temp_dir,
        )

    # Alias for callers naming the bridge operation more explicitly.
    install_pack = install
