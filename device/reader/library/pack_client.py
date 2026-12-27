"""Bounded HTTPS client for reading authorized StoryPack manifests.

This module implements the device side of the server endpoint::

    GET /v1/packs/{pack_id}/manifest?profile_id=...&delivery_id=...
    GET /v1/packs/{pack_id}/manifest?profile_id=...&assignment_id=...
    GET /v1/packs/{pack_id}/manifest?profile_id=...

The optional ``delivery_id`` identifies a family delivery and the optional
``assignment_id`` identifies a class assignment.  They are strictly mutually
exclusive: supplying both, or supplying an invalid identifier, is rejected
before a token is requested or any network request is sent.  Supplying neither
keeps the original free-reading behaviour.

Only the Python standard library is used and no background work, retries, or
redirects are performed.  A call to :meth:`PackManifestClient.fetch_manifest`
validates its arguments, asks the configured token provider for one bearer
token, sends exactly one HTTPS request, reads a bounded response body, closes
the response, strictly decodes the body as UTF-8 JSON, validates the manifest
identity and the basic structure of ``segments``/``assets``, and returns the
parsed manifest as a JSON object (``dict``).

The raw response bytes are not returned by ``fetch_manifest``; callers that
need the original bytes can use :meth:`PackManifestClient.fetch_manifest_bytes`,
which performs the same validation and then returns the accepted body bytes.
The basic checks here are intentionally not a replacement for the full
StoryPack validator: the installer still validates the complete manifest and
every installed resource.

Security properties:

* The configured base URL must use HTTPS and must not contain userinfo, a
  query string, a fragment, or a backslash.
* ``pack_id``, ``profile_id``, and the optional ``assignment_id`` or
  ``delivery_id`` must be short, printable, non-whitespace ASCII strings.
  ``assignment_id`` and ``delivery_id`` are mutually exclusive.  They are
  percent-encoded as single path/query components, so caller-supplied
  characters cannot alter the endpoint, query string, or target host.
* Redirect responses are never followed.  The default urllib opener rejects
  redirects before issuing a second request, and any 3xx status returned by an
  injected transport is rejected as well.
* Response bodies are bounded by :data:`MAX_RESPONSE_BYTES` (both through a
  declared ``Content-Length`` and by bounded streaming reads).
* Every obtained response is closed, including on status, read, size, or JSON
  validation failures.
* Token-provider failures, transport failures, HTTP status failures, and
  malformed responses are reported as safe exceptions whose messages contain
  neither the bearer token nor response bodies or original exception text.
* JSON decoding is strict UTF-8: duplicate object keys, ``NaN``/``Infinity``
  constants, non-finite numbers, invalid UTF-8, and malformed or structurally
  invalid manifests are rejected.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit, urlunsplit

__all__ = [
    "AuthenticationError",
    "ClientConfigurationError",
    "DEFAULT_TIMEOUT",
    "ENDPOINT_PREFIX",
    "HttpStatusError",
    "InvalidIdentifierError",
    "InvalidTokenError",
    "MAX_ID_LENGTH",
    "MAX_MANIFEST_BYTES",
    "MAX_RESPONSE_BODY_BYTES",
    "MAX_RESPONSE_BYTES",
    "ManifestClient",
    "ManifestFormatError",
    "ManifestValidationError",
    "NetworkError",
    "PackClient",
    "PackClientError",
    "PackManifestClient",
    "PackManifestError",
    "PackManifestHttpClient",
    "RedirectError",
    "RequestValidationError",
    "ResponseError",
    "ResponseTooLarge",
    "ResponseValidationError",
    "StoryPackManifestClient",
    "TokenError",
    "TokenProviderError",
    "fetch_manifest",
]

DEFAULT_TIMEOUT = 15.0
MAX_RESPONSE_BYTES = 256 * 1024
MAX_RESPONSE_BODY_BYTES = MAX_RESPONSE_BYTES
MAX_MANIFEST_BYTES = MAX_RESPONSE_BYTES
MAX_ID_LENGTH = 128
MAX_TOKEN_LENGTH = 8192
ENDPOINT_PREFIX = "/v1/packs/"
MANIFEST_PATH_SUFFIX = "/manifest"

_READ_CHUNK_SIZE = 64 * 1024
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class PackClientError(Exception):
    """Base class for all safe errors raised by the manifest client."""


class ClientConfigurationError(PackClientError, ValueError):
    """The client was configured with an invalid URL, timeout, or injectable."""


class RequestValidationError(PackClientError, ValueError):
    """A request argument such as an identifier is invalid."""


class InvalidIdentifierError(RequestValidationError):
    """An identifier is empty, too long, or contains unsafe characters."""


class TokenError(PackClientError):
    """The bearer token could not be obtained or is malformed."""


class TokenProviderError(TokenError):
    """The token provider raised an exception."""


class InvalidTokenError(TokenError):
    """The token provider returned a value unsuitable for a bearer header."""


class NetworkError(PackClientError):
    """The transport failed before a usable HTTP response was obtained."""


class ResponseError(PackClientError):
    """The HTTP response was unusable or violated the response contract."""


class ResponseValidationError(ResponseError):
    """The response body was malformed or did not match the manifest contract."""


class ManifestValidationError(ResponseValidationError):
    """The response JSON is not a structurally valid StoryPack manifest."""


class ResponseTooLarge(ResponseError):
    """The response body exceeded the bounded response size."""


class HttpStatusError(PackClientError):
    """The server returned a non-success HTTP status."""

    _message_prefix = "manifest request failed"

    def __init__(self, status_code: Any = None) -> None:
        if isinstance(status_code, bool) or not isinstance(status_code, int):
            code: Optional[int] = None
        else:
            code = status_code
        self.status_code = code
        if code is None:
            message = self._message_prefix
        else:
            message = f"{self._message_prefix} with HTTP status {code}"
        super().__init__(message)


class AuthenticationError(HttpStatusError):
    """The server rejected the device credential with HTTP 401 or 403."""

    _message_prefix = "authentication failed"


class RedirectError(HttpStatusError):
    """A redirect response was rejected without following it."""

    _message_prefix = "redirect response rejected"


class _RedirectRejected(Exception):
    """Internal sentinel raised by the default opener on any redirect."""

    def __init__(self, status_code: Any = None) -> None:
        super().__init__()
        self.status_code = status_code


class _RejectRedirectsHandler(urllib.request.HTTPRedirectHandler):
    """urllib redirect handler that refuses to issue a follow-up request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            try:
                fp.close()
            except Exception:
                pass
        raise _RedirectRejected(code)


def _build_default_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_RejectRedirectsHandler())


def _validate_base_url(base_url: Any) -> Tuple[str, str]:
    """Validate an HTTPS base URL, returning ``(netloc, base_path)``."""
    if not isinstance(base_url, str) or not base_url:
        raise ClientConfigurationError("base_url must be a non-empty string")
    for character in base_url:
        codepoint = ord(character)
        if codepoint < 0x21 or codepoint > 0x7E:
            raise ClientConfigurationError(
                "base_url must contain only printable, non-whitespace ASCII characters"
            )
    if "?" in base_url or "#" in base_url or "\\" in base_url:
        raise ClientConfigurationError(
            "base_url must not contain a query, fragment, or backslash"
        )
    try:
        parts = urlsplit(base_url)
    except ValueError:
        raise ClientConfigurationError("base_url is not a valid URL") from None
    if parts.scheme.lower() != "https":
        raise ClientConfigurationError("base_url must use https")
    if not parts.netloc:
        raise ClientConfigurationError("base_url must include a host")
    if "@" in parts.netloc:
        raise ClientConfigurationError("base_url must not include userinfo")
    try:
        username = parts.username
        password = parts.password
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        raise ClientConfigurationError("base_url is not a valid URL") from None
    if username is not None or password is not None:
        raise ClientConfigurationError("base_url must not include userinfo")
    if not hostname:
        raise ClientConfigurationError("base_url must include a host")
    if port is not None and not 1 <= port <= 65535:
        raise ClientConfigurationError("base_url has an invalid port")
    if parts.query or parts.fragment:
        raise ClientConfigurationError("base_url must not include a query or fragment")
    return parts.netloc, parts.path.rstrip("/")


def _validate_timeout(timeout: Any) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ClientConfigurationError(
            "timeout must be a positive finite number of seconds"
        )
    value = float(timeout)
    if not math.isfinite(value) or value <= 0:
        raise ClientConfigurationError(
            "timeout must be a positive finite number of seconds"
        )
    return value


def _validate_max_response_bytes(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ClientConfigurationError(
            "max_response_bytes must be a positive integer"
        )
    return value


def _validate_identifier(value: Any, label: str) -> str:
    if type(value) is not str or not value or len(value) > MAX_ID_LENGTH:
        raise InvalidIdentifierError(
            f"{label} must be a non-empty string of at most "
            f"{MAX_ID_LENGTH} printable ASCII characters"
        )
    for character in value:
        codepoint = ord(character)
        if codepoint < 0x21 or codepoint > 0x7E:
            raise InvalidIdentifierError(
                f"{label} must contain only printable, non-whitespace ASCII characters"
            )
    return value


def _coerce_status(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _extract_status(response: Any) -> Optional[int]:
    try:
        for attribute in ("status", "status_code", "code"):
            value = getattr(response, attribute, None)
            if value is not None:
                return _coerce_status(value)
        getcode = getattr(response, "getcode", None)
        if callable(getcode):
            return _coerce_status(getcode())
    except Exception:
        return None
    return None


def _declared_content_length(response: Any) -> Optional[int]:
    try:
        headers = getattr(response, "headers", None)
        if headers is None:
            headers = getattr(response, "header", None)
        if headers is None:
            return None
        value = None
        getter = getattr(headers, "get", None)
        if callable(getter):
            value = getter("Content-Length")
            if value is None:
                value = getter("content-length")
        if value is None:
            items = getattr(headers, "items", None)
            if callable(items):
                for key, item in items():
                    if isinstance(key, str) and key.lower() == "content-length":
                        value = item
                        break
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("ascii")
        if isinstance(value, int) and not isinstance(value, bool):
            return value if value >= 0 else None
        if isinstance(value, str):
            value = value.strip()
            if not value.isdigit():
                return None
            return int(value)
    except Exception:
        return None
    return None


def _coerce_body_chunk(chunk: Any) -> Optional[bytes]:
    if isinstance(chunk, bytes):
        return chunk
    if isinstance(chunk, (bytearray, memoryview)):
        return bytes(chunk)
    if isinstance(chunk, str):
        try:
            return chunk.encode("utf-8")
        except UnicodeError:
            return None
    return None


def _call_read(read: Callable[..., Any], amount: int) -> Tuple[bool, Any]:
    """Call ``read(amount)`` with a small no-argument fallback for test fakes."""
    try:
        return True, read(amount)
    except TypeError:
        pass
    except Exception:
        return False, None
    try:
        return True, read()
    except Exception:
        return False, None


def _read_bounded_response(response: Any, max_bytes: int) -> bytes:
    """Validate status and read a bounded response body; caller closes it."""
    status = _extract_status(response)
    if status is None:
        raise ResponseValidationError("response has an invalid status")
    if 300 <= status < 400:
        raise RedirectError(status)
    if status in (401, 403):
        raise AuthenticationError(status)
    if status != 200:
        raise HttpStatusError(status)

    declared_length = _declared_content_length(response)
    if declared_length is not None and declared_length > max_bytes:
        raise ResponseTooLarge("response body exceeds size limit")

    read = getattr(response, "read", None)
    if not callable(read):
        raise ResponseValidationError("response does not provide a body")

    chunks: List[bytes] = []
    total = 0
    limit = max_bytes + 1
    while total < limit:
        amount = min(_READ_CHUNK_SIZE, limit - total)
        ok, chunk = _call_read(read, amount)
        if not ok or chunk is None:
            raise ResponseValidationError("failed to read response body")
        data = _coerce_body_chunk(chunk)
        if data is None:
            raise ResponseValidationError("response body has an invalid type")
        if not data:
            break
        chunks.append(data)
        total += len(data)
        if total > max_bytes:
            raise ResponseTooLarge("response body exceeds size limit")
    return b"".join(chunks)


def _close_response(response: Any) -> None:
    closer = getattr(response, "close", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass


def _unique_object(pairs: Any) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: Any) -> Any:
    raise ValueError("non-standard JSON constant")


def _parse_finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonblank_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _decode_strict_json(body: bytes) -> Any:
    try:
        text = body.decode("utf-8")
    except (UnicodeError, AttributeError):
        raise ManifestValidationError("manifest is not valid UTF-8") from None
    try:
        return json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_parse_finite_float,
        )
    except (ValueError, TypeError, RecursionError):
        raise ManifestValidationError("manifest is not valid strict JSON") from None


def _validate_segments(segments: Any) -> None:
    if type(segments) is not list:
        raise ManifestValidationError("manifest segments must be a list")
    if not segments:
        raise ManifestValidationError("manifest segments must not be empty")
    seen_ids = set()
    for index, segment in enumerate(segments):
        if type(segment) is not dict:
            raise ManifestValidationError(
                f"manifest segment {index} must be an object"
            )
        segment_id = segment.get("segmentId")
        if not _is_nonblank_str(segment_id):
            raise ManifestValidationError(
                f"manifest segment {index} has an invalid segmentId"
            )
        if not _is_nonblank_str(segment.get("text")):
            raise ManifestValidationError(
                f"manifest segment {index} has an invalid text"
            )
        if segment_id in seen_ids:
            raise ManifestValidationError("manifest contains duplicate segment ids")
        seen_ids.add(segment_id)


def _is_safe_asset_path(path: Any) -> bool:
    if not _is_nonblank_str(path):
        return False
    if path != path.strip():
        return False
    if path.startswith("/") or "\\" in path or ":" in path:
        return False
    for character in path:
        codepoint = ord(character)
        if codepoint < 0x20 or codepoint == 0x7F:
            return False
    for part in path.split("/"):
        if part in ("", ".", ".."):
            return False
        if part != part.strip() or part.endswith("."):
            return False
    return True


def _validate_assets(assets: Any) -> None:
    if type(assets) is not list:
        raise ManifestValidationError("manifest assets must be a list")
    if not assets:
        raise ManifestValidationError("manifest assets must not be empty")
    seen_paths = set()
    for index, asset in enumerate(assets):
        if type(asset) is not dict:
            raise ManifestValidationError(
                f"manifest asset {index} must be an object"
            )
        path = asset.get("path")
        size = asset.get("size")
        digest = asset.get("sha256")
        if not _is_safe_asset_path(path):
            raise ManifestValidationError(
                f"manifest asset {index} has an invalid path"
            )
        if not _is_int(size) or size < 0:
            raise ManifestValidationError(
                f"manifest asset {index} has an invalid size"
            )
        if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
            raise ManifestValidationError(
                f"manifest asset {index} has an invalid sha256"
            )
        if path in seen_paths:
            raise ManifestValidationError("manifest contains duplicate asset paths")
        seen_paths.add(path)


def _validate_manifest(manifest: Any, expected_pack_id: str) -> Dict[str, Any]:
    if type(manifest) is not dict:
        raise ManifestValidationError("manifest must be a JSON object")

    if not _is_nonblank_str(manifest.get("bookId")):
        raise ManifestValidationError("manifest has an invalid bookId")
    if not _is_nonblank_str(manifest.get("editionId")):
        raise ManifestValidationError("manifest has an invalid editionId")
    revision = manifest.get("packRevision")
    if not _is_int(revision) or revision < 1:
        raise ManifestValidationError("manifest has an invalid packRevision")

    for key in ("packId", "pack_id"):
        if key not in manifest:
            continue
        value = manifest[key]
        if not _is_nonblank_str(value):
            raise ManifestValidationError(f"manifest has an invalid {key}")
        if value != expected_pack_id:
            raise ManifestValidationError(
                f"manifest {key} does not match the requested pack_id"
            )

    if "segments" not in manifest:
        raise ManifestValidationError("manifest is missing segments")
    if "assets" not in manifest:
        raise ManifestValidationError("manifest is missing assets")
    _validate_segments(manifest["segments"])
    _validate_assets(manifest["assets"])
    return manifest


class PackManifestClient:
    """HTTPS client that reads authorized StoryPack manifests.

    Args:
        base_url: HTTPS service base URL, optionally with a path prefix.  It
            must not contain userinfo, a query string, or a fragment.
        token_provider: Zero-argument callable returning the bearer token.  It
            is called at most once per :meth:`fetch_manifest` call.
        timeout: Positive finite socket timeout in seconds.
        opener: Optional urllib-style opener object with ``open(request,
            timeout=...)`` or callable ``opener(request, timeout=...)``.
            Mutually exclusive with ``transport``.
        transport: Optional low-level test transport called as
            ``transport(method, url, headers, body, timeout)`` returning a
            response-like object with a status, bounded ``read`` method, and
            optional ``close`` method.  The ``body`` argument is ``b""`` for
            GET requests.  Mutually exclusive with ``opener``.
        max_response_bytes: Optional positive integer bound for the response
            body.  Defaults to :data:`MAX_RESPONSE_BYTES`.
    """

    def __init__(
        self,
        base_url: Any,
        token_provider: Any,
        timeout: Any = DEFAULT_TIMEOUT,
        opener: Any = None,
        transport: Any = None,
        *,
        max_response_bytes: Any = MAX_RESPONSE_BYTES,
    ) -> None:
        self.base_url = base_url
        self._base_netloc, self._base_path = _validate_base_url(base_url)
        if not callable(token_provider):
            raise ClientConfigurationError("token_provider must be callable")
        self._token_provider = token_provider
        self.timeout = _validate_timeout(timeout)
        self.max_response_bytes = _validate_max_response_bytes(max_response_bytes)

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
            self._opener = _build_default_opener()
            self._transport = None

    def _build_url(
        self,
        pack_id: str,
        profile_id: str,
        assignment_id: Optional[str],
        delivery_id: Optional[str] = None,
    ) -> str:
        path = (
            self._base_path
            + ENDPOINT_PREFIX
            + quote(pack_id, safe="")
            + MANIFEST_PATH_SUFFIX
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
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
            raise InvalidTokenError("token provider returned an invalid token")
        for character in token:
            codepoint = ord(character)
            if codepoint < 0x21 or codepoint > 0x7E:
                raise InvalidTokenError("token provider returned an invalid token")
        return token

    def _failure_for_status(self, status_code: Any) -> PackClientError:
        if status_code in (401, 403):
            return AuthenticationError(status_code)
        if isinstance(status_code, int) and 300 <= status_code < 400:
            return RedirectError(status_code)
        return HttpStatusError(status_code)

    def _send(self, url: str, headers: Dict[str, str]) -> bytes:
        failure: Optional[PackClientError] = None
        response: Any = None
        transport_failed = False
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
        except _RedirectRejected as exc:
            failure = RedirectError(exc.status_code)
        except urllib.error.HTTPError as exc:
            status_code = getattr(exc, "code", None)
            _close_response(exc)
            failure = self._failure_for_status(status_code)
        except PackClientError:
            raise
        except urllib.error.URLError:
            transport_failed = True
        except Exception:
            transport_failed = True
        if failure is not None:
            raise failure from None
        if transport_failed:
            raise NetworkError("network request failed") from None

        try:
            return _read_bounded_response(response, self.max_response_bytes)
        finally:
            _close_response(response)

    def _fetch_body(
        self,
        pack_id: Any,
        profile_id: Any,
        assignment_id: Any = None,
        *,
        delivery_id: Any = None,
    ) -> Tuple[bytes, str]:
        validated_pack_id = _validate_identifier(pack_id, "pack_id")
        if validated_pack_id in (".", ".."):
            raise InvalidIdentifierError("pack_id must not be '.' or '..'")
        validated_profile_id = _validate_identifier(profile_id, "profile_id")
        validated_assignment_id = None
        if assignment_id is not None:
            validated_assignment_id = _validate_identifier(
                assignment_id, "assignment_id"
            )
        validated_delivery_id = None
        if delivery_id is not None:
            validated_delivery_id = _validate_identifier(
                delivery_id, "delivery_id"
            )
        if (
            validated_assignment_id is not None
            and validated_delivery_id is not None
        ):
            raise InvalidIdentifierError(
                "assignment_id and delivery_id are mutually exclusive"
            )
        url = self._build_url(
            validated_pack_id,
            validated_profile_id,
            validated_assignment_id,
            validated_delivery_id,
        )
        token = self._obtain_token()
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
        }
        body = self._send(url, headers)
        return body, validated_pack_id

    def fetch_manifest(
        self,
        pack_id: str,
        profile_id: str,
        assignment_id: Optional[str] = None,
        *,
        delivery_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetch and validate one StoryPack manifest.

        ``assignment_id`` and ``delivery_id`` are optional and mutually
        exclusive; supplying neither requests the free-reading manifest.
        Returns the parsed manifest as a ``dict`` (the decoded JSON object)
        after strict UTF-8 JSON parsing and basic identity/``segments``/
        ``assets`` validation.  Raw response bytes are not returned; use
        :meth:`fetch_manifest_bytes` when the body bytes are needed.  No
        redirect is followed, the response body is bounded, the response is
        always closed, and raised exceptions never contain the bearer token or
        response body.
        """
        body, validated_pack_id = self._fetch_body(
            pack_id, profile_id, assignment_id, delivery_id=delivery_id
        )
        payload = _decode_strict_json(body)
        return _validate_manifest(payload, validated_pack_id)

    def fetch_manifest_bytes(
        self,
        pack_id: str,
        profile_id: str,
        assignment_id: Optional[str] = None,
        *,
        delivery_id: Optional[str] = None,
    ) -> bytes:
        """Fetch one StoryPack manifest and return its validated raw bytes.

        ``assignment_id`` and ``delivery_id`` are optional and mutually
        exclusive; supplying neither requests the free-reading manifest.
        The returned bytes are the decoded UTF-8 body exactly as received from
        the server.  The same strict JSON and manifest structure validation as
        :meth:`fetch_manifest` is applied before the bytes are returned.
        """
        body, validated_pack_id = self._fetch_body(
            pack_id, profile_id, assignment_id, delivery_id=delivery_id
        )
        payload = _decode_strict_json(body)
        _validate_manifest(payload, validated_pack_id)
        return body


def fetch_manifest(
    pack_id: str,
    profile_id: str,
    assignment_id: Optional[str] = None,
    *,
    delivery_id: Optional[str] = None,
    base_url: Any,
    token_provider: Any,
    timeout: Any = DEFAULT_TIMEOUT,
    opener: Any = None,
    transport: Any = None,
    max_response_bytes: Any = MAX_RESPONSE_BYTES,
) -> Dict[str, Any]:
    """One-shot convenience wrapper around :class:`PackManifestClient`.

    Equivalent to constructing a client with the given configuration and
    calling ``client.fetch_manifest(pack_id, profile_id, assignment_id,
    delivery_id=delivery_id)``.
    """
    client = PackManifestClient(
        base_url,
        token_provider,
        timeout=timeout,
        opener=opener,
        transport=transport,
        max_response_bytes=max_response_bytes,
    )
    return client.fetch_manifest(
        pack_id,
        profile_id,
        assignment_id,
        delivery_id=delivery_id,
    )


# Common descriptive aliases so callers can use the name matching their layer.
ManifestClient = PackManifestClient
StoryPackManifestClient = PackManifestClient
PackManifestHttpClient = PackManifestClient
PackClient = PackManifestClient
PackManifestError = PackClientError
ManifestFormatError = ManifestValidationError
