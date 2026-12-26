"""Install formal StoryPack v1 ZIP archives into a local library.

The installer accepts only a local ZIP file, validates its manifest with the
read-only validator in ``content/storypack/validator/manifest.py``, verifies
every declared asset's size and SHA-256, and publishes a completely staged
pack with one same-volume directory rename.  A failed install never modifies
an already installed revision.

Layout (all path components are derived safely from the identifiers)::

    <library_root>/books/b-<sha256(bookId)>/e-<sha256(editionId)>/r<revision>/

Each published revision directory contains ``manifest.json``, the declared
assets, and one internal metadata file used for idempotence and conflict
checks.  Staging directories live under ``<library_root>/.staging`` so every
staged tree is on the same filesystem as its final destination.

Only the Python 3.10 standard library is used.  No network access is made.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from content.storypack.validator.manifest import (
        ManifestValidationError,
        validate_manifest,
    )
except ModuleNotFoundError:  # Support importing this file without repo root on sys.path.
    import importlib.util

    _VALIDATOR_PATH = (
        Path(__file__).resolve().parents[3]
        / "content"
        / "storypack"
        / "validator"
        / "manifest.py"
    )
    _SPEC = importlib.util.spec_from_file_location(
        "_storypack_manifest_validator_for_installer", _VALIDATOR_PATH
    )
    if _SPEC is None or _SPEC.loader is None:
        raise
    _VALIDATOR_MODULE = importlib.util.module_from_spec(_SPEC)
    _SPEC.loader.exec_module(_VALIDATOR_MODULE)
    ManifestValidationError = _VALIDATOR_MODULE.ManifestValidationError
    validate_manifest = _VALIDATOR_MODULE.validate_manifest


__all__ = [
    "InstalledPack",
    "MANIFEST_MEMBER",
    "PackConflictError",
    "PackInstallError",
    "PackInstallationError",
    "PackInstaller",
    "PackValidationError",
    "available_old_versions",
    "get_available_versions",
    "install_pack",
]

MANIFEST_MEMBER = "manifest.json"

_STAGING_DIR_NAME = ".staging"
_META_PREFIX = ".pack-meta"
_META_NAME_RE = re.compile(r"\.pack-meta(?:-[0-9]+)?\.json")
_META_FORMAT_VERSION = 1
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_REVISION_DIR_RE = re.compile(r"r([1-9][0-9]*)")
_READ_CHUNK_SIZE = 1024 * 1024

_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{number}" for number in range(1, 10)}
    | {f"LPT{number}" for number in range(1, 10)}
)

_ZIP_READ_ERRORS = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    OSError,
    EOFError,
    RuntimeError,
    NotImplementedError,
    ValueError,
)


class PackInstallError(Exception):
    """Base class for all installer failures."""


class PackValidationError(PackInstallError):
    """Raised when the ZIP, manifest, paths, or resource verification fail.

    ``errors`` holds detailed validation error strings when available.
    """

    def __init__(self, message, errors=None):
        self.errors = list(errors or ())
        if self.errors:
            details = "\n".join(f"- {error}" for error in self.errors)
            message = f"{message}:\n{details}"
        super().__init__(message)


PackInstallationError = PackInstallError


class PackConflictError(PackInstallError):
    """Raised when a revision already exists with different or unverifiable content."""


@dataclass(frozen=True)
class InstalledPack:
    """Metadata and location of one fully installed pack revision."""

    book_id: str
    edition_id: str
    pack_revision: int
    content_digest: str
    root: Path
    manifest: dict[str, Any]
    reused_existing: bool = False


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonblank_str(value):
    return isinstance(value, str) and value.strip() != ""


def _unsafe_path_reason(path):
    """Return why ``path`` is not a safe relative POSIX path, or None."""
    for character in path:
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


def _no_duplicate_object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key {key!r}")
        result[key] = value
    return result


def _reject_json_constant(token):
    raise ValueError(f"non-standard JSON constant {token!r}")


def _parse_json_bytes(data, label):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PackValidationError(f"{label}: not valid UTF-8: {exc}") from exc
    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, RecursionError) as exc:
        raise PackValidationError(f"{label}: invalid JSON: {exc}") from exc


def _validate_manifest_structure(manifest):
    try:
        validate_manifest(manifest, root=None, verify_files=False)
    except ManifestValidationError as exc:
        raise PackValidationError("invalid StoryPack manifest", exc.errors) from exc


def _asset_paths(manifest):
    return [asset["path"] for asset in manifest["assets"]]


def _content_digest(manifest):
    """Canonical digest of the complete validated pack content."""
    payload = json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(b"storypack-v1\0" + payload).hexdigest()


def _choose_meta_name(asset_paths):
    occupied = set(asset_paths)
    counter = 0
    while True:
        if counter == 0:
            name = f"{_META_PREFIX}.json"
        else:
            name = f"{_META_PREFIX}-{counter}.json"
        if name not in occupied and not any(
            path.startswith(name + "/") for path in occupied
        ):
            return name
        counter += 1


def _encode_identifier(prefix, value):
    if not _is_nonblank_str(value):
        raise ValueError("identifier must be a non-blank string")
    # A hash keeps the path fixed-length, case-collision-free, and free of any
    # user-controlled traversal characters.
    encoded = hashlib.sha256(
        value.encode("utf-8", "surrogatepass")
    ).hexdigest()
    return f"{prefix}-{encoded}"


def _inspect_archive(archive):
    """Validate member names/layout, returning ``(files, directories)``.

    ``files`` maps safe relative paths to their ``ZipInfo``.  Duplicate and
    case-colliding members, symlink/special members, encrypted members, and
    file/directory path conflicts are rejected here before any extraction.
    """
    files = {}
    directories = set()
    seen = {}
    file_keys = set()

    for info in archive.infolist():
        name = info.filename
        if not isinstance(name, str) or name == "":
            raise PackValidationError("ZIP contains a member with an empty name")

        is_directory = name.endswith("/")
        relative_path = name[:-1] if is_directory else name
        if relative_path == "":
            raise PackValidationError(f"unsafe ZIP member path {name!r}")

        reason = _unsafe_path_reason(relative_path)
        if reason is not None:
            raise PackValidationError(
                f"unsafe ZIP member path {name!r}: {reason}"
            )

        normalized_key = unicodedata.normalize("NFC", relative_path).casefold()
        if normalized_key in seen:
            raise PackValidationError(
                f"duplicate ZIP member {name!r} conflicts with "
                f"{seen[normalized_key]!r}"
            )
        seen[normalized_key] = name

        mode = info.external_attr >> 16
        file_type = stat.S_IFMT(mode)
        if is_directory:
            if file_type not in (0, stat.S_IFDIR):
                raise PackValidationError(
                    f"ZIP directory member {name!r} has an invalid file type"
                )
            directories.add(relative_path)
        else:
            if file_type not in (0, stat.S_IFREG):
                raise PackValidationError(
                    f"ZIP member {name!r} is not a regular file"
                )
            if info.flag_bits & 0x1:
                raise PackValidationError(
                    f"encrypted ZIP member {name!r} is not supported"
                )
            files[relative_path] = info
            file_keys.add(normalized_key)

    # Reject layouts where one member path is used as both a file and a
    # directory prefix (for example file "a" and file "a/b").
    for relative_path in list(files) + list(directories):
        key = unicodedata.normalize("NFC", relative_path).casefold()
        parts = key.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            if prefix in file_keys:
                raise PackValidationError(
                    f"ZIP member {relative_path!r} conflicts with a file at "
                    f"path prefix {prefix!r}"
                )

    return files, directories


def _read_zip_member(archive, info):
    try:
        with archive.open(info, "r") as handle:
            data = handle.read()
    except _ZIP_READ_ERRORS as exc:
        raise PackValidationError(
            f"cannot read ZIP member {info.filename!r}: {exc}"
        ) from exc
    if len(data) != info.file_size:
        raise PackValidationError(
            f"corrupt ZIP member {info.filename!r}: expected {info.file_size} "
            f"bytes, read {len(data)}"
        )
    return data


def _check_resource_set(files, directories, asset_paths):
    expected_files = {MANIFEST_MEMBER} | set(asset_paths)
    actual_files = set(files)
    missing = sorted(expected_files - actual_files)
    extra = sorted(actual_files - expected_files)

    allowed_directories = set()
    for relative_path in expected_files:
        parts = relative_path.split("/")
        for index in range(1, len(parts)):
            allowed_directories.add("/".join(parts[:index]))
    extra_directories = sorted(directories - allowed_directories)

    errors = []
    if missing:
        errors.append(
            "missing ZIP resources declared by the manifest: "
            + ", ".join(repr(path) for path in missing)
        )
    if extra:
        errors.append(
            "unexpected extra ZIP resources not declared by the manifest: "
            + ", ".join(repr(path) for path in extra)
        )
    if extra_directories:
        errors.append(
            "unexpected extra ZIP directories: "
            + ", ".join(repr(path) for path in extra_directories)
        )
    if errors:
        raise PackValidationError(
            "ZIP contents do not match declared manifest resources", errors
        )


def _write_staged_file(stage_dir, relative_path, data):
    destination = stage_dir.joinpath(*relative_path.split("/"))
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as handle:
            handle.write(data)
    except OSError as exc:
        raise PackInstallError(
            f"failed to stage {relative_path!r}: {exc}"
        ) from exc


def _extract_asset(archive, info, stage_dir, relative_path):
    destination = stage_dir.joinpath(*relative_path.split("/"))
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PackInstallError(
            f"failed to stage {relative_path!r}: {exc}"
        ) from exc
    try:
        source = archive.open(info, "r")
    except _ZIP_READ_ERRORS as exc:
        raise PackValidationError(
            f"cannot read ZIP member {info.filename!r}: {exc}"
        ) from exc
    try:
        output = destination.open("xb")
    except OSError as exc:
        try:
            source.close()
        except OSError:
            pass
        raise PackInstallError(
            f"failed to stage {relative_path!r}: {exc}"
        ) from exc

    total = 0
    try:
        with source, output:
            while True:
                try:
                    chunk = source.read(_READ_CHUNK_SIZE)
                except _ZIP_READ_ERRORS as exc:
                    raise PackValidationError(
                        f"cannot read ZIP member {info.filename!r}: {exc}"
                    ) from exc
                if not chunk:
                    break
                total += len(chunk)
                try:
                    output.write(chunk)
                except OSError as exc:
                    raise PackInstallError(
                        f"failed to stage {relative_path!r}: {exc}"
                    ) from exc
    except PackInstallError:
        raise
    except _ZIP_READ_ERRORS as exc:
        raise PackValidationError(
            f"cannot read ZIP member {info.filename!r}: {exc}"
        ) from exc
    except OSError as exc:
        raise PackInstallError(
            f"failed to stage {relative_path!r}: {exc}"
        ) from exc

    if total != info.file_size:
        raise PackValidationError(
            f"corrupt ZIP member {info.filename!r}: expected {info.file_size} "
            f"bytes, extracted {total}"
        )


def _validate_staged(stage_dir, manifest):
    try:
        validate_manifest(manifest, root=stage_dir, verify_files=True)
    except ManifestValidationError as exc:
        raise PackValidationError(
            "StoryPack resource verification failed", exc.errors
        ) from exc


def _write_metadata(path, manifest, digest):
    payload = {
        "installerMetaVersion": _META_FORMAT_VERSION,
        "bookId": manifest["bookId"],
        "editionId": manifest["editionId"],
        "packRevision": manifest["packRevision"],
        "contentDigest": digest,
    }
    text = json.dumps(payload, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise PackInstallError(f"failed to write install metadata: {exc}") from exc


def _is_valid_metadata(value):
    return (
        isinstance(value, dict)
        and _is_int(value.get("installerMetaVersion"))
        and value.get("installerMetaVersion") == _META_FORMAT_VERSION
        and _is_nonblank_str(value.get("bookId"))
        and _is_nonblank_str(value.get("editionId"))
        and _is_int(value.get("packRevision"))
        and value.get("packRevision") >= 1
        and isinstance(value.get("contentDigest"), str)
        and _SHA256_RE.fullmatch(value["contentDigest"]) is not None
    )


def _metadata_paths(revision_dir, manifest=None):
    yielded = set()
    if manifest is not None:
        try:
            preferred = revision_dir / _choose_meta_name(_asset_paths(manifest))
        except (KeyError, TypeError):
            preferred = None
        if preferred is not None and preferred.is_file():
            yield preferred
            yielded.add(preferred.name)
    try:
        children = sorted(revision_dir.iterdir(), key=lambda entry: entry.name)
    except OSError:
        return
    for child in children:
        if child.name in yielded:
            continue
        if _META_NAME_RE.fullmatch(child.name) and child.is_file():
            yield child


def _read_metadata(revision_dir, manifest=None):
    for path in _metadata_paths(revision_dir, manifest):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        try:
            value = _parse_json_bytes(data, f"metadata {path.name!r}")
        except PackInstallError:
            continue
        if _is_valid_metadata(value):
            return value
    return None


def _read_installed_manifest(revision_dir):
    path = revision_dir / MANIFEST_MEMBER
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise PackValidationError(
            f"cannot read installed manifest {path}: {exc}"
        ) from exc
    return _parse_json_bytes(data, "installed manifest.json")


class PackInstaller:
    """Install and query offline StoryPack revisions in one library root."""

    def __init__(self, library_root):
        self.library_root = Path(library_root)

    @property
    def root(self):
        """Alias for ``library_root``."""
        return self.library_root

    # ------------------------------------------------------------------
    # Query API
    # ------------------------------------------------------------------
    @staticmethod
    def _require_identifier(value, label):
        if not _is_nonblank_str(value):
            raise ValueError(f"{label} must be a non-blank string")
        return value

    @staticmethod
    def _require_revision(value):
        if not (_is_int(value) and value >= 1):
            raise ValueError("pack_revision must be a positive integer")
        return value

    def _edition_root(self, book_id, edition_id):
        return (
            self.library_root
            / "books"
            / _encode_identifier("b", book_id)
            / _encode_identifier("e", edition_id)
        )

    @staticmethod
    def _revision_dir_name(pack_revision):
        return f"r{pack_revision}"

    def _revision_dir(self, book_id, edition_id, pack_revision):
        return self._edition_root(book_id, edition_id) / self._revision_dir_name(
            pack_revision
        )

    def _read_installed_version(self, revision_dir, verify=False):
        if not revision_dir.is_dir():
            return None
        try:
            manifest = _read_installed_manifest(revision_dir)
            try:
                validate_manifest(
                    manifest,
                    root=revision_dir if verify else None,
                    verify_files=verify,
                )
            except ManifestValidationError:
                return None
            meta = _read_metadata(revision_dir, manifest)
            if meta is None:
                return None
            if (
                meta["bookId"] != manifest["bookId"]
                or meta["editionId"] != manifest["editionId"]
                or meta["packRevision"] != manifest["packRevision"]
                or self._revision_dir_name(manifest["packRevision"])
                != revision_dir.name
                or meta["contentDigest"] != _content_digest(manifest)
            ):
                return None
        except (PackInstallError, OSError, UnicodeError, ValueError, KeyError):
            return None

        return InstalledPack(
            book_id=manifest["bookId"],
            edition_id=manifest["editionId"],
            pack_revision=manifest["packRevision"],
            content_digest=meta["contentDigest"],
            root=revision_dir,
            manifest=manifest,
            reused_existing=False,
        )

    def list_versions(self, book_id, edition_id, *, verify=False):
        """Return installed revisions for ``(book_id, edition_id)`` ascending."""
        self._require_identifier(book_id, "book_id")
        self._require_identifier(edition_id, "edition_id")
        edition_dir = self._edition_root(book_id, edition_id)
        try:
            children = list(edition_dir.iterdir())
        except OSError:
            return []

        versions = []
        for child in children:
            match = _REVISION_DIR_RE.fullmatch(child.name)
            if match is None or not child.is_dir():
                continue
            version = self._read_installed_version(child, verify=verify)
            if version is None:
                continue
            if (
                version.book_id != book_id
                or version.edition_id != edition_id
                or self._revision_dir_name(version.pack_revision) != child.name
            ):
                continue
            versions.append(version)
        versions.sort(key=lambda item: item.pack_revision)
        return versions

    def available_versions(self, book_id, edition_id, *, verify=False):
        """Alias for :meth:`list_versions`."""
        return self.list_versions(book_id, edition_id, verify=verify)

    def get_installed(self, book_id, edition_id, pack_revision, *, verify=False):
        """Return the installed revision, or ``None`` if it is not available."""
        self._require_identifier(book_id, "book_id")
        self._require_identifier(edition_id, "edition_id")
        self._require_revision(pack_revision)
        revision_dir = self._revision_dir(book_id, edition_id, pack_revision)
        version = self._read_installed_version(revision_dir, verify=verify)
        if version is None:
            return None
        if (
            version.book_id != book_id
            or version.edition_id != edition_id
            or version.pack_revision != pack_revision
        ):
            return None
        return version

    def get_installed_version(self, book_id, edition_id, pack_revision, *, verify=False):
        """Alias for :meth:`get_installed`."""
        return self.get_installed(
            book_id, edition_id, pack_revision, verify=verify
        )

    def available_old_versions(
        self, book_id, edition_id, current_revision=None, *, verify=False
    ):
        """Return installed revisions older than ``current_revision``.

        When ``current_revision`` is omitted, the highest installed revision is
        treated as the current one.  Results are ordered from oldest to newest.
        """
        versions = self.list_versions(book_id, edition_id, verify=verify)
        if current_revision is None:
            if not versions:
                return []
            cutoff = max(version.pack_revision for version in versions)
        else:
            cutoff = self._require_revision(current_revision)
        return [
            version
            for version in versions
            if version.pack_revision < cutoff
        ]

    # ------------------------------------------------------------------
    # Install API
    # ------------------------------------------------------------------
    def _create_stage_dir(self):
        staging_root = self.library_root / _STAGING_DIR_NAME
        try:
            staging_root.mkdir(parents=True, exist_ok=True)
            stage_dir = staging_root / uuid.uuid4().hex
            stage_dir.mkdir(exist_ok=False)
        except OSError as exc:
            raise PackInstallError(
                f"cannot create staging directory under {staging_root}: {exc}"
            ) from exc
        return stage_dir

    def _cleanup_staging_root(self):
        try:
            (self.library_root / _STAGING_DIR_NAME).rmdir()
        except OSError:
            pass

    def _cleanup_empty_parents(self, directory):
        current = directory
        while current != self.library_root and current.parent != current:
            try:
                current.rmdir()
            except OSError:
                break
            current = current.parent

    def _existing_result(self, final_dir, manifest, digest):
        if not final_dir.is_dir():
            raise PackConflictError(
                f"install target {final_dir} exists and is not a directory"
            )
        meta = _read_metadata(final_dir, manifest)
        if meta is None:
            raise PackConflictError(
                f"existing install at {final_dir} has no valid installer metadata"
            )
        if (
            meta["bookId"] != manifest["bookId"]
            or meta["editionId"] != manifest["editionId"]
            or meta["packRevision"] != manifest["packRevision"]
        ):
            raise PackConflictError(
                f"existing install at {final_dir} belongs to a different pack identity"
            )
        if meta["contentDigest"] != digest:
            raise PackConflictError(
                f"{manifest['bookId']}/{manifest['editionId']} revision "
                f"{manifest['packRevision']} is already installed with different content"
            )

        # Same version and same digest: verify the existing files are intact
        # before reporting a successful idempotent install.
        try:
            existing_manifest = _read_installed_manifest(final_dir)
            validate_manifest(existing_manifest, root=final_dir, verify_files=True)
            existing_digest = _content_digest(existing_manifest)
        except (PackInstallError, ManifestValidationError) as exc:
            raise PackConflictError(
                f"existing install at {final_dir} cannot be verified: {exc}"
            ) from exc
        if (
            existing_digest != digest
            or existing_digest != meta["contentDigest"]
        ):
            raise PackConflictError(
                f"existing install at {final_dir} has inconsistent content"
            )
        return InstalledPack(
            book_id=manifest["bookId"],
            edition_id=manifest["editionId"],
            pack_revision=manifest["packRevision"],
            content_digest=digest,
            root=final_dir,
            manifest=existing_manifest,
            reused_existing=True,
        )

    def _publish(self, stage_dir, final_dir, manifest, digest):
        parent = final_dir.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
            os.rename(stage_dir, final_dir)
        except OSError as exc:
            if final_dir.is_dir():
                return self._existing_result(final_dir, manifest, digest)
            self._cleanup_empty_parents(parent)
            raise PackInstallError(
                f"failed to publish pack atomically to {final_dir}: {exc}"
            ) from exc
        return InstalledPack(
            book_id=manifest["bookId"],
            edition_id=manifest["editionId"],
            pack_revision=manifest["packRevision"],
            content_digest=digest,
            root=final_dir,
            manifest=manifest,
            reused_existing=False,
        )

    def _resolve_input(self, zip_path):
        if not isinstance(zip_path, (str, os.PathLike)):
            raise PackValidationError(
                "zip_path must be a local filesystem path"
            )
        try:
            source = Path(zip_path)
        except (TypeError, ValueError) as exc:
            raise PackValidationError(f"invalid zip path: {exc}") from exc
        try:
            is_file = source.is_file()
        except OSError as exc:
            raise PackValidationError(
                f"cannot access ZIP file {str(source)!r}: {exc}"
            ) from exc
        if not is_file:
            raise PackValidationError(
                f"input pack is not an existing local ZIP file: {str(source)!r}"
            )
        return source

    def install(self, zip_path):
        """Validate and atomically install one local formal StoryPack v1 ZIP.

        Returns an :class:`InstalledPack`.  Reinstalling the same revision with
        the same content is idempotent (``reused_existing`` is True).  A
        different or unverifiable existing content at the same revision raises
        :class:`PackConflictError` without touching it.  Any validation,
        staging, or publish failure raises :class:`PackInstallError` and leaves
        already installed revisions unchanged.
        """
        source = self._resolve_input(zip_path)
        stage_dir = None
        try:
            try:
                archive = zipfile.ZipFile(source, "r")
            except _ZIP_READ_ERRORS as exc:
                raise PackValidationError(
                    f"cannot open ZIP archive {str(source)!r}: {exc}"
                ) from exc

            with archive:
                files, directories = _inspect_archive(archive)
                if MANIFEST_MEMBER not in files:
                    raise PackValidationError(
                        f"ZIP archive is missing required {MANIFEST_MEMBER!r}"
                    )
                manifest_bytes = _read_zip_member(
                    archive, files[MANIFEST_MEMBER]
                )
                manifest = _parse_json_bytes(
                    manifest_bytes, f"ZIP member {MANIFEST_MEMBER!r}"
                )
                _validate_manifest_structure(manifest)
                asset_paths = _asset_paths(manifest)
                if MANIFEST_MEMBER in asset_paths:
                    raise PackValidationError(
                        f"asset path {MANIFEST_MEMBER!r} conflicts with the manifest member"
                    )
                _check_resource_set(files, directories, asset_paths)
                digest = _content_digest(manifest)
                final_dir = self._revision_dir(
                    manifest["bookId"],
                    manifest["editionId"],
                    manifest["packRevision"],
                )

                stage_dir = self._create_stage_dir()
                _write_staged_file(stage_dir, MANIFEST_MEMBER, manifest_bytes)
                for relative_path in sorted(asset_paths):
                    _extract_asset(
                        archive, files[relative_path], stage_dir, relative_path
                    )
                _validate_staged(stage_dir, manifest)

                meta_name = _choose_meta_name(asset_paths)
                _write_metadata(stage_dir / meta_name, manifest, digest)

            if final_dir.exists():
                return self._existing_result(final_dir, manifest, digest)
            return self._publish(stage_dir, final_dir, manifest, digest)
        finally:
            if stage_dir is not None:
                try:
                    if stage_dir.exists():
                        shutil.rmtree(stage_dir)
                except OSError:
                    pass
                self._cleanup_staging_root()


def install_pack(library_root, zip_path):
    """Convenience wrapper around ``PackInstaller(library_root).install``."""
    return PackInstaller(library_root).install(zip_path)


def get_available_versions(library_root, book_id, edition_id, *, verify=False):
    """Convenience wrapper around ``PackInstaller.list_versions``."""
    return PackInstaller(library_root).list_versions(
        book_id, edition_id, verify=verify
    )


def available_old_versions(
    library_root, book_id, edition_id, current_revision=None, *, verify=False
):
    """Convenience wrapper around ``PackInstaller.available_old_versions``."""
    return PackInstaller(library_root).available_old_versions(
        book_id, edition_id, current_revision, verify=verify
    )
