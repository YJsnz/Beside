"""Bounded HTTPS upload client for the device reading-event journal.

This module implements the device side of the server's
``POST /v1/events/batches`` endpoint.  It intentionally uses only the Python
standard library and performs no background work: a call to
:meth:`ReadingHttpsClient.sync_once` reads at most one bounded batch from a
journal, sends it once, validates the complete server response, and
acknowledges only the events the server accepted or reported as duplicates.
There is no automatic retry.

Security properties:

* The configured base URL must use HTTPS and must not contain userinfo, a
  query string, or a fragment.
* Redirect responses are never followed, so the bearer credential cannot be
  forwarded to another location.  The default urllib opener installs a
  redirect handler that raises before making a second request, and a 3xx
  response from an injected transport is rejected as well.
* Request batches are limited to 100 events and 256 KiB of JSON.  Response
  bodies are bounded as well.
* Token-provider failures, transport failures, and non-success HTTP statuses
  are converted into safe exceptions that contain neither the bearer token
  nor the original exception message.  Response bodies are never included in
  error messages.
"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit, urlunsplit

__all__ = [
    "ACK_STATUSES",
    "AuthenticationError",
    "BatchLimitError",
    "ClientConfigurationError",
    "DEFAULT_TIMEOUT",
    "ENDPOINT_PATH",
    "EVENT_STATUSES",
    "HttpStatusError",
    "HttpsClient",
    "HttpsReadingClient",
    "InvalidTokenError",
    "MAX_BATCH_EVENTS",
    "MAX_BATCH_SIZE",
    "MAX_REQUEST_BODY_BYTES",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BODY_BYTES",
    "MAX_RESPONSE_BYTES",
    "NetworkError",
    "ReadingHttpClient",
    "ReadingHttpsClient",
    "ReadingHttpsClientError",
    "ReadingSyncClient",
    "ReadingSyncError",
    "RedirectError",
    "RequestTooLarge",
    "RequestValidationError",
    "ResponseError",
    "ResponseTooLarge",
    "ResponseValidationError",
    "StorageError",
    "SyncClient",
    "SyncError",
    "SyncResult",
    "TokenError",
    "TokenProviderError",
]

# Wire-contract bounds mirrored from the server routes and event parser.
MAX_BATCH_SIZE = 100
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 256 * 1024
DEFAULT_TIMEOUT = 15.0
ENDPOINT_PATH = "/v1/events/batches"

# Backwards-friendly descriptive aliases for the same bounds.
MAX_BATCH_EVENTS = MAX_BATCH_SIZE
MAX_REQUEST_BODY_BYTES = MAX_REQUEST_BYTES
MAX_RESPONSE_BODY_BYTES = MAX_RESPONSE_BYTES

# Statuses defined by the server's batch ingestion contract.
EVENT_STATUSES = frozenset(
    ("accepted", "duplicate", "retry", "forbidden", "invalid", "conflict")
)
# Only these statuses mean the device no longer needs to upload the event.
ACK_STATUSES = frozenset(("accepted", "duplicate"))

_READ_CHUNK_SIZE = 64 * 1024


class ReadingSyncError(Exception):
    """Base class for all safe errors raised by the HTTPS sync client."""


class ClientConfigurationError(ReadingSyncError, ValueError):
    """The client was configured with an invalid URL, timeout, or injectable."""


class TokenError(ReadingSyncError):
    """The bearer token could not be obtained or is malformed."""


class TokenProviderError(TokenError):
    """The token provider raised an exception."""


class InvalidTokenError(TokenError):
    """The token provider returned a value unsuitable for a bearer header."""


class NetworkError(ReadingSyncError):
    """The transport failed before a usable HTTP response was obtained."""


class ResponseError(ReadingSyncError):
    """The HTTP response was unusable or violated the response contract."""


class ResponseValidationError(ResponseError):
    """The response body was malformed or did not match the sent events."""


class ResponseTooLarge(ResponseError):
    """The response body exceeded the bounded response size."""


class HttpStatusError(ReadingSyncError):
    """The server returned a non-success HTTP status."""

    _message_prefix = "HTTP request failed"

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


class RequestValidationError(ReadingSyncError, ValueError):
    """Pending journal data could not be turned into a valid request."""


class BatchLimitError(RequestValidationError):
    """The pending batch exceeds the maximum number of events."""


class RequestTooLarge(RequestValidationError):
    """The serialized request body exceeds the maximum size."""


class StorageError(ReadingSyncError):
    """The journal failed while reading pending events or acknowledging."""


@dataclass
class SyncResult:
    """Safe report returned by :meth:`ReadingHttpsClient.sync_once`.

    ``outcomes`` maps every sent event id to the status reported by the
    server, in the journal's pending order.  ``acknowledged`` lists the ids
    acknowledged locally because the status was ``accepted`` or ``duplicate``.
    ``preserved`` lists the sent ids that remain pending for operator review
    or a later retry.
    """

    outcomes: Dict[str, str]
    acknowledged: List[str]
    preserved: List[str]

    @property
    def all_acknowledged(self) -> bool:
        """True when every event in the batch was acknowledged locally."""
        return not self.preserved

    @property
    def event_outcomes(self) -> Dict[str, str]:
        """Alias for :attr:`outcomes`."""
        return self.outcomes

    @property
    def acknowledged_ids(self) -> List[str]:
        """Alias for :attr:`acknowledged`."""
        return self.acknowledged

    @property
    def remaining_ids(self) -> List[str]:
        """Alias for :attr:`preserved`."""
        return self.preserved

    @property
    def results(self) -> List[Dict[str, str]]:
        """Server-shaped per-event result list in pending order."""
        return [
            {"event_id": event_id, "status": status}
            for event_id, status in self.outcomes.items()
        ]


class _RedirectRejected(Exception):
    """Internal sentinel raised by the default opener on any redirect."""

    def __init__(self, status_code: Any = None) -> None:
        super().__init__()
        self.status_code = status_code


class _RejectRedirectsHandler(urllib.request.HTTPRedirectHandler):
    """urllib redirect handler that refuses to issue a follow-up request."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise _RedirectRejected(code)


def _build_default_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_RejectRedirectsHandler())


def _validate_base_url(base_url: Any) -> str:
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

    base_path = parts.path.rstrip("/")
    endpoint_path = base_path + ENDPOINT_PATH
    return urlunsplit(("https", parts.netloc, endpoint_path, "", ""))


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


def _valid_event_id(value: Any) -> bool:
    if type(value) is not str:
        return False
    if not 1 <= len(value) <= 128:
        return False
    return all(0x21 <= ord(character) <= 0x7E for character in value)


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


def _respond(response: Any, allowed_status=(200,), max_bytes=MAX_RESPONSE_BYTES) -> bytes:
    """Validate status and read a bounded response body; caller closes it."""
    status = _extract_status(response)
    if status is None:
        raise ResponseValidationError("response has an invalid status")
    if 300 <= status < 400:
        raise RedirectError(status)
    if status in (401, 403):
        raise AuthenticationError(status)
    if status not in allowed_status:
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
        if not ok:
            raise ResponseValidationError("failed to read response body")
        if chunk is None:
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


def _parse_results(body: bytes, expected_ids: List[str]) -> Dict[str, str]:
    parse_failed = False
    payload: Any = None
    try:
        text = body.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        parse_failed = True
    if parse_failed:
        raise ResponseValidationError("response body is not valid JSON")

    if type(payload) is not dict or set(payload.keys()) != {"results"}:
        raise ResponseValidationError("response does not match the result contract")
    results = payload["results"]
    if type(results) is not list:
        raise ResponseValidationError("response results must be a list")
    if len(results) != len(expected_ids):
        raise ResponseValidationError("response results are incomplete")

    expected_set = set(expected_ids)
    parsed: Dict[str, str] = {}
    for item in results:
        if type(item) is not dict or set(item.keys()) != {"event_id", "status"}:
            raise ResponseValidationError("response result is malformed")
        event_id = item["event_id"]
        status = item["status"]
        if type(event_id) is not str or event_id not in expected_set:
            raise ResponseValidationError("response event_id does not match the request")
        if event_id in parsed:
            raise ResponseValidationError("response contains a duplicate event_id")
        if type(status) is not str or status not in EVENT_STATUSES:
            raise ResponseValidationError("response contains an invalid status")
        parsed[event_id] = status

    if set(parsed.keys()) != expected_set:
        raise ResponseValidationError("response results are incomplete")
    return {event_id: parsed[event_id] for event_id in expected_ids}


class ReadingHttpsClient:
    """HTTPS batch client for a reading-event journal.

    Args:
        base_url: HTTPS service base URL, optionally with a path prefix.  It
            must not contain userinfo, a query string, or a fragment.
        token_provider: Zero-argument callable returning the bearer token.  It
            is called at most once per non-empty :meth:`sync_once` call.
        timeout: Positive finite socket timeout in seconds.
        opener: Optional urllib-style opener object with ``open(request,
            timeout=...)`` or callable ``opener(request, timeout=...)``.
            Mutually exclusive with ``transport``.
        transport: Optional low-level test transport called as
            ``transport(method, url, headers, body, timeout)`` returning a
            response-like object with a status, bounded ``read`` method, and
            optional ``close`` method.  Mutually exclusive with ``opener``.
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
        self.endpoint_url = _validate_base_url(base_url)
        if not callable(token_provider):
            raise ClientConfigurationError("token_provider must be callable")
        self._token_provider = token_provider
        self.timeout = _validate_timeout(timeout)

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

    def _obtain_token(self) -> str:
        provider_failed = False
        token: Any = None
        try:
            token = self._token_provider()
        except Exception:
            provider_failed = True
        if provider_failed:
            raise TokenProviderError("token provider failed")
        if not isinstance(token, str) or not token:
            raise InvalidTokenError("token provider returned an invalid token")
        for character in token:
            codepoint = ord(character)
            if codepoint < 0x21 or codepoint > 0x7E:
                raise InvalidTokenError("token provider returned an invalid token")
        return token

    def _failure_for_status(self, status_code: Any) -> ReadingSyncError:
        if status_code in (401, 403):
            return AuthenticationError(status_code)
        if isinstance(status_code, int) and 300 <= status_code < 400:
            return RedirectError(status_code)
        return HttpStatusError(status_code)

    def _send(self, headers: Dict[str, str], body: bytes, *, method="POST", query=None, allowed_status=(200,),
              max_response_bytes=MAX_RESPONSE_BYTES) -> bytes:
        if method not in ("POST", "GET", "PUT"):
            raise RequestValidationError("unsupported request method")
        url = self.endpoint_url + ("?" + urlencode(query) if query else "")
        failure: Optional[ReadingSyncError] = None
        response: Any = None
        transport_failed = False
        try:
            if self._transport is not None:
                response = self._transport(
                    method,
                    url,
                    dict(headers),
                    body,
                    self.timeout,
                )
            else:
                request = urllib.request.Request(
                    url,
                    data=body if method in ("POST", "PUT") else None,
                    headers=dict(headers),
                    method=method,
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
        except ReadingSyncError:
            raise
        except urllib.error.URLError:
            transport_failed = True
        except Exception:
            transport_failed = True
        if failure is not None:
            raise failure
        if transport_failed:
            raise NetworkError("network request failed")

        try:
            return _respond(response, allowed_status, max_response_bytes)
        finally:
            _close_response(response)

    def sync_once(self, journal: Any) -> SyncResult:
        """Upload one bounded pending batch and report per-event outcomes.

        An empty journal queue returns an empty result without calling the
        token provider or transport.  A valid response acknowledges only
        events whose status is ``accepted`` or ``duplicate``; every other
        event remains pending in the journal.  If the response is invalid,
        no event is acknowledged and :class:`ResponseValidationError` is
        raised.
        """
        pending_fn = getattr(journal, "pending", None)
        acknowledge_fn = getattr(journal, "acknowledge", None)
        if not callable(pending_fn) or not callable(acknowledge_fn):
            raise ClientConfigurationError(
                "journal must provide pending() and acknowledge()"
            )

        pending_failed = False
        events: Any = None
        try:
            events = pending_fn(MAX_BATCH_SIZE)
        except Exception:
            pending_failed = True
        if pending_failed:
            raise StorageError("failed to read pending events")
        if not isinstance(events, (list, tuple)):
            raise RequestValidationError("pending events must be a list")
        if not events:
            return SyncResult(outcomes={}, acknowledged=[], preserved=[])
        if len(events) > MAX_BATCH_SIZE:
            raise BatchLimitError("batch exceeds maximum event count")

        expected_ids: List[str] = []
        seen_ids = set()
        for event in events:
            if not isinstance(event, dict):
                raise RequestValidationError("pending event must be a mapping")
            event_id = event.get("event_id")
            if not _valid_event_id(event_id):
                raise RequestValidationError("pending event has an invalid event_id")
            if event_id in seen_ids:
                raise RequestValidationError("pending batch has duplicate event_ids")
            seen_ids.add(event_id)
            expected_ids.append(event_id)

        serialization_failed = False
        body = b""
        try:
            body = json.dumps(
                {"events": list(events)},
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, OverflowError, RecursionError):
            serialization_failed = True
        if serialization_failed:
            raise RequestValidationError("pending events are not JSON serializable")
        if len(body) > MAX_REQUEST_BYTES:
            raise RequestTooLarge("request body exceeds size limit")

        token = self._obtain_token()
        headers = {
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        response_body = self._send(headers, body)
        outcomes = _parse_results(response_body, expected_ids)

        acknowledged: List[str] = []
        for event_id in expected_ids:
            status = outcomes[event_id]
            if status not in ACK_STATUSES:
                continue
            ack_failed = False
            ack_result: Any = None
            try:
                ack_result = acknowledge_fn(event_id)
            except Exception:
                ack_failed = True
            if ack_failed:
                raise StorageError("failed to record acknowledgement")
            if ack_result is not False:
                acknowledged.append(event_id)

        acknowledged_set = set(acknowledged)
        preserved = [
            event_id
            for event_id in expected_ids
            if event_id not in acknowledged_set
        ]
        return SyncResult(
            outcomes=outcomes,
            acknowledged=acknowledged,
            preserved=preserved,
        )


# Common descriptive aliases so callers can use the name matching their layer.
HttpsReadingClient = ReadingHttpsClient
ReadingHttpClient = ReadingHttpsClient
ReadingSyncClient = ReadingHttpsClient
HttpsClient = ReadingHttpsClient
SyncClient = ReadingHttpsClient
ReadingHttpsClientError = ReadingSyncError
SyncError = ReadingSyncError
