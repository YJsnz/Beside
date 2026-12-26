"""Tests for R18-02 scheduled questions."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from device.reader.dialogue.scheduled_questions import (  # noqa: E402
    EditionMismatchError,
    ParagraphOutOfBoundsError,
    QuestionValidationError,
    ScheduledQuestions,
    UnpublishedQuestionError,
)


class SimulatedReaderSession:
    """Small stand-in for a real reader's playback surface."""

    def __init__(
        self,
        book_id="book-1",
        edition_id="edition-1",
        version="v1",
        paragraph_ids=("p-1", "p-2", "p-3"),
        *,
        playing=True,
    ):
        self.book_id = book_id
        self.edition_id = edition_id
        self.version = version
        self.paragraph_ids = tuple(paragraph_ids)
        self.position = self.paragraph_ids[0]
        self.is_playing = bool(playing)
        self.is_paused = not self.is_playing
        self.pause_calls = 0
        self.resume_calls = 0
        self.seek_calls = []
        self.spoken = []
        self.speak_error = None
        self.on_speak = None

    def pause(self):
        self.pause_calls += 1
        self.is_playing = False
        self.is_paused = True

    def resume(self):
        self.resume_calls += 1
        self.is_playing = True
        self.is_paused = False

    def get_position(self):
        return self.position

    def seek(self, position):
        self.seek_calls.append(position)
        self.position = position

    def speak(self, question):
        self.spoken.append(question)
        if self.on_speak is not None:
            self.on_speak(question)
        if self.speak_error is not None:
            raise self.speak_error

    def boundary_event(self, paragraph_id, **overrides):
        event = {
            "book_id": self.book_id,
            "edition_id": self.edition_id,
            "version": self.version,
            "paragraph_id": paragraph_id,
        }
        event.update(overrides)
        return event

    def move_to(self, paragraph_id):
        self.position = paragraph_id


def make_question(
    book_id="book-1",
    edition_id="edition-1",
    version="v1",
    draft_id="draft-1",
    insertion_paragraph_id="p-2",
    question="What does this paragraph mean?",
    published=True,
    **extra
):
    payload = {
        "book_id": book_id,
        "edition_id": edition_id,
        "version": version,
        "draft_id": draft_id,
        "insertion_paragraph_id": insertion_paragraph_id,
        "question": question,
        "published": published,
    }
    payload.update(extra)
    return payload


class ScheduledQuestionsTests(unittest.TestCase):
    def open_controller(self, session, paragraphs=("p-1", "p-2", "p-3")):
        controller = ScheduledQuestions(session)
        controller.open_book(
            session.book_id,
            session.edition_id,
            session.version,
            paragraphs,
        )
        return controller

    def test_boundary_triggers_once_pauses_body_and_skip_restores(self):
        session = SimulatedReaderSession(playing=True)
        controller = self.open_controller(session)
        controller.receive_published(make_question())

        # A different boundary does nothing.
        result = controller.on_paragraph_boundary(
            session.boundary_event("p-1")
        )
        self.assertFalse(result)
        self.assertEqual(result.reason, "no_question")
        self.assertEqual(session.spoken, [])
        self.assertTrue(session.is_playing)
        self.assertFalse(session.is_paused)

        # Reaching the insertion boundary pauses playback and speaks.
        session.move_to("p-2")
        session.on_speak = lambda _q: session.move_to("speech-overlay")
        result = controller.on_paragraph_boundary(
            session.boundary_event("p-2")
        )
        self.assertTrue(result)
        self.assertEqual(result.reason, "triggered")
        self.assertEqual(session.spoken, ["What does this paragraph mean?"])
        self.assertFalse(session.is_playing)
        self.assertTrue(session.is_paused)
        self.assertIsNotNone(controller.active_question)
        self.assertEqual(controller.active_question.draft_id, "draft-1")

        # Duplicate boundary events while the prompt is active do nothing.
        duplicate = controller.on_paragraph_boundary(
            session.boundary_event("p-2")
        )
        self.assertFalse(duplicate)
        self.assertEqual(duplicate.reason, "question_active")
        self.assertEqual(len(session.spoken), 1)
        self.assertEqual(session.pause_calls, 1)

        # Skipping restores the original position and playing state.
        self.assertTrue(controller.skip())
        self.assertTrue(session.is_playing)
        self.assertFalse(session.is_paused)
        self.assertEqual(session.position, "p-2")
        self.assertEqual(session.seek_calls[-1], "p-2")
        self.assertIsNone(controller.active_question)
        self.assertFalse(controller.is_question_active)
        self.assertEqual(session.resume_calls, 1)
        self.assertFalse(controller.skip())

        # The consumed boundary never triggers again in this round.
        again = controller.on_paragraph_boundary(
            session.boundary_event("p-2")
        )
        self.assertFalse(again)
        self.assertEqual(again.reason, "duplicate_boundary")
        self.assertEqual(len(session.spoken), 1)
        self.assertTrue(session.is_playing)

    def test_paused_session_stays_paused_after_skip(self):
        session = SimulatedReaderSession(playing=False)
        controller = self.open_controller(session)
        controller.receive_published(make_question())

        session.move_to("p-2")
        session.on_speak = lambda _q: session.move_to("speech-overlay")
        result = controller.on_paragraph_boundary(
            session.boundary_event("p-2")
        )
        self.assertTrue(result)
        self.assertFalse(session.is_playing)
        self.assertTrue(session.is_paused)
        self.assertEqual(session.pause_calls, 0)
        self.assertEqual(session.resume_calls, 0)

        self.assertTrue(controller.skip())
        self.assertFalse(session.is_playing)
        self.assertTrue(session.is_paused)
        self.assertEqual(session.position, "p-2")
        self.assertEqual(session.resume_calls, 0)
        self.assertEqual(session.pause_calls, 0)
        self.assertIsNone(controller.active_question)

    def test_duplicate_published_data_and_duplicate_boundary_events(self):
        session = SimulatedReaderSession(playing=True)
        controller = self.open_controller(session)

        first = controller.receive_published(make_question())
        second = controller.receive_published(make_question())
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 0)

        session.move_to("p-2")
        self.assertTrue(
            controller.on_paragraph_boundary(session.boundary_event("p-2"))
        )
        self.assertEqual(len(session.spoken), 1)
        # Repeated event at the same boundary while active.
        self.assertFalse(
            controller.on_paragraph_boundary(session.boundary_event("p-2"))
        )
        self.assertTrue(controller.skip())
        # Repeated event after skip, and a full re-run of the boundary.
        self.assertFalse(
            controller.on_paragraph_boundary(session.boundary_event("p-2"))
        )
        self.assertEqual(len(session.spoken), 1)

        # Conflicting data with the same draft id is rejected.
        with self.assertRaises(QuestionValidationError):
            controller.receive_published(
                make_question(question="A different question")
            )

    def test_rejects_unpublished_cross_edition_and_out_of_bounds(self):
        session = SimulatedReaderSession(playing=True)
        controller = self.open_controller(session)

        cases = [
            (make_question(published=False), UnpublishedQuestionError),
            (make_question(published="draft"), UnpublishedQuestionError),
            (make_question(book_id="other-book"), EditionMismatchError),
            (make_question(edition_id="edition-2"), EditionMismatchError),
            (make_question(version="v2"), EditionMismatchError),
            (
                make_question(insertion_paragraph_id="p-99"),
                ParagraphOutOfBoundsError,
            ),
        ]
        for payload, error in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(error):
                    controller.receive_published(payload)
                self.assertEqual(session.spoken, [])

        # Explicit status field must also be "published".
        draft_payload = make_question()
        draft_payload.pop("published")
        draft_payload["status"] = "draft"
        with self.assertRaises(UnpublishedQuestionError):
            controller.receive_published(draft_payload)

        missing_status = make_question()
        missing_status.pop("published")
        with self.assertRaises(UnpublishedQuestionError):
            controller.receive_published(missing_status)

        with self.assertRaises(QuestionValidationError):
            controller.receive_published(
                make_question(question="   ")
            )

        # A batch is validated atomically: one bad record rejects all.
        with self.assertRaises(ParagraphOutOfBoundsError):
            controller.receive_published(
                [
                    make_question(draft_id="draft-ok"),
                    make_question(
                        draft_id="draft-bad",
                        insertion_paragraph_id="p-99",
                    ),
                ]
            )
        session.move_to("p-2")
        self.assertFalse(
            controller.on_paragraph_boundary(session.boundary_event("p-2"))
        )
        self.assertEqual(session.spoken, [])

        # Out-of-bounds or cross-edition boundary events are rejected.
        out_of_bounds = controller.on_paragraph_boundary(
            session.boundary_event("p-99")
        )
        self.assertFalse(out_of_bounds)
        self.assertEqual(out_of_bounds.reason, "out_of_bounds")
        stale = controller.on_paragraph_boundary(
            session.boundary_event("p-2", edition_id="edition-2")
        )
        self.assertFalse(stale)
        self.assertEqual(stale.reason, "stale_edition")
        self.assertEqual(session.spoken, [])

        # Valid published data still works after rejections.
        controller.receive_published(make_question())
        self.assertTrue(
            controller.on_paragraph_boundary(session.boundary_event("p-2"))
        )
        self.assertEqual(len(session.spoken), 1)

    def test_switch_book_cancels_active_round_and_rejects_late_events(self):
        session = SimulatedReaderSession(playing=True)
        controller = self.open_controller(session)
        controller.receive_published(make_question())

        session.move_to("p-2")
        self.assertTrue(
            controller.on_paragraph_boundary(session.boundary_event("p-2"))
        )
        self.assertEqual(len(session.spoken), 1)
        self.assertIsNotNone(controller.active_question)
        old_event = session.boundary_event("p-2")

        # Switch to another book/edition.
        controller.switch_book(
            "book-2", "edition-2", "v2", ("p-1", "p-2", "p-3")
        )
        self.assertIsNone(controller.active_question)
        self.assertFalse(controller.skip())
        self.assertEqual(controller.book_id, "book-2")
        self.assertEqual(controller.edition_id, "edition-2")
        self.assertEqual(controller.version, "v2")

        # Late event from the old reading edition is rejected.
        late = controller.on_paragraph_boundary(old_event)
        self.assertFalse(late)
        self.assertEqual(late.reason, "stale_edition")
        self.assertEqual(len(session.spoken), 1)
        self.assertIsNone(controller.active_question)

        # Old schedule is gone; new edition questions can be received.
        session.book_id = "book-2"
        session.edition_id = "edition-2"
        session.version = "v2"
        session.move_to("p-3")
        controller.receive_published(
            make_question(
                book_id="book-2",
                edition_id="edition-2",
                version="v2",
                draft_id="draft-2",
                insertion_paragraph_id="p-3",
                question="New edition question?",
            )
        )
        # Even with matching paragraph id, old identity remains stale.
        self.assertFalse(controller.on_paragraph_boundary(old_event))
        self.assertEqual(len(session.spoken), 1)

        result = controller.on_paragraph_boundary(
            session.boundary_event("p-3")
        )
        self.assertTrue(result)
        self.assertEqual(
            session.spoken, ["What does this paragraph mean?", "New edition question?"]
        )

        # Exiting reading cancels the active round and rejects late events.
        self.assertTrue(controller.exit_reading())
        self.assertIsNone(controller.active_question)
        after_exit = controller.on_paragraph_boundary(
            session.boundary_event("p-3")
        )
        self.assertFalse(after_exit)
        self.assertEqual(after_exit.reason, "no_active_reading")
        self.assertEqual(len(session.spoken), 2)
        self.assertFalse(controller.exit_reading())

    def test_speech_failure_restores_state_and_propagates(self):
        session = SimulatedReaderSession(playing=True)
        controller = self.open_controller(session)
        controller.receive_published(make_question())

        failure = RuntimeError("tts engine failed")
        session.move_to("p-2")
        session.on_speak = lambda _q: session.move_to("speech-overlay")
        session.speak_error = failure

        with self.assertRaises(RuntimeError) as ctx:
            controller.on_paragraph_boundary(session.boundary_event("p-2"))
        self.assertIs(ctx.exception, failure)
        self.assertTrue(session.is_playing)
        self.assertFalse(session.is_paused)
        self.assertEqual(session.position, "p-2")
        self.assertEqual(session.seek_calls[-1], "p-2")
        self.assertIsNone(controller.active_question)
        self.assertFalse(controller.skip())
        self.assertEqual(len(session.spoken), 1)

        # Failure consumed the boundary; duplicates do not speak again.
        session.speak_error = None
        duplicate = controller.on_paragraph_boundary(
            session.boundary_event("p-2")
        )
        self.assertFalse(duplicate)
        self.assertEqual(len(session.spoken), 1)
        self.assertTrue(session.is_playing)

    def test_speech_failure_from_paused_state_restores_paused(self):
        session = SimulatedReaderSession(playing=False)
        controller = self.open_controller(session)
        controller.receive_published(make_question())

        session.move_to("p-2")
        session.speak_error = OSError("audio device unavailable")
        with self.assertRaises(OSError):
            controller.on_paragraph_boundary(session.boundary_event("p-2"))

        self.assertFalse(session.is_playing)
        self.assertTrue(session.is_paused)
        self.assertEqual(session.position, "p-2")
        self.assertIsNone(controller.active_question)
        self.assertEqual(session.resume_calls, 0)

    def test_injected_speak_callback_works_without_reader_speak(self):
        class MinimalReader:
            def __init__(self):
                self.is_playing = True
                self.is_paused = False
                self.position = "p-1"
                self.paused = 0
                self.resumed = 0

            def pause(self):
                self.paused += 1
                self.is_playing = False
                self.is_paused = True

            def resume(self):
                self.resumed += 1
                self.is_playing = True
                self.is_paused = False

        reader = MinimalReader()
        prompts = []
        controller = ScheduledQuestions(reader, speak=prompts.append)
        controller.open_book("book-1", "edition-1", "v1", ("p-1", "p-2"))
        controller.receive_published(make_question())
        reader.position = "p-2"

        result = controller.on_paragraph_boundary("p-2")
        self.assertTrue(result)
        self.assertEqual(prompts, ["What does this paragraph mean?"])
        self.assertFalse(reader.is_playing)
        self.assertTrue(reader.is_paused)

        self.assertTrue(controller.skip())
        self.assertTrue(reader.is_playing)
        self.assertFalse(reader.is_paused)
        self.assertEqual(reader.position, "p-2")


if __name__ == "__main__":
    unittest.main()
