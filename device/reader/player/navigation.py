"""Segment-aware playback navigation built on :class:`PlaybackController`.

The controller owns an ordered, non-empty, unique sequence of segment IDs and
one :class:`PlaybackController` per segment.  It drives the active controller
through its injected sink, routes short ``previous``/``next``/``finish``/
``listen`` button events, and persists the final segment/offset checkpoint
through an injected ``ProgressStore`` when ``finish`` succeeds.

Long ``previous`` and ``next`` button presses adjust the playback speed one
level down or up respectively (clamped to the supported levels), without
switching segments or moving the source position.  Playback speed is preserved
across segment switches and pauses.  An optional speed callback is invoked
with the new level only when the level actually changes.

Only the Python standard library and the copied read-only modules are used.
No audio device, clock, network, or hardware is accessed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Callable, Optional

from ..adapters.buttons import LONG, SHORT, ButtonEvent
from ..storage.progress import ProgressConflictError
from .playback import (
    DEFAULT_CHUNK_FRAMES,
    DEFAULT_SPEED,
    SPEED_LEVELS,
    PlaybackController,
    normalize_speed,
)

__all__ = [
    "DEFAULT_SPEED",
    "NavigationController",
    "PlaybackNavigationController",
    "SPEED_LEVELS",
]

_KEY_FIELDS = ("key", "button", "name", "control", "id", "code", "label")
_KIND_FIELDS = (
    "kind",
    "action",
    "press",
    "press_type",
    "press_kind",
    "type",
    "event_type",
)
_SHORT_KINDS = frozenset(
    {
        SHORT,
        "short_press",
        "shortpress",
        "short_click",
        "shortclick",
        "single",
        "single_press",
        "click",
        "tap",
    }
)
_LONG_KINDS = frozenset(
    {
        LONG,
        "long_press",
        "longpress",
        "long_click",
        "longclick",
        "hold",
    }
)
_IDENTITY_FIELDS = ("child_id", "book_id", "edition_id", "session_id")


def _normalise_token(value: object) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return None
    token = str(value).strip().lower()
    if not token:
        return None
    return token.replace("-", "_").replace(" ", "_")


def _safe_field(event: object, names: tuple[str, ...]) -> object:
    if event is None:
        return None
    if isinstance(event, Mapping):
        for name in names:
            try:
                if name in event:
                    return event[name]
            except Exception:
                return None
        return None
    for name in names:
        try:
            if hasattr(event, name):
                return getattr(event, name)
        except Exception:
            return None
    return None


def _event_key_and_kind(event: object) -> tuple[Optional[str], Optional[str]]:
    """Extract a button key and press kind without trusting the event object."""
    if isinstance(event, ButtonEvent):
        return _normalise_token(event.key), _normalise_token(event.kind)

    key = _normalise_token(_safe_field(event, _KEY_FIELDS))
    kind = _normalise_token(_safe_field(event, _KIND_FIELDS))
    return key, kind


def _require_nonempty_string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _read_identity(source: object) -> dict[str, str]:
    if isinstance(source, Mapping):
        missing = [field for field in _IDENTITY_FIELDS if field not in source]
        if missing:
            raise ValueError(
                "identity is missing field(s): " + ", ".join(missing)
            )
        values = {field: source[field] for field in _IDENTITY_FIELDS}
    elif source is not None:
        values = {}
        for field in _IDENTITY_FIELDS:
            try:
                if not hasattr(source, field):
                    raise ValueError(f"identity is missing field: {field}")
                values[field] = getattr(source, field)
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(
                    f"identity could not provide field {field!r}"
                ) from exc
    else:
        raise ValueError("identity is required")

    return {
        field: _require_nonempty_string(values[field], field)
        for field in _IDENTITY_FIELDS
    }


def _validate_segment_ids(segment_ids: object) -> tuple[str, ...]:
    if isinstance(
        segment_ids,
        (str, bytes, bytearray, memoryview, Mapping, set, frozenset),
    ):
        raise TypeError("segment_ids must be an ordered sequence of strings")
    if not isinstance(segment_ids, Sequence):
        raise TypeError("segment_ids must be an ordered sequence of strings")

    ids = tuple(segment_ids)
    if not ids:
        raise ValueError("segment_ids must not be empty")

    seen: set[str] = set()
    for index, segment_id in enumerate(ids):
        if not isinstance(segment_id, str):
            raise TypeError(
                f"segment_ids[{index}] must be a string, not "
                f"{type(segment_id).__name__}"
            )
        if not segment_id.strip():
            raise ValueError(
                f"segment_ids[{index}] must be a non-empty string"
            )
        if segment_id in seen:
            raise ValueError(f"duplicate segment id: {segment_id!r}")
        seen.add(segment_id)
    return ids


def _validate_wav_sources(
    segment_ids: tuple[str, ...], wav_sources: object
) -> list[object]:
    if isinstance(wav_sources, Mapping):
        expected = set(segment_ids)
        try:
            supplied = set(wav_sources.keys())
        except TypeError as exc:
            raise TypeError("wav_sources keys must be segment ids") from exc
        missing = [segment_id for segment_id in segment_ids if segment_id not in supplied]
        if missing:
            raise ValueError(
                "wav_sources is missing segment(s): " + ", ".join(missing)
            )
        extra = [key for key in wav_sources.keys() if key not in expected]
        if extra:
            raise ValueError(
                "wav_sources contains unknown segment(s): "
                + ", ".join(repr(key) for key in extra)
            )
        return [wav_sources[segment_id] for segment_id in segment_ids]

    if isinstance(
        wav_sources, (str, bytes, bytearray, memoryview, set, frozenset)
    ):
        raise TypeError("wav_sources must be a sequence or mapping of sources")
    if not isinstance(wav_sources, Sequence):
        raise TypeError("wav_sources must be a sequence or mapping of sources")

    sources = list(wav_sources)
    if len(sources) != len(segment_ids):
        raise ValueError(
            f"wav_sources has {len(sources)} source(s) for "
            f"{len(segment_ids)} segment id(s)"
        )
    return sources


def _method_getter(
    source: object, names: tuple[str, ...]
) -> Optional[Callable[[], Any]]:
    for name in names:
        try:
            attribute = getattr(source, name)
        except Exception:
            continue
        if callable(attribute):
            return lambda attribute=attribute: attribute()
    return None


def _make_getter(
    source: object, method_names: tuple[str, ...], label: str
) -> Callable[[], Any]:
    getter = _method_getter(source, method_names)
    if getter is not None:
        return getter
    if callable(source):
        return lambda source=source: source()
    if hasattr(source, "__next__"):
        return lambda source=source: next(source)
    raise TypeError(
        f"{label} must be callable, an iterator, or expose one of "
        + ", ".join(method_names)
    )


def _first_present(*values: object) -> object:
    for value in values:
        if value is not None:
            return value
    return None


def _looks_like_identity(value: object) -> bool:
    if isinstance(value, Mapping):
        try:
            return all(field in value for field in _IDENTITY_FIELDS)
        except Exception:
            return False
    try:
        return all(hasattr(value, field) for field in _IDENTITY_FIELDS)
    except Exception:
        return False


class NavigationController:
    """Navigate between ordered WAV segments and persist finish progress.

    Parameters are intentionally usable both positionally and by keyword.
    ``segment_ids`` and ``wav_sources`` must describe the same ordered set of
    segments; ``wav_sources`` may instead be a mapping keyed by segment id.
    ``progress_store`` (alias ``store``) and the event id/sequence providers
    are required.  The first segment starts playing at frame zero unless
    ``initial_segment_id`` (alias ``start_segment_id``) selects another one.
    """

    def __init__(
        self,
        segment_ids: Sequence[str],
        wav_sources: object,
        sink: object,
        child_id: object = None,
        book_id: object = None,
        edition_id: object = None,
        session_id: object = None,
        progress_store: object = None,
        event_id_provider: object = None,
        sequence_provider: object = None,
        *,
        identity: object = None,
        store: object = None,
        progress: object = None,
        event_id_factory: object = None,
        id_provider: object = None,
        next_event_id: object = None,
        event_id_source: object = None,
        event_id_generator: object = None,
        seq_provider: object = None,
        sequence_factory: object = None,
        next_sequence: object = None,
        next_seq: object = None,
        sequence_source: object = None,
        sequence_generator: object = None,
        provider: object = None,
        event_provider: object = None,
        identity_provider: object = None,
        event_identity_provider: object = None,
        chunk_frames: int = DEFAULT_CHUNK_FRAMES,
        initial_segment_id: object = None,
        start_segment_id: object = None,
        speed: object = None,
        initial_speed: object = None,
        playback_speed: object = None,
        speed_callback: object = None,
        speed_changed_callback: object = None,
        speed_change_callback: object = None,
        on_speed_change: object = None,
        on_speed_changed: object = None,
        speed_listener: object = None,
        callback: object = None,
    ) -> None:
        self._segment_ids = _validate_segment_ids(segment_ids)
        sources = _validate_wav_sources(self._segment_ids, wav_sources)

        # An identity mapping/object may be supplied positionally where
        # child_id would otherwise be expected.
        if (
            identity is None
            and child_id is not None
            and not isinstance(child_id, (str, bytes))
            and _looks_like_identity(child_id)
            and book_id is None
            and edition_id is None
            and session_id is None
        ):
            identity = child_id
            child_id = None

        if identity is not None:
            if any(
                value is not None
                for value in (child_id, book_id, edition_id, session_id)
            ):
                raise ValueError(
                    "provide either identity or the individual identity fields"
                )
            identity_values = _read_identity(identity)
        else:
            identity_values = {
                "child_id": _require_nonempty_string(child_id, "child_id"),
                "book_id": _require_nonempty_string(book_id, "book_id"),
                "edition_id": _require_nonempty_string(edition_id, "edition_id"),
                "session_id": _require_nonempty_string(session_id, "session_id"),
            }
        self._identity = identity_values
        self._child_id = identity_values["child_id"]
        self._book_id = identity_values["book_id"]
        self._edition_id = identity_values["edition_id"]
        self._session_id = identity_values["session_id"]

        store_candidates = [
            value
            for value in (progress_store, store, progress)
            if value is not None
        ]
        if not store_candidates:
            raise TypeError("a ProgressStore must be provided")
        selected_store = store_candidates[0]
        for candidate in store_candidates[1:]:
            if candidate is not selected_store:
                raise ValueError("conflicting ProgressStore arguments")
        if not callable(getattr(selected_store, "save", None)):
            raise TypeError("progress store must expose a callable save() method")
        self._store = selected_store

        self._event_id_getter: Optional[Callable[[], Any]] = None
        self._sequence_getter: Optional[Callable[[], Any]] = None
        self._combined_getter: Optional[Callable[[], Any]] = None

        event_id_source_value = _first_present(
            event_id_provider,
            event_id_factory,
            id_provider,
            next_event_id,
            event_id_source,
            event_id_generator,
        )
        sequence_source_value = _first_present(
            sequence_provider,
            seq_provider,
            sequence_factory,
            next_sequence,
            next_seq,
            sequence_source,
            sequence_generator,
        )
        combined_source = _first_present(
            provider,
            event_provider,
            identity_provider,
            event_identity_provider,
        )

        if event_id_source_value is not None:
            self._event_id_getter = _make_getter(
                event_id_source_value,
                (
                    "next_event_id",
                    "event_id",
                    "new_event_id",
                    "generate_event_id",
                ),
                "event id provider",
            )
        if sequence_source_value is not None:
            self._sequence_getter = _make_getter(
                sequence_source_value,
                (
                    "next_sequence",
                    "next_seq",
                    "sequence",
                    "seq",
                    "new_sequence",
                ),
                "sequence provider",
            )

        if combined_source is not None:
            if self._event_id_getter is None:
                self._event_id_getter = _method_getter(
                    combined_source,
                    (
                        "next_event_id",
                        "event_id",
                        "new_event_id",
                        "generate_event_id",
                    ),
                )
            if self._sequence_getter is None:
                self._sequence_getter = _method_getter(
                    combined_source,
                    (
                        "next_sequence",
                        "next_seq",
                        "sequence",
                        "seq",
                        "new_sequence",
                    ),
                )
            if (
                self._event_id_getter is None
                and self._sequence_getter is None
                and (callable(combined_source) or hasattr(combined_source, "__next__"))
            ):
                if callable(combined_source):
                    self._combined_getter = (
                        lambda source=combined_source: source()
                    )
                else:
                    self._combined_getter = (
                        lambda source=combined_source: next(source)
                    )

        if self._combined_getter is None and (
            self._event_id_getter is None or self._sequence_getter is None
        ):
            raise TypeError(
                "event id and sequence providers are both required"
            )

        requested_speeds = [
            normalize_speed(value)
            for value in (speed, initial_speed, playback_speed)
            if value is not None
        ]
        self._speed = DEFAULT_SPEED
        if requested_speeds:
            self._speed = requested_speeds[0]
            if any(
                value != self._speed for value in requested_speeds[1:]
            ):
                raise ValueError("conflicting initial speed arguments")

        callback_candidates = [
            value
            for value in (
                speed_callback,
                speed_changed_callback,
                speed_change_callback,
                on_speed_change,
                on_speed_changed,
                speed_listener,
                callback,
            )
            if value is not None
        ]
        if not callback_candidates:
            self._speed_callback: Optional[Callable[[float], Any]] = None
        else:
            selected_callback = callback_candidates[0]
            if any(
                candidate is not selected_callback
                for candidate in callback_candidates[1:]
            ):
                raise ValueError("conflicting speed callback arguments")
            if not callable(selected_callback):
                raise TypeError("speed callback must be callable")
            self._speed_callback = selected_callback

        # Build all players up front so invalid WAV inputs fail before any
        # navigation state exists, and so file-like sources are read once.
        self._players = [
            PlaybackController(
                source,
                sink,
                chunk_frames=chunk_frames,
                speed=self._speed,
            )
            for source in sources
        ]

        pause_output = getattr(sink, "pause_output", None)
        resume_output = getattr(sink, "resume_output", None)
        if callable(pause_output) != callable(resume_output):
            raise TypeError("output lifecycle requires both pause_output and resume_output")
        self._pause_output = pause_output if callable(pause_output) else None
        self._resume_output = resume_output if callable(resume_output) else None
        validate_format = getattr(sink, "validate_format", None)
        if callable(validate_format):
            for player in self._players:
                validate_format(player.frame_rate, player.channels, player.sample_width)

        chosen_initial = _first_present(initial_segment_id, start_segment_id)
        if initial_segment_id is not None and start_segment_id is not None:
            if initial_segment_id != start_segment_id:
                raise ValueError(
                    "initial_segment_id and start_segment_id disagree"
                )
        if chosen_initial is None:
            start_index = 0
        else:
            if not isinstance(chosen_initial, str):
                raise TypeError("initial segment id must be a string")
            try:
                start_index = self._segment_ids.index(chosen_initial)
            except ValueError as exc:
                raise ValueError(
                    f"unknown initial segment id: {chosen_initial!r}"
                ) from exc

        self._index = start_index
        self._active = self._players[start_index]
        self._active.start(0)
        self._elapsed_before = 0.0
        self._frames_before = 0
        self._exited = False
        self._pending_identity: Optional[tuple[str, int]] = None
        if self._resume_output is not None:
            self._resume_output()

    # -- identity and segment information ---------------------------------
    @property
    def segment_ids(self) -> tuple[str, ...]:
        return self._segment_ids

    @property
    def current_segment_id(self) -> str:
        return self._segment_ids[self._index]

    @property
    def segment_id(self) -> str:
        return self.current_segment_id

    @property
    def current_index(self) -> int:
        return self._index

    @property
    def segment_index(self) -> int:
        return self._index

    @property
    def child_id(self) -> str:
        return self._child_id

    @property
    def book_id(self) -> str:
        return self._book_id

    @property
    def edition_id(self) -> str:
        return self._edition_id

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def player(self) -> PlaybackController:
        return self._active

    @property
    def playback(self) -> PlaybackController:
        return self._active

    @property
    def current_player(self) -> PlaybackController:
        return self._active

    @property
    def playback_controller(self) -> PlaybackController:
        return self._active

    @property
    def speed(self) -> float:
        """Current playback speed level shared across segment switches."""
        return self._speed

    @speed.setter
    def speed(self, value: object) -> None:
        self.set_speed(value)

    @property
    def playback_speed(self) -> float:
        """Alias for :attr:`speed`."""
        return self._speed

    @playback_speed.setter
    def playback_speed(self, value: object) -> None:
        self.set_speed(value)

    @property
    def speed_levels(self) -> tuple[float, ...]:
        """Supported playback speed levels, in ascending order."""
        return SPEED_LEVELS

    @property
    def speed_callback(self) -> Optional[Callable[[float], Any]]:
        """Callback invoked with the new level whenever speed changes."""
        return self._speed_callback

    @speed_callback.setter
    def speed_callback(self, value: object) -> None:
        self.set_speed_callback(value)

    on_speed_change = speed_callback
    on_speed_changed = speed_callback
    speed_changed_callback = speed_callback
    speed_change_callback = speed_callback

    # -- transport and progress -------------------------------------------
    @property
    def state(self):
        return self._active.state

    @property
    def is_exited(self) -> bool:
        return self._exited

    @property
    def exited(self) -> bool:
        return self._exited

    @property
    def is_playing(self) -> bool:
        return not self._exited and self._active.is_playing

    @property
    def is_paused(self) -> bool:
        return not self._exited and self._active.is_paused

    @property
    def is_finished(self) -> bool:
        return self._exited or self._active.is_finished

    @property
    def position_frames(self) -> int:
        return self._active.position_frames

    @property
    def total_frames(self) -> int:
        return self._active.total_frames

    @property
    def position_seconds(self) -> float:
        return self._active.position_seconds

    @property
    def position_ms(self) -> int:
        return round(
            self._active.position_frames * 1000 / self._active.frame_rate
        )

    @property
    def offset_ms(self) -> int:
        return self.position_ms

    @property
    def played_frames(self) -> int:
        """Frames accepted by the sink across all visited segments so far."""
        return self._frames_before + self._active.played_frames

    @property
    def total_played_frames(self) -> int:
        return self.played_frames

    @property
    def elapsed_seconds(self) -> float:
        """Cumulative emitted media time across switches, excluding pauses."""
        return self._elapsed_before + self._active.elapsed_seconds

    @property
    def total_elapsed_seconds(self) -> float:
        return self.elapsed_seconds

    @property
    def duration_seconds(self) -> float:
        return self._active.duration_seconds

    @property
    def checkpoint(self) -> dict[str, Any]:
        return {
            "child_id": self._child_id,
            "book_id": self._book_id,
            "edition_id": self._edition_id,
            "session_id": self._session_id,
            "segment_id": self.current_segment_id,
            "offset_ms": self.offset_ms,
        }

    def current_checkpoint(self) -> dict[str, Any]:
        return self.checkpoint

    def step(self) -> int:
        """Emit the next chunk from the current segment, or 0 after exit."""
        if self._exited:
            return 0
        return self._active.step()

    def pause(self) -> bool:
        if self._exited:
            return False
        changed = self._active.pause()
        if changed and self._pause_output is not None:
            self._pause_output()
        return changed

    def resume(self) -> bool:
        if self._exited:
            return False
        if not self._active.is_paused:
            return False
        if self._resume_output is not None:
            self._resume_output()
        return self._active.resume()

    def toggle_pause(self) -> bool:
        if self._exited:
            return False
        if self._active.is_paused:
            return self.resume()
        return self.pause()

    # -- playback speed ----------------------------------------------------
    def set_speed_callback(self, callback: object) -> None:
        """Install (or clear, with ``None``) the speed-change callback."""
        if callback is None:
            self._speed_callback = None
            return
        if not callable(callback):
            raise TypeError("speed callback must be callable or None")
        self._speed_callback = callback

    def _announce_speed(self) -> None:
        callback = self._speed_callback
        if callback is not None:
            callback(self._speed)

    def set_speed(self, speed: object) -> bool:
        """Change playback speed on all segments, preserving position/state.

        Returns ``True`` and invokes the callback when the level actually
        changes; returns ``False`` without invoking the callback otherwise.
        """
        normalized = normalize_speed(speed)
        if self._exited:
            return False
        if normalized == self._speed:
            return False
        for player in self._players:
            player.set_speed(normalized)
        self._speed = normalized
        self._announce_speed()
        return True

    set_playback_speed = set_speed

    def increase_speed(self) -> bool:
        """Raise speed one level, clamped at the maximum without callback."""
        index = SPEED_LEVELS.index(self._speed)
        if index >= len(SPEED_LEVELS) - 1:
            return False
        return self.set_speed(SPEED_LEVELS[index + 1])

    def decrease_speed(self) -> bool:
        """Lower speed one level, clamped at the minimum without callback."""
        index = SPEED_LEVELS.index(self._speed)
        if index <= 0:
            return False
        return self.set_speed(SPEED_LEVELS[index - 1])

    speed_up = increase_speed
    speed_down = decrease_speed
    faster = increase_speed
    slower = decrease_speed

    def _switch_to(self, new_index: int) -> None:
        previous = self._active
        was_paused = previous.is_paused
        current_speed = previous.playback_speed
        self._speed = current_speed
        if not was_paused and self._pause_output is not None:
            self._pause_output()
            self._resume_output()
        target = self._players[new_index]
        target.set_speed(current_speed)
        target.start(0)
        if was_paused:
            target.pause()
        self._elapsed_before += previous.elapsed_seconds
        self._frames_before += previous.played_frames
        self._index = new_index
        self._active = target

    def go_previous(self) -> bool:
        """Switch to the adjacent previous segment from its start.

        At the first segment this is a no-op that does not restart playback.
        """
        if self._exited or self._index == 0:
            return False
        self._switch_to(self._index - 1)
        return True

    def go_next(self) -> bool:
        """Switch to the adjacent next segment from its start.

        At the last segment this is a no-op that does not restart playback.
        """
        if self._exited or self._index >= len(self._segment_ids) - 1:
            return False
        self._switch_to(self._index + 1)
        return True

    def replay_current(self) -> bool:
        """Restart the current segment while preserving cumulative output counters."""
        if self._exited:
            return False
        active = self._active
        was_paused = active.is_paused
        if not was_paused and self._pause_output is not None:
            self._pause_output()
            self._resume_output()
        self._elapsed_before += active.elapsed_seconds
        self._frames_before += active.played_frames
        active.start(0)
        if was_paused:
            active.pause()
        return True

    def _next_event_identity(self) -> tuple[str, int]:
        if self._combined_getter is not None:
            result = self._combined_getter()
            if isinstance(result, Mapping):
                event_id = result.get("event_id")
                seq = result.get("seq", result.get("sequence"))
            elif isinstance(result, (tuple, list)) and len(result) == 2:
                event_id, seq = result
            else:
                event_id = getattr(result, "event_id", None)
                seq = getattr(result, "seq", getattr(result, "sequence", None))

            if not isinstance(event_id, str) or not event_id.strip():
                raise ValueError(
                    "event identity provider returned an invalid event_id"
                )
            if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
                raise ValueError(
                    "event identity provider returned an invalid sequence"
                )
            return event_id, seq

        assert self._event_id_getter is not None
        assert self._sequence_getter is not None
        event_id = self._event_id_getter()
        seq = self._sequence_getter()
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event id provider returned an invalid event_id")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
            raise ValueError("sequence provider returned an invalid sequence")
        return event_id, seq

    def finish(self) -> bool:
        """Persist the current checkpoint and mark the session exited.

        The checkpoint and matching event are written atomically by
        ``ProgressStore.save`` before the exited flag is set.  If provider or
        persistence fails, the exception propagates unchanged and navigation
        state, including playback position, remains intact and retryable.
        """
        if self._exited:
            return False

        if self._pending_identity is None:
            pending = self._next_event_identity()
            self._pending_identity = pending
        event_id, seq = self._pending_identity

        checkpoint = self.checkpoint
        event = {
            "event_id": event_id,
            "session_id": self._session_id,
            "seq": seq,
            "payload": checkpoint,
        }
        try:
            self._store.save(checkpoint, event)
        except ProgressConflictError:
            # A conflict may require a fresh event id/sequence on retry.
            self._pending_identity = None
            raise
        self._pending_identity = None
        self._exited = True
        if self._pause_output is not None:
            self._pause_output()
        return True

    def suspend_output(self) -> None:
        """Drain hardware output at a question boundary, including a finished segment."""
        if self._pause_output is not None:
            self._pause_output()

    def close(self) -> None:
        """Release output without saving; the sink owner performs final close."""
        if not self._exited and self._pause_output is not None:
            self._pause_output()
        self._exited = True

    def handle_button(self, event: object) -> bool:
        """Apply a button event safely; ignore malformed/unsupported events.

        Short ``previous``/``next`` switch segments, short ``listen`` toggles
        pause/resume, and short ``finish`` persists progress.  Long
        ``previous``/``next`` decrease/increase the speed one level without
        changing the segment or source position.
        """
        if self._exited:
            return False
        try:
            key, kind = _event_key_and_kind(event)
        except Exception:
            return False
        if kind in _LONG_KINDS:
            if key == "previous":
                return self.decrease_speed()
            if key == "next":
                return self.increase_speed()
            return False
        if kind not in _SHORT_KINDS:
            return False
        if key == "previous":
            return self.go_previous()
        if key == "next":
            return self.go_next()
        if key == "finish":
            return self.finish()
        if key == "listen":
            return self.toggle_pause()
        return False

    handle_button_event = handle_button
    handle_event = handle_button


# Descriptive alias matching the PlaybackController naming convention.
PlaybackNavigationController = NavigationController
