"""Device interaction state machine for choosing a reading source.

``ReadingSourceSelection`` wraps a validated
:class:`~device.reader.planner.source.ReadingSourceResolver` and a set of
human-readable display labels.  It follows the same key/event conventions as
:class:`~device.reader.session.child_selection.ChildSelection`:

* Free reading is always offered first, followed by every scoped family
  delivery and class assignment candidate from the resolver.
* The initial prompt announces every option and highlights the first one.
* ``previous`` / ``next`` short presses cycle through the offered options.
* A ``listen`` short press confirms the highlighted option.
* A ``finish`` short press cancels the selection.
* Long presses, unknown keys/kinds, and malformed events are ignored.
* Speech is performed through the injected ``speak(text)`` callback before
  any state is committed; a speech failure propagates unchanged and leaves
  the state exactly as it was before the attempted transition.
* Tasks are never selected silently: a choice becomes available only after an
  explicit ``listen`` confirmation.

The confirmed ``selected_choice`` is an immutable
:class:`~device.reader.planner.source.ReadingSourceChoice` pinned to the
resolver's exact child/profile/pack scope.  ``create_bridge`` is the explicit
integration point that constructs ``ReaderBridge.from_source_choice`` only
after confirmation, preserving that scope and the bridge's pinned source.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

from .source import (
    InvalidReadingSourceError,
    ReadingSourceCandidate,
    ReadingSourceChoice,
    ReadingSourceKind,
    ReadingSourceResolver,
    ReadingSourceScope,
)

__all__ = [
    "DEFAULT_FREE_LABEL",
    "ReadingSourceOption",
    "ReadingSourceSelection",
    "ReadingSourceSelectionError",
    "SourceSelection",
    "SourceSelectionNotConfirmedError",
    "create_reader_bridge",
]

DEFAULT_FREE_LABEL = "自由阅读"
CANCEL_PROMPT = "已取消选择"

_SHORT_KINDS = frozenset(
    {
        "short",
        "short_press",
        "shortpress",
        "short-press",
        "single",
        "single_press",
        "tap",
        "click",
        "press",
    }
)

_KEY_ALIASES = {
    "previous": "previous",
    "prev": "previous",
    "next": "next",
    "listen": "listen",
    "confirm": "listen",
    "finish": "finish",
    "cancel": "finish",
}


class ReadingSourceSelectionError(RuntimeError, ValueError):
    """Base error for reading-source selection state failures."""


class SourceSelectionNotConfirmedError(ReadingSourceSelectionError):
    """A bridge was requested before a reading source was confirmed."""


def _normalize(value: Any) -> Optional[str]:
    """Normalize an event attribute or enum value to a lowercase string."""
    if value is None:
        return None
    value = getattr(value, "value", value)
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def _validate_label(value: Any, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidReadingSourceError(
            f"{context} display label must be a non-empty string"
        )
    return value.strip()


def _default_task_label(candidate: ReadingSourceCandidate) -> str:
    if candidate.kind is ReadingSourceKind.FAMILY_DELIVERY:
        return f"家庭阅读任务（{candidate.family_delivery_id}）"
    return f"课堂作业（{candidate.assignment_id}）"


@dataclass(frozen=True)
class ReadingSourceOption:
    """One offered reading source option and its display label."""

    candidate: ReadingSourceCandidate
    label: str

    def __post_init__(self) -> None:
        if not isinstance(self.candidate, ReadingSourceCandidate):
            raise InvalidReadingSourceError(
                "option candidate must be a ReadingSourceCandidate"
            )
        _validate_label(self.label, "option")

    @property
    def kind(self) -> ReadingSourceKind:
        return self.candidate.kind

    @property
    def scope(self) -> ReadingSourceScope:
        return self.candidate.scope

    @property
    def child_id(self) -> str:
        return self.candidate.child_id

    @property
    def profile_id(self) -> str:
        return self.candidate.profile_id

    @property
    def pack_id(self) -> str:
        return self.candidate.pack_id

    @property
    def family_delivery_id(self) -> Optional[str]:
        return self.candidate.family_delivery_id

    @property
    def assignment_id(self) -> Optional[str]:
        return self.candidate.assignment_id

    @property
    def source_id(self) -> Optional[str]:
        return self.candidate.source_id

    @property
    def is_free(self) -> bool:
        return self.candidate.is_free


def _is_pair(item: Any) -> bool:
    return isinstance(item, (tuple, list)) and len(item) == 2


def _mapping_label(
    mapping: Mapping[Any, str], candidate: ReadingSourceCandidate
) -> Optional[str]:
    keys = [candidate]
    try:
        keys.append(ReadingSourceChoice.from_candidate(candidate))
    except InvalidReadingSourceError:  # pragma: no cover - defensive
        pass
    source_id = candidate.source_id
    if source_id is not None:
        keys.append(source_id)
        keys.append((candidate.kind, source_id))
        keys.append((candidate.kind.value, source_id))
    keys.append(candidate.kind)
    keys.append(candidate.kind.value)
    for key in keys:
        try:
            if key in mapping:
                return _validate_label(mapping[key], f"{candidate.kind.value}")
        except TypeError:
            continue
    return None


class ReadingSourceSelection:
    """State machine for explicitly selecting one reading source.

    The resolver's candidates are validated by
    :class:`ReadingSourceResolver`; this class adds user interaction only.
    ``labels`` may be:

    * a mapping keyed by candidate, choice, source id, kind, or
      ``(kind, source_id)``;
    * a sequence aligned with the offered options (free first, then scoped
      candidates), with the scoped candidates only, or with the resolver's
      candidates when it already contains a free candidate;
    * a sequence of ``(key, label)`` pairs.

    A free label defaults to :data:`DEFAULT_FREE_LABEL` and can be overridden
    with ``free_label`` or a label for the free candidate.
    """

    def __init__(
        self,
        resolver: ReadingSourceResolver,
        labels: Optional[Any] = None,
        speak: Optional[Callable[[str], Any]] = None,
        *,
        free_label: Optional[str] = None,
        candidate_labels: Optional[Any] = None,
        display_labels: Optional[Any] = None,
    ) -> None:
        # Support ReadingSourceSelection(resolver, speak) as a two-arg form.
        if (
            speak is None
            and candidate_labels is None
            and display_labels is None
            and callable(labels)
        ):
            speak = labels
            labels = None

        if not callable(speak):
            raise TypeError("speak must be a callable speech output function")

        if not isinstance(resolver, ReadingSourceResolver):
            raise InvalidReadingSourceError(
                "resolver must be a validated ReadingSourceResolver"
            )

        if candidate_labels is not None and display_labels is not None:
            raise InvalidReadingSourceError(
                "specify only one of candidate_labels and display_labels"
            )
        if candidate_labels is not None:
            if labels is not None:
                raise InvalidReadingSourceError(
                    "specify only one of labels and candidate_labels"
                )
            labels = candidate_labels
        elif display_labels is not None:
            if labels is not None:
                raise InvalidReadingSourceError(
                    "specify only one of labels and display_labels"
                )
            labels = display_labels

        if free_label is not None:
            free_label = _validate_label(free_label, "free")

        self._speak: Callable[[str], Any] = speak
        self._resolver = resolver
        self._scope = resolver.scope
        self._options = self._build_options(labels, free_label)
        self._index: int = 0
        self._selected_choice: Optional[ReadingSourceChoice] = None
        self._selected_label: Optional[str] = None
        self._state: str = "selecting"

        # Initial announcement is part of starting selection; speech failure
        # propagates out of the constructor.
        self.restart()

    # ------------------------------------------------------------------
    # Option construction and label validation
    # ------------------------------------------------------------------
    def _build_options(
        self, labels: Optional[Any], free_label: Optional[str]
    ) -> tuple[ReadingSourceOption, ...]:
        resolver = self._resolver
        free_candidate = None
        nonfree: list[ReadingSourceCandidate] = []
        for candidate in resolver.candidates:
            if candidate.kind is ReadingSourceKind.FREE:
                if free_candidate is None:
                    free_candidate = candidate
                continue
            nonfree.append(candidate)
        if free_candidate is None:
            free_candidate = ReadingSourceCandidate.free(
                self._scope.child_id,
                self._scope.profile_id,
                self._scope.pack_id,
            )

        offered = (free_candidate, *nonfree)
        labels_for_offered: list[Optional[str]] = [None] * len(offered)

        # Normalize pair-sequence label forms into a mapping first.
        if (
            labels is not None
            and not isinstance(labels, Mapping)
            and not isinstance(labels, (str, bytes))
        ):
            try:
                raw = list(labels)
            except TypeError:
                raise InvalidReadingSourceError(
                    "labels must be a mapping or a sequence of display labels"
                ) from None
            if raw and all(_is_pair(item) for item in raw):
                normalised: dict[Any, str] = {}
                for key, value in raw:
                    normalised[key] = _validate_label(value, "candidate")
                labels = normalised
            elif raw and not all(isinstance(item, str) for item in raw):
                raise InvalidReadingSourceError(
                    "display labels must be non-empty strings"
                )
            else:
                labels = raw
        elif isinstance(labels, str):
            raise InvalidReadingSourceError(
                "labels must be a mapping or a sequence, not a single string"
            )

        from_mapping = isinstance(labels, Mapping)
        if from_mapping:
            # Validate every supplied mapping value up front.
            for value in labels.values():
                _validate_label(value, "candidate")
            for position, candidate in enumerate(offered):
                if candidate.is_free and free_label is not None:
                    continue
                found = _mapping_label(labels, candidate)
                if found is not None:
                    labels_for_offered[position] = found
                elif not candidate.is_free:
                    raise InvalidReadingSourceError(
                        "missing display label for reading source "
                        f"{candidate.kind.value!r} / {candidate.source_id!r}"
                    )
        elif labels is not None:
            sequence = list(labels)
            validated = [
                _validate_label(item, f"option {index + 1}")
                for index, item in enumerate(sequence)
            ]
            resolver_has_free = any(
                candidate.kind is ReadingSourceKind.FREE
                for candidate in resolver.candidates
            )
            if (
                resolver_has_free
                and len(validated) == len(resolver.candidates)
            ):
                by_candidate: dict[ReadingSourceCandidate, str] = {}
                for candidate, label in zip(resolver.candidates, validated):
                    by_candidate[candidate] = label
                for position, candidate in enumerate(offered):
                    if candidate in by_candidate:
                        labels_for_offered[position] = by_candidate[candidate]
            elif len(validated) == len(offered):
                labels_for_offered = list(validated)
            elif len(validated) == len(nonfree):
                for offset, label in enumerate(validated):
                    labels_for_offered[offset + 1] = label
            elif not validated and not nonfree:
                pass
            else:
                raise InvalidReadingSourceError(
                    "display label count does not match the offered "
                    "reading sources"
                )

        options: list[ReadingSourceOption] = []
        for position, candidate in enumerate(offered):
            if candidate.is_free:
                if free_label is not None:
                    label = free_label
                elif labels_for_offered[position] is not None:
                    label = labels_for_offered[position]
                else:
                    label = DEFAULT_FREE_LABEL
            else:
                label = labels_for_offered[position]
                if label is None:
                    label = _default_task_label(candidate)
            options.append(ReadingSourceOption(candidate, label))
        return tuple(options)

    # ------------------------------------------------------------------
    # Read-only inspection
    # ------------------------------------------------------------------
    @property
    def resolver(self) -> ReadingSourceResolver:
        return self._resolver

    @property
    def scope(self) -> ReadingSourceScope:
        return self._scope

    @property
    def options(self) -> tuple[ReadingSourceOption, ...]:
        return self._options

    @property
    def candidates(self) -> tuple[ReadingSourceCandidate, ...]:
        return tuple(option.candidate for option in self._options)

    @property
    def labels(self) -> tuple[str, ...]:
        return tuple(option.label for option in self._options)

    @property
    def display_labels(self) -> tuple[str, ...]:
        return self.labels

    @property
    def state(self) -> str:
        """Current state: ``selecting`` / ``selected`` / ``cancelled``."""
        return self._state

    @property
    def current_index(self) -> int:
        return self._index

    @property
    def current_option(self) -> ReadingSourceOption:
        return self._options[self._index]

    @property
    def current_candidate(self) -> ReadingSourceCandidate:
        return self._options[self._index].candidate

    @property
    def current_label(self) -> str:
        return self._options[self._index].label

    @property
    def current_display_label(self) -> str:
        return self.current_label

    @property
    def current_kind(self) -> ReadingSourceKind:
        return self._options[self._index].kind

    @property
    def selected_choice(self) -> Optional[ReadingSourceChoice]:
        """Confirmed immutable choice; ``None`` until explicit confirmation."""
        return self._selected_choice

    @property
    def selected_source_choice(self) -> Optional[ReadingSourceChoice]:
        return self._selected_choice

    @property
    def selected_label(self) -> Optional[str]:
        return self._selected_label

    @property
    def confirmed(self) -> bool:
        return self._state == "selected" and self._selected_choice is not None

    @property
    def is_free(self) -> bool:
        return self.current_candidate.is_free

    def __len__(self) -> int:
        return len(self._options)

    # ------------------------------------------------------------------
    # Prompt text
    # ------------------------------------------------------------------
    def _options_summary(self) -> str:
        return "、".join(
            f"{index + 1}. {option.label}"
            for index, option in enumerate(self._options)
        )

    def _initial_prompt(self) -> str:
        return (
            "请选择阅读来源，"
            f"共 {len(self._options)} 个可选：{self._options_summary()}。"
            f"当前候选：{self._options[0].label}（第 1 个，共 {len(self._options)} 个）"
        )

    def _candidate_prompt(self, index: int) -> str:
        option = self._options[index]
        return (
            f"当前候选：{option.label}"
            f"（第 {index + 1} 个，共 {len(self._options)} 个）"
        )

    # ------------------------------------------------------------------
    # State transitions (speak first, commit only on success)
    # ------------------------------------------------------------------
    def restart(self) -> None:
        """Restart selection from the free option without committing early."""
        prompt = self._initial_prompt()
        self._speak(prompt)
        self._index = 0
        self._selected_choice = None
        self._selected_label = None
        self._state = "selecting"

    reset = restart
    start = restart

    def handle_event(self, event: Any) -> None:
        """Handle one button event; short presses only, unknown ignored."""
        key = _KEY_ALIASES.get(_normalize(getattr(event, "key", None)))
        kind = _normalize(getattr(event, "kind", None))
        if key is None or kind not in _SHORT_KINDS:
            return

        if self._state == "cancelled":
            return

        if self._state == "selected":
            if key == "finish":
                self._cancel()
            return

        if key in ("previous", "next"):
            self._move_candidate(-1 if key == "previous" else 1)
        elif key == "listen":
            self._confirm_current()
        elif key == "finish":
            self._cancel()

    on_event = handle_event
    process_event = handle_event

    def _move_candidate(self, step: int) -> None:
        target = (self._index + step) % len(self._options)
        prompt = self._candidate_prompt(target)
        # Speak before changing index so a failure keeps the previous state.
        self._speak(prompt)
        self._index = target

    def _confirm_current(self) -> None:
        option = self._options[self._index]
        # Resolve the validated immutable choice before announcing; the
        # resolver is already validated, so this only converts candidate to
        # the pinned choice for the exact scope.
        choice = self._resolver.resolve(option.candidate)
        prompt = f"已选择：{option.label}"
        # Speak before committing; on failure nothing is selected.
        self._speak(prompt)
        self._selected_choice = choice
        self._selected_label = option.label
        self._state = "selected"

    def _cancel(self) -> None:
        # Speak before clearing any confirmed selection.
        self._speak(CANCEL_PROMPT)
        self._state = "cancelled"
        self._selected_choice = None
        self._selected_label = None
        self._index = 0

    # ------------------------------------------------------------------
    # ReaderBridge integration
    # ------------------------------------------------------------------
    def create_bridge(
        self,
        reader: Any,
        journal: Any,
        *,
        progress_interval_ms: Optional[int] = None,
    ) -> Any:
        """Create ``ReaderBridge.from_source_choice`` for the confirmed choice.

        Raises :class:`SourceSelectionNotConfirmedError` unless a choice was
        explicitly confirmed and is still active.  The immutable choice pins
        its exact child/profile/pack scope and source; the bridge rejects any
        later attempt to switch the source for the same session.
        """
        choice = self._selected_choice
        if self._state != "selected" or choice is None:
            raise SourceSelectionNotConfirmedError(
                "cannot create a ReaderBridge before confirming a reading source"
            )
        from ..sync.reader_bridge import ReaderBridge

        if progress_interval_ms is None:
            return ReaderBridge.from_source_choice(reader, journal, choice)
        return ReaderBridge.from_source_choice(
            reader,
            journal,
            choice,
            progress_interval_ms=progress_interval_ms,
        )

    to_bridge = create_bridge

    def __repr__(self) -> str:
        return (
            f"ReadingSourceSelection(scope={self._scope!r}, "
            f"state={self._state!r}, index={self._index!r}, "
            f"selected_choice={self._selected_choice!r})"
        )


# Short, convenient alias.
SourceSelection = ReadingSourceSelection


def create_reader_bridge(
    selection: ReadingSourceSelection,
    reader: Any,
    journal: Any,
    *,
    progress_interval_ms: Optional[int] = None,
) -> Any:
    """Module-level helper equivalent to ``selection.create_bridge(...)``."""
    if not isinstance(selection, ReadingSourceSelection):
        raise TypeError("selection must be a ReadingSourceSelection")
    return selection.create_bridge(
        reader,
        journal,
        progress_interval_ms=progress_interval_ms,
    )
