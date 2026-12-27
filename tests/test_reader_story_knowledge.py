"""Editorial sample coverage and reading-bound retrieval."""

import unittest

from content.knowledge.reader_sample import load_internal_sample
from device.reader.dialogue.evidence import EvidenceIndex, RetrievalStatus
from device.reader.dialogue.spoken_matching import normalize_spoken_question, select_spoken_alias


class StoryKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.data = load_internal_sample()
        self.index = EvidenceIndex(self.data["segments"], self.data["entries"],
            default_book_id=self.data["bookId"], default_edition_id=self.data["editionId"])

    def retrieve(self, question, current, visible):
        return self.index.retrieve_spoken(query=question, current_segment_id=current,
            book_id=self.data["bookId"], edition_id=self.data["editionId"], visible_segment_ids=visible)

    def test_every_page_and_alias_has_a_cited_answer(self):
        for segment in self.data["segments"]:
            entries = [e for e in self.data["entries"] if e["segmentId"] == segment["segmentId"]]
            self.assertGreaterEqual(len(entries), 2)
            for entry in entries:
                for question in entry["questions"]:
                    result = self.retrieve(question, segment["segmentId"], [])
                    self.assertEqual(result.status, RetrievalStatus.ANSWERED, question)
                    self.assertEqual(result.answer, entry["answer"])
                    self.assertIn(result.matches[0].quote, segment["text"])

    def test_colloquial_bank_is_broad_and_future_aliases_stay_hidden(self):
        self.assertGreaterEqual(sum(len(e["questions"]) for e in self.data["entries"]), 100)
        pages = [s["segmentId"] for s in self.data["segments"]]
        for entry in self.data["entries"]:
            page = pages.index(entry["segmentId"])
            if page == 0:
                continue
            for question in entry["questions"]:
                result = self.retrieve(question, pages[page - 1], pages[:page - 1])
                self.assertEqual(result.status, RetrievalStatus.PENDING, question)

    def test_cause_prior_page_future_and_unknown(self):
        result = self.retrieve("纸船为什么停下来", "pond-3", ["pond-1", "pond-2"])
        self.assertIn("荷叶挡住", result.answer)
        result = self.retrieve("纸船为什么向前漂", "pond-3", ["pond-2"])
        self.assertIn("微风", result.answer)
        self.assertEqual(self.retrieve("小禾明天打算做什么", "pond-2", []).status, RetrievalStatus.PENDING)
        self.assertEqual(self.retrieve("纸船是用什么胶水粘的", "pond-2", []).status, RetrievalStatus.PENDING)

    def test_colloquial_asr_and_semantic_boundaries(self):
        for question in ("纸船为什莫停下来", "纸船为甚么停下莱", "纸船碰到荷叶后怎么样了"):
            result = self.retrieve(question, "pond-3", ["pond-1", "pond-2"])
            self.assertEqual(result.answer, "荷叶挡住了纸船，纸船停了下来。", question)
        for question in ("纸船没有停下来吗", "两只纸船为什么停下来", "小禾明天还要带纸船去哪儿玩"):
            self.assertEqual(self.retrieve(question, "pond-3", ["pond-1", "pond-2"]).status,
                             RetrievalStatus.PENDING, question)

    def test_spoken_prefix_variants_and_two_character_errors(self):
        self.assertEqual(normalize_spoken_question("请问小船在哪儿？"), "小船在哪里")
        self.assertEqual(normalize_spoken_question("小船在哪里"), "小船在哪里")
        for question in ("请问纸船为啥停下来", "纸穿为什莫停下莱"):
            result = self.retrieve(question, "pond-3", ["pond-1", "pond-2"])
            self.assertEqual(result.answer, "荷叶挡住了纸船，纸船停了下来。", question)
        self.assertIsNone(select_spoken_alias("纸船没有停下来", [("答案", "纸船为什么停下来")]))
        self.assertIsNone(select_spoken_alias("两只纸船为什么停下来", [("答案", "纸船为什么停下来")]))
        self.assertEqual(self.retrieve("请问小禾明天打算做什么", "pond-2", ["pond-1"]).status,
                         RetrievalStatus.PENDING)
