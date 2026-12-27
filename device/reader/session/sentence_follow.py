"""Sentence-follow practice over sentence-aligned reader segments."""

from dataclasses import dataclass
from difflib import SequenceMatcher
import math
import re
import time

from contracts.reader_context import source_sentences
from ..dialogue.question_flow import QuestionFlowStateError, _assert_state_unchanged, _capture_reader_state


def _spoken_text(text):
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE).casefold()


@dataclass(frozen=True)
class FollowPrompt:
    generation: int
    segment_id: str
    text: str
    deadline: float


class SentenceFollow:
    """Drive one sentence, then wait for a response, skip, or timeout.

    Reader operations and callbacks must be serialized on the reading thread.
    A prompt token prevents late recognition results from advancing a new turn.
    """

    def __init__(self, reader, *, timeout=8.0, clock=time.monotonic):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 60:
            raise ValueError("timeout must be between 1 and 60 seconds")
        segments = reader.manifest.get("segments", [])
        if not segments or any(len(source_sentences(s["text"])) != 1 for s in segments):
            raise ValueError("follow mode requires one sentence per audio segment")
        self.reader, self.timeout, self.clock = reader, timeout, clock
        self.text = {s["segmentId"]: s["text"] for s in segments}
        self.prompt = None
        self.generation = 0
        self.advance_pending = False
        self.finished = False
        self.demonstrating = False
        self.feedback = None
        self._snapshot = _capture_reader_state(reader)

    def _current(self):
        try:
            _assert_state_unchanged(self.reader, self._snapshot)
        except QuestionFlowStateError:
            self.cancel()
            return False
        return True

    def step(self):
        if self.finished or not self._current():
            return 0
        self.poll()
        if self.prompt is not None:
            return 0
        if self.advance_pending:
            self.advance_pending = False
            if not self.reader.go_next():
                self.finished = True
                return 0
            self._snapshot = _capture_reader_state(self.reader)
        emitted = self.reader.step(fact_mode="demo") if self.demonstrating else self.reader.step()
        if self.reader.is_finished:
            self.demonstrating = False
            self.feedback = None
            sid = self.reader.current_segment_id
            self.generation += 1
            self.prompt = FollowPrompt(self.generation, sid, self.text[sid], self.clock() + self.timeout)
        return emitted

    def _complete(self):
        self.prompt = None
        self.advance_pending = True

    def submit(self, prompt, transcript, *, confidence=None, capture_ok=True, location_stable=True):
        """Return matched, retry, or stale. A weak match leaves the prompt open."""
        if not self._current() or prompt is not self.prompt or prompt is None:
            return "stale"
        if self.clock() >= prompt.deadline:
            self._complete()
            return "timeout"
        if not capture_ok:
            self.feedback = "capture_unavailable"
            return "retry"
        if not location_stable:
            self.feedback = "location_uncertain"
            return "retry"
        if (isinstance(confidence, bool)
                or not isinstance(confidence, (int, float)) or not math.isfinite(confidence)
                or not 0.65 <= confidence <= 1):
            self.feedback = "recognition_uncertain"
            return "retry"
        expected, actual = _spoken_text(prompt.text), _spoken_text(transcript) if isinstance(transcript, str) else ""
        if not actual or SequenceMatcher(None, expected, actual, autojunk=False).ratio() < 0.8:
            self.feedback = "try_again"
            return "retry"
        self.feedback = None
        self._complete()
        return "matched"

    def replay(self, prompt):
        """Replay a sentence as a demonstration, keeping the follow turn open."""
        if not self._current() or prompt is not self.prompt or prompt is None:
            return False
        if not self.reader.replay_current_segment():
            return False
        self.generation += 1
        self.prompt = None
        self.feedback = None
        self.demonstrating = True
        return True

    def submit_text(self, prompt, transcript):
        """Advance on exact normalized text only, without a pronunciation score."""
        if not self._current() or prompt is not self.prompt or prompt is None:
            return "stale"
        if self.clock() >= prompt.deadline:
            self._complete()
            return "timeout"
        expected = _spoken_text(prompt.text)
        actual = _spoken_text(transcript) if isinstance(transcript, str) else ""
        if not expected or actual != expected:
            self.feedback = "try_again"
            return "retry"
        self.feedback = "text_match_only"
        self._complete()
        return "matched_text"

    def skip(self, prompt):
        if not self._current() or prompt is not self.prompt or prompt is None:
            return False
        self._complete()
        return True

    def poll(self):
        if self._current() and self.prompt is not None and self.clock() >= self.prompt.deadline:
            self._complete()
            return True
        return False

    def cancel(self):
        self.generation += 1
        self.prompt = None
        self.advance_pending = False
        self.finished = True
