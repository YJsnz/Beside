"""Bounded HTTPS upload client for pending reader-dialogue questions.

This module implements the device side of the server's ``POST /v1/questions``
endpoint.  A pending question is uploaded using its persisted ``event_id`` as
``source_event_id``; the local queue entry is confirmed only after a strict
HTTP 200 response containing a non-empty string ``question_id`` and a boolean
``created``.  ``created=False`` is an idempotent success.

Security properties mirror :mod:`device.reader.sync.https_client`:

* the base URL must be HTTPS without userinfo, query string, or fragment;
* redirects are never followed, including responses from injected transports;
* response bodies are bounded;
* timeouts are configurable and validated;
* transport, credential, status, and response failures are converted to safe
  exceptions that contain neither the bearer token nor the question text;
* every send uses the caller-provided immutable context resolved by the
  original persisted event id, and a missing or mismatching context prevents
  the request from being sent at all.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import json
from typing import Any, Callable, Dict, List, Optional

try:  # Package import when imported as device.reader.dialogue.question_sync.
    from ..sync import https_client as _https
except ImportError:  # Fallback for workspace-root imports without packages.
    from device.reader.sync import https_client as _https

# Reused bounds and configuration.
MAX_RESPONSE_BYTES = _https.MAX_RESPONSE_BYTES
MAX_RESPONSE_BODY_BYTES = _https.MAX_RESPONSE_BODY_BYTES
MAX_RESPONSE_BYTES_ALIAS = MAX_RESPONSE_BYTES
DEFAULT_TIMEOUT = _https.DEFAULT_TIMEOUT
ENDPOINT_PATH = "/v1/questions"

# Re-exported safe error types (the same taxonomy as the event upload client).
ReadingSyncError = _https.ReadingSyncError
QuestionSyncError = ReadingSyncError
ClientConfigurationError = _https.ClientConfigurationError
TokenError = _https.TokenError
TokenProviderError = _https.TokenProviderError
InvalidTokenError = _https.InvalidTokenError
NetworkError = _https.NetworkError
ResponseError = _https.ResponseError
ResponseValidationError = _https.ResponseValidationError
ResponseTooLarge = _https.ResponseTooLarge
HttpStatusError = _https.HttpStatusError
AuthenticationError = _https.AuthenticationError
RedirectError = _https.RedirectError
RequestValidationError = _https.RequestValidationError
StorageError = _https.StorageError


class QuestionContextError(QuestionSyncError, ValueError):
    """Raised by callers that want a distinct context-validation error."""


@dataclass(frozen=True)
class QuestionContext:
    """Trusted, immutable identity context for one persisted question event.

    The caller resolves this context using the original persisted ``event_id``.
    The four scope fields are checked against the local queue record before any
    request is made.  ``profile_id`` and ``pack_id`` are required wire fields;
    ``assignment_id`` is optional and omitted from the request when ``None``.
    """

    child_id: str
    book_id: str
    edition_id: str
    segment_id: str
    profile_id: str
    pack_id: str
    assignment_id: Optional[str] = None
    family_delivery_id: Optional[str] = None
    teacher_grant_id: Optional[str] = None


# Descriptive aliases for the immutable context type.
TrustedQuestionContext = QuestionContext
QuestionIdentityContext = QuestionContext
QuestionSyncContext = QuestionContext


@dataclass
class QuestionSyncResult:
    """Safe report of confirmed and preserved event ids.

    ``confirmed`` contains the original persisted event ids for which the
    server returned a valid success response and ``store.confirm(event_id)``
    was called successfully.  ``preserved`` contains the event ids that remain
    pending locally.  ``question_ids`` and ``created`` are keyed by the
    original event id for confirmed questions.
    """

    confirmed: List[str] = field(default_factory=list)
    preserved: List[str] = field(default_factory=list)
    question_ids: Dict[str, str] = field(default_factory=dict)
    created: Dict[str, bool] = field(default_factory=dict)
    outcomes: Dict[str, str] = field(default_factory=dict)

    @property
    def all_confirmed(self) -> bool:
        return not self.preserved

    @property
    def confirmed_ids(self) -> List[str]:
        return self.confirmed

    @property
    def preserved_ids(self) -> List[str]:
        return self.preserved

    @property
    def acknowledged(self) -> List[str]:
        """Alias for :attr:`confirmed`."""
        return self.confirmed

    @property
    def acknowledged_ids(self) -> List[str]:
        """Alias for :attr:`confirmed`."""
        return self.confirmed

    @property
    def remaining_ids(self) -> List[str]:
        """Alias for :attr:`preserved`."""
        return self.preserved

    @property
    def duplicate_ids(self) -> List[str]:
        return [
            event_id
            for event_id in self.confirmed
            if self.created.get(event_id) is False
        ]


QuestionSyncReport = QuestionSyncResult
QuestionSyncOutcome = QuestionSyncResult

_CONTEXT_FIELDS = (
    "child_id",
    "book_id",
    "edition_id",
    "segment_id",
    "profile_id",
    "pack_id",
)
_SCOPE_FIELDS = ("child_id", "book_id", "edition_id", "segment_id")


def _is_nonempty_text(value: Any) -> bool:
    return type(value) is str and bool(value.strip())


def _get_item_field(item: Any, name: str) -> Any:
    if isinstance(item, Mapping):
        return item.get(name)
    return getattr(item, name, None)


def _looks_like_store(value: Any) -> bool:
    return callable(getattr(value, "list_pending", None)) and callable(
        getattr(value, "confirm", None)
    )


def _coerce_context(value: Any) -> Optional[QuestionContext]:
    """Return an immutable context snapshot, or ``None`` when invalid."""

    if value is None:
        return None
    if isinstance(value, QuestionContext):
        raw = {name: getattr(value, name) for name in _CONTEXT_FIELDS}
        assignment_id = value.assignment_id
        family_delivery_id = value.family_delivery_id
        teacher_grant_id = value.teacher_grant_id
    elif isinstance(value, Mapping):
        raw = {}
        for name in _CONTEXT_FIELDS:
            if name not in value:
                return None
            raw[name] = value[name]
        assignment_id = value.get("assignment_id")
        family_delivery_id = value.get("family_delivery_id")
        teacher_grant_id = value.get("teacher_grant_id")
    else:
        return None

    for name in _CONTEXT_FIELDS:
        if not _is_nonempty_text(raw[name]):
            return None
    if assignment_id is not None and not _is_nonempty_text(assignment_id):
        return None
    if family_delivery_id is not None and (not _is_nonempty_text(family_delivery_id) or assignment_id is not None):
        return None
    if teacher_grant_id is not None and (assignment_id is None or not _is_nonempty_text(teacher_grant_id)):
        return None
    return QuestionContext(
        child_id=raw["child_id"],
        book_id=raw["book_id"],
        edition_id=raw["edition_id"],
        segment_id=raw["segment_id"],
        profile_id=raw["profile_id"],
        pack_id=raw["pack_id"],
        assignment_id=assignment_id,
        family_delivery_id=family_delivery_id,
        teacher_grant_id=teacher_grant_id,
    )


def _resolve_context(contexts: Any, event_id: str) -> Any:
    """Resolve a trusted context strictly by the persisted original event id."""

    if contexts is None:
        return None
    try:
        if isinstance(contexts, Mapping):
            getter = getattr(contexts, "get", None)
            if callable(getter):
                return getter(event_id)
            return contexts[event_id]
        if callable(contexts):
            return contexts(event_id)
    except Exception:
        return None
    return None


def _context_matches(
    context: QuestionContext,
    item: Any,
    requested_scope: Mapping[str, str],
) -> bool:
    for name in _SCOPE_FIELDS:
        local_value = _get_item_field(item, name)
        expected_value = requested_scope[name]
        if getattr(context, name) != local_value:
            return False
        if local_value != expected_value:
            return False
    return True


def _parse_question_response(body: bytes) -> tuple[str, bool]:
    parse_failed = False
    payload: Any = None
    try:
        text = body.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_https._unique_object,
            parse_constant=_https._reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        parse_failed = True
    if parse_failed:
        raise ResponseValidationError("response body is not valid JSON")

    if type(payload) is not dict or set(payload.keys()) != {
        "question_id",
        "created",
    }:
        raise ResponseValidationError("response does not match the question contract")

    question_id = payload["question_id"]
    created = payload["created"]
    if type(question_id) is not str or not question_id.strip():
        raise ResponseValidationError("response question_id is invalid")
    if type(created) is not bool:
        raise ResponseValidationError("response created flag is invalid")
    return question_id, created


def _serialize_question(
    event_id: str,
    context: QuestionContext,
    question_text: str,
) -> Optional[bytes]:
    payload: Dict[str, Any] = {
        "source_event_id": event_id,
        "profile_id": context.profile_id,
        "pack_id": context.pack_id,
        "segment_id": context.segment_id,
        "question_text": question_text,
    }
    if context.assignment_id is not None:
        payload["assignment_id"] = context.assignment_id
        if context.teacher_grant_id is not None:
            payload["teacher_grant_id"] = context.teacher_grant_id
    if context.family_delivery_id is not None:
        payload["delivery_id"] = context.family_delivery_id
    try:
        return json.dumps(
            payload,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError):
        return None


class QuestionSyncClient(_https.ReadingHttpsClient):
    """HTTPS client for uploading pending dialogue questions one at a time.

    The constructor mirrors :class:`device.reader.sync.https_client.
    ReadingHttpsClient` and adds an optional ``store``.  When no store is
    configured at construction time, it may be supplied as the first argument
    to :meth:`sync_once`.
    """

    ENDPOINT_PATH = ENDPOINT_PATH

    def __init__(
        self,
        base_url: Any,
        token_provider: Any,
        timeout: Any = DEFAULT_TIMEOUT,
        opener: Any = None,
        transport: Any = None,
        store: Any = None,
    ) -> None:
        # Accept a store passed third positionally for convenience.
        if store is None and _looks_like_store(timeout) and not isinstance(
            timeout, (bool, int, float)
        ):
            store = timeout
            timeout = DEFAULT_TIMEOUT

        super().__init__(
            base_url,
            token_provider,
            timeout=timeout,
            opener=opener,
            transport=transport,
        )

        # Reuse the base URL security validation above, then replace only the
        # endpoint path appended by the reading-event client.
        event_suffix = _https.ENDPOINT_PATH
        validated = self.endpoint_url
        if validated.endswith(event_suffix):
            base_endpoint = validated[: -len(event_suffix)]
        else:  # Defensive: cannot occur with the pinned reference implementation.
            raise ClientConfigurationError("invalid base_url endpoint")
        self.endpoint_url = base_endpoint + self.ENDPOINT_PATH
        self._store = store

    def _validate_store(self, store: Any) -> None:
        if store is None:
            raise ClientConfigurationError(
                "store must provide list_pending() and confirm()"
            )
        if not callable(getattr(store, "list_pending", None)) or not callable(
            getattr(store, "confirm", None)
        ):
            raise ClientConfigurationError(
                "store must provide list_pending() and confirm()"
            )

    def _parse_sync_args(self, args, kwargs):
        allowed = {
            "store",
            "child_id",
            "book_id",
            "edition_id",
            "segment_id",
            "contexts",
            "context",
            "context_resolver",
            "resolver",
        }
        unexpected = set(kwargs) - allowed
        if unexpected:
            name = sorted(unexpected)[0]
            raise TypeError(f"sync_once() got an unexpected keyword argument {name!r}")

        store = kwargs.get("store")
        child_id = kwargs.get("child_id")
        book_id = kwargs.get("book_id")
        edition_id = kwargs.get("edition_id")
        segment_id = kwargs.get("segment_id")

        provided_contexts = [
            kwargs[name]
            for name in ("contexts", "context", "context_resolver", "resolver")
            if kwargs.get(name) is not None
        ]
        if len(provided_contexts) > 1:
            raise TypeError("sync_once() received multiple context arguments")
        contexts = provided_contexts[0] if provided_contexts else None

        remaining = list(args)
        if remaining and not isinstance(remaining[0], str):
            if not _looks_like_store(remaining[0]):
                raise ClientConfigurationError(
                    "store must provide list_pending() and confirm()"
                )
            if store is not None:
                raise TypeError("sync_once() received multiple store arguments")
            store = remaining.pop(0)

        values = {
            "child_id": child_id,
            "book_id": book_id,
            "edition_id": edition_id,
            "segment_id": segment_id,
        }
        for name in ("child_id", "book_id", "edition_id", "segment_id"):
            if remaining:
                if values[name] is not None:
                    raise TypeError(f"sync_once() got multiple values for {name!r}")
                values[name] = remaining.pop(0)

        if remaining:
            if contexts is not None:
                raise TypeError("sync_once() received multiple context arguments")
            contexts = remaining.pop(0)
        if remaining:
            raise TypeError("sync_once() received too many positional arguments")

        if store is None:
            store = self._store
        self._validate_store(store)

        for name in ("child_id", "book_id", "edition_id", "segment_id"):
            if not _is_nonempty_text(values[name]):
                raise ClientConfigurationError(
                    f"{name} must be a non-empty string"
                )

        return store, values, contexts

    def sync_once(self, *args, **kwargs) -> QuestionSyncResult:
        """Upload pending questions for one explicit identity scope once.

        The four scope identifiers (``child_id``, ``book_id``, ``edition_id``,
        ``segment_id``) select the queue via ``store.list_pending``.  Only
        records with an exact matching trusted context resolved by their
        persisted original ``event_id`` are sent.  Missing or mismatching
        contexts leave the record pending without any network request.

        No automatic retries are performed.  Transport, credential, HTTP
        status, redirect, malformed response, oversized response, and local
        confirmation failures raise safe exceptions; the affected queue entry
        remains pending.
        """

        store, scope, contexts = self._parse_sync_args(args, kwargs)
        list_pending = store.list_pending
        confirm = store.confirm

        list_failed = False
        pending: Any = None
        try:
            pending = list_pending(
                scope["child_id"],
                scope["book_id"],
                scope["edition_id"],
                scope["segment_id"],
            )
        except Exception:
            list_failed = True
        if list_failed:
            raise StorageError("failed to read pending questions") from None
        if not isinstance(pending, (list, tuple)):
            raise StorageError("pending questions could not be read") from None

        result = QuestionSyncResult()
        seen_ids = set()
        for item in pending:
            event_id = _get_item_field(item, "event_id")
            if not _is_nonempty_text(event_id):
                raise RequestValidationError(
                    "pending question has an invalid event_id"
                )
            if event_id in seen_ids:
                raise RequestValidationError(
                    "pending questions contain duplicate event_ids"
                )
            seen_ids.add(event_id)

        token: Optional[str] = None
        for item in pending:
            event_id = _get_item_field(item, "event_id")

            # Every local scope field must agree with the explicitly requested
            # scope before the item can be considered for upload.
            scope_matches = all(
                _get_item_field(item, name) == scope[name]
                for name in _SCOPE_FIELDS
            )
            if not scope_matches:
                self._preserve(result, event_id, "preserved_scope_mismatch")
                continue

            context = _coerce_context(_resolve_context(contexts, event_id))
            if context is None:
                self._preserve(result, event_id, "preserved_missing_context")
                continue
            if not _context_matches(context, item, scope):
                self._preserve(result, event_id, "preserved_context_mismatch")
                continue

            question_text = _get_item_field(item, "question")
            if not _is_nonempty_text(question_text):
                self._preserve(result, event_id, "preserved_invalid_question")
                continue

            # Always use the persisted original event_id as source_event_id.
            body = _serialize_question(event_id, context, question_text)
            if body is None:
                self._preserve(result, event_id, "preserved_invalid_question")
                continue

            if token is None:
                token = self._obtain_token()
            headers = {
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }

            response_body = self._send(headers, body)
            question_id, created = _parse_question_response(response_body)

            confirm_failed = False
            confirm_result: Any = None
            try:
                confirm_result = confirm(event_id)
            except Exception:
                confirm_failed = True
            if confirm_failed:
                raise StorageError("failed to confirm pending question") from None

            if confirm_result is False:
                self._preserve(
                    result, event_id, "preserved_confirm_not_applied"
                )
                continue

            result.confirmed.append(event_id)
            result.question_ids[event_id] = question_id
            result.created[event_id] = created
            result.outcomes[event_id] = "duplicate" if created is False else "confirmed"

        return result

    @staticmethod
    def _preserve(result: QuestionSyncResult, event_id: str, reason: str) -> None:
        result.preserved.append(event_id)
        result.outcomes[event_id] = reason


# Common descriptive aliases.
QuestionHttpsClient = QuestionSyncClient
QuestionClient = QuestionSyncClient
HttpsQuestionClient = QuestionSyncClient
PendingQuestionSyncClient = QuestionSyncClient


def sync_once(*args, **kwargs) -> QuestionSyncResult:
    """Functional convenience wrapper around :meth:`QuestionSyncClient.sync_once`.

    It accepts either an existing client as the first argument (or ``client=``)
    or the keyword arguments needed to construct one (``base_url`` and
    ``token_provider``), forwarded to the client's ``sync_once`` method.
    """

    if args and isinstance(args[0], QuestionSyncClient):
        return args[0].sync_once(*args[1:], **kwargs)
    client_kwargs = {}
    if "client" in kwargs:
        client = kwargs.pop("client")
        if not isinstance(client, QuestionSyncClient):
            raise ClientConfigurationError("client must be a QuestionSyncClient")
        return client.sync_once(*args, **kwargs)

    for name in ("base_url", "token_provider", "timeout", "opener", "transport", "store"):
        if name in kwargs:
            client_kwargs[name] = kwargs.pop(name)
    if "base_url" not in client_kwargs or "token_provider" not in client_kwargs:
        raise ClientConfigurationError(
            "base_url and token_provider are required to create a client"
        )
    client = QuestionSyncClient(**client_kwargs)
    return client.sync_once(*args, **kwargs)


__all__ = [
    "AuthenticationError",
    "ClientConfigurationError",
    "DEFAULT_TIMEOUT",
    "ENDPOINT_PATH",
    "HttpStatusError",
    "HttpsQuestionClient",
    "InvalidTokenError",
    "MAX_RESPONSE_BODY_BYTES",
    "MAX_RESPONSE_BYTES",
    "NetworkError",
    "PendingQuestionSyncClient",
    "QuestionClient",
    "QuestionContext",
    "QuestionContextError",
    "QuestionHttpsClient",
    "QuestionIdentityContext",
    "QuestionSyncClient",
    "QuestionSyncContext",
    "QuestionSyncError",
    "QuestionSyncOutcome",
    "QuestionSyncReport",
    "QuestionSyncResult",
    "ReadingSyncError",
    "RedirectError",
    "RequestValidationError",
    "ResponseError",
    "ResponseTooLarge",
    "ResponseValidationError",
    "StorageError",
    "TokenError",
    "TokenProviderError",
    "TrustedQuestionContext",
    "parse_question_response",
    "sync_once",
]

# Public parser alias.
parse_question_response = _parse_question_response
