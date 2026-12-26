"""Shared, timestamp-driven button debouncing for reader and simulator.

The adapter has no dependency on real time, hardware, or a particular I/O
implementation.  Callers provide raw samples at millisecond timestamps, and
the adapter reports only debounced, stable transitions.
"""

from __future__ import annotations

from dataclasses import dataclass

KEYS: tuple[str, ...] = ("previous", "next", "question", "listen", "finish")
SHORT = "short"
LONG = "long"
DEFAULT_DEBOUNCE_MS = 30
DEFAULT_LONG_MS = 600


@dataclass(frozen=True)
class ButtonEvent:
    """An immutable debounced button event."""

    key: str
    kind: str


@dataclass
class _KeyState:
    """Mutable debouncing state for one key."""

    stable: bool = False
    raw: bool = False
    transition_since: int | None = None
    press_at_ms: int | None = None


def _require_non_negative_int(value: object, name: str) -> int:
    """Validate an integer timestamp/configuration value without bool coercion."""

    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


class Buttons:
    """Debounce raw button input across five logical keys.

    Raw input is supplied with :meth:`raw`; time can also move forward without
    input via :meth:`advance`.  A change to the raw state must remain stable
    for ``debounce_ms`` before it becomes the new stable state.  A stable
    press creates no event.  A later stable release emits exactly one
    :class:`ButtonEvent` whose kind is ``"long"`` when the debounced press
    and release edges are at least ``long_ms`` apart, otherwise ``"short"``.

    All times are non-negative integer milliseconds and must be monotonically
    non-decreasing across calls on this instance.  Pending stable transitions
    are committed at their exact deadlines, in deadline order (ties follow
    :data:`KEYS`), and are committed before new raw input at the same or a
    later timestamp is applied.
    """

    def __init__(
        self,
        debounce_ms: int = DEFAULT_DEBOUNCE_MS,
        long_ms: int = DEFAULT_LONG_MS,
        *,
        debounce: int | None = None,
        long: int | None = None,
    ) -> None:
        if debounce is not None:
            if debounce_ms != DEFAULT_DEBOUNCE_MS:
                raise ValueError(
                    "specify only one of debounce_ms and debounce"
                )
            debounce_ms = debounce
        if long is not None:
            if long_ms != DEFAULT_LONG_MS:
                raise ValueError("specify only one of long_ms and long")
            long_ms = long

        self.debounce_ms = _require_non_negative_int(
            debounce_ms, "debounce_ms"
        )
        self.long_ms = _require_non_negative_int(long_ms, "long_ms")
        self._states: dict[str, _KeyState] = {
            key: _KeyState() for key in KEYS
        }
        self._now_ms = 0

    @property
    def debounce(self) -> int:
        """Alias for :attr:`debounce_ms`."""

        return self.debounce_ms

    @property
    def long(self) -> int:
        """Alias for :attr:`long_ms`."""

        return self.long_ms

    @property
    def now_ms(self) -> int:
        """The timestamp of the most recently accepted call."""

        return self._now_ms

    @staticmethod
    def _validate_key(key: object) -> None:
        if not isinstance(key, str):
            raise TypeError("key must be a str")
        if key not in KEYS:
            raise ValueError(f"unknown button key: {key!r}")

    def _validate_time(self, at_ms: object) -> int:
        timestamp = _require_non_negative_int(at_ms, "at_ms")
        if timestamp < self._now_ms:
            raise ValueError(
                "at_ms must be monotonically non-decreasing "
                f"(got {timestamp}, previous was {self._now_ms})"
            )
        return timestamp

    def raw(self, key: str, pressed: bool, at_ms: int) -> list[ButtonEvent]:
        """Apply a raw button sample and return newly stable release events.

        Validation happens before any state or clock mutation.  Once the
        arguments are accepted, all pending stable transitions due at or
        before ``at_ms`` (for every key) are committed at their deadlines
        before this raw sample is applied.  A raw sample equal to the
        current raw candidate is a no-op and does not restart debouncing.
        """

        # Validate all input before advancing time or touching any state.
        self._validate_key(key)
        if not isinstance(pressed, bool):
            raise TypeError("pressed must be a bool")
        timestamp = self._validate_time(at_ms)

        events = self._advance_to(timestamp)
        state = self._states[key]

        if pressed != state.raw:
            state.raw = pressed
            if pressed == state.stable:
                # Returned to the stable level before the pending change
                # could mature: that pending transition is cancelled.
                state.transition_since = None
            else:
                state.transition_since = timestamp

        # Normally empty, but commits immediately when debounce_ms == 0.
        events.extend(self._commit_due(timestamp))
        return events

    def advance(self, at_ms: int) -> list[ButtonEvent]:
        """Advance time and return all release events that became stable."""

        timestamp = self._validate_time(at_ms)
        return self._advance_to(timestamp)

    def _advance_to(self, at_ms: int) -> list[ButtonEvent]:
        events = self._commit_due(at_ms)
        self._now_ms = at_ms
        return events

    def _commit_due(self, at_ms: int) -> list[ButtonEvent]:
        """Commit all pending stable transitions due by ``at_ms``.

        Transitions are applied at ``transition_since + debounce_ms`` rather
        than at the time of the call.  Selecting the earliest deadline first
        keeps event output deterministic and chronological across keys.
        """

        events: list[ButtonEvent] = []

        while True:
            chosen_key: str | None = None
            chosen_deadline: int | None = None

            for key in KEYS:
                state = self._states[key]
                if state.transition_since is None:
                    continue
                deadline = state.transition_since + self.debounce_ms
                if deadline > at_ms:
                    continue
                if (
                    chosen_deadline is None
                    or deadline < chosen_deadline
                ):
                    chosen_key = key
                    chosen_deadline = deadline

            if chosen_key is None or chosen_deadline is None:
                break

            state = self._states[chosen_key]
            new_stable = state.raw
            state.stable = new_stable
            state.transition_since = None

            if new_stable:
                state.press_at_ms = chosen_deadline
            else:
                press_at = state.press_at_ms
                state.press_at_ms = None
                if press_at is not None:
                    held_ms = chosen_deadline - press_at
                    kind = LONG if held_ms >= self.long_ms else SHORT
                    events.append(ButtonEvent(chosen_key, kind))

        return events


__all__ = [
    "Buttons",
    "ButtonEvent",
    "KEYS",
    "SHORT",
    "LONG",
    "DEFAULT_DEBOUNCE_MS",
    "DEFAULT_LONG_MS",
]
