"""Deterministic virtual-clock button simulator.

The simulator deliberately delegates all debouncing, timing, validation, and
event construction to the shared reader adapter's :class:`Buttons` class.
It only supplies an ergonomic virtual clock and press/release helpers.
"""

from __future__ import annotations

from device.reader.adapters.buttons import (
    DEFAULT_DEBOUNCE_MS,
    DEFAULT_LONG_MS,
    KEYS,
    ButtonEvent,
    Buttons,
)


class ButtonSimulator:
    """Drive the shared button adapter with a deterministic virtual clock.

    The clock starts at ``0`` ms.  :meth:`press` and :meth:`release` act at
    the current virtual time, and :meth:`advance` moves the clock forward by a
    relative number of milliseconds.  No real time, threads, or hardware are
    involved.
    """

    def __init__(
        self,
        debounce_ms: int = DEFAULT_DEBOUNCE_MS,
        long_ms: int = DEFAULT_LONG_MS,
        *,
        debounce: int | None = None,
        long: int | None = None,
    ) -> None:
        self._buttons = Buttons(
            debounce_ms=debounce_ms,
            long_ms=long_ms,
            debounce=debounce,
            long=long,
        )
        self._now_ms = 0

    @property
    def buttons(self) -> Buttons:
        """The shared reader-adapter instance used by this simulator."""

        return self._buttons

    @property
    def now_ms(self) -> int:
        """Current virtual timestamp in milliseconds."""

        return self._now_ms

    @property
    def now(self) -> int:
        """Alias for :attr:`now_ms`."""

        return self._now_ms

    @property
    def debounce_ms(self) -> int:
        return self._buttons.debounce_ms

    @property
    def long_ms(self) -> int:
        return self._buttons.long_ms

    def _resolve_press_time(self, at_ms: int | None) -> int:
        if at_ms is None:
            return self._now_ms
        if isinstance(at_ms, bool) or not isinstance(at_ms, int):
            raise TypeError("at_ms must be an int")
        if at_ms < 0:
            raise ValueError("at_ms must be non-negative")
        if at_ms < self._now_ms:
            raise ValueError(
                "at_ms must be monotonically non-decreasing "
                f"(got {at_ms}, previous was {self._now_ms})"
            )
        return at_ms

    def press(self, key: str, at_ms: int | None = None) -> list[ButtonEvent]:
        """Apply a raw press for ``key`` at the current (or given) time.

        Returns any events that became due before this input was applied.
        """

        timestamp = self._resolve_press_time(at_ms)
        events = self._buttons.raw(key, True, timestamp)
        self._now_ms = timestamp
        return events

    def release(
        self, key: str, at_ms: int | None = None
    ) -> list[ButtonEvent]:
        """Apply a raw release for ``key`` at the current (or given) time.

        A release does not itself emit an event; it schedules the debounced
        release transition.  Any events already due before this input are
        returned.
        """

        timestamp = self._resolve_press_time(at_ms)
        events = self._buttons.raw(key, False, timestamp)
        self._now_ms = timestamp
        return events

    def advance(self, ms: int) -> list[ButtonEvent]:
        """Advance the virtual clock by ``ms`` milliseconds.

        Returns all button events whose stable release deadlines are reached,
        in chronological order.
        """

        if isinstance(ms, bool) or not isinstance(ms, int):
            raise TypeError("ms must be an int")
        if ms < 0:
            raise ValueError("ms must be non-negative")
        target = self._now_ms + ms
        events = self._buttons.advance(target)
        self._now_ms = target
        return events

    def advance_to(self, at_ms: int) -> list[ButtonEvent]:
        """Advance the virtual clock to an absolute timestamp."""

        if isinstance(at_ms, bool) or not isinstance(at_ms, int):
            raise TypeError("at_ms must be an int")
        if at_ms < 0:
            raise ValueError("at_ms must be non-negative")
        if at_ms < self._now_ms:
            raise ValueError(
                "at_ms must be monotonically non-decreasing "
                f"(got {at_ms}, previous was {self._now_ms})"
            )
        events = self._buttons.advance(at_ms)
        self._now_ms = at_ms
        return events


# Friendly aliases for callers that refer to the simulator generically.
Simulator = ButtonSimulator
ButtonsSimulator = ButtonSimulator

__all__ = [
    "ButtonSimulator",
    "ButtonsSimulator",
    "Simulator",
    "ButtonEvent",
    "Buttons",
    "KEYS",
    "DEFAULT_DEBOUNCE_MS",
    "DEFAULT_LONG_MS",
]
