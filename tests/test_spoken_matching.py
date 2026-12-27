"""ASR tolerance remains bounded by reviewed, visible story evidence."""

import unittest

from device.reader.dialogue.evidence import EvidenceIndex, RetrievalStatus
from device.reader.dialogue.spoken_matching import select_spoken_alias
from device.reader.dialogue.pending_questions import PendingQuestionStore
from device.reader.dialogue.spoken_question import handle_spoken_question
from test_spoken_question import Reader, Recognizer, Microphone, endpoint, make_binding

SEGMENTS = [{"segmentId": "s1", "text": "纸船漂向荷叶旁边。"},
            {"segmentId": "s2", "text": "纸船停在桥下。"},
            {"segmentId": "s3", "text": "纸船回到岸边。"}]
ENTRIES = [
    {"id": "a", "segmentId": "s1", "questions": ["纸船漂向哪里"],
     "answer": "荷叶旁边。", "quote": "荷叶旁边"},
    {"id": "b", "segmentId": "s2", "questions": ["纸船停在哪里"],
     "answer": "桥下。", "quote": "桥下"},
    {"id": "c", "segmentId": "s3", "questions": ["纸船回到哪里"],
     "answer": "岸边。", "quote": "岸边"},
]


class SpokenMatchingTests(unittest.TestCase):
    def setUp(self):
        self.index = EvidenceIndex(SEGMENTS, ENTRIES, default_book_id="b", default_edition_id="e")

    def ask(self, query, current="s2", visible=("s1",)):
        return self.index.retrieve_spoken(query=query, current_segment_id=current,
            book_id="b", edition_id="e", visible_segment_ids=visible)

    def test_typo_spacing_and_read_history(self):
        for query in ("纸船飘向哪里", "纸 船 漂 向 哪 里？", "纸船漂向哪里"):
            with self.subTest(query=query):
                result = self.ask(query)
                self.assertEqual(result.status, RetrievalStatus.ANSWERED)
                self.assertEqual(result.answer, "荷叶旁边。")
                self.assertEqual(result.matches[0].segment_id, "s1")

    def test_unread_and_skipped_segments_are_excluded(self):
        self.assertEqual(self.ask("纸船回到哪里").status, RetrievalStatus.PENDING)
        self.assertEqual(self.ask("纸船漂向哪里", current="s3", visible=()).status, RetrievalStatus.PENDING)

    def test_critical_semantics_and_ambiguity(self):
        for query, alias in (("纸船没有漂向哪里", "纸船漂向哪里"),
                             ("纸船为什么漂向荷叶", "纸船漂向哪个地方"),
                             ("两只纸船在哪里", "一只纸船在哪里")):
            self.assertIsNone(select_spoken_alias(query, [("答案", alias)]))
        self.assertIsNone(select_spoken_alias("纸船漂向哪里", [
            ("甲", "纸船漂向哪里"), ("乙", "纸船飘向哪里")]))

    def test_observed_boat_prefix_errors_require_reviewed_action(self):
        for query in ("吃穿漂向哪里", "只穿飘向哪里", "直穿漂向哪里"):
            self.assertEqual(self.ask(query).status, RetrievalStatus.ANSWERED)
        for query in ("吃穿在哪里", "只穿没有漂向哪里", "两只纸船漂向哪里"):
            self.assertIsNone(select_spoken_alias(query, [("答案", "纸船漂向哪里")]))
        self.assertIsNone(select_spoken_alias("只穿飘向哪里", [
            ("甲", "纸船漂向哪里"), ("乙", "纸船飘向哪里")]))
        self.assertEqual(select_spoken_alias("直穿后来这么样了", [
            ("答案", "纸船后来怎么样了")]), "纸船后来怎么样了")

    def test_exact_current_segment_has_priority(self):
        entries = [dict(ENTRIES[0], questions=["纸船在哪里"]),
                   dict(ENTRIES[1], questions=["纸船在哪里"])]
        self.index = EvidenceIndex(SEGMENTS, entries, default_book_id="b", default_edition_id="e")
        self.assertEqual(self.ask("纸船在哪里").answer, "桥下。")

    def test_spoken_flow_preserves_transcript_and_limits_visibility(self):
        class ChineseReader(Reader):
            @property
            def manifest(self):
                return {"segments": [{"segmentId": "seg-1", "text": "纸船漂向荷叶旁边。"},
                                     {"segmentId": "seg-2", "text": "纸船停在桥下。"}]}

            @property
            def coverage(self):
                return {}

        entries = [dict(ENTRIES[0], segmentId="seg-1"), dict(ENTRIES[1], segmentId="seg-2")]
        store = PendingQuestionStore(":memory:")
        self.addCleanup(store.close)
        reader = ChineseReader()
        result = handle_spoken_question(reader, Recognizer("纸船飘向哪里"), Microphone(),
            event_id="voice-1", pending_store=store, upload_binding=make_binding(),
            knowledge_entries=entries, endpoint_factory=endpoint)
        self.assertEqual(result.flow.answer, "荷叶旁边。")
        self.assertEqual(result.flow.question, "纸船飘向哪里")
        result = handle_spoken_question(reader, Recognizer("纸船停在哪里"), Microphone(),
            event_id="voice-2", pending_store=store, upload_binding=make_binding(),
            knowledge_entries=entries, endpoint_factory=endpoint)
        self.assertEqual(result.flow.status, RetrievalStatus.PENDING)
        self.assertEqual(store.get("voice-2").question, "纸船停在哪里")


if __name__ == "__main__":
    unittest.main()
