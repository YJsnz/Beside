"""In-memory, insertion-ordered event outbox for reader sync.

SIM-04 scope: this module is a deterministic simulation helper only.  It has no
database, file-system persistence, network, or wall-clock dependencies.

The outbox keeps an immutable first-seen copy of every event ID.  Re-enqueueing
an ID with an equal payload is an idempotent no-op; reusing an ID with a
different payload is a conflict.  An event leaves ``pending`` only when its
own ID is explicitly acknowledged.

Event payloads are restricted to JSON data (objects with string keys, arrays,
strings, finite numbers, booleans, and null).  Each event stores a deep,
immutable snapshot taken at construction; every access returns a defensive
copy, so neither the caller's original objects nor returned payload values can
mutate stored state.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Iterable, Iterator

__all__ = [
    "Event",
    "OutboxEvent",
    "Outbox",
    "OutboxConflictError",
]


def _validate_event_id(event_id: Any) -> str:
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id must be a non-empty string")
    return event_id


def _validate_payload(payload: Any) -> None:
    if payload is None:
        raise ValueError("payload must be non-empty")
    try:
        is_empty = len(payload) == 0
    except TypeError:
        is_empty = False
    if is_empty:
        raise ValueError("payload must be non-empty")


def _freeze_json(value: Any, active: set[int] | None = None) -> Any:
    """Validate JSON data and return an immutable deep snapshot of it."""
    if value is None or type(value) is bool or type(value) is int or type(value) is str:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("payload numbers must be finite")
        return value

    if isinstance(value, list):
        if active is None:
            active = set()
        marker = id(value)
        if marker in active:
            raise ValueError("payload must not contain cyclic data")
        active.add(marker)
        try:
            # A tuple is used internally as the immutable representation of a
            # JSON array; access thaws it back into a fresh list.
            return tuple(_freeze_json(item, active) for item in value)
        finally:
            active.remove(marker)

    if isinstance(value, dict):
        if active is None:
            active = set()
        marker = id(value)
        if marker in active:
            raise ValueError("payload must not contain cyclic data")
        active.add(marker)
        try:
            frozen: dict[str, Any] = {}
            for key, item in value.items():
                if type(key) is not str:
                    raise ValueError("payload object keys must be strings")
                frozen[key] = _freeze_json(item, active)
            # A read-only mapping prevents mutation of the stored snapshot.
            return MappingProxyType(frozen)
        finally:
            active.remove(marker)

    raise ValueError(
        f"payload must contain only JSON data, got {type(value).__name__}"
    )


def _thaw_json(value: Any) -> Any:
    """Return a fresh mutable copy of a frozen JSON snapshot."""
    if isinstance(value, MappingProxyType):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


@dataclass(frozen=True, init=False)
class Event:
    """An immutable outbox event with a non-empty ID and JSON payload.

    A deep immutable snapshot of ``payload`` is taken at construction.  The
    ``payload`` attribute returns a fresh defensive copy on every access, so
    mutating either the original object or an accessed payload cannot change
    the stored event.  This keeps idempotency/conflict comparisons stable.
    """

    event_id: str
    _payload: Any

    def __init__(self, event_id: str, payload: Any) -> None:
        _validate_event_id(event_id)
        _validate_payload(payload)
        frozen_payload = _freeze_json(payload)
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "_payload", frozen_payload)

    @property
    def payload(self) -> Any:
        return _thaw_json(self._payload)

    def __repr__(self) -> str:
        return f"Event(event_id={self.event_id!r}, payload={self.payload!r})"


# A descriptive alias for callers that prefer the explicit name.
OutboxEvent = Event


class OutboxConflictError(ValueError):
    """Raised when an existing event ID is reused with a different payload."""


class _PendingSnapshot(tuple):
    """Immutable snapshot of pending events.

    It is a tuple subclass so it can be used like a sequence, and it is also
    callable so both ``outbox.pending`` and ``outbox.pending()`` return the
    same ordered snapshot.
    """

    __slots__ = ()

    def __call__(self) -> tuple[Event, ...]:
        return tuple(self)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, list):
            return list(self) == other
        return tuple.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return not self == other

    __hash__ = tuple.__hash__


_MISSING: Any = object()


class Outbox:
    """Shared in-memory outbox with ID-based idempotency.

    Pending events are kept in insertion order.  Acknowledging an ID removes
    only that pending event; unknown or already-acknowledged IDs are ignored.
    Accepted IDs remain known after acknowledgement so conflicting payloads
    can never be introduced under a previously used ID.
    """

    def __init__(self, events: Iterable[Event] = ()) -> None:
        self._pending: dict[str, Event] = {}
        self._seen: dict[str, Event] = {}
        for event in events:
            self.enqueue(event)

    @staticmethod
    def _coerce_event(event: Any, payload: Any, event_id: str | None) -> Event:
        """Build a snapshotted Event from an Event, ID plus payload, or object."""
        if event_id is not None:
            if event is not None:
                raise TypeError("provide either event or event_id, not both")
            if payload is _MISSING:
                raise TypeError("payload is required when event_id is provided")
            return Event(event_id=event_id, payload=payload)

        if event is None:
            raise TypeError("event or event_id is required")

        if isinstance(event, Event):
            if payload is not _MISSING:
                raise TypeError("payload must not be supplied together with an Event")
            # Build a fresh snapshot so the outbox owns its stored state even
            # if given an Event subclass or another event representation.
            return Event(event_id=event.event_id, payload=event.payload)

        if isinstance(event, str):
            if payload is _MISSING:
                raise TypeError("payload is required when enqueueing by event_id")
            return Event(event_id=event, payload=payload)

        if (
            payload is _MISSING
            and hasattr(event, "event_id")
            and hasattr(event, "payload")
        ):
            return Event(event_id=event.event_id, payload=event.payload)

        raise TypeError(
            "event must be an Event, an event_id plus payload, or expose "
            "event_id and payload attributes"
        )

    def enqueue(
        self,
        event: Any = None,
        payload: Any = _MISSING,
        *,
        event_id: str | None = None,
    ) -> bool:
        """Enqueue an event by ID.

        Returns ``True`` when a new pending event was added.  Returns ``False``
        for an idempotent duplicate (same ID and equal payload), preserving the
        original insertion position.  Raises :class:`OutboxConflictError` when
        the ID already exists with a different payload.
        """
        queued = self._coerce_event(event, payload, event_id)

        existing = self._seen.get(queued.event_id)
        if existing is not None:
            if existing.payload != queued.payload:
                raise OutboxConflictError(
                    f"event_id {queued.event_id!r} already exists with a "
                    "different payload"
                )
            return False

        self._seen[queued.event_id] = queued
        self._pending[queued.event_id] = queued
        return True

    def ack(self, event: str | Event | Any) -> bool:
        """Remove a pending event only when its explicit ID matches.

        Accepts an event ID or an object with an ``event_id`` attribute.
        Returns ``True`` if a pending event was removed and ``False`` for an
        unknown, already-acknowledged, or invalid ID.  Acknowledgements never
        affect any other pending event.
        """
        if isinstance(event, Event):
            event_id = event.event_id
        elif isinstance(event, str):
            event_id = event
        else:
            event_id = getattr(event, "event_id", event)

        if not isinstance(event_id, str) or not event_id:
            return False
        if event_id not in self._pending:
            return False

        del self._pending[event_id]
        return True

    acknowledge = ack

    @property
    def pending(self) -> _PendingSnapshot:
        """Insertion-ordered immutable snapshot of pending events."""
        return _PendingSnapshot(self._pending.values())

    @property
    def pending_ids(self) -> tuple[str, ...]:
        """Insertion-ordered IDs of the currently pending events."""
        return tuple(self._pending)

    def __len__(self) -> int:
        return len(self._pending)

    def __iter__(self) -> Iterator[Event]:
        return iter(self._pending.values())

    def __contains__(self, event_id: object) -> bool:
        return isinstance(event_id, str) and event_id in self._pending
