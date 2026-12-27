"""Reading-event envelopes for the device wire protocol.

The builder in this module is deliberately self-contained: it performs no
I/O, talks to no hardware or network, and has no server dependencies.  It
turns validated reading lifecycle calls into fresh, JSON-ready event
envelopes and keeps only the minimum protocol state needed to enforce
ordering and cumulative progress rules.
"""

from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Set, Tuple

#: Largest value allowed for sequence numbers and millisecond fields.
MAX_INT32 = (1 << 31) - 1

#: Alias for callers that think of the sequence bound by name.
MAX_SEQ = MAX_INT32

#: Longest permitted identifier, in characters.
MAX_ID_LENGTH = 128


class ReadingEventError(Exception):
    """Base class for reading-event calls rejected by the builder."""


class ReadingEventValidationError(ReadingEventError, ValueError, TypeError):
    """An argument, generated identifier, or clock value is invalid."""


class ReadingEventStateError(ReadingEventError, ValueError, RuntimeError):
    """A call violates the reading lifecycle or cumulative-progress rules."""


def _validate_id(value: Any, field: str) -> str:
    """Return *value* if it is a valid protocol identifier.

    Identifiers are non-empty strings of at most 128 printable,
    non-whitespace ASCII characters (``!`` through ``~``).
    """
    if not isinstance(value, str):
        raise ReadingEventValidationError(f"{field} must be a string")
    if not 1 <= len(value) <= MAX_ID_LENGTH:
        raise ReadingEventValidationError(
            f"{field} must contain between 1 and {MAX_ID_LENGTH} characters"
        )
    for character in value:
        codepoint = ord(character)
        if codepoint < 0x21 or codepoint > 0x7E:
            raise ReadingEventValidationError(
                f"{field} must contain only printable, non-whitespace ASCII characters"
            )
    return value


def _validate_milliseconds(value: Any, field: str) -> int:
    """Return *value* if it is a non-bool integer in ``0..MAX_INT32``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReadingEventValidationError(f"{field} must be an integer")
    if value < 0 or value > MAX_INT32:
        raise ReadingEventValidationError(
            f"{field} must be between 0 and {MAX_INT32}"
        )
    return int(value)


def _format_timestamp(value: Any) -> str:
    """Convert a timezone-aware datetime to a UTC ISO string ending in ``Z``."""
    if not isinstance(value, datetime):
        raise ReadingEventValidationError("clock must return a datetime")
    if value.tzinfo is None:
        raise ReadingEventValidationError("clock must return a timezone-aware datetime")
    if value.utcoffset() is None:
        raise ReadingEventValidationError("clock must return a timezone-aware datetime")
    utc_value = value.astimezone(timezone.utc)
    return utc_value.isoformat().replace("+00:00", "Z")


class ReadingEventBuilder:
    """Build ordered reading events for one profile session.

    Args:
        profile_id: Identifier of the profile producing the reading.
        session_id: Identifier of the reading session.
        id_factory: Zero-argument callable returning a new event identifier.
        clock: Zero-argument callable returning a timezone-aware datetime.

    Each successful method call returns a brand-new dictionary envelope and
    a brand-new payload dictionary.  Invalid calls, rejected identifiers,
    and failures raised by ``id_factory`` or ``clock`` leave all builder
    state untouched, so the caller may retry with corrected input.
    """

    def __init__(
        self,
        profile_id: str,
        session_id: str,
        *,
        id_factory: Callable[[], str],
        clock: Callable[[], datetime],
    ) -> None:
        self._profile_id = _validate_id(profile_id, "profile_id")
        self._session_id = _validate_id(session_id, "session_id")
        if not callable(id_factory):
            raise ReadingEventValidationError("id_factory must be callable")
        if not callable(clock):
            raise ReadingEventValidationError("clock must be callable")
        self._id_factory = id_factory
        self._clock = clock
        self._started = False
        self._ended = False
        self._next_seq = 1
        self._last_effective_ms: Optional[int] = None
        self._generated_ids: Set[str] = set()

    @property
    def profile_id(self) -> str:
        """The immutable profile identifier for this builder."""
        return self._profile_id

    @property
    def session_id(self) -> str:
        """The immutable session identifier for this builder."""
        return self._session_id

    def _ensure_open(self, kind: str) -> None:
        if not self._started:
            raise ReadingEventStateError(
                f"{kind} cannot be emitted before started"
            )
        if self._ended:
            raise ReadingEventStateError(
                f"{kind} cannot be emitted after ended"
            )

    def _ensure_effective_ms(self, effective_ms: int) -> None:
        if (
            self._last_effective_ms is not None
            and effective_ms < self._last_effective_ms
        ):
            raise ReadingEventStateError(
                "effective_ms must be cumulative and nondecreasing"
            )

    def _make_metadata(self) -> Tuple[int, str, str]:
        """Generate metadata for one event without mutating builder state."""
        seq = self._next_seq
        if seq > MAX_INT32:
            raise ReadingEventStateError(
                f"sequence number cannot exceed {MAX_INT32}"
            )

        # Generate and validate the identifier first.  Its value is only
        # recorded once the whole event has been produced successfully.
        event_id = _validate_id(self._id_factory(), "event_id")
        if event_id in self._generated_ids:
            raise ReadingEventStateError(
                f"duplicate generated event_id: {event_id!r}"
            )

        # Any exception from the clock propagates unchanged; invalid clock
        # results are normalised into a validation error.
        occurred_at = _format_timestamp(self._clock())
        return seq, event_id, occurred_at

    def _commit(
        self,
        seq: int,
        event_id: str,
        kind: str,
        occurred_at: str,
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        self._next_seq = seq + 1
        self._generated_ids.add(event_id)
        return {
            "event_id": event_id,
            "session_id": self._session_id,
            "profile_id": self._profile_id,
            "seq": seq,
            "kind": kind,
            "occurred_at": occurred_at,
            "payload": payload,
        }

    def started(
        self,
        pack_id: str,
        assignment_id: Optional[str] = None,
        *,
        family_delivery_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Emit the mandatory first ``started`` event.

        ``assignment_id`` and ``family_delivery_id`` are optional and mutually
        exclusive; when both are ``None`` their keys are omitted from the
        payload.  Supplying both values is rejected before any identifier or
        timestamp is generated or any builder state changes.  An explicitly
        supplied value must be a valid ID.
        """
        if self._started or self._ended:
            raise ReadingEventStateError("started may only be emitted once")
        if assignment_id is not None and family_delivery_id is not None:
            raise ReadingEventValidationError(
                "assignment_id and family_delivery_id are mutually exclusive"
            )
        valid_pack_id = _validate_id(pack_id, "pack_id")
        valid_assignment_id = None
        if assignment_id is not None:
            valid_assignment_id = _validate_id(assignment_id, "assignment_id")
        valid_family_delivery_id = None
        if family_delivery_id is not None:
            valid_family_delivery_id = _validate_id(
                family_delivery_id, "family_delivery_id"
            )

        seq, event_id, occurred_at = self._make_metadata()
        payload: Dict[str, Any] = {"pack_id": valid_pack_id}
        if valid_assignment_id is not None:
            payload["assignment_id"] = valid_assignment_id
        elif valid_family_delivery_id is not None:
            payload["family_delivery_id"] = valid_family_delivery_id

        event = self._commit(seq, event_id, "started", occurred_at, payload)
        self._started = True
        return event

    def progress(
        self,
        segment_id: str,
        offset_ms: int,
        effective_ms: int,
    ) -> Dict[str, Any]:
        """Emit a ``progress`` event for an open, started reading.

        Offsets may move backwards within or across segments.  ``effective_ms``
        is cumulative and must not decrease relative to previously accepted
        progress or ended events.
        """
        self._ensure_open("progress")
        valid_segment_id = _validate_id(segment_id, "segment_id")
        valid_offset_ms = _validate_milliseconds(offset_ms, "offset_ms")
        valid_effective_ms = _validate_milliseconds(effective_ms, "effective_ms")
        self._ensure_effective_ms(valid_effective_ms)

        seq, event_id, occurred_at = self._make_metadata()
        payload: Dict[str, Any] = {
            "segment_id": valid_segment_id,
            "offset_ms": valid_offset_ms,
            "effective_ms": valid_effective_ms,
        }
        event = self._commit(seq, event_id, "progress", occurred_at, payload)
        self._last_effective_ms = valid_effective_ms
        return event

    def coverage(
        self,
        segment_id: str,
        start_ms: int,
        end_ms: int,
    ) -> Dict[str, Any]:
        """Emit a ``coverage`` interval for a started, open reading.

        Coverage is segment-relative and half-open ``[start_ms, end_ms)``.
        It never changes the cumulative ``effective_ms`` baseline or latest
        progress position, so it may be interleaved with progress and question
        events in any order before ``ended``.
        """
        self._ensure_open("coverage")
        valid_segment_id = _validate_id(segment_id, "segment_id")
        valid_start_ms = _validate_milliseconds(start_ms, "start_ms")
        valid_end_ms = _validate_milliseconds(end_ms, "end_ms")
        if valid_start_ms >= valid_end_ms:
            raise ReadingEventValidationError(
                "end_ms must be greater than start_ms"
            )

        seq, event_id, occurred_at = self._make_metadata()
        payload: Dict[str, Any] = {
            "segment_id": valid_segment_id,
            "start_ms": valid_start_ms,
            "end_ms": valid_end_ms,
        }
        return self._commit(seq, event_id, "coverage", occurred_at, payload)

    def question(self) -> Dict[str, Any]:
        """Emit a ``question`` marker with an empty payload and no raw text."""
        self._ensure_open("question")
        seq, event_id, occurred_at = self._make_metadata()
        return self._commit(seq, event_id, "question", occurred_at, {})

    def ended(
        self,
        segment_id: str,
        offset_ms: int,
        effective_ms: int,
    ) -> Dict[str, Any]:
        """Emit the terminal ``ended`` event for an open, started reading."""
        self._ensure_open("ended")
        valid_segment_id = _validate_id(segment_id, "segment_id")
        valid_offset_ms = _validate_milliseconds(offset_ms, "offset_ms")
        valid_effective_ms = _validate_milliseconds(effective_ms, "effective_ms")
        self._ensure_effective_ms(valid_effective_ms)

        seq, event_id, occurred_at = self._make_metadata()
        payload: Dict[str, Any] = {
            "segment_id": valid_segment_id,
            "offset_ms": valid_offset_ms,
            "effective_ms": valid_effective_ms,
        }
        event = self._commit(seq, event_id, "ended", occurred_at, payload)
        self._last_effective_ms = valid_effective_ms
        self._ended = True
        return event
