"""PACK-01 trusted StoryPack publication service.

This module is an internal, server-side publication operation.  It has no HTTP
endpoint, and ``review_reference`` is supplied by the trusted caller as a
workflow attestation rather than being inferred or generated here.

The manifest file is validated with the repository's canonical StoryPack
manifest validator.  Asset files are verified against the manifest, copied
atomically into a content-addressed asset store while their size and SHA-256
digest are checked again, and then the story pack and immutable publication
metadata are registered in one PostgreSQL transaction.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import stat
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

__all__ = [
    "AssetVerificationError",
    "InvalidPublicationInput",
    "InvalidStoryPackManifest",
    "PublicationConflict",
    "PublicationError",
    "publish_story_pack",
]

_VISIBILITIES = ("public", "family", "class")
_CHUNK_SIZE = 1024 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_RFC3339_RE = re.compile(
    r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})"
    r"T(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})"
    r"(?:\.(?P<fraction>[0-9]{1,9}))?"
    r"(?P<zone>Z|[+-][0-9]{2}:[0-9]{2})"
)


class PublicationError(Exception):
    """Base class for sanitized StoryPack publication failures."""


class InvalidPublicationInput(PublicationError, ValueError):
    """Raised when trusted publication arguments are missing or malformed."""


class PublicationConflict(PublicationError, ValueError):
    """Raised when a revision conflicts with existing or legacy content."""


class AssetVerificationError(PublicationError, ValueError):
    """Raised when an asset cannot be copied or an existing store object is bad."""


def _load_manifest_validator():
    repository_root = Path(__file__).resolve().parents[4]
    validator_path = (
        repository_root
        / "content"
        / "storypack"
        / "validator"
        / "manifest.py"
    )
    module_name = "content.storypack.validator.manifest"
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    if not validator_path.is_file():
        raise PublicationError("StoryPack manifest validator is unavailable")

    repository_text = str(repository_root)
    if repository_text not in sys.path:
        sys.path.append(repository_text)
    try:
        return importlib.import_module(module_name)
    except Exception as exc:
        raise PublicationError(
            f"StoryPack manifest validator cannot be loaded: {exc}"
        ) from exc


_validator = _load_manifest_validator()
ManifestValidationError = _validator.ManifestValidationError


class InvalidStoryPackManifest(PublicationError, ManifestValidationError):
    """Raised when the manifest file or its referenced assets fail validation."""


def _require_path(value, field):
    if value is None:
        raise InvalidPublicationInput(f"{field} is required")
    if not isinstance(value, (str, os.PathLike)):
        raise InvalidPublicationInput(f"{field} must be a filesystem path")
    if isinstance(value, str) and value == "":
        raise InvalidPublicationInput(f"{field} must not be empty")
    return value


def _require_nonblank_text(value, field):
    if type(value) is not str:
        raise InvalidPublicationInput(f"{field} must be a string")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InvalidPublicationInput(
            f"{field} is not valid UTF-8"
        ) from exc
    if not encoded or not value.strip():
        raise InvalidPublicationInput(f"{field} must be non-blank")
    if "\x00" in value:
        raise InvalidPublicationInput(f"{field} contains NUL")
    return value


def _validate_visibility(value):
    if type(value) is not str or value not in _VISIBILITIES:
        raise InvalidPublicationInput(
            "visibility must be public, family or class"
        )
    return value


def _parse_expires_at(value):
    if type(value) is not str:
        raise InvalidStoryPackManifest(
            ["rights.expiresAt: expected an RFC 3339 timestamp"]
        )
    match = _RFC3339_RE.fullmatch(value)
    if match is None:
        raise InvalidStoryPackManifest(
            ["rights.expiresAt: expected an RFC 3339 timestamp"]
        )
    fraction = match.group("fraction") or ""
    microsecond = int((fraction + "000000")[:6])
    try:
        parsed = datetime(
            int(match.group("year")),
            int(match.group("month")),
            int(match.group("day")),
            int(match.group("hour")),
            int(match.group("minute")),
            int(match.group("second")),
            microsecond,
        )
    except ValueError as exc:
        raise InvalidStoryPackManifest(
            [f"rights.expiresAt: invalid timestamp ({exc})"]
        ) from exc

    zone = match.group("zone")
    if zone == "Z":
        tzinfo = timezone.utc
    else:
        sign = 1 if zone[0] == "+" else -1
        hours = int(zone[1:3])
        minutes = int(zone[4:6])
        try:
            tzinfo = timezone(
                sign * timedelta(hours=hours, minutes=minutes)
            )
        except ValueError as exc:
            raise InvalidStoryPackManifest(
                [f"rights.expiresAt: invalid timezone offset ({exc})"]
            ) from exc
    return parsed.replace(tzinfo=tzinfo)


def _canonical_manifest_bytes(manifest):
    try:
        text = json.dumps(
            manifest,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        return text.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise InvalidStoryPackManifest(
            [f"manifest: cannot encode canonical UTF-8 JSON: {exc}"]
        ) from exc


def _resolve_pack_root(asset_root):
    try:
        root_path = Path(asset_root)
    except (TypeError, ValueError) as exc:
        raise AssetVerificationError(f"invalid asset root: {exc}") from exc
    try:
        root_resolved = root_path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise AssetVerificationError(
            f"cannot resolve asset root {str(root_path)!r}: {exc}"
        ) from exc
    if not root_resolved.is_dir():
        raise AssetVerificationError(
            f"asset root {str(root_resolved)!r} is not a directory"
        )
    return root_resolved


def _prepare_store_root(store_root):
    try:
        store_path = Path(store_root)
    except (TypeError, ValueError) as exc:
        raise InvalidPublicationInput(
            f"invalid asset store root: {exc}"
        ) from exc
    try:
        store_path.mkdir(parents=True, exist_ok=True)
        store_resolved = store_path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise InvalidPublicationInput(
            f"cannot prepare asset store root {str(store_path)!r}: {exc}"
        ) from exc
    if not store_resolved.is_dir():
        raise InvalidPublicationInput(
            f"asset store root {str(store_resolved)!r} is not a directory"
        )
    return store_resolved


def _resolve_asset_source(root_resolved, relative_path):
    candidate = root_resolved.joinpath(*relative_path.split("/"))
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise AssetVerificationError(
            f"cannot resolve asset {relative_path!r}: {exc}"
        ) from exc
    if (
        resolved == root_resolved
        or not resolved.is_relative_to(root_resolved)
        or not resolved.is_file()
    ):
        raise AssetVerificationError(
            f"asset {relative_path!r} is not a regular file inside asset root"
        )
    return resolved


def _existing_asset_matches(dest_path, expected_sha256, expected_size):
    try:
        info = dest_path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise AssetVerificationError(
            f"cannot inspect existing stored asset: {exc}"
        ) from exc
    if not stat.S_ISREG(info.st_mode):
        raise AssetVerificationError(
            "existing content-addressed asset path is not a regular file"
        )

    hasher = hashlib.sha256()
    actual_size = 0
    try:
        with dest_path.open("rb") as handle:
            while True:
                chunk = handle.read(_CHUNK_SIZE)
                if not chunk:
                    break
                actual_size += len(chunk)
                hasher.update(chunk)
    except OSError as exc:
        raise AssetVerificationError(
            f"cannot read existing stored asset: {exc}"
        ) from exc

    if actual_size != expected_size or hasher.hexdigest() != expected_sha256:
        raise AssetVerificationError(
            "existing content-addressed asset is corrupt and will not be overwritten"
        )
    return True


def _publish_without_overwrite(temp_path, dest_path, expected_sha256, expected_size):
    if os.name != "nt":
        raise AssetVerificationError(
            "filesystem cannot atomically install content-addressed asset"
        )
    try:
        os.rename(temp_path, dest_path)
        return
    except FileExistsError:
        if not _existing_asset_matches(
            dest_path, expected_sha256, expected_size
        ):
            raise AssetVerificationError(
                "existing content-addressed asset disappeared during publication"
            )
        return
    except OSError as exc:
        raise AssetVerificationError(
            f"cannot atomically store asset: {exc}"
        ) from exc


def _install_temp_asset(temp_path, dest_path, expected_sha256, expected_size):
    for _ in range(3):
        try:
            os.link(temp_path, dest_path)
            return
        except FileExistsError:
            if _existing_asset_matches(
                dest_path, expected_sha256, expected_size
            ):
                return
        except OSError as exc:
            if os.name == "nt":
                _publish_without_overwrite(
                    temp_path, dest_path, expected_sha256, expected_size
                )
                return
            raise AssetVerificationError(
                f"filesystem cannot atomically install asset: {exc}"
            ) from exc
    raise AssetVerificationError(
        "could not install content-addressed asset after concurrent changes"
    )


def _store_asset(store_resolved, source_path, expected_sha256, expected_size):
    if not (
        isinstance(expected_sha256, str)
        and _SHA256_RE.fullmatch(expected_sha256)
    ):
        raise AssetVerificationError("invalid declared asset SHA-256")
    if type(expected_size) is not int or expected_size < 0:
        raise AssetVerificationError("invalid declared asset size")

    dest_path = store_resolved / expected_sha256
    if _existing_asset_matches(dest_path, expected_sha256, expected_size):
        return dest_path

    try:
        temp_fd, temp_name = tempfile.mkstemp(
            prefix=".storypack-asset-", suffix=".part", dir=store_resolved
        )
    except OSError as exc:
        raise AssetVerificationError(
            f"cannot create temporary asset in store: {exc}"
        ) from exc
    temp_path = Path(temp_name)

    try:
        hasher = hashlib.sha256()
        total_size = 0
        try:
            with os.fdopen(temp_fd, "wb") as out:
                temp_fd = -1
                try:
                    with source_path.open("rb") as source:
                        while True:
                            chunk = source.read(_CHUNK_SIZE)
                            if not chunk:
                                break
                            total_size += len(chunk)
                            if total_size > expected_size:
                                raise AssetVerificationError(
                                    "asset is larger than its declared size"
                                )
                            hasher.update(chunk)
                            out.write(chunk)
                except OSError as exc:
                    raise AssetVerificationError(
                        f"cannot read asset file: {exc}"
                    ) from exc
                out.flush()
                os.fsync(out.fileno())
        finally:
            if temp_fd != -1:
                try:
                    os.close(temp_fd)
                except OSError:
                    pass

        if total_size != expected_size:
            raise AssetVerificationError(
                "asset size does not match the verified manifest"
            )
        if hasher.hexdigest() != expected_sha256:
            raise AssetVerificationError(
                "asset SHA-256 does not match the verified manifest"
            )

        _install_temp_asset(
            temp_path, dest_path, expected_sha256, expected_size
        )
        return dest_path
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _copy_verified_assets(manifest, asset_root, store_resolved):
    root_resolved = _resolve_pack_root(asset_root)
    for asset in manifest["assets"]:
        relative_path = asset["path"]
        source_path = _resolve_asset_source(root_resolved, relative_path)
        _store_asset(
            store_resolved,
            source_path,
            asset["sha256"],
            asset["size"],
        )


def _require_rights_unexpired(cur, expires_at):
    cur.execute("SELECT clock_timestamp()")
    db_now = cur.fetchone()[0]
    if expires_at <= db_now:
        raise InvalidPublicationInput(
            "manifest rights have expired according to database clock"
        )


def _advisory_lock(cur, book_id, edition_id, revision):
    material = json.dumps(
        [book_id, edition_id, revision],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(material).digest()
    key = int.from_bytes(digest[:8], "big", signed=True)
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (key,))


def _check_existing_publication(
    cur,
    pack_id,
    canonical_bytes,
    manifest_sha256,
    visibility,
    family_id,
    review_reference,
    class_id=None,
):
    cur.execute(
        """
        SELECT manifest_bytes,
               manifest_sha256,
               visibility,
               family_id,
               review_reference
          FROM story_pack_publications
         WHERE pack_id = %s
        """,
        (pack_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise PublicationConflict(
            "story pack revision already exists without a verified publication"
        )

    stored_bytes = row[0]
    if isinstance(stored_bytes, memoryview):
        stored_bytes = stored_bytes.tobytes()
    elif isinstance(stored_bytes, bytearray):
        stored_bytes = bytes(stored_bytes)

    if stored_bytes != canonical_bytes or row[1] != manifest_sha256:
        raise PublicationConflict(
            "story pack revision is already published with different content"
        )
    if (
        row[2] != visibility
        or row[3] != family_id
        or row[4] != review_reference
    ):
        raise PublicationConflict(
            "story pack revision is already published with different scope, "
            "owner, or review reference"
        )
    if class_id is not None:
        cur.execute("SELECT class_id FROM story_pack_publications WHERE pack_id=%s", (pack_id,))
        if cur.fetchone()[0] != class_id:
            raise PublicationConflict("story pack revision is already published in another class")


def publish_story_pack(
    conn,
    manifest_path=None,
    asset_root=None,
    store_root=None,
    visibility=None,
    family_id=None,
    review_reference=None,
    *,
    manifest_file=None,
    asset_store_root=None,
    class_id=None,
):
    """Validate and publish one StoryPack, returning its story pack id.

    The operation is idempotent for the same verified manifest content, scope,
    family owner and review reference.  Any difference conflicts with the
    existing revision, including a legacy ``story_packs`` row that has no
    verified publication metadata.
    """
    if manifest_path is None:
        manifest_path = manifest_file
    elif manifest_file is not None:
        raise InvalidPublicationInput(
            "supply only one of manifest_path and manifest_file"
        )

    if store_root is None:
        store_root = asset_store_root
    elif asset_store_root is not None:
        raise InvalidPublicationInput(
            "supply only one of store_root and asset_store_root"
        )

    manifest_path = _require_path(manifest_path, "manifest_path")
    asset_root = _require_path(asset_root, "asset_root")
    store_root = _require_path(store_root, "store_root")
    visibility = _validate_visibility(visibility)
    review_reference = _require_nonblank_text(
        review_reference, "review_reference"
    )

    if visibility == "family":
        family_id = _require_nonblank_text(family_id, "family_id")
    else:
        if family_id is not None:
            raise InvalidPublicationInput(
                "family_id is only allowed for family visibility"
            )
    if visibility == "class":
        class_id = _require_nonblank_text(class_id, "class_id")
    elif class_id is not None:
        raise InvalidPublicationInput("class_id is only allowed for class visibility")

    try:
        manifest = _validator.validate_manifest_file(
            manifest_path, root=asset_root, verify_files=True
        )
    except ManifestValidationError as exc:
        raise InvalidStoryPackManifest(exc.errors) from exc

    book_id = manifest["bookId"]
    edition_id = manifest["editionId"]
    revision = manifest["packRevision"]
    expires_at = _parse_expires_at(manifest["rights"]["expiresAt"])
    canonical_bytes = _canonical_manifest_bytes(manifest)
    manifest_sha256 = hashlib.sha256(canonical_bytes).hexdigest()

    with conn.transaction():
        with conn.cursor() as cur:
            _advisory_lock(cur, book_id, edition_id, revision)

            _require_rights_unexpired(cur, expires_at)

            if family_id is not None:
                cur.execute(
                    "SELECT id FROM families WHERE id = %s FOR SHARE",
                    (family_id,),
                )
                if cur.fetchone() is None:
                    raise InvalidPublicationInput(
                        "family_id does not reference an existing family"
                    )
            if class_id is not None:
                cur.execute("SELECT id FROM classrooms WHERE id=%s FOR SHARE", (class_id,))
                if cur.fetchone() is None:
                    raise InvalidPublicationInput("class_id does not reference an existing classroom")

            cur.execute(
                """
                SELECT id
                  FROM story_packs
                 WHERE book_id = %s
                   AND edition_id = %s
                   AND revision = %s
                 FOR UPDATE
                """,
                (book_id, edition_id, revision),
            )
            existing = cur.fetchone()
            if existing is not None:
                existing_id = existing[0]
                _check_existing_publication(
                    cur,
                    existing_id,
                    canonical_bytes,
                    manifest_sha256,
                    visibility,
                    family_id,
                    review_reference,
                    class_id,
                )
                store_resolved = _prepare_store_root(store_root)
                _copy_verified_assets(
                    manifest, asset_root, store_resolved
                )
                _require_rights_unexpired(cur, expires_at)
                return existing_id

            pack_id = str(uuid.uuid4())
            cur.execute(
                """
                INSERT INTO story_packs (
                    id, book_id, edition_id, revision, manifest_key
                )
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (book_id, edition_id, revision) DO NOTHING
                RETURNING id
                """,
                (
                    pack_id,
                    book_id,
                    edition_id,
                    revision,
                    manifest_sha256,
                ),
            )
            inserted = cur.fetchone()
            if inserted is None:
                cur.execute(
                    """
                    SELECT id
                      FROM story_packs
                     WHERE book_id = %s
                       AND edition_id = %s
                       AND revision = %s
                     FOR UPDATE
                    """,
                    (book_id, edition_id, revision),
                )
                raced = cur.fetchone()
                if raced is None:
                    raise PublicationError(
                        "story pack revision conflict could not be resolved"
                    )
                existing_id = raced[0]
                _check_existing_publication(
                    cur,
                    existing_id,
                    canonical_bytes,
                    manifest_sha256,
                    visibility,
                    family_id,
                    review_reference,
                    class_id,
                )
                store_resolved = _prepare_store_root(store_root)
                _copy_verified_assets(
                    manifest, asset_root, store_resolved
                )
                _require_rights_unexpired(cur, expires_at)
                return existing_id

            store_resolved = _prepare_store_root(store_root)
            _copy_verified_assets(manifest, asset_root, store_resolved)
            _require_rights_unexpired(cur, expires_at)

            if class_id is not None:
                cur.execute(
                    """INSERT INTO story_pack_publications (
                        pack_id, manifest_bytes, manifest_sha256, visibility, family_id,
                        review_reference, expires_at, class_id
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (pack_id, canonical_bytes, manifest_sha256, visibility, family_id,
                     review_reference, expires_at, class_id),
                )
                return pack_id
            cur.execute(
                """
                INSERT INTO story_pack_publications (
                    pack_id, manifest_bytes, manifest_sha256, visibility,
                    family_id, review_reference, expires_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    pack_id,
                    canonical_bytes,
                    manifest_sha256,
                    visibility,
                    family_id,
                    review_reference,
                    expires_at,
                ),
            )
            return pack_id
