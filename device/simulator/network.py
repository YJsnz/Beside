"""Deterministic simulated network, fake receiver, and outbox sync.

SIM-04 scope: simulation only.  There are no sockets, hardware interfaces,
databases, timers, random sources, or wall-clock reads here.  Every outcome is
driven by explicit state changes and fault-injection calls, so runs are
reproducible.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Iterator

from device.reader.sync.outbox import Event, Outbox

__all__ = [
    "SimulationError",
    "NetworkError",
    "NetworkOfflineError",
    "SendFailedError",
    "FakeReceiver",
    "SimulatedNetwork",
    "NetworkSimulator",
    "Simulator",
    "SyncResult",
    "sync_outbox",
    "sync",
]


def _require_event(event: Any) -> Event:
    if isinstance(event, Event) or (
        hasattr(event, "event_id") and hasattr(event, "payload")
    ):
        # Always take an independent snapshot so the simulated network and
        # receiver never share mutable payload state with a sender.
        return Event(event_id=event.event_id, payload=event.payload)
    raise TypeError("expected an Event with event_id and payload")


def _require_event_id(event_id: Any) -> str:
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id must be a non-empty string")
    return event_id


class SimulationError(RuntimeError):
    """Base class for simulated transport failures."""


class NetworkError(SimulationError):
    """Base class for failures reported by the simulated network."""


class NetworkOfflineError(NetworkError):
    """Raised when a send is attempted while the simulated network is offline."""


class SendFailedError(NetworkError):
    """Raised when an injected send failure prevents delivery to the receiver."""


class FakeReceiver:
    """In-memory receiver that deduplicates deliveries by event ID.

    The first delivery for an event ID is stored.  Any later delivery with the
    same ID is acknowledged without adding a second event or replacing the
    stored payload; the duplicate is counted for observability.  A lost ack is
    therefore retried safely: the receiver recognizes the duplicate and acks
    it, while the outbox can finally remove the original pending event.
    """

    def __init__(self) -> None:
        self._events: dict[str, Event] = {}
        self.receive_count = 0
        self.duplicate_count = 0
        self.duplicate_ids: list[str] = []

    def receive(self, event: Event) -> str:
        """Store the first copy of an event and return its acknowledgement ID."""
        event = _require_event(event)
        self.receive_count += 1

        existing = self._events.get(event.event_id)
        if existing is not None:
            self.duplicate_count += 1
            self.duplicate_ids.append(event.event_id)
            return event.event_id

        self._events[event.event_id] = event
        return event.event_id

    @property
    def events(self) -> tuple[Event, ...]:
        """Stored events in first-delivery order."""
        return tuple(self._events.values())

    @property
    def event_ids(self) -> tuple[str, ...]:
        """Stored event IDs in first-delivery order."""
        return tuple(self._events)

    def get(self, event_id: str) -> Event | None:
        """Return the stored event for an ID, if present."""
        return self._events.get(event_id)

    def __len__(self) -> int:
        return len(self._events)

    def __iter__(self) -> Iterator[Event]:
        return iter(self._events.values())

    def __contains__(self, event_id: object) -> bool:
        return isinstance(event_id, str) and event_id in self._events


class SimulatedNetwork:
    """A deterministic in-memory link between an outbox and a fake receiver.

    ``send`` raises :class:`NetworkOfflineError` while offline and
    :class:`SendFailedError` for an injected send failure; neither reaches the
    receiver.  Otherwise the event is delivered and the matching ack ID is
    returned, except that an injected lost-ack consumes the ack after delivery
    and returns ``None``.  A lost ack is one-shot per event ID, so the next
    retry reaches the receiver again, is deduplicated, and is acknowledged.
    """

    def __init__(
        self,
        receiver: FakeReceiver | None = None,
        *,
        online: bool = True,
        drop_ack_ids: Iterable[str] = (),
        fail_send_ids: Iterable[str] = (),
    ) -> None:
        self.receiver = receiver if receiver is not None else FakeReceiver()
        self._online = bool(online)
        # Each listed ID loses the ack of its next successful delivery once.
        self._drop_ack_once: set[str] = {
            _require_event_id(event_id) for event_id in drop_ack_ids
        }
        # Each listed ID fails every send until cleared or explicitly allowed.
        self._fail_send_ids: set[str] = {
            _require_event_id(event_id) for event_id in fail_send_ids
        }
        self._fail_next_sends: set[str] = set()
        self._fail_next_any = 0

        # Deterministic counters; no clock or randomness is involved.
        self.send_attempts = 0
        self.delivered = 0
        self.failed_sends = 0
        self.lost_acks = 0

    @property
    def online(self) -> bool:
        return self._online

    @online.setter
    def online(self, value: bool) -> None:
        self._online = bool(value)

    @property
    def is_online(self) -> bool:
        return self._online

    def set_online(self, online: bool) -> None:
        """Set the link state explicitly."""
        self._online = bool(online)

    def go_online(self) -> None:
        """Reconnect the simulated network."""
        self._online = True

    def go_offline(self) -> None:
        """Disconnect the simulated network; no events are delivered."""
        self._online = False

    # Common connection-oriented spellings.
    reconnect = go_online
    disconnect = go_offline

    def lose_next_ack(self, event_id: str) -> None:
        """Drop the ack of the next successful delivery of ``event_id`` once."""
        self._drop_ack_once.add(_require_event_id(event_id))

    drop_next_ack = lose_next_ack

    def fail_next_send(self, event_id: str | None = None) -> None:
        """Inject a one-shot send failure.

        With an ``event_id``, the next send of that event fails.  Without one,
        the next send attempt fails regardless of its event ID.  The event is
        not delivered and the one-shot fault is consumed.
        """
        if event_id is None:
            self._fail_next_any += 1
        else:
            self._fail_next_sends.add(_require_event_id(event_id))

    def allow_send(self, event_id: str) -> None:
        """Remove persistent or one-shot send failures for an event ID."""
        event_id = _require_event_id(event_id)
        self._fail_send_ids.discard(event_id)
        self._fail_next_sends.discard(event_id)

    def clear_faults(self) -> None:
        """Clear all pending ack-loss and send-failure injections."""
        self._drop_ack_once.clear()
        self._fail_send_ids.clear()
        self._fail_next_sends.clear()
        self._fail_next_any = 0

    def send(self, event: Event) -> str | None:
        """Simulate one send attempt.

        Returns the explicit ack ID when delivery and acknowledgement succeed.
        Returns ``None`` when the event was delivered but its ack was lost.
        Raises :class:`NetworkOfflineError` when offline, or
        :class:`SendFailedError` for an injected send failure, without
        delivering the event.
        """
        event = _require_event(event)

        if not self._online:
            raise NetworkOfflineError(
                f"network is offline; event {event.event_id!r} was not sent"
            )

        self.send_attempts += 1
        persistent_failure = event.event_id in self._fail_send_ids
        one_shot_failure = event.event_id in self._fail_next_sends
        any_failure = self._fail_next_any > 0

        if persistent_failure or one_shot_failure or any_failure:
            if one_shot_failure:
                self._fail_next_sends.remove(event.event_id)
            if any_failure:
                self._fail_next_any -= 1
            self.failed_sends += 1
            raise SendFailedError(
                f"simulated send failure for event_id {event.event_id!r}"
            )

        ack = self.receiver.receive(event)
        self.delivered += 1

        if event.event_id in self._drop_ack_once:
            self._drop_ack_once.remove(event.event_id)
            self.lost_acks += 1
            return None

        return ack


@dataclass(frozen=True)
class SyncResult:
    """Immutable summary of one ``sync_outbox`` pass.

    ``remaining`` is the ordered snapshot of the outbox after the pass.  An
    event is in at most one of ``acknowledged``, ``failed``, ``lost_acks``,
    or ``ignored_acks`` for that pass, and any unacknowledged event remains
    in ``remaining``.
    """

    acknowledged: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    lost_acks: tuple[str, ...] = ()
    ignored_acks: tuple[str, ...] = ()
    offline: bool = False
    remaining: tuple[str, ...] = ()

    @property
    def acked(self) -> tuple[str, ...]:
        """Alias for ``acknowledged``."""
        return self.acknowledged

    @property
    def pending(self) -> tuple[str, ...]:
        """Alias for ``remaining``."""
        return self.remaining

    @property
    def unacked(self) -> tuple[str, ...]:
        """Alias for ``remaining``."""
        return self.remaining

    @property
    def complete(self) -> bool:
        """True when no events remain pending."""
        return not self.remaining


def sync_outbox(outbox: Outbox, network: Any) -> SyncResult:
    """Attempt to deliver all currently pending events in insertion order.

    * While offline, no sends are attempted and every pending event remains.
    * A failed send or a lost ack leaves that event pending and continues with
      the remaining pending events.
    * Only a returned ack whose ID exactly matches the event just sent removes
      that event from the outbox.
    * If the link goes offline mid-pass, the pass stops; already acknowledged
      events stay removed and the rest remain pending.
    """
    acknowledged: list[str] = []
    failed: list[str] = []
    lost_acks: list[str] = []
    ignored_acks: list[str] = []
    offline = False

    pending_events = list(outbox.pending)
    if not pending_events:
        return SyncResult(
            offline=not bool(getattr(network, "online", True)),
            remaining=outbox.pending_ids,
        )

    if not bool(getattr(network, "online", True)):
        return SyncResult(offline=True, remaining=outbox.pending_ids)

    for event in pending_events:
        if not bool(getattr(network, "online", True)):
            offline = True
            break

        try:
            ack = network.send(event)
        except NetworkOfflineError:
            offline = True
            break
        except NetworkError:
            failed.append(event.event_id)
            continue

        if ack is None:
            # Delivered but unacknowledged: keep pending for a later retry.
            lost_acks.append(event.event_id)
            continue

        if ack != event.event_id:
            # An ack for another ID must never remove this event (or any other
            # pending event).  Treat it as an invalid/unknown acknowledgement.
            ignored_acks.append(str(ack))
            continue

        if outbox.ack(ack):
            acknowledged.append(ack)
        else:
            ignored_acks.append(str(ack))

    return SyncResult(
        acknowledged=tuple(acknowledged),
        failed=tuple(failed),
        lost_acks=tuple(lost_acks),
        ignored_acks=tuple(ignored_acks),
        offline=offline,
        remaining=outbox.pending_ids,
    )


# Short alias for callers that prefer ``sync(outbox, network)``.
sync = sync_outbox


class Simulator(SimulatedNetwork):
    """Convenience bundle of a shared :class:`Outbox`, fake receiver, and link.

    The simulator is itself the simulated network (so ``go_offline``,
    ``go_online``, ``lose_next_ack``, and ``fail_next_send`` live directly on
    it), and it adds ``outbox`` plus ``sync()`` for one-call passes.
    """

    def __init__(
        self,
        outbox: Outbox | None = None,
        receiver: FakeReceiver | None = None,
        *,
        online: bool = True,
        drop_ack_ids: Iterable[str] = (),
        fail_send_ids: Iterable[str] = (),
    ) -> None:
        super().__init__(
            receiver,
            online=online,
            drop_ack_ids=drop_ack_ids,
            fail_send_ids=fail_send_ids,
        )
        self.outbox = outbox if outbox is not None else Outbox()

    @property
    def network(self) -> "Simulator":
        """The simulator itself is the simulated network."""
        return self

    @property
    def pending(self) -> tuple[Event, ...]:
        """Pending events in the simulator's shared outbox."""
        return tuple(self.outbox.pending)

    def enqueue(self, *args: Any, **kwargs: Any) -> bool:
        """Enqueue an event in the simulator's shared outbox."""
        return self.outbox.enqueue(*args, **kwargs)

    def sync(self) -> SyncResult:
        """Run one deterministic sync pass over the shared outbox."""
        return sync_outbox(self.outbox, self)


# Common alternative name for the network component.
NetworkSimulator = SimulatedNetwork
