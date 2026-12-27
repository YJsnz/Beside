"""Bounded HTTPS client for listing family-plan deliveries one page at a time.

This module implements the device side of the server endpoint::

    GET /v1/family-plan-deliveries?profile_id=...&cursor=...&limit=...

``profile_id`` is required.  ``cursor`` is optional and identifies the next
page; when supplied it must be a 1..256 character base64url string without
padding (``=``).  ``limit`` defaults to 50 and must be an integer in the range
1..100.  The server must answer with HTTP 200 and a strict UTF-8 JSON object
containing exactly the fields ``items`` and ``next_cursor``.  ``items`` is a
list of objects containing exactly ``delivery_id`` and ``pack_id``, sorted in
strictly ascending ASCII ``delivery_id`` order, and ``next_cursor`` is either
``null`` or a valid base64url cursor string.

Only the Python standard library is used.  The client reuses
:class:`device.reader.library.pack_client.PackManifestClient` configuration
validation, token handling, redirect rejection, and safe-error conventions.
There are no retries, no redirect following, no background work, and exactly
one request is sent per page call.  No cursor is decoded or inspected: cursors
are treated as opaque values that are validated lexically and safely
percent-encoded in the request URL.

Security properties:

* The configured base URL must use HTTPS and must not contain userinfo, a
  query string, a fragment, or a backslash (validated by the existing client).
* ``profile_id`` must be a short, printable, non-whitespace ASCII string.
  ``cursor`` and ``limit`` are validated as well.  All input validation is
  completed before the token provider is called or any request is sent.
* Redirect responses are never followed.  The default urllib opener rejects
  redirects before issuing a second request, and any 3xx status returned by an
  injected transport is rejected as well.
* Response bodies are bounded by :data:`MAX_RESPONSE_BYTES` (both through a
  declared ``Content-Length`` and by bounded streaming reads).  The response
  body is read strictly with ``read(amount)`` for a positive integer
  ``amount``; it never falls back to an unbounded ``read()`` call.
* Every obtained response is closed, including on status, read, size, or JSON
  validation failures.
* Token-provider failures, transport failures, HTTP status failures, and
  malformed responses are reported as safe exceptions whose messages contain
  neither the bearer token nor response bodies or original exception text.
* JSON decoding is strict UTF-8: duplicate object keys, ``NaN``/``Infinity``
  constants, non-finite numbers, invalid UTF-8, unknown or missing fields,
  unsafe path identifiers, and malformed responses are rejected.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections import namedtuple
from typing import Any, Dict, List, Optional

from urllib.parse import quote, urlunsplit

try:  # Imported as part of the device.reader.library package.
    from . import pack_client as _pack_client
except ImportError:  # pragma: no cover - supports a direct module import.
    import pack_client as _pack_client  # type: ignore[no-redef]


DEFAULT_TIMEOUT = _pack_client.DEFAULT_TIMEOUT
MAX_RESPONSE_BYTES = _pack_client.MAX_RESPONSE_BYTES
MAX_RESPONSE_BODY_BYTES = _pack_client.MAX_RESPONSE_BODY_BYTES
MAX_ID_LENGTH = _pack_client.MAX_ID_LENGTH
DEFAULT_LIMIT = 50
MIN_LIMIT = 1
MAX_LIMIT = 100
MAX_CURSOR_LENGTH = 256
ENDPOINT_PREFIX = "/v1/family-plan-deliveries"

_READ_CHUNK_SIZE = 64 * 1024
_RESPONSE_FIELDS = frozenset(("items", "next_cursor"))
_ITEM_FIELDS = frozenset(("delivery_id", "pack_id"))
_CURSOR_RE = re.compile(r"[A-Za-z0-9_-]{1,%d}" % MAX_CURSOR_LENGTH)


class HttpStatusError(_pack_client.HttpStatusError):
    """The server returned a non-success HTTP status."""

    _message_prefix = "delivery list request failed"


class AuthenticationError(
    _pack_client.AuthenticationError, HttpStatusError
):
    """The server rejected the device credential with HTTP 401 or 403."""


class RedirectError(_pack_client.RedirectError, HttpStatusError):
    """A redirect response was rejected without following it."""


class ResponseValidationError(_pack_client.ResponseValidationError):
    """The delivery list response was malformed or violated the contract."""


class InvalidCursorError(_pack_client.RequestValidationError):
    """A request cursor is not a valid unpadded base64url string."""


class InvalidLimitError(_pack_client.RequestValidationError):
    """A requested page limit is not an integer in the allowed range."""


PackClientError = _pack_client.PackClientError
DeliveryListError = _pack_client.PackClientError
ClientConfigurationError = _pack_client.ClientConfigurationError
RequestValidationError = _pack_client.RequestValidationError
InvalidIdentifierError = _pack_client.InvalidIdentifierError
TokenError = _pack_client.TokenError
TokenProviderError = _pack_client.TokenProviderError
InvalidTokenError = _pack_client.InvalidTokenError
NetworkError = _pack_client.NetworkError
ResponseError = _pack_client.ResponseError
ResponseTooLarge = _pack_client.ResponseTooLarge


_DeliveryItemBase = namedtuple(
    "DeliveryItem", ("delivery_id", "pack_id")
)


class DeliveryItem(_DeliveryItemBase):
    """Immutable ``(delivery_id, pack_id)`` entry of a delivery page."""

    __slots__ = ()

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            if key == "delivery_id":
                return self.delivery_id
            if key == "pack_id":
                return self.pack_id
            raise KeyError(key)
        return _DeliveryItemBase.__getitem__(self, key)


_DeliveryPageBase = namedtuple(
    "DeliveryPage", ("items", "next_cursor")
)


class DeliveryPage(_DeliveryPageBase):
    """Immutable single page of deliveries.

    ``items`` is a tuple of :class:`DeliveryItem` values and ``next_cursor``
    is either ``None`` or the opaque base64url cursor string for the next
    page.  Both attributes are read-only.
    """

    __slots__ = ()

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            if key == "items":
                return self.items
            if key == "next_cursor":
                return self.next_cursor
            raise KeyError(key)
        return _DeliveryPageBase.__getitem__(self, key)


def _is_valid_cursor(value: Any) -> bool:
    return type(value) is str and _CURSOR_RE.fullmatch(value) is not None


def _validate_cursor_argument(cursor: Any) -> Optional[str]:
    if cursor is None:
        return None
    if not _is_valid_cursor(cursor):
        raise InvalidCursorError(
            "cursor must be a non-empty base64url string of at most "
            f"{MAX_CURSOR_LENGTH} characters without padding"
        )
    return cursor


def _validate_limit(limit: Any) -> int:
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not MIN_LIMIT <= limit <= MAX_LIMIT
    ):
        raise InvalidLimitError(
            f"limit must be an integer between {MIN_LIMIT} and {MAX_LIMIT}"
        )
    return limit


def _read_exact_chunk(read: Any, amount: int) -> bytes:
    """Call ``read(amount)`` strictly, never falling back to ``read()``."""
    read_failed = False
    chunk: Any = None
    try:
        chunk = read(amount)
    except Exception:
        read_failed = True
    if read_failed:
        raise ResponseValidationError("failed to read response body") from None
    data = _pack_client._coerce_body_chunk(chunk)
    if data is None:
        raise ResponseValidationError("response body has an invalid type")
    return data


def _read_bounded_response(response: Any, max_bytes: int) -> bytes:
    """Validate status and read a bounded response body; caller closes it."""
    status = _pack_client._extract_status(response)
    if status is None:
        raise ResponseValidationError("response has an invalid status")
    if 300 <= status < 400:
        raise RedirectError(status)
    if status in (401, 403):
        raise AuthenticationError(status)
    if status != 200:
        raise HttpStatusError(status)

    declared_length = _pack_client._declared_content_length(response)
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
        data = _read_exact_chunk(read, amount)
        if not data:
            break
        chunks.append(data)
        total += len(data)
        if total > max_bytes:
            raise ResponseTooLarge("response body exceeds size limit")
    return b"".join(chunks)


def _decode_strict_json(body: bytes) -> Any:
    text: Optional[str] = None
    decode_failed = False
    try:
        text = body.decode("utf-8")
    except (UnicodeError, AttributeError):
        decode_failed = True
    if decode_failed:
        raise ResponseValidationError(
            "delivery list response is not valid UTF-8"
        ) from None

    payload: Any = None
    parse_failed = False
    try:
        payload = json.loads(
            text,
            object_pairs_hook=_pack_client._unique_object,
            parse_constant=_pack_client._reject_constant,
            parse_float=_pack_client._parse_finite_float,
        )
    except (ValueError, TypeError, RecursionError):
        parse_failed = True
    if parse_failed:
        raise ResponseValidationError(
            "delivery list response is not valid strict JSON"
        ) from None
    return payload


def _is_valid_response_id(value: Any) -> bool:
    if type(value) is not str or not value or len(value) > MAX_ID_LENGTH:
        return False
    for character in value:
        codepoint = ord(character)
        if codepoint < 0x21 or codepoint > 0x7E:
            return False
    return True


def _is_valid_delivery_id(value: Any) -> bool:
    if not _is_valid_response_id(value):
        return False
    return (
        value not in (".", "..")
        and "/" not in value
        and "\\" not in value
    )


def _is_valid_pack_id(value: Any) -> bool:
    if not _is_valid_response_id(value):
        return False
    return value not in (".", "..")


def _validate_page(
    payload: Any,
    expected_limit: int,
    request_cursor: Optional[str],
) -> DeliveryPage:
    if type(payload) is not dict:
        raise ResponseValidationError(
            "delivery list response must be a JSON object"
        )
    keys = set(payload.keys())
    if "items" not in keys or "next_cursor" not in keys:
        raise ResponseValidationError(
            "delivery list response is missing required fields"
        )
    if keys != _RESPONSE_FIELDS:
        raise ResponseValidationError(
            "delivery list response has unexpected fields"
        )

    raw_items = payload["items"]
    if type(raw_items) is not list:
        raise ResponseValidationError(
            "delivery list response items must be a list"
        )
    if len(raw_items) > expected_limit:
        raise ResponseValidationError(
            "delivery list response exceeds the requested limit"
        )

    items: List[DeliveryItem] = []
    seen_ids = set()
    previous_id: Optional[str] = None
    for index, raw_item in enumerate(raw_items):
        if type(raw_item) is not dict:
            raise ResponseValidationError(
                f"delivery list item {index} must be an object"
            )
        item_keys = set(raw_item.keys())
        if "delivery_id" not in item_keys or "pack_id" not in item_keys:
            raise ResponseValidationError(
                f"delivery list item {index} is missing required fields"
            )
        if item_keys != _ITEM_FIELDS:
            raise ResponseValidationError(
                f"delivery list item {index} has unexpected fields"
            )
        delivery_id = raw_item["delivery_id"]
        pack_id = raw_item["pack_id"]
        if not _is_valid_delivery_id(delivery_id):
            raise ResponseValidationError(
                f"delivery list item {index} has an invalid delivery_id"
            )
        if not _is_valid_pack_id(pack_id):
            raise ResponseValidationError(
                f"delivery list item {index} has an invalid pack_id"
            )
        if delivery_id in seen_ids:
            raise ResponseValidationError(
                "delivery list response contains duplicate delivery ids"
            )
        seen_ids.add(delivery_id)
        if previous_id is not None and delivery_id < previous_id:
            raise ResponseValidationError(
                "delivery list response is not sorted by ascending delivery_id"
            )
        previous_id = delivery_id
        items.append(DeliveryItem(delivery_id, pack_id))

    next_cursor = payload["next_cursor"]
    if next_cursor is not None:
        if not _is_valid_cursor(next_cursor):
            raise ResponseValidationError(
                "delivery list response has an invalid next_cursor"
            )
        if request_cursor is not None and next_cursor == request_cursor:
            raise ResponseValidationError(
                "delivery list response next_cursor did not advance"
            )

    return DeliveryPage(tuple(items), next_cursor)


class DeliveryListClient(_pack_client.PackManifestClient):
    """HTTPS client that lists family-plan deliveries one page per call.

    The constructor signature and configuration validation are identical to
    :class:`device.reader.library.pack_client.PackManifestClient`.

    Args:
        base_url: HTTPS service base URL, optionally with a path prefix.  It
            must not contain userinfo, a query string, or a fragment.
        token_provider: Zero-argument callable returning the bearer token.  It
            is called at most once per page call.
        timeout: Positive finite socket timeout in seconds.
        opener: Optional urllib-style opener object with ``open(request,
            timeout=...)`` or callable ``opener(request, timeout=...)``.
            Mutually exclusive with ``transport``.
        transport: Optional low-level test transport called as
            ``transport(method, url, headers, body, timeout)`` returning a
            response-like object with a status, bounded ``read`` method, and
            optional ``close`` method.  For this client ``method`` is always
            ``"GET"`` and ``body`` is ``b""``.  Mutually exclusive with
            ``opener``.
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
        super().__init__(
            base_url,
            token_provider,
            timeout=timeout,
            opener=opener,
            transport=transport,
            max_response_bytes=max_response_bytes,
        )

    def _build_list_url(
        self,
        profile_id: str,
        cursor: Optional[str],
        limit: int,
    ) -> str:
        path = self._base_path + ENDPOINT_PREFIX
        query = "profile_id=" + quote(profile_id, safe="")
        if cursor is not None:
            query += "&cursor=" + quote(cursor, safe="")
        query += "&limit=" + str(limit)
        return urlunsplit(("https", self._base_netloc, path, query, ""))

    def _failure_for_status(self, status_code: Any) -> PackClientError:
        if status_code in (401, 403):
            return AuthenticationError(status_code)
        if isinstance(status_code, int) and 300 <= status_code < 400:
            return RedirectError(status_code)
        return HttpStatusError(status_code)

    def _send_get(self, url: str, headers: Dict[str, str]) -> bytes:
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
        except _pack_client._RedirectRejected as exc:
            failure = RedirectError(exc.status_code)
        except urllib.error.HTTPError as exc:
            status_code = getattr(exc, "code", None)
            _pack_client._close_response(exc)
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
            _pack_client._close_response(response)

    def list_deliveries(
        self,
        profile_id: str,
        cursor: Optional[str] = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DeliveryPage:
        """Fetch and validate exactly one page of family-plan deliveries.

        All request arguments are validated before the token provider is
        called.  Exactly one HTTPS ``GET`` request is sent, the response body
        is read with bounded ``read(amount)`` calls, the response is closed,
        and the strict JSON body is validated.  The immutable result contains
        ``items`` in ascending ASCII ``delivery_id`` order and an optional
        non-advancing-free ``next_cursor``.  No redirect is followed, no retry
        is attempted, and raised errors never contain the bearer token or
        response body.
        """
        validated_profile_id = _pack_client._validate_identifier(
            profile_id, "profile_id"
        )
        validated_cursor = _validate_cursor_argument(cursor)
        validated_limit = _validate_limit(limit)
        url = self._build_list_url(
            validated_profile_id,
            validated_cursor,
            validated_limit,
        )
        token = self._obtain_token()
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
        }
        body = self._send_get(url, headers)
        payload = _decode_strict_json(body)
        return _validate_page(payload, validated_limit, validated_cursor)

    # Descriptive aliases for callers using different method names.
    def fetch_deliveries(
        self,
        profile_id: str,
        cursor: Optional[str] = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DeliveryPage:
        return self.list_deliveries(profile_id, cursor, limit)

    def list_page(
        self,
        profile_id: str,
        cursor: Optional[str] = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DeliveryPage:
        return self.list_deliveries(profile_id, cursor, limit)

    def fetch_page(
        self,
        profile_id: str,
        cursor: Optional[str] = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DeliveryPage:
        return self.list_deliveries(profile_id, cursor, limit)

    def list_family_plan_deliveries(
        self,
        profile_id: str,
        cursor: Optional[str] = None,
        limit: int = DEFAULT_LIMIT,
    ) -> DeliveryPage:
        return self.list_deliveries(profile_id, cursor, limit)


def list_deliveries(
    profile_id: str,
    cursor: Optional[str] = None,
    limit: int = DEFAULT_LIMIT,
    *,
    base_url: Any,
    token_provider: Any,
    timeout: Any = DEFAULT_TIMEOUT,
    opener: Any = None,
    transport: Any = None,
    max_response_bytes: Any = MAX_RESPONSE_BYTES,
) -> DeliveryPage:
    """One-shot convenience wrapper around :class:`DeliveryListClient`.

    Equivalent to constructing a client with the given configuration and
    calling ``client.list_deliveries(profile_id, cursor, limit)``.
    """
    client = DeliveryListClient(
        base_url,
        token_provider,
        timeout=timeout,
        opener=opener,
        transport=transport,
        max_response_bytes=max_response_bytes,
    )
    return client.list_deliveries(profile_id, cursor, limit)


fetch_deliveries = list_deliveries
fetch_page = list_deliveries
list_family_plan_deliveries = list_deliveries

# Descriptive aliases matching the naming style of the existing clients.
DeliveryListHttpClient = DeliveryListClient
FamilyPlanDeliveryListClient = DeliveryListClient
FamilyDeliveryListClient = DeliveryListClient
DeliveryListPage = DeliveryPage
DeliveryListItem = DeliveryItem
InvalidRequestError = RequestValidationError
DeliveryListHttpStatusError = HttpStatusError
DeliveryListAuthenticationError = AuthenticationError
DeliveryListRedirectError = RedirectError
DeliveryListResponseError = ResponseValidationError
DeliveryListValidationError = ResponseValidationError
DeliveryListNetworkError = NetworkError

__all__ = [
    "AuthenticationError",
    "ClientConfigurationError",
    "DEFAULT_LIMIT",
    "DEFAULT_TIMEOUT",
    "DeliveryItem",
    "DeliveryListAuthenticationError",
    "DeliveryListClient",
    "DeliveryListError",
    "DeliveryListHttpClient",
    "DeliveryListHttpStatusError",
    "DeliveryListItem",
    "DeliveryListNetworkError",
    "DeliveryListPage",
    "DeliveryListRedirectError",
    "DeliveryListResponseError",
    "DeliveryListValidationError",
    "DeliveryPage",
    "ENDPOINT_PREFIX",
    "FamilyDeliveryListClient",
    "FamilyPlanDeliveryListClient",
    "HttpStatusError",
    "InvalidCursorError",
    "InvalidIdentifierError",
    "InvalidLimitError",
    "InvalidRequestError",
    "InvalidTokenError",
    "MAX_CURSOR_LENGTH",
    "MAX_ID_LENGTH",
    "MAX_LIMIT",
    "MAX_RESPONSE_BODY_BYTES",
    "MAX_RESPONSE_BYTES",
    "MIN_LIMIT",
    "NetworkError",
    "PackClientError",
    "RedirectError",
    "RequestValidationError",
    "ResponseError",
    "ResponseTooLarge",
    "ResponseValidationError",
    "TokenError",
    "TokenProviderError",
    "fetch_deliveries",
    "fetch_page",
    "list_deliveries",
    "list_family_plan_deliveries",
]
