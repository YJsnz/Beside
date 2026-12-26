"""R04-06: gate asynchronous answers and drop stale results.

The gate issues opaque tokens for answers started in the current child, book,
edition, session, and monotonically increasing question round.  Changing any
of that context invalidates every outstanding token permanently; returning to
an earlier identity never revives an old token.

Synchronous and concurrency contract
------------------------------------
* Every public method is synchronous.  No method starts a thread or returns an
  awaitable, and injected callbacks run synchronously on the caller's thread.
* A single reentrant lock serializes operations.  ``deliver`` verifies the
  token, consumes it, and invokes the playback callback inside one critical
  section.  Consequently a context change, cancellation, or new question
  cannot occur between verification and playback.
* Callbacks may reenter this gate from the same thread (for example, playback
  may invalidate another token).  A callback must not block waiting for a
  different thread that needs to enter this gate, because that would deadlock.
* ``cancel`` removes the token before calling the optional cancellation
  callback.  A failing callback propagates its exception, and the token stays
  permanently invalid.
* Stale, cancelled, or duplicate deliveries return ``False`` without invoking
  playback.  Playback is invoked at most once per token; if an optional
  ``result_id`` is supplied, it is also invoked at most once per gate lifetime
  for that result id.  A failing playback callback propagates its exception
  and still leaves the token/result consumed.
"""

from __future__ import annotations

from dataclasses import dataclass
from secrets import token_urlsafe
import threading
from typing import Any, Callable, Dict, Hashable, Optional, Set, Union


Playback = Callable[[Any], None]
CancelCallback = Callable[[], None]
AnswerToken = str

_UNSET = object()


class NoActiveSessionError(RuntimeError):
    """Raised when an answer is started after the session was exited."""


@dataclass(frozen=True)
class _Binding:
    child_id: Any
    book_id: Any
    edition: Any
    session_id: Any
    round: int
    generation: int


class AnswerGate:
    """Synchronous, thread-safe gate for device answer playback."""

    def __init__(
        self,
        child_id: Any,
        book_id: Any,
        edition: Any,
        session_id: Any,
        *,
        round: int = 0,
    ) -> None:
        if isinstance(round, bool) or not isinstance(round, int) or round < 0:
            raise ValueError("round must be a non-negative integer")
        self._lock = threading.RLock()
        self._child_id = child_id
        self._book_id = book_id
        self._edition = edition
        self._session_id = session_id
        self._round = round
        self._generation = 0
        self._active: Dict[AnswerToken, _Binding] = {}
        self._played_results: Set[Hashable] = set()

    @property
    def child_id(self) -> Any:
        with self._lock:
            return self._child_id

    @property
    def book_id(self) -> Any:
        with self._lock:
            return self._book_id

    @property
    def edition(self) -> Any:
        with self._lock:
            return self._edition

    @property
    def session_id(self) -> Any:
        with self._lock:
            return self._session_id

    @property
    def round(self) -> int:
        with self._lock:
            return self._round

    def _binding_locked(self) -> _Binding:
        return _Binding(
            child_id=self._child_id,
            book_id=self._book_id,
            edition=self._edition,
            session_id=self._session_id,
            round=self._round,
            generation=self._generation,
        )

    def _invalidate_locked(self) -> None:
        self._generation += 1
        self._active.clear()

    def new_question(self) -> int:
        """Advance the question round and permanently revoke old tokens."""
        with self._lock:
            self._round += 1
            self._invalidate_locked()
            return self._round

    def switch_child(self, child_id: Any) -> None:
        """Change the current child and permanently revoke old tokens."""
        with self._lock:
            self._child_id = child_id
            self._invalidate_locked()

    def switch_book(self, book_id: Any, edition: Any = _UNSET) -> None:
        """Change the current book (and optionally edition), revoking tokens."""
        with self._lock:
            self._book_id = book_id
            if edition is not _UNSET:
                self._edition = edition
            self._invalidate_locked()

    def switch_edition(self, edition: Any) -> None:
        """Change the current edition and permanently revoke old tokens."""
        with self._lock:
            self._edition = edition
            self._invalidate_locked()

    def switch_session(self, session_id: Any) -> None:
        """Enter/change the current session and permanently revoke old tokens."""
        with self._lock:
            self._session_id = session_id
            self._invalidate_locked()

    def exit_session(self) -> None:
        """Exit the current session and permanently revoke old tokens."""
        with self._lock:
            self._session_id = None
            self._invalidate_locked()

    def start_answer(self) -> AnswerToken:
        """Issue an opaque token bound to the current context and round."""
        with self._lock:
            if self._session_id is None:
                raise NoActiveSessionError(
                    "cannot start an answer without an active session"
                )
            token = token_urlsafe(32)
            while token in self._active:
                token = token_urlsafe(32)
            self._active[token] = self._binding_locked()
            return token

    def deliver(
        self,
        token: AnswerToken,
        result: Any,
        playback: Playback,
        *,
        result_id: Optional[Hashable] = None,
    ) -> bool:
        """Verify and consume *token*, then synchronously call *playback*.

        Return ``True`` if playback ran, otherwise ``False`` for a stale,
        cancelled, or duplicate token/result.  Playback exceptions propagate.
        """
        with self._lock:
            binding = self._active.get(token)
            if binding is None:
                return False
            if binding != self._binding_locked():
                self._active.pop(token, None)
                return False
            if result_id is not None:
                try:
                    already_played = result_id in self._played_results
                except TypeError as exc:
                    raise TypeError("result_id must be hashable") from exc
                if already_played:
                    self._active.pop(token, None)
                    return False
            if not callable(playback):
                raise TypeError("playback must be callable")

            # Consume before invoking injected code: even if playback raises,
            # this answer can never be played a second time.
            self._active.pop(token, None)
            if result_id is not None:
                self._played_results.add(result_id)
            playback(result)
            return True

    def cancel(
        self,
        token: AnswerToken,
        cancel_callback: Optional[CancelCallback] = None,
    ) -> bool:
        """Revoke *token* first, then synchronously run an optional callback.

        Returns ``True`` only when this call revoked a live token.  Repeated
        cancellation calls are idempotent and do not rerun the callback.  If
        the callback raises, the token remains revoked and the exception is
        propagated unchanged.
        """
        with self._lock:
            binding = self._active.pop(token, None)
            if binding is None:
                return False
            if cancel_callback is not None:
                if not callable(cancel_callback):
                    raise TypeError("cancel_callback must be callable or None")
                cancel_callback()
            return True


__all__ = ["AnswerGate", "AnswerToken", "NoActiveSessionError"]
