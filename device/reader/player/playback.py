"""Frame-accurate, sink-injected WAV playback with pause/resume and speed.

The controller is deliberately independent of any real audio device, clock, or
button-adapter package.  It decodes a PCM WAV into memory, emits bounded chunks
of whole frames to an injected output sink, and advances its position only for
frames that the sink accepted while playback was running.

Playback speeds
---------------
Supported playback speed levels are ``0.75``, ``1.0``, ``1.25`` and ``1.5``
(:data:`SPEED_LEVELS`), with a default of ``1.0``.  The sink always receives
PCM at the WAV's fixed sample rate; changing speed performs actual PCM rate
conversion (nearest-neighbour frame selection) rather than changing the output
rate or skipping bytes.  Because this is plain resampling rather than
time-stretching, speed changes also shift the pitch: faster speeds sound
higher and slower speeds sound lower.  Every sample width and channel layout
supported by the WAV decoder is handled frame-by-frame.

``speed`` / ``playback_speed`` and ``set_speed(speed)`` read or change the
current level at any time without changing the absolute source position,
counters, or playback state (including while paused).  ``increase_speed()``,
``decrease_speed()``, ``speed_up()`` and ``speed_down()`` step one level and
clamp at the supported bounds.  The source position is kept as an exact
quarter-frame accumulator so repeated resampling cannot drift; ``position_frames``
remains an absolute offset in original source frames.

Public API
----------
``PlaybackController(wav_source, sink, *, chunk_frames=1024, offset_frames=None,
speed=None)``
    ``wav_source`` may be WAV ``bytes``/``bytearray``/``memoryview``, a path to
    a WAV file, or a binary file-like object whose ``read()`` returns bytes.
    ``sink`` is either a callable ``sink(pcm: bytes)`` or an object exposing a
    callable ``write(pcm: bytes)`` method (for example ``io.BytesIO``).
    ``chunk_frames`` is the maximum number of frames emitted by one ``step()``.
    If ``offset_frames`` is supplied, playback starts immediately at that
    frame; otherwise the controller is in the ``ready`` state until
    ``start()`` is called.  ``speed`` optionally selects the initial level.

``start(offset_frames=0)``
    Begin (or restart) playback at an absolute frame offset, including
    ``offset_frames == total_frames`` for an immediately finished player.
    Per-run counters (``played_frames`` and ``elapsed_seconds``) reset.

``step() -> int``
    While playing, send up to ``chunk_frames`` frames to the sink and return
    the number of frames emitted.  Return ``0`` without calling the sink while
    ready, paused, or finished.  The final chunk may be shorter than
    ``chunk_frames``; a successful final step moves the state to ``finished``.

``pause()``, ``resume()``, ``toggle_pause() -> bool``
    Change state explicitly and return whether the state changed.

``handle_button(event) -> bool``
    Duck-typed button handling, with no import of
    ``device.reader.adapters.buttons``.  A short ``listen`` event toggles
    pause/resume and returns ``True`` when the toggle changed state.  Events
    for other keys, long presses, unknown actions, malformed events, and
    events arriving while ready or finished are ignored (``False``).

    An event may be an object or a mapping.  The key is read from the first
    present field among ``key``, ``button``, ``name``, ``control``, ``id``,
    ``code`` and ``label``.  The press kind is read from ``action``, ``press``,
    ``press_type``, ``press_kind``, ``kind``, ``type``, ``event_type`` and
    ``duration``.  Key matching is case-insensitive for ``"listen"``; short
    values include ``"short"``, ``"short_press"``, ``"short_click"``,
    ``"single"``, ``"click"`` and ``"tap"``.  Explicit boolean-like ``short`` /
    ``is_short`` / ``short_press`` flags and a false ``long`` / ``is_long``
    flag are also understood when no action field is present.
    ``handle_button_event`` is an alias for ``handle_button``.

Sink contract and failures
--------------------------
A sink call must consume the entire chunk, then return either ``None`` or the
integer number of bytes consumed (equal to ``len(chunk)``).  Any exception
raised by the sink propagates unchanged.  A short or malformed return raises
``PlaybackSinkError``.  In all failure cases the position, output counters, and
playback state are left unchanged, so calling ``step()`` again retries the
same unplayed chunk.  Sinks should raise rather than report a partial write.

``position_frames`` is the absolute source-frame offset of the next frame to
emit.  ``played_frames`` counts output frames accepted by the sink in the
current run (at the fixed sink/WAV sample rate), and ``elapsed_seconds`` is
``played_frames / frame_rate``.  At non-1x speeds the emitted frame count is
therefore the actual output duration; time spent paused never contributes to
it.  ``is_finished`` becomes true only after the final converted chunk has
actually been accepted by the sink.

Example
-------
::

    player = PlaybackController(wav_bytes, sink, chunk_frames=512)
    player.start(offset_frames=8000)
    while not player.is_finished:
        player.handle_button(next_button_event)  # short listen toggles pause
        player.step()

Only Python's standard library is used; WAV input must be uncompressed PCM.
"""

from __future__ import annotations

import io
import os
import wave
from collections.abc import Mapping
from enum import Enum
from typing import Any, BinaryIO, Callable, Optional, Union

__all__ = [
    "DEFAULT_CHUNK_FRAMES",
    "DEFAULT_PLAYBACK_SPEED",
    "DEFAULT_SPEED",
    "InvalidWavError",
    "PLAYBACK_SPEEDS",
    "PlaybackController",
    "PlaybackError",
    "PlaybackSinkError",
    "PlaybackState",
    "SPEED_LEVELS",
    "WavPlaybackController",
    "normalise_speed",
    "normalize_speed",
]

DEFAULT_CHUNK_FRAMES = 1024
SPEED_LEVELS: tuple[float, ...] = (0.75, 1.0, 1.25, 1.5)
PLAYBACK_SPEEDS = SPEED_LEVELS
DEFAULT_SPEED = 1.0
DEFAULT_PLAYBACK_SPEED = DEFAULT_SPEED

WavSource = Union[bytes, bytearray, memoryview, str, os.PathLike, BinaryIO]
SinkCallable = Callable[[bytes], Optional[int]]


def normalize_speed(speed: object) -> float:
    """Validate and normalise a playback speed level to its float value."""
    if isinstance(speed, bool) or not isinstance(speed, (int, float)):
        raise TypeError("speed must be one of the numeric speed levels")
    value = float(speed)
    if value not in SPEED_LEVELS:
        allowed = ", ".join(f"{level:g}" for level in SPEED_LEVELS)
        raise ValueError(
            f"unsupported playback speed {speed!r}; expected one of: {allowed}"
        )
    return value


normalise_speed = normalize_speed


class PlaybackError(Exception):
    """Base class for controller-specific playback failures."""


class InvalidWavError(PlaybackError, ValueError):
    """Raised when WAV input is missing, malformed, truncated, or not PCM."""


class PlaybackSinkError(PlaybackError, RuntimeError):
    """Raised when a sink does not accept a whole chunk and report it correctly."""


class PlaybackState(str, Enum):
    """Lifecycle state of a :class:`PlaybackController`."""

    READY = "ready"
    PLAYING = "playing"
    PAUSED = "paused"
    FINISHED = "finished"


def _read_wav_source(source: WavSource) -> bytes:
    """Return the raw WAV bytes from an in-memory, path, or file-like source."""
    if isinstance(source, (bytes, bytearray, memoryview)):
        return bytes(source)

    if isinstance(source, (str, os.PathLike)):
        with open(source, "rb") as wav_file:
            return wav_file.read()

    read = getattr(source, "read", None)
    if callable(read):
        data = read()
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(
                "wav_source.read() must return bytes, not "
                f"{type(data).__name__}"
            )
        return bytes(data)

    raise TypeError(
        "wav_source must be bytes, a path-like object, or a binary file-like object"
    )


def _decode_wav(data: bytes) -> tuple[int, int, int, int, bytes]:
    """Decode PCM WAV bytes into (channels, sample_width, rate, frames, pcm)."""
    if not data:
        raise InvalidWavError("WAV data is empty")

    try:
        with wave.open(io.BytesIO(data), "rb") as wav_file:
            if wav_file.getcomptype() != "NONE":
                raise InvalidWavError(
                    f"unsupported WAV compression: {wav_file.getcomptype()!r}"
                )

            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            frame_rate = wav_file.getframerate()
            total_frames = wav_file.getnframes()

            if channels <= 0 or sample_width <= 0 or frame_rate <= 0:
                raise InvalidWavError(
                    "WAV header must have positive channels, sample width, and frame rate"
                )
            if total_frames < 0:
                raise InvalidWavError("WAV header has a negative frame count")

            frame_size = channels * sample_width
            expected_bytes = total_frames * frame_size
            pcm = wav_file.readframes(total_frames)
    except InvalidWavError:
        raise
    except (wave.Error, EOFError, OSError, OverflowError) as exc:
        raise InvalidWavError(f"invalid PCM WAV data: {exc}") from exc

    if len(pcm) != expected_bytes:
        raise InvalidWavError(
            "WAV PCM data is truncated: header declares "
            f"{expected_bytes} bytes but {len(pcm)} bytes are available"
        )

    return channels, sample_width, frame_rate, total_frames, pcm


def _resolve_sink(sink: object) -> SinkCallable:
    """Return a callable that writes one PCM chunk to the injected sink."""
    if callable(sink):
        return sink  # type: ignore[return-value]

    write = getattr(sink, "write", None)
    if callable(write):
        return write

    raise TypeError(
        "sink must be callable or expose a callable write(pcm) method"
    )


def _validate_chunk_frames(chunk_frames: object) -> int:
    if isinstance(chunk_frames, bool) or not isinstance(chunk_frames, int):
        raise TypeError("chunk_frames must be an integer")
    if chunk_frames <= 0:
        raise ValueError("chunk_frames must be greater than zero")
    return chunk_frames


def _validate_offset_frames(offset_frames: object, total_frames: int) -> int:
    if isinstance(offset_frames, bool) or not isinstance(offset_frames, int):
        raise TypeError("offset_frames must be an integer")
    if offset_frames < 0:
        raise ValueError("offset_frames must be non-negative")
    if offset_frames > total_frames:
        raise ValueError(
            f"offset_frames ({offset_frames}) exceeds total frames ({total_frames})"
        )
    return offset_frames


# Button-event duck typing.  These names mirror common ButtonEvent shapes
# without importing device.reader.adapters.buttons.
_KEY_FIELDS = ("key", "button", "name", "control", "id", "code", "label")
_ACTION_FIELDS = (
    "action",
    "press",
    "press_type",
    "press_kind",
    "kind",
    "type",
    "event_type",
    "duration",
)
_SHORT_FLAG_FIELDS = ("short", "is_short", "short_press", "is_short_press")
_LONG_FLAG_FIELDS = ("long", "is_long", "long_press", "is_long_press")
_SHORT_ACTIONS = frozenset(
    {
        "short",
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


def _normalise_token(value: object) -> Optional[str]:
    """Normalise an event token (string, enum, or enum-like) for comparison."""
    if value is None:
        return None
    if isinstance(value, Enum):
        value = value.value
    elif not isinstance(value, (str, bytes, bytearray)):
        enum_value = getattr(value, "value", None)
        if isinstance(enum_value, str):
            value = enum_value

    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return None

    token = str(value).strip().lower()
    if not token:
        return None
    return token.replace("-", "_").replace(" ", "_")


def _event_field(event: object, names: tuple[str, ...]) -> object:
    """Read the first present field from a mapping or arbitrary event object."""
    if event is None:
        return None

    if isinstance(event, Mapping):
        for name in names:
            try:
                if name in event:
                    return event[name]
            except TypeError:
                return None
        return None

    for name in names:
        try:
            if hasattr(event, name):
                return getattr(event, name)
        except Exception:
            # A hostile or half-initialised duck-typed event is simply ignored.
            return None
    return None


def _is_short_listen_event(event: object) -> bool:
    """Return True only for a short press of the ``listen`` button."""
    key = _normalise_token(_event_field(event, _KEY_FIELDS))
    if key is None:
        # Tolerate one-token event descriptions such as "listen_short".
        action_token = _normalise_token(_event_field(event, _ACTION_FIELDS))
        return action_token in {"listen_short", "short_listen"}

    if key != "listen":
        return False

    action = _normalise_token(_event_field(event, _ACTION_FIELDS))
    if action is not None:
        return action in _SHORT_ACTIONS

    short_flag = _event_field(event, _SHORT_FLAG_FIELDS)
    if short_flag is not None:
        return bool(short_flag)

    long_flag = _event_field(event, _LONG_FLAG_FIELDS)
    if long_flag is not None:
        return not bool(long_flag)

    return False


class PlaybackController:
    """Synchronous, frame-based PCM WAV player with an injected output sink.

    See the module docstring for the full API, sink contract, and button-event
    matching rules.  The controller performs no I/O other than reading
    ``wav_source`` during construction and calling the sink from :meth:`step`.
    """

    SPEED_LEVELS = SPEED_LEVELS
    PLAYBACK_SPEEDS = PLAYBACK_SPEEDS
    DEFAULT_SPEED = DEFAULT_SPEED

    def __init__(
        self,
        wav_source: WavSource,
        sink: object,
        *,
        chunk_frames: int = DEFAULT_CHUNK_FRAMES,
        offset_frames: Optional[int] = None,
        speed: object = None,
        playback_speed: object = None,
        initial_speed: object = None,
    ) -> None:
        self._chunk_frames = _validate_chunk_frames(chunk_frames)
        self._write = _resolve_sink(sink)

        (
            self._channels,
            self._sample_width,
            self._frame_rate,
            self._total_frames,
            self._pcm,
        ) = _decode_wav(_read_wav_source(wav_source))

        requested_speeds = [
            normalize_speed(value)
            for value in (speed, playback_speed, initial_speed)
            if value is not None
        ]
        selected_speed = DEFAULT_SPEED
        if requested_speeds:
            selected_speed = requested_speeds[0]
            if any(value != selected_speed for value in requested_speeds[1:]):
                raise ValueError("conflicting initial speed arguments")

        self._frame_size = self._channels * self._sample_width
        self._state = PlaybackState.READY
        self._position_frames = 0
        self._start_offset_frames = 0
        self._played_frames = 0
        self._speed = DEFAULT_SPEED
        self._speed_q4 = 4
        self._cursor_q4 = 0

        if requested_speeds:
            self.set_speed(selected_speed)
        if offset_frames is not None:
            self.start(offset_frames)

    # -- immutable format information -------------------------------------
    @property
    def channels(self) -> int:
        """Number of interleaved audio channels in the WAV."""
        return self._channels

    @property
    def sample_width(self) -> int:
        """Bytes per sample (per channel) in the WAV."""
        return self._sample_width

    @property
    def frame_rate(self) -> int:
        """WAV sample frames per second."""
        return self._frame_rate

    @property
    def frame_size(self) -> int:
        """Bytes in one frame (``channels * sample_width``)."""
        return self._frame_size

    @property
    def total_frames(self) -> int:
        """Total number of frames in the WAV."""
        return self._total_frames

    @property
    def chunk_frames(self) -> int:
        """Maximum number of frames emitted by one :meth:`step` call."""
        return self._chunk_frames

    @property
    def duration_seconds(self) -> float:
        """Total media duration of the WAV in seconds."""
        return self._total_frames / self._frame_rate

    @property
    def speed(self) -> float:
        """Current playback speed level (default ``1.0``)."""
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

    # -- position, counters, and state ------------------------------------
    @property
    def state(self) -> PlaybackState:
        """Current lifecycle state."""
        return self._state

    @property
    def is_ready(self) -> bool:
        """True before the first :meth:`start` call."""
        return self._state is PlaybackState.READY

    @property
    def is_playing(self) -> bool:
        """True while :meth:`step` is allowed to emit frames."""
        return self._state is PlaybackState.PLAYING

    @property
    def is_paused(self) -> bool:
        """True when playback is paused between :meth:`pause` and :meth:`resume`."""
        return self._state is PlaybackState.PAUSED

    @property
    def is_finished(self) -> bool:
        """True after the final frame was accepted by the sink (or at end offset)."""
        return self._state is PlaybackState.FINISHED

    @property
    def position_frames(self) -> int:
        """Absolute frame offset of the next frame to output."""
        return self._position_frames

    @property
    def source_position_q4(self) -> int:
        """Exact source cursor in quarter frames, capped at the total."""
        total_q4 = self._total_frames * 4
        if self._cursor_q4 > total_q4:
            return total_q4
        return self._cursor_q4

    @property
    def start_offset_frames(self) -> int:
        """Frame offset at which the current run started."""
        return self._start_offset_frames

    @property
    def played_frames(self) -> int:
        """Frames accepted by the sink during the current run."""
        return self._played_frames

    @property
    def frames_played(self) -> int:
        """Alias for :attr:`played_frames`."""
        return self._played_frames

    @property
    def remaining_frames(self) -> int:
        """Frames not yet accepted by the sink."""
        return self._total_frames - self._position_frames

    @property
    def position_seconds(self) -> float:
        """Absolute media time corresponding to :attr:`position_frames`."""
        return self._position_frames / self._frame_rate

    @property
    def elapsed_seconds(self) -> float:
        """Media time emitted in this run; paused time never contributes."""
        return self._played_frames / self._frame_rate

    @property
    def remaining_seconds(self) -> float:
        """Media time remaining in the WAV."""
        return self.remaining_frames / self._frame_rate

    # -- transport ---------------------------------------------------------
    def start(self, offset_frames: int = 0) -> None:
        """Start or restart playback at absolute ``offset_frames``.

        Valid offsets are ``0`` through :attr:`total_frames` inclusive.
        Starting at the final offset leaves the controller finished without
        emitting anything.  Any existing pause is cleared and the per-run
        output counters are reset.
        """
        offset = _validate_offset_frames(offset_frames, self._total_frames)
        self._start_offset_frames = offset
        self._position_frames = offset
        self._cursor_q4 = offset * 4
        self._played_frames = 0
        if offset == self._total_frames:
            self._state = PlaybackState.FINISHED
        else:
            self._state = PlaybackState.PLAYING

    def step(self) -> int:
        """Emit the next bounded chunk of whole output frames to the sink.

        Returns the number of output frames actually emitted (and accepted)
        during this call.  No sink call is made and ``0`` is returned while
        ready, paused, or finished.  At non-1x speeds the source frames are
        resampled to the fixed WAV/sink frame rate.  If the sink raises or
        rejects the chunk, the exception propagates and no position, counter,
        or state change occurs, so the same chunk is retried next time.
        """
        if self._state is not PlaybackState.PLAYING:
            return 0

        total_q4 = self._total_frames * 4
        if self._cursor_q4 >= total_q4:
            # Defensive: normally start()/step() keep this invariant already.
            self._state = PlaybackState.FINISHED
            return 0

        if self._speed_q4 == 4 and self._cursor_q4 % 4 == 0:
            # Exact 1x fast path: byte-identical to the original behaviour.
            frames_to_emit = min(
                self._chunk_frames,
                self._total_frames - self._position_frames,
            )
            byte_start = self._position_frames * self._frame_size
            byte_end = byte_start + frames_to_emit * self._frame_size
            chunk = self._pcm[byte_start:byte_end]
            new_cursor_q4 = self._cursor_q4 + frames_to_emit * 4
        else:
            pcm = self._pcm
            frame_size = self._frame_size
            cursor_q4 = self._cursor_q4
            speed_q4 = self._speed_q4
            converted = bytearray()
            frames_to_emit = 0
            while (
                frames_to_emit < self._chunk_frames
                and cursor_q4 < total_q4
            ):
                # Nearest-neighbour resampling: pick the original source frame
                # at floor(cursor) and advance the exact quarter-frame cursor.
                source_index = cursor_q4 // 4
                sample_start = source_index * frame_size
                converted += pcm[sample_start : sample_start + frame_size]
                cursor_q4 += speed_q4
                frames_to_emit += 1
            chunk = bytes(converted)
            new_cursor_q4 = cursor_q4

        if frames_to_emit <= 0:
            return 0

        new_position_frames = (
            self._total_frames
            if new_cursor_q4 >= total_q4
            else new_cursor_q4 // 4
        )

        result = self._write(chunk)

        if result is not None:
            if isinstance(result, bool) or not isinstance(result, int):
                raise PlaybackSinkError(
                    "sink must return None or an integer byte count, not "
                    f"{type(result).__name__}"
                )
            if result != len(chunk):
                raise PlaybackSinkError(
                    f"sink accepted {result} of {len(chunk)} bytes; "
                    "a step's chunk must be consumed in full"
                )

        # Commit only after the sink has accepted the whole chunk.
        self._cursor_q4 = new_cursor_q4
        self._position_frames = new_position_frames
        self._played_frames += frames_to_emit
        if new_cursor_q4 >= total_q4:
            self._state = PlaybackState.FINISHED
        return frames_to_emit

    # -- speed control -----------------------------------------------------
    def set_speed(self, speed: object) -> bool:
        """Change the playback speed level without moving the source position.

        Returns ``True`` if the level changed, ``False`` if it was already
        current.  The absolute source position, output counters, and lifecycle
        state (including paused) are left untouched.
        """
        normalized = normalize_speed(speed)
        if normalized == self._speed:
            return False
        self._speed = normalized
        self._speed_q4 = int(round(normalized * 4))
        return True

    set_playback_speed = set_speed

    def increase_speed(self) -> bool:
        """Raise the speed by one level, clamped at the maximum."""
        index = SPEED_LEVELS.index(self._speed)
        if index >= len(SPEED_LEVELS) - 1:
            return False
        return self.set_speed(SPEED_LEVELS[index + 1])

    def decrease_speed(self) -> bool:
        """Lower the speed by one level, clamped at the minimum."""
        index = SPEED_LEVELS.index(self._speed)
        if index <= 0:
            return False
        return self.set_speed(SPEED_LEVELS[index - 1])

    speed_up = increase_speed
    speed_down = decrease_speed
    faster = increase_speed
    slower = decrease_speed

    def pause(self) -> bool:
        """Pause playback if currently playing; return whether state changed."""
        if self._state is PlaybackState.PLAYING:
            self._state = PlaybackState.PAUSED
            return True
        return False

    def resume(self) -> bool:
        """Resume playback if currently paused; return whether state changed."""
        if self._state is PlaybackState.PAUSED:
            self._state = PlaybackState.PLAYING
            return True
        return False

    def toggle_pause(self) -> bool:
        """Toggle between playing and paused; return whether state changed."""
        if self._state is PlaybackState.PLAYING:
            self._state = PlaybackState.PAUSED
            return True
        if self._state is PlaybackState.PAUSED:
            self._state = PlaybackState.PLAYING
            return True
        return False

    def handle_button(self, event: object) -> bool:
        """Apply a duck-typed button event.

        A short ``listen`` press toggles pause/resume and returns ``True`` only
        if playback actually toggled.  Every other event is ignored and
        returns ``False``.  This method never emits audio.
        """
        if not _is_short_listen_event(event):
            return False
        return self.toggle_pause()

    handle_button_event = handle_button

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(state={self._state.value!r}, "
            f"position_frames={self._position_frames}, "
            f"total_frames={self._total_frames}, "
            f"chunk_frames={self._chunk_frames})"
        )


# Descriptive alias; ``PlaybackController`` is the canonical public name.
WavPlaybackController = PlaybackController
