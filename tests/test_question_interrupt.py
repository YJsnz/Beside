"""Tests for device.reader.session.question_interrupt."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from device.reader.session.question_interrupt import (  # noqa: E402
    PlaybackState,
    QuestionInterruptError,
    QuestionInterruptStateMachine,
    QuestionState,
    QuestionStatus,
)


class FakeReadingSession:
    """In-memory reading session; ``advance`` models reading progress."""

    def __init__(self, *, playing=False, paused=False):
        if playing and paused:
            raise ValueError("session cannot be both playing and paused")
        if not playing and not paused:
            raise ValueError("session must be playing or paused")
        self._state = "playing" if playing else "paused"
        self.pause_calls = 0
        self.resume_calls = 0
        self.position = 0

    def is_playing(self):
        return self._state == "playing"

    def is_paused(self):
        return self._state == "paused"

    def pause(self):
        self.pause_calls += 1
        self._state = "paused"

    def resume(self):
        self.resume_calls += 1
        self._state = "playing"

    def advance(self):
        """Simulate reading progress; only meaningful while playing."""
        if self._state == "playing":
            self.position += 1


class FakeRadio:
    def __init__(self):
        self.start_calls = 0
        self.end_calls = 0

    def start(self):
        self.start_calls += 1

    def end(self):
        self.end_calls += 1


class PropertyReadingSession:
    """Reading session exposing ``is_playing``/``is_paused`` as properties."""

    def __init__(self, *, playing=False, paused=False):
        if playing and paused:
            raise ValueError("session cannot be both playing and paused")
        if not playing and not paused:
            raise ValueError("session must be playing or paused")
        self.playing = playing
        self.paused = paused
        self.pause_calls = 0
        self.resume_calls = 0

    @property
    def is_playing(self):
        return self.playing

    @property
    def is_paused(self):
        return self.paused

    def pause(self):
        self.pause_calls += 1
        self.playing = False
        self.paused = True

    def resume(self):
        self.resume_calls += 1
        self.playing = True
        self.paused = False


class QuestionInterruptTests(unittest.TestCase):
    def test_playing_session_pauses_during_listening_and_resumes_with_text(self):
        session = FakeReadingSession(playing=True)
        radio = FakeRadio()
        sm = QuestionInterruptStateMachine(
            session,
            on_radio_start=radio.start,
            on_radio_stop=radio.end,
        )

        started = sm.press_question_key()
        self.assertEqual(started.status, QuestionStatus.LISTENING)
        self.assertEqual(started.attempt_id, 1)
        self.assertEqual(started.original_state, PlaybackState.PLAYING)
        self.assertEqual(sm.state, QuestionState.LISTENING)
        self.assertTrue(sm.is_listening)
        self.assertEqual(session._state, "paused")
        self.assertEqual(session.pause_calls, 1)
        self.assertEqual(session.resume_calls, 0)
        self.assertEqual(session.position, 0)
        self.assertEqual(radio.start_calls, 1)
        self.assertEqual(radio.end_calls, 0)

        # During listening the session remains paused and does not advance.
        session.advance()
        self.assertEqual(session.position, 0)

        result = sm.finish_listening("  what does this word mean?  ")
        self.assertEqual(result.status, QuestionStatus.ANSWER_READY)
        self.assertTrue(result.is_answer_ready)
        self.assertFalse(result.requires_repeat)
        self.assertEqual(result.text, "what does this word mean?")
        self.assertEqual(result.answer_text, "what does this word mean?")
        self.assertEqual(result.attempt_id, 1)
        self.assertEqual(result.original_state, PlaybackState.PLAYING)
        self.assertEqual(sm.state, QuestionState.IDLE)
        self.assertFalse(sm.is_listening)
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(radio.end_calls, 1)

    def test_paused_session_stays_paused_and_restores_paused_state(self):
        session = FakeReadingSession(paused=True)
        radio = FakeRadio()
        sm = QuestionInterruptStateMachine(
            session,
            on_radio_start=radio.start,
            on_radio_stop=radio.end,
        )

        started = sm.press_question_key()
        self.assertEqual(started.status, QuestionStatus.LISTENING)
        self.assertEqual(started.original_state, PlaybackState.PAUSED)
        self.assertEqual(session._state, "paused")
        self.assertEqual(session.pause_calls, 0)
        self.assertEqual(session.resume_calls, 0)
        self.assertEqual(radio.start_calls, 1)

        result = sm.finish_listening("read this sentence again")
        self.assertEqual(result.status, QuestionStatus.ANSWER_READY)
        self.assertEqual(result.text, "read this sentence again")
        self.assertEqual(result.original_state, PlaybackState.PAUSED)
        self.assertEqual(session._state, "paused")
        self.assertEqual(session.pause_calls, 0)
        self.assertEqual(session.resume_calls, 0)
        self.assertEqual(radio.end_calls, 1)
        self.assertEqual(sm.state, QuestionState.IDLE)

    def test_empty_and_invalid_text_restore_state_and_require_repeat(self):
        for original_playing in (True, False):
            for index, value in enumerate((None, "", "   ", "\n\t", 123)):
                with self.subTest(original_playing=original_playing, value=value):
                    session = FakeReadingSession(
                        playing=original_playing,
                        paused=not original_playing,
                    )
                    radio = FakeRadio()
                    sm = QuestionInterruptStateMachine(
                        session,
                        on_radio_start=radio.start,
                        on_radio_stop=radio.end,
                    )
                    started = sm.press_question_key()
                    self.assertEqual(started.attempt_id, 1)

                    result = sm.finish_listening(value)
                    self.assertEqual(result.status, QuestionStatus.REPEAT_REQUIRED)
                    self.assertTrue(result.requires_repeat)
                    self.assertFalse(result.is_answer_ready)
                    self.assertIsNone(result.text)
                    self.assertIsNone(result.answer_text)
                    if original_playing:
                        self.assertEqual(session._state, "playing")
                        self.assertEqual(session.resume_calls, 1)
                        self.assertEqual(session.pause_calls, 1)
                    else:
                        self.assertEqual(session._state, "paused")
                        self.assertEqual(session.resume_calls, 0)
                        self.assertEqual(session.pause_calls, 0)
                    self.assertEqual(radio.end_calls, 1)
                    self.assertEqual(sm.state, QuestionState.IDLE)

    def test_radio_failure_restores_state_and_propagates_original_exception(self):
        for original_playing in (True, False):
            with self.subTest(original_playing=original_playing):
                session = FakeReadingSession(
                    playing=original_playing,
                    paused=not original_playing,
                )
                radio = FakeRadio()
                sm = QuestionInterruptStateMachine(
                    session,
                    on_radio_start=radio.start,
                    on_radio_stop=radio.end,
                )
                started = sm.press_question_key()
                self.assertEqual(started.status, QuestionStatus.LISTENING)

                failure = RuntimeError("microphone stream broke")
                with self.assertRaises(RuntimeError) as caught:
                    sm.fail_listening(failure)
                self.assertIs(caught.exception, failure)

                if original_playing:
                    self.assertEqual(session._state, "playing")
                    self.assertEqual(session.resume_calls, 1)
                else:
                    self.assertEqual(session._state, "paused")
                    self.assertEqual(session.resume_calls, 0)
                self.assertEqual(session.pause_calls, 1 if original_playing else 0)
                self.assertEqual(radio.end_calls, 1)
                self.assertEqual(sm.state, QuestionState.IDLE)
                self.assertFalse(sm.is_listening)

                # A late result after the failure is ignored.
                late = sm.finish_listening("too late")
                self.assertEqual(late.status, QuestionStatus.IGNORED)
                if original_playing:
                    self.assertEqual(session.resume_calls, 1)
                self.assertEqual(radio.end_calls, 1)

    def test_failure_still_restores_and_propagates_when_stop_callback_raises(self):
        session = FakeReadingSession(playing=True)

        def broken_stop():
            raise ValueError("radio stop failed")

        sm = QuestionInterruptStateMachine(
            session,
            on_radio_stop=broken_stop,
        )
        sm.press_question_key()

        failure = OSError("mic unplugged")
        with self.assertRaises(OSError) as caught:
            sm.fail_listening(failure)
        self.assertIs(caught.exception, failure)
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(sm.state, QuestionState.IDLE)

    def test_start_callback_failure_restores_original_state_and_propagates(self):
        session = FakeReadingSession(playing=True)

        def broken_start():
            raise ConnectionError("radio unavailable")

        sm = QuestionInterruptStateMachine(
            session,
            on_radio_start=broken_start,
        )
        with self.assertRaises(ConnectionError):
            sm.press_question_key()

        self.assertEqual(sm.state, QuestionState.IDLE)
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.pause_calls, 1)
        self.assertEqual(session.resume_calls, 1)

        # No stale attempt remains: a late result must not restore again.
        late = sm.finish_listening("late")
        self.assertEqual(late.status, QuestionStatus.IGNORED)
        self.assertEqual(session.resume_calls, 1)

    def test_end_callback_failure_still_restores_and_propagates(self):
        session = FakeReadingSession(playing=True)

        def broken_end():
            raise ValueError("radio shutdown failed")

        sm = QuestionInterruptStateMachine(
            session,
            on_radio_stop=broken_end,
        )
        sm.press_question_key()
        with self.assertRaises(ValueError):
            sm.finish_listening("valid question")

        self.assertEqual(sm.state, QuestionState.IDLE)
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.resume_calls, 1)

    def test_cancel_restores_state_and_late_result_is_ignored(self):
        session = FakeReadingSession(playing=True)
        radio = FakeRadio()
        sm = QuestionInterruptStateMachine(
            session,
            on_radio_start=radio.start,
            on_radio_stop=radio.end,
        )
        sm.press_question_key()

        cancelled = sm.cancel()
        self.assertEqual(cancelled.status, QuestionStatus.CANCELLED)
        self.assertEqual(cancelled.attempt_id, 1)
        self.assertEqual(cancelled.original_state, PlaybackState.PLAYING)
        self.assertEqual(sm.state, QuestionState.IDLE)
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(radio.end_calls, 1)

        # Repeated cancellation is idempotent.
        again = sm.cancel()
        self.assertEqual(again.status, QuestionStatus.IGNORED)
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(radio.end_calls, 1)

        # Late result without or with the old attempt id cannot restore again.
        late = sm.finish_listening("late answer")
        self.assertEqual(late.status, QuestionStatus.IGNORED)
        self.assertIsNone(late.text)
        stale = sm.finish_listening("late answer", attempt_id=1)
        self.assertEqual(stale.status, QuestionStatus.IGNORED)
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(session.pause_calls, 1)
        self.assertEqual(radio.end_calls, 1)
        self.assertEqual(sm.state, QuestionState.IDLE)

    def test_book_switch_does_not_restore_old_session_and_ignores_late_result(self):
        old_session = FakeReadingSession(playing=True)
        new_session = FakeReadingSession(playing=True)
        radio = FakeRadio()
        sm = QuestionInterruptStateMachine(
            old_session,
            on_radio_start=radio.start,
            on_radio_stop=radio.end,
        )
        started = sm.press_question_key()
        self.assertEqual(session_state(old_session), "paused")
        self.assertEqual(started.original_state, PlaybackState.PLAYING)

        switched = sm.switch_book(new_session)
        self.assertEqual(switched.status, QuestionStatus.CANCELLED)
        self.assertEqual(sm.state, QuestionState.IDLE)
        self.assertIs(sm.session, new_session)
        self.assertEqual(radio.end_calls, 1)

        # Old session is abandoned and must not be restored at switch time.
        self.assertEqual(session_state(old_session), "paused")
        self.assertEqual(old_session.resume_calls, 0)
        self.assertEqual(old_session.pause_calls, 1)
        self.assertEqual(session_state(new_session), "playing")
        self.assertEqual(new_session.pause_calls, 0)
        self.assertEqual(new_session.resume_calls, 0)

        # Late result for old attempt is ignored and touches neither session.
        late = sm.finish_listening("old book answer", attempt_id=1)
        self.assertEqual(late.status, QuestionStatus.IGNORED)
        self.assertEqual(old_session.resume_calls, 0)
        self.assertEqual(old_session.pause_calls, 1)
        self.assertEqual(session_state(old_session), "paused")
        self.assertEqual(new_session.pause_calls, 0)
        self.assertEqual(new_session.resume_calls, 0)
        self.assertEqual(radio.end_calls, 1)

    def test_exit_session_drops_session_and_late_result_cannot_restore_it(self):
        old_session = FakeReadingSession(playing=True)
        radio = FakeRadio()
        sm = QuestionInterruptStateMachine(
            old_session,
            on_radio_start=radio.start,
            on_radio_stop=radio.end,
        )
        sm.press_question_key()

        exited = sm.exit_session()
        self.assertEqual(exited.status, QuestionStatus.CANCELLED)
        self.assertIsNone(sm.session)
        self.assertEqual(sm.state, QuestionState.IDLE)
        self.assertEqual(session_state(old_session), "paused")
        self.assertEqual(old_session.resume_calls, 0)
        self.assertEqual(radio.end_calls, 1)

        late = sm.finish_listening("late after exit")
        self.assertEqual(late.status, QuestionStatus.IGNORED)
        self.assertEqual(old_session.resume_calls, 0)
        self.assertEqual(session_state(old_session), "paused")
        with self.assertRaises(QuestionInterruptError):
            sm.press_question_key()

    def test_late_result_from_old_attempt_does_not_affect_current_attempt(self):
        session = FakeReadingSession(playing=True)
        radio = FakeRadio()
        sm = QuestionInterruptStateMachine(
            session,
            on_radio_start=radio.start,
            on_radio_stop=radio.end,
        )
        first = sm.press_question_key()
        self.assertEqual(first.attempt_id, 1)
        sm.cancel()
        self.assertEqual(session.resume_calls, 1)

        second = sm.press_question_key()
        self.assertEqual(second.attempt_id, 2)
        self.assertEqual(session._state, "paused")

        stale = sm.finish_listening("stale from first", attempt_id=1)
        self.assertEqual(stale.status, QuestionStatus.IGNORED)
        self.assertTrue(sm.is_listening)
        self.assertEqual(sm.attempt_id, 2)
        self.assertEqual(session._state, "paused")
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(radio.end_calls, 1)

        fresh = sm.finish_listening("fresh from second", attempt_id=2)
        self.assertEqual(fresh.status, QuestionStatus.ANSWER_READY)
        self.assertEqual(fresh.text, "fresh from second")
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.resume_calls, 2)
        self.assertEqual(radio.end_calls, 2)

    def test_duplicate_events_are_idempotent(self):
        session = FakeReadingSession(playing=True)
        radio = FakeRadio()
        sm = QuestionInterruptStateMachine(
            session,
            on_radio_start=radio.start,
            on_radio_stop=radio.end,
        )

        first = sm.press_question_key()
        duplicate_press = sm.press_question_key()
        self.assertEqual(first.status, QuestionStatus.LISTENING)
        self.assertEqual(duplicate_press.status, QuestionStatus.LISTENING)
        self.assertEqual(duplicate_press.attempt_id, first.attempt_id)
        self.assertEqual(duplicate_press.original_state, PlaybackState.PLAYING)
        self.assertEqual(session.pause_calls, 1)
        self.assertEqual(session.resume_calls, 0)
        self.assertEqual(radio.start_calls, 1)

        first_start_event = sm.radio_started()
        duplicate_start_event = sm.radio_started(first.attempt_id)
        self.assertEqual(first_start_event.status, QuestionStatus.LISTENING)
        self.assertEqual(duplicate_start_event.status, QuestionStatus.LISTENING)
        self.assertEqual(session.pause_calls, 1)
        self.assertEqual(radio.start_calls, 1)

        result = sm.finish_listening("valid question", attempt_id=first.attempt_id)
        self.assertEqual(result.status, QuestionStatus.ANSWER_READY)
        self.assertEqual(result.text, "valid question")
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(radio.end_calls, 1)

        duplicate_finish = sm.finish_listening("valid question", attempt_id=first.attempt_id)
        self.assertEqual(duplicate_finish.status, QuestionStatus.IGNORED)
        duplicate_finish_no_id = sm.finish_listening("valid question")
        self.assertEqual(duplicate_finish_no_id.status, QuestionStatus.IGNORED)
        duplicate_radio_start = sm.radio_started(first.attempt_id)
        self.assertEqual(duplicate_radio_start.status, QuestionStatus.IGNORED)
        duplicate_cancel = sm.cancel()
        self.assertEqual(duplicate_cancel.status, QuestionStatus.IGNORED)
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(session.pause_calls, 1)
        self.assertEqual(radio.end_calls, 1)
        self.assertEqual(sm.state, QuestionState.IDLE)

    def test_explicit_events_without_injected_callbacks(self):
        session = FakeReadingSession(playing=True)
        sm = QuestionInterruptStateMachine(session)

        started = sm.on_question_key_short_press()
        self.assertEqual(started.status, QuestionStatus.LISTENING)
        self.assertEqual(session._state, "paused")

        confirmed = sm.handle_radio_started(started.attempt_id)
        self.assertEqual(confirmed.status, QuestionStatus.LISTENING)

        # Invalid/empty result via explicit finish event.
        empty = sm.on_radio_result("", attempt_id=started.attempt_id)
        self.assertEqual(empty.status, QuestionStatus.REPEAT_REQUIRED)
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.resume_calls, 1)

        # Another question using the explicit failure event.
        second = sm.press_question_key()
        self.assertEqual(second.attempt_id, 2)
        failure = RuntimeError("explicit failure")
        with self.assertRaises(RuntimeError) as caught:
            sm.handle_radio_error(failure, attempt_id=second.attempt_id)
        self.assertIs(caught.exception, failure)
        self.assertEqual(session._state, "playing")
        self.assertEqual(session.resume_calls, 2)
        self.assertEqual(sm.state, QuestionState.IDLE)


    def test_property_style_playing_session_pauses_and_resumes(self):
        session = PropertyReadingSession(playing=True)
        sm = QuestionInterruptStateMachine(session)

        started = sm.press_question_key()
        self.assertEqual(started.status, QuestionStatus.LISTENING)
        self.assertEqual(started.original_state, PlaybackState.PLAYING)
        self.assertTrue(session.is_paused)
        self.assertFalse(session.is_playing)
        self.assertEqual(session.pause_calls, 1)
        self.assertEqual(session.resume_calls, 0)

        result = sm.finish_listening("what is this?")
        self.assertEqual(result.status, QuestionStatus.ANSWER_READY)
        self.assertEqual(result.text, "what is this?")
        self.assertEqual(result.original_state, PlaybackState.PLAYING)
        self.assertTrue(session.is_playing)
        self.assertFalse(session.is_paused)
        self.assertEqual(session.pause_calls, 1)
        self.assertEqual(session.resume_calls, 1)
        self.assertEqual(sm.state, QuestionState.IDLE)

    def test_property_style_paused_session_restores_paused_without_resume(self):
        session = PropertyReadingSession(paused=True)
        sm = QuestionInterruptStateMachine(session)

        started = sm.press_question_key()
        self.assertEqual(started.status, QuestionStatus.LISTENING)
        self.assertEqual(started.original_state, PlaybackState.PAUSED)
        self.assertTrue(session.is_paused)
        self.assertFalse(session.is_playing)
        self.assertEqual(session.pause_calls, 0)
        self.assertEqual(session.resume_calls, 0)

        result = sm.finish_listening("repeat this")
        self.assertEqual(result.status, QuestionStatus.ANSWER_READY)
        self.assertEqual(result.text, "repeat this")
        self.assertEqual(result.original_state, PlaybackState.PAUSED)
        self.assertTrue(session.is_paused)
        self.assertFalse(session.is_playing)
        self.assertEqual(session.pause_calls, 0)
        self.assertEqual(session.resume_calls, 0)
        self.assertEqual(sm.state, QuestionState.IDLE)


def session_state(session):
    if session.is_playing():
        return "playing"
    if session.is_paused():
        return "paused"
    return "unknown"


if __name__ == "__main__":
    unittest.main()
