"""Frame-accurate, sink-injected WAV playback with pause/resume.

The controller is deliberately independent of any real audio device, clock, or
button-adapter package.  It decodes a PCM WAV into memory, emits bounded chunks
of whole frames to an injected output sink, and advances its position only for
frames that the sink accepted while playback was running.

Public API
----------
``PlaybackController(wav_source, sink, *, chunk_frames=1024, offset_frames=None)``
    ``wav_source`` may be WAV ``bytes``/``bytearray``/``memoryview``, a path to
    a WAV file, or a binary file-like object whose ``read()`` returns bytes.
    ``sink`` is either a callable ``sink(pcm: bytes)`` or an object exposing a
    callable ``write(pcm: bytes)`` method (for example ``io.BytesIO``).
    ``chunk_frames`` is the maximum number of frames emitted by one ``step()``.
    If ``offset_frames`` is supplied, playback starts immediately at that
    frame; otherwise the controller is in the ``ready`` state until
    ``start()`` is called.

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

``position_frames`` is the absolute frame offset of the next frame to emit.
``played_frames`` counts frames accepted by the sink in the current run, and
``elapsed_seconds`` is ``played_frames / frame_rate``.  Because this is media
time derived solely from emitted frames, time spent paused never contributes
to it.  ``is_finished`` becomes true only after the last frame has actually
been accepted by the sink.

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
    "InvalidWavError",
    "PlaybackController",
    "PlaybackError",
    "PlaybackSinkError",
    "PlaybackState",
    "WavPlaybackController",
]

DEFAULT_CHUNK_FRAMES = 1024

WavSource = Union[bytes, bytearray, memoryview, str, os.PathLike, BinaryIO]
SinkCallable = Callable[[bytes], Optional[int]]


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

    def __init__(
        self,
        wav_source: WavSource,
        sink: object,
        *,
        chunk_frames: int = DEFAULT_CHUNK_FRAMES,
        offset_frames: Optional[int] = None,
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

        self._frame_size = self._channels * self._sample_width
        self._state = PlaybackState.READY
        self._position_frames = 0
        self._start_offset_frames = 0
        self._played_frames = 0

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
        self._played_frames = 0
        if offset == self._total_frames:
            self._state = PlaybackState.FINISHED
        else:
            self._state = PlaybackState.PLAYING

    def step(self) -> int:
        """Emit the next bounded chunk of whole frames to the sink.

        Returns the number of frames actually emitted (and accepted) during
        this call.  No sink call is made and ``0`` is returned while ready,
        paused, or finished.  If the sink raises or rejects the chunk, the
        exception propagates and no position, counter, or state change occurs.
        """
        if self._state is not PlaybackState.PLAYING:
            return 0

        remaining = self._total_frames - self._position_frames
        if remaining <= 0:
            # Defensive: normally start()/step() keep this invariant already.
            self._state = PlaybackState.FINISHED
            return 0

        frames_to_emit = min(self._chunk_frames, remaining)
        byte_start = self._position_frames * self._frame_size
        byte_end = byte_start + frames_to_emit * self._frame_size
        chunk = self._pcm[byte_start:byte_end]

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
        self._position_frames += frames_to_emit
        self._played_frames += frames_to_emit
        if self._position_frames == self._total_frames:
            self._state = PlaybackState.FINISHED
        return frames_to_emit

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
