"""Opt-in composition wrapper bridging an offline reader to a reading journal.

:class:`ReaderBridge` ties one :class:`~device.reader.session.offline_reader.OfflineReader`
session to one :class:`~device.reader.sync.reading_journal.ReadingJournal`
session.  It is entirely optional: the reader, journal, playback pipeline, and
existing callers are unchanged.  The bridge only observes public reader facts
and delegates transport calls; it never inspects raw story text, never touches
the network or audio hardware, and never changes the reader's child identity.

Lifecycle::

    bridge = ReaderBridge(
        reader,
        journal,
        profile_id="profile-1",
        pack_id="pack-1",
        assignment_id=None,
        family_delivery_id=None,
        progress_interval_ms=10_000,
    )
    bridge.start()                 # resolves await-choice, journals "started"
    emitted = bridge.step()        # journals cumulative "progress"
    bridge.pause()                 # flushes changed progress
    bridge.resume()
    bridge.record_child_question("question-event-1")  # once per event id
    bridge.finish()                # journals "ended", then reader.finish()

Journal failures are never swallowed.  A failed progress/question/ended write
is remembered and retried by later calls on the same bridge, while a failure
from ``reader.finish`` can be retried without emitting a second ``ended``
event.  A bridge is bound to the reader's child and session at construction;
if the reader switches child or session, every bridge operation rejects the
change and a fresh bridge must be created for the new identity.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Optional

try:  # Prefer a package import, but tolerate loading this file standalone.
    from .reading_journal import ReadingJournal
    from ..planner.source import (
        InvalidReadingSourceError,
        ReadingSourceCandidate,
        ReadingSourceChoice,
        ReadingSourceKind,
    )
except ImportError:  # pragma: no cover - used only for standalone loading
    from reading_journal import ReadingJournal  # type: ignore[no-redef]
    try:
        from device.reader.planner.source import (  # type: ignore[no-redef]
            InvalidReadingSourceError,
            ReadingSourceCandidate,
            ReadingSourceChoice,
            ReadingSourceKind,
        )
    except ImportError:
        from planner.source import (  # type: ignore[no-redef]
            InvalidReadingSourceError,
            ReadingSourceCandidate,
            ReadingSourceChoice,
            ReadingSourceKind,
        )

__all__ = [
    "DEFAULT_PROGRESS_INTERVAL_MS",
    "ReaderBridge",
    "ReaderBridgeError",
    "ReaderBridgeIdentityError",
    "ReaderBridgeSourceError",
    "ReaderBridgeStateError",
]

DEFAULT_PROGRESS_INTERVAL_MS = 30_000

_MISSING = object()


class ReaderBridgeError(RuntimeError):
    """Base error for :class:`ReaderBridge` lifecycle and safety failures."""


class ReaderBridgeStateError(ReaderBridgeError):
    """An operation was attempted in an invalid bridge lifecycle state."""


class ReaderBridgeIdentityError(ReaderBridgeError, ValueError):
    """The reader's child or session changed after the bridge was bound."""


class ReaderBridgeSourceError(ReaderBridgeError, ValueError, TypeError):
    """A reading-source choice is invalid or was changed for a pinned session."""


# Backwards-compatible public aliases.
BridgeError = ReaderBridgeError
BridgeStateError = ReaderBridgeStateError
BridgeIdentityError = ReaderBridgeIdentityError


def _require_nonempty_string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


class ReaderBridge:
    """Compose one ``OfflineReader`` session with one ``ReadingJournal``.

    Parameters mirror the wire protocol: ``profile_id``, ``pack_id`` and the
    optional, mutually exclusive ``assignment_id``/``family_delivery_id`` are
    written into the initial ``started`` event.
    ``progress_interval_ms`` controls how much cumulative effective playback
    time must elapse between periodic progress events (segment changes and
    pauses flush earlier when progress actually changed).
    """

    def __init__(
        self,
        reader: Any,
        journal: Any,
        *,
        profile_id: str,
        pack_id: str,
        assignment_id: Optional[str] = None,
        family_delivery_id: Optional[str] = None,
        local_grant_id: Optional[str] = None,
        progress_interval_ms: int = DEFAULT_PROGRESS_INTERVAL_MS,
    ) -> None:
        if reader is None:
            raise TypeError("reader is required")
        if journal is None:
            raise TypeError("journal is required")
        for method_name in ("step", "pause", "resume", "finish"):
            if not callable(getattr(reader, method_name, None)):
                raise TypeError(f"reader must provide {method_name}()")
        for method_name in (
            "record_child_question",
        ):
            if not callable(getattr(reader, method_name, None)):
                raise TypeError(f"reader must provide {method_name}()")
        for method_name in ("started", "progress", "question", "ended"):
            if not callable(getattr(journal, method_name, None)):
                raise TypeError(f"journal must provide {method_name}()")
        # Coverage is emitted only when the journal supports it, so legacy
        # journal-compatible stubs keep working unchanged.
        self._journal_supports_coverage = callable(
            getattr(journal, "coverage", None)
        )

        if (
            isinstance(progress_interval_ms, bool)
            or not isinstance(progress_interval_ms, int)
            or progress_interval_ms < 0
        ):
            raise ValueError(
                "progress_interval_ms must be a non-negative integer"
            )

        if assignment_id is not None and family_delivery_id is not None:
            raise ValueError(
                "assignment_id and family_delivery_id are mutually exclusive"
            )

        self._reader = reader
        self._journal: ReadingJournal = journal
        self._profile_id = _require_nonempty_string(profile_id, "profile_id")
        self._pack_id = _require_nonempty_string(pack_id, "pack_id")
        if assignment_id is not None:
            assignment_id = _require_nonempty_string(
                assignment_id, "assignment_id"
            )
        if family_delivery_id is not None:
            family_delivery_id = _require_nonempty_string(
                family_delivery_id, "family_delivery_id"
            )
        self._assignment_id = assignment_id
        self._family_delivery_id = family_delivery_id
        self._local_grant_id = (_require_nonempty_string(local_grant_id, "local_grant_id")
                                if local_grant_id is not None else None)
        self._progress_interval_ms = progress_interval_ms

        # Bind the bridge to exactly one reader child/session identity.
        self._child_id = _require_nonempty_string(
            getattr(reader, "child_id", None), "reader.child_id"
        )
        self._session_id = _require_nonempty_string(
            getattr(reader, "session_id", None), "reader.session_id"
        )
        self._session_object = getattr(reader, "session", None)
        self._source_choice = self._make_source_choice()

        self._started = False
        self._start_choice_resolved = False
        self._started_event: Optional[dict[str, Any]] = None
        self._ended_written = False
        self._ended_event: Optional[dict[str, Any]] = None
        self._reader_finished = False
        self._finish_complete = False

        # Last successfully journaled progress snapshot as
        # (segment_id, offset_ms, effective_ms).
        self._last_progress: Optional[tuple[str, int, int]] = None
        # A progress snapshot that could not be journaled yet, so it is not
        # silently lost.  A later successful cumulative snapshot supersedes it.
        self._pending_progress: Optional[tuple[str, int, int]] = None

        # Segment-relative coverage intervals already committed to the journal
        # as merged integer-ms unions.  Uncovered deltas from reader facts are
        # emitted in batches on progress flushes; failed writes stay pending.
        self._journaled_coverage: dict[str, list[tuple[int, int]]] = {}
        self._coverage_needs_retry = False

        # Child-question event ids are deduplicated locally; reader facts are
        # also updated through reader.record_child_question().  Ids whose
        # question write failed remain pending until retried.
        self._journaled_question_ids: set[str] = set()
        self._pending_question_ids: list[str] = []

    # ------------------------------------------------------------------
    # Read-only inspection
    # ------------------------------------------------------------------
    @property
    def reader(self) -> Any:
        return self._reader

    @property
    def journal(self) -> Any:
        return self._journal

    @property
    def child_id(self) -> str:
        return self._child_id

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def profile_id(self) -> str:
        return self._profile_id

    @property
    def pack_id(self) -> str:
        return self._pack_id

    @property
    def assignment_id(self) -> Optional[str]:
        return self._assignment_id

    @property
    def family_delivery_id(self) -> Optional[str]:
        return self._family_delivery_id

    @property
    def source_choice(self) -> Optional[ReadingSourceChoice]:
        return self._source_choice

    @property
    def progress_interval_ms(self) -> int:
        return self._progress_interval_ms

    def _make_source_choice(self) -> Optional[ReadingSourceChoice]:
        try:
            if self._assignment_id is not None:
                return ReadingSourceChoice.class_assignment(
                    self._child_id,
                    self._profile_id,
                    self._pack_id,
                    self._assignment_id,
                )
            if self._family_delivery_id is not None:
                return ReadingSourceChoice.family_delivery(
                    self._child_id,
                    self._profile_id,
                    self._pack_id,
                    self._family_delivery_id,
                )
            return ReadingSourceChoice.free(
                self._child_id, self._profile_id, self._pack_id
            )
        except InvalidReadingSourceError:
            # Preserve existing behavior for legacy identifiers that are
            # rejected by the journal rather than by the bridge constructor.
            return None

    # ------------------------------------------------------------------
    # Public construction from an immutable reading-source choice
    # ------------------------------------------------------------------
    @classmethod
    def from_source_choice(
        cls,
        reader: Any,
        journal: Any,
        source_choice: Any,
        *,
        progress_interval_ms: int = DEFAULT_PROGRESS_INTERVAL_MS,
    ) -> "ReaderBridge":
        """Create a bridge whose reading source is pinned for the session."""
        if isinstance(source_choice, ReadingSourceCandidate):
            choice = ReadingSourceChoice.from_candidate(source_choice)
        elif isinstance(source_choice, ReadingSourceChoice):
            choice = source_choice
        else:
            raise ReaderBridgeSourceError(
                "source_choice must be a ReadingSourceChoice or "
                "ReadingSourceCandidate"
            )
        try:
            reader_child_id = getattr(reader, "child_id")
        except Exception:
            reader_child_id = None
        if choice.scope.child_id != reader_child_id:
            raise ReaderBridgeSourceError(
                "source choice child_id does not match the reader child"
            )
        return cls(
            reader,
            journal,
            profile_id=choice.scope.profile_id,
            pack_id=choice.scope.pack_id,
            assignment_id=choice.assignment_id,
            family_delivery_id=choice.family_delivery_id,
            progress_interval_ms=progress_interval_ms,
        )

    @property
    def is_started(self) -> bool:
        return self._started

    @property
    def started(self) -> bool:
        return self._started

    @property
    def is_finished(self) -> bool:
        return self._finish_complete

    @property
    def finished(self) -> bool:
        return self._finish_complete

    @property
    def started_event(self) -> Optional[dict[str, Any]]:
        return dict(self._started_event) if self._started_event is not None else None

    @property
    def ended_event(self) -> Optional[dict[str, Any]]:
        return dict(self._ended_event) if self._ended_event is not None else None

    # ------------------------------------------------------------------
    # Identity and state guards
    # ------------------------------------------------------------------
    def _check_identity(self) -> None:
        try:
            child_id = getattr(self._reader, "child_id")
            session_id = getattr(self._reader, "session_id")
            session_object = getattr(self._reader, "session", None)
        except Exception as exc:
            raise ReaderBridgeIdentityError(
                "reader identity is no longer readable; create a new bridge "
                "for a new reading identity"
            ) from exc
        if (
            child_id != self._child_id
            or session_id != self._session_id
            or (
                self._session_object is not None
                and session_object is not self._session_object
            )
        ):
            raise ReaderBridgeIdentityError(
                "reader child or session changed; create a new ReaderBridge "
                "for the new identity"
            )

    def _require_started(self, action: str) -> None:
        self._check_identity()
        if not self._started:
            raise ReaderBridgeStateError(
                f"cannot {action} before start() has journaled started"
            )
        if not self._start_choice_resolved:
            raise ReaderBridgeStateError(
                f"cannot {action} before start() has resolved the reading choice"
            )
        if self._ended_written or self._finish_complete:
            raise ReaderBridgeStateError(
                f"cannot {action} after the reading session has finished"
            )

    def _require_not_finished(self, action: str) -> None:
        if self._ended_written or self._finish_complete:
            raise ReaderBridgeStateError(
                f"cannot {action} after the reading session has finished"
            )

    # ------------------------------------------------------------------
    # Reader observation helpers
    # ------------------------------------------------------------------
    def _question_active(self) -> bool:
        for name in (
            "is_question_active",
            "question_active",
            "has_active_question",
            "awaiting_question",
        ):
            try:
                value = getattr(self._reader, name, False)
            except Exception:
                continue
            if callable(value):
                try:
                    value = value()
                except Exception:
                    continue
            if bool(value):
                return True
        return False

    def _reader_is_paused(self) -> bool:
        try:
            return bool(getattr(self._reader, "is_paused", False))
        except Exception:
            return False

    def _reader_is_playing(self) -> bool:
        try:
            value = bool(getattr(self._reader, "is_playing", False))
        except Exception:
            return False
        return value and not self._question_active() and not self._reader_is_paused()

    def _reader_is_exited(self) -> bool:
        try:
            return bool(getattr(self._reader, "is_exited", False))
        except Exception:
            return False

    def _progress_snapshot(self) -> tuple[str, int, int]:
        segment_id = getattr(self._reader, "current_segment_id", None)
        if not isinstance(segment_id, str) or not segment_id.strip():
            raise ReaderBridgeStateError(
                "reader has no active segment to record progress for"
            )
        try:
            offset_ms = getattr(self._reader, "offset_ms")
        except Exception as exc:
            raise ReaderBridgeStateError(
                f"reader offset_ms is unavailable: {exc}"
            ) from exc
        if (
            isinstance(offset_ms, bool)
            or not isinstance(offset_ms, int)
            or offset_ms < 0
        ):
            raise ReaderBridgeStateError(
                "reader offset_ms must be a non-negative integer"
            )

        try:
            facts = getattr(self._reader, "facts")
        except Exception as exc:
            raise ReaderBridgeStateError(
                f"reader facts are unavailable: {exc}"
            ) from exc
        if isinstance(facts, Mapping):
            effective_ms = facts.get("effective_ms")
        else:
            effective_ms = getattr(facts, "effective_ms", None)
        if (
            isinstance(effective_ms, bool)
            or not isinstance(effective_ms, int)
            or effective_ms < 0
        ):
            raise ReaderBridgeStateError(
                "reader facts effective_ms must be a non-negative integer"
            )
        return segment_id, offset_ms, effective_ms

    # ------------------------------------------------------------------
    # Coverage observation and coalescing
    # ------------------------------------------------------------------
    @staticmethod
    def _merge_coverage_intervals(
        intervals: Iterable[tuple[int, int]],
    ) -> list[tuple[int, int]]:
        ordered = sorted(intervals)
        merged: list[tuple[int, int]] = []
        for start_ms, end_ms in ordered:
            if merged and start_ms <= merged[-1][1]:
                if end_ms > merged[-1][1]:
                    merged[-1] = (merged[-1][0], end_ms)
            else:
                merged.append((start_ms, end_ms))
        return merged

    @staticmethod
    def _uncovered_coverage(
        current: list[tuple[int, int]],
        emitted: list[tuple[int, int]],
    ) -> list[tuple[int, int]]:
        """Return intervals in ``current`` not already present in ``emitted``."""
        result: list[tuple[int, int]] = []
        for start_ms, end_ms in current:
            cursor = start_ms
            for emitted_start, emitted_end in emitted:
                if emitted_end <= cursor:
                    continue
                if emitted_start >= end_ms:
                    break
                if emitted_start > cursor:
                    result.append((cursor, min(emitted_start, end_ms)))
                if emitted_end > cursor:
                    cursor = emitted_end
                if cursor >= end_ms:
                    break
            if cursor < end_ms:
                result.append((cursor, end_ms))
        return result

    def _coverage_snapshot(self) -> dict[str, list[tuple[int, int]]]:
        """Read and normalize conservative coverage unions from the reader."""
        reader = self._reader
        value: Any = None
        found = False
        for name in (
            "coverage_intervals",
            "coverage",
            "reading_coverage",
            "covered_intervals",
            "segment_coverage",
        ):
            try:
                candidate = getattr(reader, name)
            except Exception:
                continue
            if candidate is not None:
                value = candidate
                found = True
                break
        if not found:
            try:
                facts = getattr(reader, "facts", None)
            except Exception:
                facts = None
            if isinstance(facts, Mapping):
                for key in (
                    "coverage",
                    "coverage_intervals",
                    "covered_intervals",
                ):
                    if key in facts:
                        value = facts[key]
                        found = True
                        break
        if not found or value is None:
            return {}
        if callable(value):
            try:
                value = value()
            except Exception as exc:
                raise ReaderBridgeStateError(
                    f"reader coverage is unavailable: {exc}"
                ) from exc
        if not isinstance(value, Mapping):
            raise ReaderBridgeStateError(
                "reader coverage must be a mapping of segment intervals"
            )

        normalized: dict[str, list[tuple[int, int]]] = {}
        for segment_id, raw_intervals in value.items():
            if not isinstance(segment_id, str) or not segment_id.strip():
                raise ReaderBridgeStateError(
                    "reader coverage segment_id must be a non-empty string"
                )
            if isinstance(
                raw_intervals, (str, bytes, bytearray, Mapping)
            ) or not isinstance(raw_intervals, Iterable):
                raise ReaderBridgeStateError(
                    "reader coverage intervals must be an iterable"
                )
            converted: list[tuple[int, int]] = []
            for item in raw_intervals:
                if isinstance(item, Mapping):
                    start_ms = item.get("start_ms")
                    end_ms = item.get("end_ms")
                else:
                    try:
                        start_ms, end_ms = item
                    except (TypeError, ValueError) as exc:
                        raise ReaderBridgeStateError(
                            "reader coverage interval must be (start, end)"
                        ) from exc
                if (
                    isinstance(start_ms, bool)
                    or not isinstance(start_ms, int)
                    or isinstance(end_ms, bool)
                    or not isinstance(end_ms, int)
                ):
                    raise ReaderBridgeStateError(
                        "reader coverage endpoints must be integers"
                    )
                if start_ms < 0 or end_ms <= start_ms:
                    raise ReaderBridgeStateError(
                        "reader coverage interval must satisfy "
                        "0 <= start_ms < end_ms"
                    )
                converted.append((start_ms, end_ms))
            if converted:
                normalized[segment_id] = self._merge_coverage_intervals(
                    converted
                )
        return normalized

    def _record_journaled_coverage(
        self, segment_id: str, interval: tuple[int, int]
    ) -> None:
        existing = self._journaled_coverage.get(segment_id, [])
        self._journaled_coverage[segment_id] = self._merge_coverage_intervals(
            [*existing, interval]
        )

    def _coverage_changed(self) -> bool:
        if not self._journal_supports_coverage:
            return False
        current = self._coverage_snapshot()
        for segment_id, intervals in current.items():
            emitted = self._journaled_coverage.get(segment_id, [])
            if self._uncovered_coverage(intervals, emitted):
                return True
        return False

    def _flush_coverage(self) -> list[dict[str, Any]]:
        """Journal uncovered coverage deltas, safely retryable on failure."""
        if not self._journal_supports_coverage:
            return []
        current = self._coverage_snapshot()
        events: list[dict[str, Any]] = []
        for segment_id, intervals in current.items():
            emitted = self._journaled_coverage.get(segment_id, [])
            for start_ms, end_ms in self._uncovered_coverage(
                intervals, emitted
            ):
                try:
                    event = self._journal.coverage(
                        self._session_id,
                        segment_id,
                        start_ms,
                        end_ms,
                    )
                except BaseException:
                    self._coverage_needs_retry = True
                    raise
                self._record_journaled_coverage(
                    segment_id, (start_ms, end_ms)
                )
                events.append(event)
        self._coverage_needs_retry = False
        return events

    # ------------------------------------------------------------------
    # Journal writes (explicit failure propagation)
    # ------------------------------------------------------------------
    def _write_progress(self, snapshot: tuple[str, int, int]) -> dict[str, Any]:
        segment_id, offset_ms, effective_ms = snapshot
        try:
            event = self._journal.progress(
                self._session_id, segment_id, offset_ms, effective_ms
            )
        except BaseException:
            # Keep the exact snapshot so a retry cannot silently lose it.
            self._pending_progress = snapshot
            raise
        self._pending_progress = None
        self._last_progress = snapshot
        return event

    def _flush_playback(
        self,
        snapshot: tuple[str, int, int],
        *,
        progress_needed: bool,
    ) -> None:
        """Flush coverage deltas then progress, keeping failures retryable."""
        if self._journal_supports_coverage:
            try:
                self._flush_coverage()
            except BaseException:
                if progress_needed:
                    self._pending_progress = snapshot
                raise
        if progress_needed:
            self._write_progress(snapshot)

    def _progress_changed(self, snapshot: tuple[str, int, int]) -> bool:
        return self._last_progress is None or snapshot != self._last_progress

    def _flush_progress_if_changed(self) -> None:
        snapshot = self._progress_snapshot()
        progress_needed = (
            self._pending_progress is not None
            or self._progress_changed(snapshot)
        )
        self._flush_playback(snapshot, progress_needed=progress_needed)

    def _flush_pending_question(self, event_id: Optional[str] = None) -> None:
        if event_id is None:
            if not self._pending_question_ids:
                return
            event_id = self._pending_question_ids[0]
        try:
            self._journal.question(self._session_id)
        except BaseException:
            if event_id not in self._pending_question_ids:
                self._pending_question_ids.append(event_id)
            raise
        if event_id in self._pending_question_ids:
            self._pending_question_ids.remove(event_id)
        self._journaled_question_ids.add(event_id)

    # ------------------------------------------------------------------
    # Start
    # ------------------------------------------------------------------
    def _resolve_start_choice(self, choice: object) -> None:
        try:
            awaiting = bool(getattr(self._reader, "awaiting_choice", False))
        except Exception:
            awaiting = False
        if not awaiting:
            return

        if choice is None:
            try:
                can_continue = bool(getattr(self._reader, "can_continue", False))
            except Exception:
                can_continue = False
            token: object = "continue" if can_continue else "start_over"
        else:
            token = choice

        choose = getattr(self._reader, "choose", None)
        if callable(choose):
            choose(token)
            return
        if not isinstance(token, str):
            raise TypeError("choice must be a string")
        normalized = token.strip().lower().replace("-", "_").replace(" ", "_")
        if normalized in ("continue", "continue_reading", "resume"):
            self._reader.continue_reading()
        elif normalized in (
            "start_over",
            "startover",
            "start over",
            "restart",
        ):
            self._reader.start_over()
        else:
            raise ValueError(f"unknown reading choice: {choice!r}")

    def _reject_source_choice_as_resume_choice(self, choice: object) -> None:
        if isinstance(
            choice,
            (
                ReadingSourceChoice,
                ReadingSourceCandidate,
                ReadingSourceKind,
            ),
        ):
            raise ReaderBridgeSourceError(
                "the reading source is pinned for this session and cannot be "
                "changed through start()"
            )
        if isinstance(choice, Mapping) and any(
            key in ("kind", "family_delivery_id", "assignment_id")
            for key in choice
        ):
            raise ReaderBridgeSourceError(
                "the reading source is pinned for this session and cannot be "
                "changed through start()"
            )

    def start(self, choice: object = None) -> bool:
        """Resolve any resume choice and journal ``started`` once.

        Choice resolution happens before the journal write and emits no audio.
        If the journal rejects or fails the write, the bridge stays unstarted
        and no audio has been emitted; ``start`` may be retried.  The reading
        source is pinned at construction and cannot be switched here.
        """
        self._check_identity()
        self._require_not_finished("start")
        self._reject_source_choice_as_resume_choice(choice)
        if self._started:
            if not self._start_choice_resolved:
                # The started event already committed; only the choice
                # resolution failed on the previous attempt, so retry that
                # without writing started a second time.
                self._resolve_start_choice(choice)
                self._check_identity()
                self._last_progress = self._progress_snapshot()
                self._pending_progress = None
                self._start_choice_resolved = True
                return True
            # ``started`` is emitted exactly once per bridge/session.
            return False

        # Journal ``started`` before touching reader choice/navigation state.
        # If the journal write fails, no reader state changed and no audio
        # can have been emitted, so a later start() can retry cleanly.
        if self._local_grant_id is not None:
            event = self._journal.started(self._profile_id, self._session_id, self._pack_id,
                self._assignment_id, family_delivery_id=self._family_delivery_id,
                local_grant_id=self._local_grant_id)
        elif self._family_delivery_id is None:
            # Preserve the legacy four-argument call for journals/stubs that
            # only support assignment and free reading sources.
            event = self._journal.started(
                self._profile_id,
                self._session_id,
                self._pack_id,
                self._assignment_id,
            )
        else:
            event = self._journal.started(
                self._profile_id,
                self._session_id,
                self._pack_id,
                None,
                family_delivery_id=self._family_delivery_id,
            )
        self._started = True
        self._started_event = dict(event) if isinstance(event, Mapping) else event
        self._resolve_start_choice(choice)
        self._check_identity()
        self._last_progress = self._progress_snapshot()
        self._pending_progress = None
        self._start_choice_resolved = True
        return True

    # ------------------------------------------------------------------
    # Playback and progress
    # ------------------------------------------------------------------
    def step(self) -> int:
        """Delegate ``reader.step`` and journal cumulative progress.

        Progress is written when the configured effective-time interval has
        elapsed or when the active segment changes.  No progress is written
        when the step produced no output or while paused/during a question.
        A previously failed progress write is retried before more audio is
        emitted when the reader is actively playing.
        """
        self._require_started("step")

        coverage_retry = (
            self._journal_supports_coverage and self._coverage_needs_retry
        )
        if (
            (self._pending_progress is not None or coverage_retry)
            and self._reader_is_playing()
            and not self._question_active()
        ):
            if coverage_retry:
                self._flush_coverage()
            if self._pending_progress is not None:
                self._write_progress(self._pending_progress)

        emitted = self._reader.step()
        if emitted <= 0:
            return emitted
        if self._question_active() or self._reader_is_paused():
            return emitted

        self._check_identity()
        snapshot = self._progress_snapshot()
        assert self._last_progress is not None
        segment_changed = snapshot[0] != self._last_progress[0]
        effective_elapsed = snapshot[2] - self._last_progress[2]
        interval_reached = effective_elapsed >= self._progress_interval_ms
        coverage_retry = (
            self._journal_supports_coverage and self._coverage_needs_retry
        )
        if (
            segment_changed
            or interval_reached
            or self._pending_progress is not None
            or coverage_retry
        ):
            progress_needed = (
                segment_changed
                or interval_reached
                or self._pending_progress is not None
            )
            self._flush_playback(snapshot, progress_needed=progress_needed)
        return emitted

    def pause(self) -> bool:
        """Delegate ``reader.pause`` and flush changed progress/coverage."""
        self._require_started("pause")
        result = self._reader.pause()
        if not self._question_active():
            coverage_retry = (
                self._journal_supports_coverage and self._coverage_needs_retry
            )
            coverage_changed = self._coverage_changed()
            if (
                self._pending_progress is not None
                or coverage_retry
                or coverage_changed
                or self._progress_changed(self._progress_snapshot())
            ):
                self._flush_progress_if_changed()
        return result

    def resume(self) -> bool:
        """Delegate ``reader.resume``; retry pending progress/coverage."""
        self._require_started("resume")
        result = self._reader.resume()
        if result and not self._question_active() and not self._reader_is_paused():
            if self._journal_supports_coverage and self._coverage_needs_retry:
                self._flush_coverage()
            if self._pending_progress is not None:
                self._write_progress(self._pending_progress)
        return result

    # ------------------------------------------------------------------
    # Questions
    # ------------------------------------------------------------------
    def record_child_question(self, event_id: str) -> bool:
        """Record one child question in reader facts and journal it once.

        The identifier is deduplicated locally (and reader facts deduplicate
        their own set), so repeated calls or retries after a failed journal
        write emit at most one ``question`` marker for that id.  No question
        text is accepted, stored, or sent.
        """
        self._require_started("record a question")
        valid_id = _require_nonempty_string(event_id, "event_id")
        if valid_id in self._journaled_question_ids:
            return False

        # Record in reader facts first; this is idempotent for repeated ids
        # and validates the id before any journal write.
        self._reader.record_child_question(valid_id)
        # Queue before writing so a journal failure can never lose this id.
        if valid_id not in self._pending_question_ids:
            self._pending_question_ids.append(valid_id)
        for pending_id in list(self._pending_question_ids):
            self._flush_pending_question(pending_id)
        return True

    # ------------------------------------------------------------------
    # Finish
    # ------------------------------------------------------------------
    def finish(self) -> bool:
        """Journal final ``ended`` and call ``reader.finish``, safely retryable.

        The final ``ended`` event is written at most once.  If ``ended`` fails,
        no reader finish is attempted and a retry writes it.  If
        ``reader.finish`` fails after ``ended`` was written, a retry only
        retries the reader finish and never emits ``ended`` a second time.
        """
        self._check_identity()
        if not self._started:
            raise ReaderBridgeStateError(
                "cannot finish before start() has journaled started"
            )
        if not self._start_choice_resolved:
            raise ReaderBridgeStateError(
                "cannot finish before start() has resolved the reading choice"
            )
        if self._finish_complete:
            return False

        if not self._ended_written:
            # Pending question markers and all remaining coverage must precede
            # the terminal event.
            while self._pending_question_ids:
                self._flush_pending_question()
            snapshot = self._progress_snapshot()
            if self._journal_supports_coverage:
                self._flush_coverage()
            event = self._journal.ended(
                self._session_id,
                snapshot[0],
                snapshot[1],
                snapshot[2],
            )
            self._ended_written = True
            self._ended_event = (
                dict(event) if isinstance(event, Mapping) else event
            )
            self._pending_progress = None
            self._last_progress = snapshot

        if not self._reader_finished:
            result = self._reader.finish()
            if result or self._reader_is_exited():
                self._reader_finished = True
            else:
                raise ReaderBridgeStateError(
                    "reader.finish() did not finish the reading session"
                )

        self._finish_complete = True
        return True

    def __repr__(self) -> str:
        return (
            f"ReaderBridge(child_id={self._child_id!r}, "
            f"session_id={self._session_id!r}, "
            f"profile_id={self._profile_id!r}, "
            f"pack_id={self._pack_id!r}, "
            f"started={self._started!r}, "
            f"finished={self._finish_complete!r})"
        )
