"""Exercise the host's durable reader lifecycle without audio hardware."""

import unittest

from device.reader.sync.journaled_reader import JournaledReader
from device.reader.sync.reading_journal import ReadingJournal
import test_reader_runtime


class JournaledReaderTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_reader_runtime.RuntimeTests("test_full_story_and_spoken_answer")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.path = self.fixture.root / "journal.sqlite3"
        self.journal = ReadingJournal(self.path)
        self.addCleanup(self.journal.close)
        self.binding = self.fixture.runtime.resolve_access("child", self.fixture.books[0]).binding

    def open_reader(self):
        reader = self.fixture.runtime.reader_factory(self.binding)
        wrapped = JournaledReader(reader, self.journal, self.binding)
        self.addCleanup(wrapped.close)
        return wrapped

    def test_pause_question_finish_and_resume_choice_survive_reopen(self):
        reader = self.open_reader()
        self.assertGreater(reader.step(), 0)
        self.assertTrue(reader.pause())
        self.assertTrue(reader.resume())
        self.assertTrue(reader.record_child_question("question-1"))
        self.assertFalse(reader.record_child_question("question-1"))
        self.assertTrue(reader.finish())
        self.assertFalse(reader.finish())
        reader.close()
        reopened = self.open_reader()
        self.assertTrue(reopened.awaiting_choice)
        self.assertTrue(reopened.choose("continue"))
        self.assertGreater(reopened.step(), 0)
        reopened.finish()
        check = ReadingJournal(self.path)
        try:
            kinds = [event["kind"] for event in check.pending()]
        finally:
            check.close()
        self.assertEqual(kinds.count("started"), 2)
        self.assertEqual(kinds.count("ended"), 2)
        self.assertEqual(kinds.count("question"), 1)
        self.assertIn("coverage", kinds)

    def test_demonstration_does_not_add_reading_time(self):
        reader = self.open_reader()
        while not reader.is_finished:
            reader.step()
        before = reader.facts["effective_ms"]
        self.assertTrue(reader.replay_current_segment())
        while not reader.is_finished:
            reader.step(fact_mode="demo")
        self.assertEqual(reader.facts["effective_ms"], before)
        reader.finish()
        kinds = [event["kind"] for event in self.journal.pending()]
        self.assertEqual(kinds.count("started"), 1)
        self.assertEqual(kinds.count("ended"), 1)


if __name__ == "__main__":
    unittest.main()
