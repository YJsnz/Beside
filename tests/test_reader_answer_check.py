from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from software.server.app.ai.checks.reader_answer import (
    ModelCandidate,
    PENDING_TEXT,
    REASON_ANSWER_TOO_LONG,
    REASON_CITATION_OUT_OF_SCOPE,
    REASON_EMPTY_ANSWER,
    REASON_INVALID_CANDIDATE,
    REASON_INVALID_CITATIONS,
    REASON_MISSING_CITATIONS,
    REASON_MISSING_EVIDENCE,
    REASON_REVIEW_CALLBACK_ERROR,
    REASON_REVIEW_NOT_APPROVED,
    REASON_REVIEW_REQUIRED,
    STATUS_FALLBACK,
    STATUS_MODEL,
    STATUS_PENDING,
    validate_reader_answer,
)


class ReaderAnswerValidationTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {
            "ev-1": "小鸟在树枝上唱歌。",
            "ev-2": "它们白天找虫子吃。",
            "ev-3": "夜里它们回窝睡觉。",
        }
        self.allowed = ["ev-1", "ev-2"]
        self.fallback_sentences = (
            self.evidence["ev-1"],
            self.evidence["ev-2"],
        )
        self.fallback_text = "\n".join(self.fallback_sentences)

    def test_approved_candidate_with_valid_citations_is_returned(self):
        candidate = ModelCandidate(
            text="小鸟站在树枝上，开心地唱着歌。",
            citation_ids=("ev-1",),
        )

        result = validate_reader_answer(
            self.evidence,
            candidate,
            self.allowed,
            review_approved=True,
        )

        self.assertEqual(result.status, STATUS_MODEL)
        self.assertEqual(result.text, candidate.text)
        self.assertEqual(result.citations, ("ev-1",))
        self.assertEqual(result.original_sentences, ())
        self.assertIsNone(result.reason)

    def test_mapping_candidate_and_approving_callback(self):
        seen_requests = []

        def reviewer(request):
            seen_requests.append(request)
            return True

        result = validate_reader_answer(
            self.evidence,
            {
                "text": "  小鸟喜欢在树上唱歌。  ",
                "citation_ids": ["ev-1", "ev-1"],
            },
            self.allowed,
            review_callback=reviewer,
        )

        self.assertEqual(result.status, STATUS_MODEL)
        self.assertEqual(result.text, "小鸟喜欢在树上唱歌。")
        self.assertEqual(result.citations, ("ev-1",))
        self.assertEqual(len(seen_requests), 1)
        request = seen_requests[0]
        self.assertEqual(request.text, result.text)
        self.assertEqual(request.citations, ("ev-1",))
        self.assertEqual(
            dict(request.cited_evidence),
            {"ev-1": self.evidence["ev-1"]},
        )
        self.assertEqual(
            request.reviewed_original_citations,
            ("ev-1", "ev-2"),
        )
        with self.assertRaises(TypeError):
            request.cited_evidence["ev-1"] = "被模型改写的内容"

    def test_out_of_scope_citation_falls_back_to_reviewed_originals(self):
        candidate = ModelCandidate(
            text="小鸟站在树枝上开心地唱歌。",
            citation_ids=("ev-1", "ev-3"),
        )

        result = validate_reader_answer(
            self.evidence,
            candidate,
            self.allowed,
            review_approved=True,
        )

        self.assertEqual(result.status, STATUS_FALLBACK)
        self.assertEqual(result.reason, REASON_CITATION_OUT_OF_SCOPE)
        self.assertEqual(result.citations, ("ev-1", "ev-2"))
        self.assertEqual(result.original_sentences, self.fallback_sentences)
        self.assertEqual(result.text, self.fallback_text)
        self.assertNotIn(candidate.text, result.text)

    def test_missing_evidence_citation_falls_back_with_only_valid_citations(self):
        candidate = ModelCandidate(
            text="小鸟开心地唱歌。",
            citation_ids=("ev-missing",),
        )

        result = validate_reader_answer(
            self.evidence,
            candidate,
            ["ev-1", "ev-missing"],
            review_approved=True,
        )

        self.assertEqual(result.status, STATUS_FALLBACK)
        self.assertEqual(result.reason, REASON_MISSING_EVIDENCE)
        self.assertEqual(result.citations, ("ev-1",))
        self.assertEqual(
            result.original_sentences,
            (self.evidence["ev-1"],),
        )
        self.assertEqual(result.text, self.evidence["ev-1"])

    def test_no_valid_fallback_basis_returns_pending_text(self):
        candidate = ModelCandidate(
            text="小鸟开心地唱歌。",
            citation_ids=("ev-missing",),
        )

        result = validate_reader_answer(
            {
                "ev-empty": "   ",
                "unrelated": self.evidence["ev-1"],
            },
            candidate,
            ["ev-empty", "ev-other-missing"],
            review_approved=True,
        )

        self.assertEqual(result.status, STATUS_PENDING)
        self.assertEqual(result.text, PENDING_TEXT)
        self.assertEqual(result.text, "待答")
        self.assertEqual(result.citations, ())
        self.assertEqual(result.original_sentences, ())
        self.assertEqual(result.reason, REASON_MISSING_EVIDENCE)

    def test_empty_answer_falls_back(self):
        result = validate_reader_answer(
            self.evidence,
            ModelCandidate("   \n\t", ("ev-1",)),
            self.allowed,
            review_approved=True,
        )

        self.assertEqual(result.status, STATUS_FALLBACK)
        self.assertEqual(result.reason, REASON_EMPTY_ANSWER)
        self.assertEqual(result.text, self.fallback_text)
        self.assertEqual(result.original_sentences, self.fallback_sentences)

    def test_missing_or_malformed_citations_fall_back(self):
        missing = validate_reader_answer(
            self.evidence,
            ModelCandidate("小鸟开心地唱歌。", ()),
            self.allowed,
            review_approved=True,
        )
        self.assertEqual(missing.status, STATUS_FALLBACK)
        self.assertEqual(missing.reason, REASON_MISSING_CITATIONS)
        self.assertEqual(missing.text, self.fallback_text)

        malformed = validate_reader_answer(
            self.evidence,
            {"text": "小鸟开心地唱歌。", "citation_ids": "ev-1"},
            self.allowed,
            review_approved=True,
        )
        self.assertEqual(malformed.status, STATUS_FALLBACK)
        self.assertEqual(malformed.reason, REASON_INVALID_CITATIONS)
        self.assertEqual(malformed.text, self.fallback_text)

        invalid_candidate = validate_reader_answer(
            self.evidence,
            "没有结构化答案和引用",
            self.allowed,
            review_approved=True,
        )
        self.assertEqual(invalid_candidate.status, STATUS_FALLBACK)
        self.assertEqual(invalid_candidate.reason, REASON_INVALID_CANDIDATE)
        self.assertEqual(invalid_candidate.text, self.fallback_text)

    def test_overlong_answer_falls_back(self):
        candidate = ModelCandidate(
            text="小鸟站在树枝上面开心地唱着歌。",
            citation_ids=("ev-1",),
        )
        self.assertGreater(len(candidate.text), 10)

        result = validate_reader_answer(
            self.evidence,
            candidate,
            self.allowed,
            max_length=10,
            review_approved=True,
        )

        self.assertEqual(result.status, STATUS_FALLBACK)
        self.assertEqual(result.reason, REASON_ANSWER_TOO_LONG)
        self.assertEqual(result.text, self.fallback_text)
        self.assertNotIn(candidate.text, result.text)

    def test_answer_at_max_length_is_allowed(self):
        text = "小" * 8
        result = validate_reader_answer(
            self.evidence,
            ModelCandidate(text, ("ev-1",)),
            self.allowed,
            max_length=8,
            review_approved=True,
        )

        self.assertEqual(result.status, STATUS_MODEL)
        self.assertEqual(result.text, text)

    def test_review_failure_falls_back(self):
        candidate = ModelCandidate(
            text="小鸟在树上开心地唱歌。",
            citation_ids=("ev-1",),
        )

        rejected = validate_reader_answer(
            self.evidence,
            candidate,
            self.allowed,
            review_approved=False,
        )
        self.assertEqual(rejected.status, STATUS_FALLBACK)
        self.assertEqual(rejected.reason, REASON_REVIEW_NOT_APPROVED)
        self.assertEqual(rejected.text, self.fallback_text)
        self.assertNotIn(candidate.text, rejected.text)

        unreviewed = validate_reader_answer(
            self.evidence,
            candidate,
            self.allowed,
        )
        self.assertEqual(unreviewed.status, STATUS_FALLBACK)
        self.assertEqual(unreviewed.reason, REASON_REVIEW_REQUIRED)
        self.assertEqual(unreviewed.text, self.fallback_text)

        callback_rejected = validate_reader_answer(
            self.evidence,
            candidate,
            self.allowed,
            review_callback=lambda request: False,
        )
        self.assertEqual(callback_rejected.status, STATUS_FALLBACK)
        self.assertEqual(
            callback_rejected.reason,
            REASON_REVIEW_NOT_APPROVED,
        )
        self.assertEqual(callback_rejected.text, self.fallback_text)

        explicit_veto = validate_reader_answer(
            self.evidence,
            candidate,
            self.allowed,
            review_approved=False,
            review_callback=lambda request: True,
        )
        self.assertEqual(explicit_veto.status, STATUS_FALLBACK)
        self.assertEqual(
            explicit_veto.reason,
            REASON_REVIEW_NOT_APPROVED,
        )

    def test_review_callback_exception_falls_back_safely(self):
        candidate = ModelCandidate(
            text="小鸟在树上开心地唱歌。",
            citation_ids=("ev-1",),
        )
        calls = []

        def failing_reviewer(request):
            calls.append(request)
            raise RuntimeError("上游事实审核不可用")

        result = validate_reader_answer(
            self.evidence,
            candidate,
            self.allowed,
            review_callback=failing_reviewer,
        )

        self.assertEqual(result.status, STATUS_FALLBACK)
        self.assertEqual(result.reason, REASON_REVIEW_CALLBACK_ERROR)
        self.assertEqual(result.citations, ("ev-1", "ev-2"))
        self.assertEqual(result.original_sentences, self.fallback_sentences)
        self.assertEqual(result.text, self.fallback_text)
        self.assertNotIn(candidate.text, result.text)
        self.assertEqual(len(calls), 1)

    def test_string_containment_does_not_substitute_for_scope_or_review(self):
        copied_text = self.evidence["ev-3"]

        out_of_scope = validate_reader_answer(
            self.evidence,
            ModelCandidate(copied_text, ("ev-3",)),
            self.allowed,
            review_approved=True,
        )
        self.assertEqual(out_of_scope.status, STATUS_FALLBACK)
        self.assertEqual(out_of_scope.reason, REASON_CITATION_OUT_OF_SCOPE)
        self.assertNotIn(copied_text, out_of_scope.text)

        unreviewed = validate_reader_answer(
            self.evidence,
            ModelCandidate(copied_text, ("ev-1",)),
            self.allowed,
        )
        self.assertEqual(unreviewed.status, STATUS_FALLBACK)
        self.assertEqual(unreviewed.reason, REASON_REVIEW_REQUIRED)
        self.assertNotIn(copied_text, unreviewed.text)


if __name__ == "__main__":
    unittest.main()
