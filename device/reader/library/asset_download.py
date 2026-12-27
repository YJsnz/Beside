"""Bounded, resumable HTTPS downloader for authorized StoryPack assets.

The server contract implemented by this module is::

    GET /v1/packs/{pack_id}/assets/{sha256}?profile_id=...&delivery_id=...
    GET /v1/packs/{pack_id}/assets/{sha256}?profile_id=...&assignment_id=...
    Range: bytes=N-            (optional)

The optional ``delivery_id`` identifies a family delivery and the optional
``assignment_id`` identifies a class assignment.  They are strictly mutually
exclusive: supplying both (even an empty string for either one), or supplying
an invalid identifier, is rejected before a token is requested or any network
request is sent.  The original class-assignment call remains compatible, and a
delivery download must omit ``assignment_id`` by passing ``None``.

A ``200`` response must contain the complete asset, an exact
``ETag: "<sha256>"`` header, and an exact ``Content-Length``.  A ``206``
response must contain the same exact ETag, the exact remaining
``Content-Length``, and a strict
``Content-Range: bytes N-(size-1)/size`` header.  Redirects are never
followed, only HTTPS base URLs are accepted, and authentication uses one
bearer token obtained from the configured token provider for one request.

The expected ``sha256`` and ``size`` supplied by the caller are assumed to
come from a StoryPack manifest that has already been validated by the
installer.  The downloader never trusts the server to define the expected
identity: the response ETag, length, range, and final bytes are all checked
against those trusted values.

Cache layout and safety
-----------------------

Files are stored in the supplied trusted local cache directory using only the
validated lowercase SHA-256 digest as the file name:

* ``<sha256>.part`` is an incomplete, contiguous prefix used for resumable
  transfers.
* ``<sha256>.asset`` is a completed file whose length and SHA-256 have been
  verified.

Symbolic links and other non-regular files are rejected for both the cache
directory (including its existing components) and the two asset files.  The
digest and URL identifiers (``pack_id``, ``profile_id``, ``assignment_id``,
and ``delivery_id``) are strictly validated and percent-encoded, so
caller-supplied values cannot escape the cache directory or alter the target
host or endpoint.

Transfer behaviour
------------------

* A verified completed ``.asset`` file is reused without any network request.
* Otherwise an existing bounded ``.part`` prefix is resumed with one
  ``Range: bytes=N-`` request.  A strict ``206`` response is appended only
  after its range headers are validated.
* If the server ignores ``Range`` and returns a valid full ``200`` response,
  the partial file is safely truncated and rewritten from byte zero.
* Reads strictly call ``read(amount)`` and are bounded by the expected size
  and by the response's declared ``Content-Length``; there is no fallback to
  an unbounded ``read()``.  Too many bytes, malformed headers, an invalid body
  chunk type, or a final digest mismatch remove the damaged partial data and
  raise a safe error.
* A transport failure, body-read exception, or premature EOF keeps the
  bounded contiguous partial prefix for a later explicit resume.  A premature
  EOF still raises a safe :class:`AssetLengthError`.  There are no automatic
  retries or retry loops: each call performs at most one request.
* Successfully verified data is promoted to ``.asset`` with ``os.replace``
  (an atomic rename on the same filesystem).
* Zero-length assets are valid manifest entries.  Their expected digest must
  be the SHA-256 of the empty byte string (otherwise the request fails before
  touching the network).  A valid zero-length asset is fetched with a normal
  ``200`` request carrying ``Content-Length: 0`` and produces an empty
  ``.asset`` file; no ``Range`` request is ever made for it.

Concurrency
-----------

**Single-writer constraint:** the caller must serialize writers for the same
``(cache_dir, sha256)`` pair (for example with one download worker per cache
directory).  No cross-process lock file is used, so two simultaneous writers
for the same asset can overwrite or unlink each other's ``.part`` or
``.asset`` file.  Concurrent downloads of different digests are independent.

Only the Python standard library is used.  The module reuses the validation
and safe network/error facilities from :mod:`pack_client`.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import stat
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, urlunsplit

try:  # Imported as part of a package (including a namespace package).
    from . import pack_client as _pc
except ImportError:  # Imported directly with the library directory on sys.path.
    import pack_client as _pc  # type: ignore[no-redef]

__all__ = [
    "ASSET_SUFFIX",
    "AssetAuthenticationError",
    "AssetDownloadClient",
    "AssetDownloadError",
    "AssetDownloader",
    "AssetHttpStatusError",
    "AssetIdentifierError",
    "AssetIntegrityError",
    "AssetLengthError",
    "AssetRedirectError",
    "AssetRequestError",
    "AssetResponseError",
    "AssetResponseTooLarge",
    "AuthenticationError",
    "CachePathError",
    "ClientConfigurationError",
    "DEFAULT_TIMEOUT",
    "EMPTY_SHA256",
    "HttpStatusError",
    "InvalidIdentifierError",
    "InvalidTokenError",
    "NetworkError",
    "PART_SUFFIX",
    "PackAssetClient",
    "PackAssetDownloader",
    "RequestValidationError",
    "ResponseError",
    "StoryPackAssetDownloader",
    "TokenError",
    "TokenProviderError",
    "download_asset",
    "download_pack_asset",
]

DEFAULT_TIMEOUT = _pc.DEFAULT_TIMEOUT
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
PART_SUFFIX = ".part"
ASSET_SUFFIX = ".asset"
ENDPOINT_PREFIX = _pc.ENDPOINT_PREFIX
ASSET_PATH_SEGMENT = "assets"

_READ_CHUNK_SIZE = 64 * 1024
_HASH_CHUNK_SIZE = 128 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_DECIMAL_RE = re.compile(r"[0-9]+")
_CONTENT_RANGE_RE = re.compile(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)")

# Public aliases of the safe errors and validation helpers from pack_client.
AuthenticationError = _pc.AuthenticationError
ClientConfigurationError = _pc.ClientConfigurationError
HttpStatusError = _pc.HttpStatusError
InvalidIdentifierError = _pc.InvalidIdentifierError
InvalidTokenError = _pc.InvalidTokenError
NetworkError = _pc.NetworkError
RequestValidationError = _pc.RequestValidationError
ResponseError = _pc.ResponseError
TokenError = _pc.TokenError
TokenProviderError = _pc.TokenProviderError


class AssetDownloadError(_pc.PackClientError):
    """Base class for all safe errors raised by the asset downloader."""


class AssetRequestError(_pc.RequestValidationError, AssetDownloadError):
    """An asset request argument (digest, size, cache path, ...) is invalid."""


class AssetIdentifierError(_pc.InvalidIdentifierError, AssetDownloadError):
    """A pack, profile, assignment, or delivery identifier is invalid."""


class _MutuallyExclusiveIdentifierError(AssetIdentifierError, AssetRequestError):
    """Both assignment_id and delivery_id were supplied to one request."""


class CachePathError(AssetRequestError):
    """A cache directory or cache file path is unsafe or unusable."""


class AssetResponseError(_pc.ResponseError, AssetDownloadError):
    """The asset response headers or body violated the response contract."""


class AssetResponseTooLarge(_pc.ResponseTooLarge, AssetResponseError):
    """The response body exceeded the size permitted by the trusted manifest."""


class AssetIntegrityError(AssetDownloadError, _pc.ResponseError):
    """The received asset failed final length or SHA-256 verification."""


class AssetLengthError(AssetIntegrityError):
    """The received asset ended before the expected length was reached."""


class AssetAuthenticationError(_pc.AuthenticationError):
    """The server rejected the device credential with HTTP 401 or 403."""

    _message_prefix = "asset authentication failed"


class AssetRedirectError(_pc.RedirectError):
    """A redirect response was rejected without following it."""

    _message_prefix = "asset redirect response rejected"


class AssetHttpStatusError(_pc.HttpStatusError):
    """The server returned a non-success HTTP status for an asset request."""

    _message_prefix = "asset request failed"


def _validate_sha256(value: Any) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise AssetRequestError(
            "sha256 must be a lowercase 64-character hexadecimal digest"
        )
    return value


def _validate_size(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AssetRequestError("size must be a non-negative integer")
    return value


def _validate_cache_dir(cache_dir: Any) -> str:
    """Validate and create (if needed) a trusted local cache directory.

    Existing symbolic-link components, non-directory components, path
    traversal components, and non-string paths are rejected.  The returned
    value is an absolute, normalized string path.
    """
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
        raise CachePathError("cache_dir must not contain parent directory components")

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
            try:
                if os.name == "nt":
                    # Use the inherited directory ACL on Windows rather than a
                    # restrictive explicit mode that can break restricted
                    # tokens/AppContainer access on newer Python versions.
                    os.mkdir(current)
                else:
                    os.mkdir(current, 0o700)
                info = os.lstat(current)
            except FileExistsError:
                try:
                    info = os.lstat(current)
                except OSError:
                    raise CachePathError("cache_dir is not accessible") from None
            except OSError:
                raise CachePathError("failed to create cache_dir") from None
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


def _cache_paths(cache_dir: str, digest: str) -> Tuple[Path, Path]:
    asset_path = os.path.join(cache_dir, digest + ASSET_SUFFIX)
    part_path = os.path.join(cache_dir, digest + PART_SUFFIX)
    if os.path.dirname(asset_path) != cache_dir or os.path.dirname(part_path) != cache_dir:
        raise CachePathError("unsafe asset cache path")
    return Path(asset_path), Path(part_path)


def _lstat_regular_or_none(path: Path, label: str) -> Optional[os.stat_result]:
    """Return lstat info for an existing regular file, ``None`` if absent.

    Symbolic links and non-regular files raise :class:`CachePathError`.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise CachePathError(f"{label} is not accessible") from None
    if stat.S_ISLNK(info.st_mode) or os.path.islink(path):
        raise CachePathError(f"{label} must not be a symbolic link")
    if not stat.S_ISREG(info.st_mode):
        raise CachePathError(f"{label} must be a regular file")
    return info


def _remove_file(path: Path) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        raise AssetDownloadError("failed to remove corrupted asset data") from None


def _file_matches(path: Path, expected_size: int, expected_sha256: str) -> bool:
    info = _lstat_regular_or_none(path, "asset file")
    if info is None:
        return False
    if info.st_size != expected_size:
        return False
    digest = hashlib.sha256()
    total = 0
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(_HASH_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > expected_size:
                    return False
                digest.update(chunk)
    except OSError:
        raise AssetDownloadError("failed to read cached asset file") from None
    if total != expected_size:
        return False
    return hmac.compare_digest(digest.hexdigest(), expected_sha256)


def _atomic_promote(part_path: Path, asset_path: Path) -> None:
    # Refuse to replace a symbolic link or directory that appeared at the
    # destination; a regular file is atomically overwritten by os.replace.
    _lstat_regular_or_none(asset_path, "asset file")
    try:
        os.replace(str(part_path), str(asset_path))
    except OSError:
        raise AssetDownloadError("failed to finalize asset file") from None


def _call_bounded_read(read: Any, amount: int) -> Tuple[bool, Any]:
    """Call ``read(amount)`` strictly, never falling back to unbounded ``read()``.

    Any exception (including ``TypeError`` for a read method that does not
    accept a size argument) is reported as a failed read so the caller can
    raise a sanitized network error rather than invoking an unbounded read.
    """
    try:
        return True, read(amount)
    except Exception:
        return False, None


_HEADER_MISSING = object()
_HEADER_INVALID = object()


def _get_single_header(response: Any, name: str) -> Any:
    try:
        headers = getattr(response, "headers", None)
        if headers is None:
            headers = getattr(response, "header", None)
    except Exception:
        return _HEADER_INVALID
    if headers is None:
        return _HEADER_MISSING
    lowered = name.lower()
    try:
        get_all = getattr(headers, "get_all", None)
        if callable(get_all):
            values = get_all(name)
            if values is None:
                return _HEADER_MISSING
            try:
                collected = list(values)
            except Exception:
                return _HEADER_INVALID
            if not collected:
                return _HEADER_MISSING
            if len(collected) != 1:
                return _HEADER_INVALID
            raw = collected[0]
        else:
            raw = None
            getter = getattr(headers, "get", None)
            if callable(getter):
                try:
                    raw = getter(name)
                except Exception:
                    return _HEADER_INVALID
                if raw is None:
                    try:
                        raw = getter(lowered)
                    except Exception:
                        return _HEADER_INVALID
            if raw is None:
                found = []
                items = getattr(headers, "items", None)
                if callable(items):
                    try:
                        pairs = list(items())
                    except Exception:
                        return _HEADER_INVALID
                    for key, value in pairs:
                        if isinstance(key, bytes):
                            try:
                                key = key.decode("ascii")
                            except Exception:
                                continue
                        if isinstance(key, str) and key.lower() == lowered:
                            found.append(value)
                if not found:
                    return _HEADER_MISSING
                if len(found) != 1:
                    return _HEADER_INVALID
                raw = found[0]
    except Exception:
        return _HEADER_INVALID
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("ascii")
        except Exception:
            return _HEADER_INVALID
    if isinstance(raw, int) and not isinstance(raw, bool):
        raw = str(raw)
    if not isinstance(raw, str):
        return _HEADER_INVALID
    return raw


def _require_header(response: Any, name: str) -> str:
    value = _get_single_header(response, name)
    if value is _HEADER_MISSING:
        raise AssetResponseError(f"response is missing {name}")
    if value is _HEADER_INVALID:
        raise AssetResponseError(f"response has an invalid {name}")
    return value


def _validate_etag(response: Any, expected_sha256: str) -> None:
    value = _require_header(response, "ETag").strip()
    if value != '"' + expected_sha256 + '"':
        raise AssetResponseError("response ETag does not match expected asset digest")


def _parse_content_length(response: Any) -> int:
    value = _require_header(response, "Content-Length").strip()
    if _DECIMAL_RE.fullmatch(value) is None:
        raise AssetResponseError("response has an invalid Content-Length")
    return int(value)


def _validate_content_range(response: Any, offset: int, size: int) -> None:
    value = _require_header(response, "Content-Range").strip()
    match = _CONTENT_RANGE_RE.fullmatch(value)
    if match is None:
        raise AssetResponseError("response has an invalid Content-Range")
    start_text, end_text, total_text = match.groups()
    if start_text != str(offset) or end_text != str(size - 1) or total_text != str(size):
        raise AssetResponseError(
            "response Content-Range does not match the requested asset range"
        )


def _validate_response_status(response: Any) -> int:
    status = _pc._extract_status(response)
    if status is None:
        raise AssetResponseError("response has an invalid HTTP status")
    if 300 <= status < 400:
        raise AssetRedirectError(status)
    if status in (401, 403):
        raise AssetAuthenticationError(status)
    if status not in (200, 206):
        raise AssetHttpStatusError(status)
    return status


def _status_error(status_code: Any) -> _pc.PackClientError:
    if status_code in (401, 403):
        return AssetAuthenticationError(status_code)
    if isinstance(status_code, int) and not isinstance(status_code, bool):
        if 300 <= status_code < 400:
            return AssetRedirectError(status_code)
    return AssetHttpStatusError(status_code)


class AssetDownloader:
    """Download authorized StoryPack assets into a local content cache.

    Args:
        base_url: HTTPS service base URL, optionally with a path prefix.  It
            must not contain userinfo, a query string, a fragment, or a
            backslash.
        token_provider: Zero-argument callable returning the bearer token.  It
            is called at most once per download call that needs the network,
            and is not called when a verified cached asset is reused.
        timeout: Positive finite socket timeout in seconds.
        opener: Optional urllib-style opener object with ``open(request,
            timeout=...)`` or callable ``opener(request, timeout=...)``.
            Mutually exclusive with ``transport``.
        transport: Optional injectable transport called as
            ``transport(method, url, headers, body, timeout)`` returning a
            response-like object with a status, bounded ``read`` method, and
            optional ``close`` method.  The ``body`` argument is ``b""``.
            Mutually exclusive with ``opener``.

    Single-writer constraint: callers must ensure at most one downloader
    writes a given ``(cache_dir, sha256)`` pair at a time.  No lock file is
    created or used.
    """

    def __init__(
        self,
        base_url: Any,
        token_provider: Any,
        timeout: Any = DEFAULT_TIMEOUT,
        opener: Any = None,
        transport: Any = None,
    ) -> None:
        self.base_url = base_url
        self._base_netloc, self._base_path = _pc._validate_base_url(base_url)
        if not callable(token_provider):
            raise ClientConfigurationError("token_provider must be callable")
        self._token_provider = token_provider
        self.timeout = _pc._validate_timeout(timeout)

        if opener is not None and transport is not None:
            raise ClientConfigurationError(
                "opener and transport are mutually exclusive"
            )
        if opener is not None:
            if not callable(getattr(opener, "open", None)) and not callable(opener):
                raise ClientConfigurationError(
                    "opener must provide open() or be callable"
                )
            self._opener = opener
            self._transport = None
        elif transport is not None:
            if not callable(transport):
                raise ClientConfigurationError("transport must be callable")
            self._opener = None
            self._transport = transport
        else:
            self._opener = _pc._build_default_opener()
            self._transport = None

    def _build_url(
        self,
        pack_id: str,
        profile_id: str,
        assignment_id: Optional[str],
        sha256: str,
        delivery_id: Optional[str] = None,
    ) -> str:
        path = (
            self._base_path
            + ENDPOINT_PREFIX
            + quote(pack_id, safe="")
            + "/"
            + ASSET_PATH_SEGMENT
            + "/"
            + sha256
        )
        query = "profile_id=" + quote(profile_id, safe="")
        if assignment_id is not None:
            query += "&assignment_id=" + quote(assignment_id, safe="")
        if delivery_id is not None:
            query += "&delivery_id=" + quote(delivery_id, safe="")
        return urlunsplit(("https", self._base_netloc, path, query, ""))

    def _obtain_token(self) -> str:
        provider_failed = False
        token: Any = None
        try:
            token = self._token_provider()
        except Exception:
            provider_failed = True
        if provider_failed:
            raise TokenProviderError("token provider failed") from None
        if (
            not isinstance(token, str)
            or not token
            or len(token) > _pc.MAX_TOKEN_LENGTH
        ):
            raise InvalidTokenError("token provider returned an invalid token")
        for character in token:
            codepoint = ord(character)
            if codepoint < 0x21 or codepoint > 0x7E:
                raise InvalidTokenError("token provider returned an invalid token")
        return token

    def _open_response(self, url: str, headers: Dict[str, str]) -> Any:
        response: Any = None
        try:
            if self._transport is not None:
                response = self._transport(
                    "GET",
                    url,
                    dict(headers),
                    b"",
                    self.timeout,
                )
            else:
                request = urllib.request.Request(
                    url,
                    headers=dict(headers),
                    method="GET",
                )
                opener = self._opener
                if callable(getattr(opener, "open", None)):
                    response = opener.open(request, timeout=self.timeout)
                else:
                    response = opener(request, self.timeout)
        except _pc._RedirectRejected as exc:
            raise AssetRedirectError(exc.status_code) from None
        except urllib.error.HTTPError as exc:
            status_code = getattr(exc, "code", None)
            _pc._close_response(exc)
            raise _status_error(status_code) from None
        except Exception:
            raise NetworkError("network request failed") from None
        if response is None:
            raise AssetResponseError("response is missing")
        return response

    def _stream_to_part(
        self,
        response: Any,
        part_path: Path,
        *,
        restart: bool,
        offset: int,
        expected_body: int,
    ) -> None:
        if restart:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        else:
            flags = os.O_WRONLY | os.O_APPEND
        flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(part_path), flags, 0o600)
        except OSError:
            raise CachePathError("failed to open partial asset file") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise CachePathError("partial asset file is not a regular file")
            if restart:
                if info.st_size != 0:
                    raise AssetDownloadError("failed to reset partial asset file")
            elif info.st_size != offset:
                raise AssetDownloadError("partial asset file changed during download")
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        try:
            handle = os.fdopen(fd, "wb")
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise CachePathError("failed to open partial asset file") from None

        read = getattr(response, "read", None)
        if not callable(read):
            try:
                handle.close()
            except OSError:
                pass
            _remove_file(part_path)
            raise AssetResponseError("response does not provide a body")

        try:
            try:
                remaining = expected_body
                while remaining > 0:
                    amount = min(_READ_CHUNK_SIZE, remaining)
                    ok, chunk = _call_bounded_read(read, amount)
                    if not ok:
                        raise NetworkError("asset download interrupted")
                    data = _pc._coerce_body_chunk(chunk)
                    if data is None:
                        raise AssetResponseError("response body has an invalid type")
                    if not data:
                        raise AssetLengthError("asset response body ended early")
                    if len(data) > remaining:
                        raise AssetResponseTooLarge(
                            "response body exceeds the expected asset size"
                        )
                    try:
                        handle.write(data)
                    except OSError:
                        raise AssetDownloadError("failed to write asset data") from None
                    remaining -= len(data)

                # Verify that the body does not continue past the declared
                # length.  This also bounds the extra read to a single byte.
                ok, chunk = _call_bounded_read(read, 1)
                if not ok:
                    raise NetworkError("asset download interrupted")
                data = _pc._coerce_body_chunk(chunk)
                if data is None:
                    raise AssetResponseError("response body has an invalid type")
                if data:
                    raise AssetResponseTooLarge(
                        "response body exceeds the expected asset size"
                    )
                try:
                    handle.flush()
                    os.fsync(handle.fileno())
                except OSError:
                    raise AssetDownloadError("failed to finalize asset data") from None
            finally:
                try:
                    handle.close()
                except OSError:
                    pass
        except AssetResponseError:
            # The stream itself violated the contract (oversized body or an
            # invalid body chunk type), so the partial no longer represents a
            # trustworthy prefix.  A premature EOF (AssetLengthError) keeps
            # the bounded contiguous prefix for a later strict 206 resume.
            _remove_file(part_path)
            raise

    def download_asset(
        self,
        pack_id: str,
        profile_id: str,
        assignment_id: Optional[str],
        sha256: str,
        size: int,
        cache_dir: Any,
        *,
        delivery_id: Optional[str] = None,
        free_reading: bool = False,
    ) -> Path:
        """Download or reuse one verified asset and return its ``.asset`` path.

        ``assignment_id`` and ``delivery_id`` are strictly mutually exclusive.
        Supplying both is always rejected, even when either value is an empty
        string, before any token is requested or network request is sent.  For
        a family delivery, pass ``assignment_id`` as ``None`` and a valid
        ``delivery_id`` as a keyword argument.  The original class assignment
        call with a non-empty ``assignment_id`` remains compatible. Free
        reading requires explicit ``free_reading=True`` with both IDs absent.

        ``sha256`` and ``size`` must come from a trusted, already-validated
        manifest.  The call performs at most one HTTPS request, never follows
        redirects, validates the exact response contract, resumes a bounded
        ``.part`` prefix on a strict ``206``, restarts safely from zero if the
        server ignores ``Range`` with a valid ``200``, and atomically replaces
        the final ``.asset`` only after length and SHA-256 verification.

        See the module docstring for the single-writer concurrency constraint.
        """
        if type(free_reading) is not bool or (free_reading and
                (assignment_id is not None or delivery_id is not None)):
            raise _MutuallyExclusiveIdentifierError("free reading cannot specify a source ID")
        if assignment_id is not None and delivery_id is not None:
            raise _MutuallyExclusiveIdentifierError(
                "assignment_id and delivery_id are mutually exclusive"
            )
        try:
            validated_pack_id = _pc._validate_identifier(pack_id, "pack_id")
            if validated_pack_id in (".", ".."):
                raise AssetIdentifierError("pack_id must not be '.' or '..'")
            validated_profile_id = _pc._validate_identifier(profile_id, "profile_id")
            validated_delivery_id = None
            validated_assignment_id = None
            if delivery_id is not None:
                validated_delivery_id = _pc._validate_identifier(
                    delivery_id, "delivery_id"
                )
            elif not free_reading:
                validated_assignment_id = _pc._validate_identifier(
                    assignment_id, "assignment_id"
                )
        except _pc.InvalidIdentifierError as exc:
            raise AssetIdentifierError(str(exc)) from None

        digest = _validate_sha256(sha256)
        expected_size = _validate_size(size)
        cache_path = _validate_cache_dir(cache_dir)
        asset_path, part_path = _cache_paths(cache_path, digest)

        # Reject symbolic links and non-regular cache leaves up front, before
        # any read, reuse, truncation, or unlink operation.
        _lstat_regular_or_none(asset_path, "asset file")
        _lstat_regular_or_none(part_path, "partial asset file")

        if expected_size == 0 and digest != EMPTY_SHA256:
            # No byte string of length zero can have a different digest, so
            # this trusted manifest entry is impossible; clean any stale
            # leaves and reject without touching the network.
            if _lstat_regular_or_none(asset_path, "asset file") is not None:
                _remove_file(asset_path)
            if _lstat_regular_or_none(part_path, "partial asset file") is not None:
                _remove_file(part_path)
            raise AssetIntegrityError(
                "zero-length asset digest does not match empty content"
            )

        asset_info = _lstat_regular_or_none(asset_path, "asset file")
        if asset_info is not None:
            if _file_matches(asset_path, expected_size, digest):
                return asset_path
            _remove_file(asset_path)

        offset = 0
        part_info = _lstat_regular_or_none(part_path, "partial asset file")
        if part_info is not None:
            if part_info.st_size > expected_size:
                _remove_file(part_path)
                offset = 0
            elif part_info.st_size == expected_size:
                if _file_matches(part_path, expected_size, digest):
                    _atomic_promote(part_path, asset_path)
                    return asset_path
                _remove_file(part_path)
                raise AssetIntegrityError("partial asset failed digest verification")
            else:
                offset = part_info.st_size

        url = self._build_url(
            validated_pack_id,
            validated_profile_id,
            validated_assignment_id,
            digest,
            validated_delivery_id,
        )
        token = self._obtain_token()
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/octet-stream",
            "Accept-Encoding": "identity",
        }
        if offset > 0:
            headers["Range"] = f"bytes={offset}-"

        response = self._open_response(url, headers)
        try:
            status = _validate_response_status(response)
            _validate_etag(response, digest)
            if status == 200:
                expected_body = expected_size
                content_length = _parse_content_length(response)
                if content_length != expected_size:
                    raise AssetResponseError(
                        "response Content-Length does not match expected asset size"
                    )
                restart = True
            else:
                if offset == 0:
                    raise AssetResponseError(
                        "unexpected partial-content response without a range request"
                    )
                _validate_content_range(response, offset, expected_size)
                expected_body = expected_size - offset
                content_length = _parse_content_length(response)
                if content_length != expected_body:
                    raise AssetResponseError(
                        "response Content-Length does not match requested range"
                    )
                restart = False

            self._stream_to_part(
                response,
                part_path,
                restart=restart,
                offset=offset,
                expected_body=expected_body,
            )
        finally:
            _pc._close_response(response)

        final_info = _lstat_regular_or_none(part_path, "partial asset file")
        if final_info is None or final_info.st_size != expected_size:
            if final_info is not None:
                _remove_file(part_path)
            raise AssetLengthError("asset length verification failed")
        if not _file_matches(part_path, expected_size, digest):
            _remove_file(part_path)
            raise AssetIntegrityError("asset digest verification failed")
        _atomic_promote(part_path, asset_path)
        return asset_path

    # Convenient aliases for callers using different naming conventions.
    download = download_asset
    fetch_asset = download_asset
    download_pack_asset = download_asset


# Descriptive aliases matching the naming style of pack_client.
AssetDownloadClient = AssetDownloader
PackAssetDownloader = AssetDownloader
PackAssetClient = AssetDownloader
StoryPackAssetDownloader = AssetDownloader


def download_asset(
    pack_id: str,
    profile_id: str,
    assignment_id: Optional[str],
    sha256: str,
    size: int,
    cache_dir: Any,
    *,
    delivery_id: Optional[str] = None,
    base_url: Any,
    token_provider: Any,
    timeout: Any = DEFAULT_TIMEOUT,
    opener: Any = None,
    transport: Any = None,
) -> Path:
    """One-shot convenience wrapper around :class:`AssetDownloader`.

    ``assignment_id`` and ``delivery_id`` are optional and mutually exclusive
    as described by :meth:`AssetDownloader.download_asset`; pass
    ``assignment_id=None`` together with a keyword ``delivery_id`` for a
    family delivery.  Equivalent to constructing a downloader with the given
    configuration and calling ``downloader.download_asset(pack_id, profile_id,
    assignment_id, sha256, size, cache_dir, delivery_id=delivery_id)``.
    """
    downloader = AssetDownloader(
        base_url,
        token_provider,
        timeout=timeout,
        opener=opener,
        transport=transport,
    )
    return downloader.download_asset(
        pack_id,
        profile_id,
        assignment_id,
        sha256,
        size,
        cache_dir,
        delivery_id=delivery_id,
    )


download_pack_asset = download_asset
