"""Validate scoped reading context and its privacy envelope."""

from types import SimpleNamespace
import unittest

from contracts.reader_context import build_reader_context
from device.reader.dialogue.reader_context import capture_reader_context
from device.reader.dialogue.question_flow import QuestionFlowStateError

MANIFEST = {"bookId": "b", "editionId": "e", "packRevision": 2,
            "segments": [{"segmentId": "s1", "text": "纸船落水。"},
                         {"segmentId": "s2", "text": "纸船漂走。"},
                         {"segmentId": "s3", "text": "纸船靠岸。"}],
            "childName": "private"}


class ReaderContextTests(unittest.TestCase):
    def build(self, **kwargs):
        values = dict(current_segment_id="s2", read_segment_ids=["s1"], question="为什么漂走？")
        values.update(kwargs)
        return build_reader_context(MANIFEST, **values)

    def test_current_and_read_only(self):
        context = self.build()
        self.assertEqual([e.segment_id for e in context.evidence], ["s2", "s1"])
        self.assertEqual(context.prompt_data(), {"question": "为什么漂走？", "currentSegmentId": "s2",
            "evidence": [{"id": "s2", "text": "纸船漂走。"}, {"id": "s1", "text": "纸船落水。"}]})
        self.assertNotIn("private", str(context.prompt_data()))

    def test_budget_keeps_whole_current_segment(self):
        self.assertEqual([e.segment_id for e in self.build(max_chars=5).evidence], ["s2"])
        with self.assertRaises(ValueError):
            self.build(max_chars=4)

    def test_invalid_scope_and_limits_rejected(self):
        for values in ({"read_segment_ids": ["unknown"]}, {"current_segment_id": "unknown"},
                       {"question": " "}, {"question": "问" * 501}, {"max_chars": True},
                       {"read_segment_ids": "s1"}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.build(**values)
        for patch in ({"packRevision": True}, {"segments": [MANIFEST["segments"][0]] * 2}):
            with self.assertRaises(ValueError):
                build_reader_context(dict(MANIFEST, **patch), current_segment_id="s1",
                                     read_segment_ids=[], question="问题")

    def test_capture_reader_checks_identity(self):
        reader = SimpleNamespace(child_id="c", book_id="b", edition_id="e", pack_revision=2,
            session_id="s", current_segment_id="s2", manifest=MANIFEST, coverage={"s1": [(0, 10)]})
        self.assertEqual(capture_reader_context(reader, "为什么？").evidence[1].segment_id, "s1")
        reader.pack_revision = 3
        with self.assertRaisesRegex(ValueError, "identity"):
            capture_reader_context(reader, "为什么？")

    def test_capture_rejects_changed_session(self):
        class ChangingReader:
            child_id, book_id, edition_id, pack_revision = "c", "b", "e", 2
            session_id, current_segment_id, manifest = "s", "s2", MANIFEST

            @property
            def coverage(self):
                self.session_id = "new"
                return {}

        with self.assertRaises(QuestionFlowStateError):
            capture_reader_context(ChangingReader(), "为什么？")


if __name__ == "__main__":
    unittest.main()
