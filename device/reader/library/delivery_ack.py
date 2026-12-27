"""Bounded HTTPS client for acknowledging family-plan delivery readiness.

This module implements the device side of the server endpoint::

    POST /v1/family-plan-deliveries/{delivery_id}/ack

The request body is a compact UTF-8 JSON object containing strictly the two
string fields ``profile_id`` and ``pack_id``.  The device credential is sent
as a bearer token in the ``Authorization`` header.  The server must answer
with HTTP 200 and a JSON object containing strictly ``delivery_id`` (equal to
the requested identifier) and ``status`` (exactly ``"ready"``).

The client reuses :class:`device.reader.library.pack_client.PackManifestClient`
configuration validation, token handling, redirect rejection, bounded response
reading, and safe-error conventions.  Only the Python standard library is
used.  There are no retries, no redirects, and no background work.

Security properties:

* The configured base URL must use HTTPS and must not contain userinfo, a
  query string, a fragment, or a backslash (validated by the existing client).
* All three identifiers must be short, printable, non-whitespace ASCII
  strings.  ``delivery_id`` is used as a single URL path component and is
  additionally rejected if it is ``"."``, ``".."``, or contains ``/`` or
  ``\\``.  It is percent-encoded with an empty safe set, so caller-supplied
  characters cannot alter the endpoint, query string, or target host.
* Invalid input is rejected before the token provider is called or any
  request is sent.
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
  constants, non-finite numbers, invalid UTF-8, unknown or missing fields,
  wrong field types, mismatched ``delivery_id``, and non-``ready`` statuses
  are rejected.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, urlunsplit

try:  # Imported as part of the device.reader.library package.
    from . import pack_client as _pack_client
except ImportError:  # pragma: no cover - supports a direct module import.
    import pack_client as _pack_client  # type: ignore[no-redef]


DEFAULT_TIMEOUT = _pack_client.DEFAULT_TIMEOUT
MAX_RESPONSE_BYTES = _pack_client.MAX_RESPONSE_BYTES
MAX_RESPONSE_BODY_BYTES = _pack_client.MAX_RESPONSE_BODY_BYTES
MAX_ID_LENGTH = _pack_client.MAX_ID_LENGTH
ENDPOINT_PREFIX = "/v1/family-plan-deliveries/"
ACK_PATH_SUFFIX = "/ack"

_READ_CHUNK_SIZE = 64 * 1024
_RESPONSE_FIELDS = frozenset(("delivery_id", "status"))
_REQUIRED_ACK_STATUS = "ready"


class HttpStatusError(_pack_client.HttpStatusError):
    """The server returned a non-success HTTP status."""

    _message_prefix = "delivery acknowledgement request failed"


class AuthenticationError(
    _pack_client.AuthenticationError, HttpStatusError
):
    """The server rejected the device credential with HTTP 401 or 403."""


class RedirectError(_pack_client.RedirectError, HttpStatusError):
    """A redirect response was rejected without following it."""


class ResponseValidationError(_pack_client.ResponseValidationError):
    """The acknowledgement response was malformed or violated the contract."""


PackClientError = _pack_client.PackClientError
DeliveryAckError = _pack_client.PackClientError
ClientConfigurationError = _pack_client.ClientConfigurationError
RequestValidationError = _pack_client.RequestValidationError
InvalidIdentifierError = _pack_client.InvalidIdentifierError
TokenError = _pack_client.TokenError
TokenProviderError = _pack_client.TokenProviderError
InvalidTokenError = _pack_client.InvalidTokenError
NetworkError = _pack_client.NetworkError
ResponseError = _pack_client.ResponseError
ResponseTooLarge = _pack_client.ResponseTooLarge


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

    chunks = []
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


def _encode_request_body(profile_id: str, pack_id: str) -> bytes:
    payload = {"profile_id": profile_id, "pack_id": pack_id}
    return json.dumps(
        payload,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def _decode_strict_json(body: bytes) -> Any:
    text = ""
    decode_failed = False
    try:
        text = body.decode("utf-8")
    except (UnicodeError, AttributeError):
        decode_failed = True
    if decode_failed:
        raise ResponseValidationError(
            "delivery acknowledgement response is not valid UTF-8"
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
            "delivery acknowledgement response is not valid strict JSON"
        ) from None
    return payload


def _validate_response(
    payload: Any, expected_delivery_id: str
) -> Dict[str, Any]:
    if type(payload) is not dict:
        raise ResponseValidationError(
            "delivery acknowledgement response must be a JSON object"
        )
    keys = set(payload.keys())
    if "delivery_id" not in payload or "status" not in payload:
        raise ResponseValidationError(
            "delivery acknowledgement response is missing required fields"
        )
    if keys != _RESPONSE_FIELDS:
        raise ResponseValidationError(
            "delivery acknowledgement response has unexpected fields"
        )

    delivery_id = payload["delivery_id"]
    if not isinstance(delivery_id, str):
        raise ResponseValidationError(
            "delivery acknowledgement response has an invalid delivery_id"
        )
    if delivery_id != expected_delivery_id:
        raise ResponseValidationError(
            "delivery acknowledgement response delivery_id does not match the request"
        )

    status = payload["status"]
    if not isinstance(status, str):
        raise ResponseValidationError(
            "delivery acknowledgement response has an invalid status"
        )
    if status != _REQUIRED_ACK_STATUS:
        raise ResponseValidationError(
            "delivery acknowledgement response status is not ready"
        )
    return payload


def _validate_ack_identifiers(
    delivery_id: Any,
    profile_id: Any,
    pack_id: Any,
) -> Tuple[str, str, str]:
    validated_delivery_id = _pack_client._validate_identifier(
        delivery_id, "delivery_id"
    )
    if (
        validated_delivery_id in (".", "..")
        or "/" in validated_delivery_id
        or "\\" in validated_delivery_id
    ):
        raise InvalidIdentifierError(
            "delivery_id must not be '.' or '..' and must not contain path separators"
        )
    validated_profile_id = _pack_client._validate_identifier(
        profile_id, "profile_id"
    )
    validated_pack_id = _pack_client._validate_identifier(pack_id, "pack_id")
    return validated_delivery_id, validated_profile_id, validated_pack_id


class DeliveryAckClient(_pack_client.PackManifestClient):
    """HTTPS client that acknowledges family-plan delivery readiness.

    The constructor signature and configuration validation are identical to
    :class:`device.reader.library.pack_client.PackManifestClient`.

    Args:
        base_url: HTTPS service base URL, optionally with a path prefix.  It
            must not contain userinfo, a query string, or a fragment.
        token_provider: Zero-argument callable returning the bearer token.  It
            is called at most once per acknowledgement call.
        timeout: Positive finite socket timeout in seconds.
        opener: Optional urllib-style opener object with ``open(request,
            timeout=...)`` or callable ``opener(request, timeout=...)``.
            Mutually exclusive with ``transport``.
        transport: Optional low-level test transport called as
            ``transport(method, url, headers, body, timeout)`` returning a
            response-like object with a status, bounded ``read`` method, and
            optional ``close`` method.  For this client ``method`` is always
            ``"POST"`` and ``body`` is the encoded JSON payload.
            Mutually exclusive with ``opener``.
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

    def _build_ack_url(self, delivery_id: str) -> str:
        path = (
            self._base_path
            + ENDPOINT_PREFIX
            + quote(delivery_id, safe="")
            + ACK_PATH_SUFFIX
        )
        return urlunsplit(("https", self._base_netloc, path, "", ""))

    def _failure_for_status(self, status_code: Any) -> PackClientError:
        if status_code in (401, 403):
            return AuthenticationError(status_code)
        if isinstance(status_code, int) and 300 <= status_code < 400:
            return RedirectError(status_code)
        return HttpStatusError(status_code)

    def _send_post(
        self,
        url: str,
        headers: Dict[str, str],
        body: bytes,
    ) -> bytes:
        failure: Optional[PackClientError] = None
        response: Any = None
        transport_failed = False
        try:
            if self._transport is not None:
                response = self._transport(
                    "POST",
                    url,
                    dict(headers),
                    body,
                    self.timeout,
                )
            else:
                request = urllib.request.Request(
                    url,
                    data=body,
                    headers=dict(headers),
                    method="POST",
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

    def acknowledge_delivery(
        self,
        delivery_id: str,
        profile_id: str,
        pack_id: str,
    ) -> Dict[str, Any]:
        """Acknowledge that a family-plan delivery is ready.

        Validates all three identifiers, asks the token provider for exactly
        one bearer token, sends exactly one HTTPS ``POST`` request, reads a
        bounded response body, closes the response, strictly decodes and
        validates the acknowledgement, and returns the parsed JSON object
        ``{"delivery_id": ..., "status": "ready"}``.  No retry or redirect
        following is performed and raised errors never contain the bearer
        token or response body.
        """
        (
            validated_delivery_id,
            validated_profile_id,
            validated_pack_id,
        ) = _validate_ack_identifiers(delivery_id, profile_id, pack_id)
        url = self._build_ack_url(validated_delivery_id)
        request_body = _encode_request_body(
            validated_profile_id, validated_pack_id
        )
        token = self._obtain_token()
        headers = {
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        response_body = self._send_post(url, headers, request_body)
        payload = _decode_strict_json(response_body)
        return _validate_response(payload, validated_delivery_id)

    # Descriptive aliases for callers using shorter method names.
    def ack_delivery(
        self,
        delivery_id: str,
        profile_id: str,
        pack_id: str,
    ) -> Dict[str, Any]:
        return self.acknowledge_delivery(delivery_id, profile_id, pack_id)

    def acknowledge(
        self,
        delivery_id: str,
        profile_id: str,
        pack_id: str,
    ) -> Dict[str, Any]:
        return self.acknowledge_delivery(delivery_id, profile_id, pack_id)

    def ack(
        self,
        delivery_id: str,
        profile_id: str,
        pack_id: str,
    ) -> Dict[str, Any]:
        return self.acknowledge_delivery(delivery_id, profile_id, pack_id)


def acknowledge_delivery(
    delivery_id: str,
    profile_id: str,
    pack_id: str,
    *,
    base_url: Any,
    token_provider: Any,
    timeout: Any = DEFAULT_TIMEOUT,
    opener: Any = None,
    transport: Any = None,
    max_response_bytes: Any = MAX_RESPONSE_BYTES,
) -> Dict[str, Any]:
    """One-shot convenience wrapper around :class:`DeliveryAckClient`.

    Equivalent to constructing a client with the given configuration and
    calling ``client.acknowledge_delivery(delivery_id, profile_id, pack_id)``.
    """
    client = DeliveryAckClient(
        base_url,
        token_provider,
        timeout=timeout,
        opener=opener,
        transport=transport,
        max_response_bytes=max_response_bytes,
    )
    return client.acknowledge_delivery(delivery_id, profile_id, pack_id)


ack_delivery = acknowledge_delivery

# Descriptive aliases matching the naming style of the existing pack client.
DeliveryAckHttpClient = DeliveryAckClient
FamilyDeliveryAckClient = DeliveryAckClient
FamilyPlanDeliveryAckClient = DeliveryAckClient
AckClient = DeliveryAckClient

DeliveryAckHttpStatusError = HttpStatusError
DeliveryAckAuthenticationError = AuthenticationError
DeliveryAckRedirectError = RedirectError
DeliveryAckResponseError = ResponseValidationError
DeliveryAckValidationError = ResponseValidationError
DeliveryAckNetworkError = NetworkError

__all__ = [
    "ACK_PATH_SUFFIX",
    "AckClient",
    "AuthenticationError",
    "ClientConfigurationError",
    "DEFAULT_TIMEOUT",
    "DeliveryAckAuthenticationError",
    "DeliveryAckClient",
    "DeliveryAckError",
    "DeliveryAckHttpClient",
    "DeliveryAckHttpStatusError",
    "DeliveryAckNetworkError",
    "DeliveryAckRedirectError",
    "DeliveryAckResponseError",
    "DeliveryAckValidationError",
    "ENDPOINT_PREFIX",
    "FamilyDeliveryAckClient",
    "FamilyPlanDeliveryAckClient",
    "HttpStatusError",
    "InvalidIdentifierError",
    "InvalidTokenError",
    "MAX_ID_LENGTH",
    "MAX_RESPONSE_BODY_BYTES",
    "MAX_RESPONSE_BYTES",
    "NetworkError",
    "PackClientError",
    "RedirectError",
    "RequestValidationError",
    "ResponseError",
    "ResponseTooLarge",
    "ResponseValidationError",
    "TokenError",
    "TokenProviderError",
    "ack_delivery",
    "acknowledge_delivery",
]
