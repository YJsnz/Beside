"""Tests for R18-03 reviewed answer branches."""

import unittest
from dataclasses import FrozenInstanceError

from software.server.app.ai.followup.answer_branches import (
    AnswerBranchResult,
    BranchConfig,
    BranchResult,
    BranchSpec,
    BranchType,
    EvidenceRef,
    FollowupState,
    ReviewedExample,
    SAFE_UNCERTAIN_HINT,
    select_answer_branch,
)


BOOK = "book-v1"
QUESTION = "q-main-1"
ALLOWED = ("ev-page-1", "ev-page-2")


def make_config():
    return BranchConfig(
        book_edition=BOOK,
        main_question_id=QUESTION,
        allowed_citations=ALLOWED,
        branches={
            BranchType.CORRECT: BranchSpec(
                hint_text="答对啦，你找到了关键线索。",
                citations=("ev-page-1",),
                examples=("小狗把球叼走了", "是小狗把球叼走了"),
            ),
            BranchType.PARTIALLY_RELEVANT: BranchSpec(
                hint_text="你说到了球，那再看看是谁把球拿走的？",
                citations=("ev-page-2",),
                examples=("我看到球在地上",),
            ),
            BranchType.UNCERTAIN: BranchSpec(
                hint_text="我们一起看看图里的小动物和球，再想一想吧。",
                citations=("ev-page-1",),
            ),
            BranchType.SKIP: BranchSpec(
                hint_text="好的，这道题先跳过，我们继续下一页。",
                citations=(),
                examples=("我不知道，跳过吧", "跳过"),
            ),
        },
    )


class AnswerBranchTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()

    def test_correct_branch_returns_reviewed_feedback_and_ends(self):
        result = select_answer_branch(self.config, "小狗把球叼走了！")

        self.assertEqual(result.branch_type, BranchType.CORRECT)
        self.assertEqual(result.branch_type, "correct")
        self.assertEqual(result.hint_text, "答对啦，你找到了关键线索。")
        self.assertEqual(result.citations, ("ev-page-1",))
        self.assertTrue(result.ended)
        self.assertFalse(result.is_follow_up)

    def test_partially_relevant_branch_asks_reviewed_followup(self):
        result = select_answer_branch(self.config, "我看到球在地上。")

        self.assertEqual(result.branch_type, BranchType.PARTIALLY_RELEVANT)
        self.assertEqual(result.hint_text, "你说到了球，那再看看是谁把球拿走的？")
        self.assertEqual(result.citations, ("ev-page-2",))
        self.assertFalse(result.ended)
        self.assertTrue(result.is_follow_up)
        self.assertTrue(result.follow_up)

    def test_skip_ends_immediately_without_followup(self):
        result = select_answer_branch(self.config, "我不知道，跳过吧！")
        self.assertEqual(result.branch_type, BranchType.SKIP)
        self.assertEqual(result.hint_text, "好的，这道题先跳过，我们继续下一页。")
        self.assertEqual(result.citations, ())
        self.assertTrue(result.ended)
        self.assertFalse(result.is_follow_up)

        after_followup = select_answer_branch(
            self.config,
            "跳过",
            prior_followups=1,
        )
        self.assertEqual(after_followup.branch_type, BranchType.SKIP)
        self.assertTrue(after_followup.ended)
        self.assertFalse(after_followup.is_follow_up)

        explicit_skip = select_answer_branch(
            self.config,
            "我不想回答这一题",
            explicit_branch="skip",
            follow_up_used=True,
        )
        self.assertEqual(explicit_skip.branch_type, BranchType.SKIP)
        self.assertTrue(explicit_skip.ended)
        self.assertFalse(explicit_skip.is_follow_up)

    def test_partial_answer_gets_at_most_one_followup_across_rounds(self):
        first = select_answer_branch(self.config, "我看到球在地上")
        self.assertEqual(first.branch_type, BranchType.PARTIALLY_RELEVANT)
        self.assertTrue(first.is_follow_up)
        self.assertFalse(first.ended)

        repeated_calls = (
            {"follow_up_used": True},
            {"prior_followups": 1},
            {"prior_follow_up_count": 1},
            {"state": FollowupState(follow_up_count=1)},
            {"state": first},
        )
        for kwargs in repeated_calls:
            with self.subTest(kwargs=kwargs):
                second = select_answer_branch(
                    self.config,
                    "我看到球在地上",
                    **kwargs,
                )
                self.assertEqual(second.branch_type, BranchType.UNCERTAIN)
                self.assertEqual(
                    second.hint_text,
                    "我们一起看看图里的小动物和球，再想一想吧。",
                )
                self.assertEqual(second.citations, ("ev-page-1",))
                self.assertFalse(second.is_follow_up)
                self.assertFalse(second.ended)
                self.assertEqual(second.reason, "followup_limit")

    def test_uncovered_answer_uses_uncertain_hint(self):
        result = select_answer_branch(self.config, "我喜欢吃苹果")

        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(
            result.hint_text,
            "我们一起看看图里的小动物和球，再想一想吧。",
        )
        self.assertEqual(result.citations, ("ev-page-1",))
        self.assertFalse(result.ended)
        self.assertFalse(result.is_follow_up)
        self.assertEqual(result.reason, "uncovered_answer")

    def test_empty_or_non_text_answer_uses_uncertain_hint(self):
        for answer in ("", "   ", "。！？", None, 123):
            with self.subTest(answer=answer):
                result = select_answer_branch(self.config, answer)
                self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
                self.assertEqual(
                    result.hint_text,
                    "我们一起看看图里的小动物和球，再想一想吧。",
                )
                self.assertEqual(result.citations, ("ev-page-1",))
                self.assertFalse(result.is_follow_up)
                self.assertFalse(result.ended)
                self.assertEqual(result.reason, "empty_answer")

    def test_empty_answer_stays_uncertain_even_with_skip_classification(self):
        result = select_answer_branch(
            self.config,
            "   ",
            explicit_branch="skip",
        )
        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.reason, "empty_answer")
        self.assertFalse(result.is_follow_up)

    def test_ambiguous_examples_across_branches_use_uncertain_hint(self):
        ambiguous_config = BranchConfig(
            book_edition=BOOK,
            main_question_id=QUESTION,
            allowed_citations=ALLOWED,
            branches={
                BranchType.CORRECT: BranchSpec(
                    hint_text="答对",
                    citations=("ev-page-1",),
                    examples=("球",),
                ),
                BranchType.PARTIALLY_RELEVANT: BranchSpec(
                    hint_text="追问",
                    citations=("ev-page-2",),
                    examples=("球",),
                ),
                BranchType.UNCERTAIN: BranchSpec(
                    hint_text="不确定提示",
                    citations=("ev-page-1",),
                ),
            },
        )
        result = select_answer_branch(ambiguous_config, "球！")

        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.hint_text, "不确定提示")
        self.assertEqual(result.citations, ("ev-page-1",))
        self.assertFalse(result.is_follow_up)
        self.assertFalse(result.ended)
        self.assertEqual(result.reason, "ambiguous_examples")

    def test_conflicting_or_multiple_explicit_classifications_use_uncertain(self):
        conflict = select_answer_branch(
            self.config,
            "小狗把球叼走了",
            explicit_branch="partial",
        )
        self.assertEqual(conflict.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(conflict.reason, "conflicting_classification")
        self.assertFalse(conflict.is_follow_up)

        multiple = select_answer_branch(
            self.config,
            "这是一个没有示例的回答",
            explicit_branch="correct",
            classification="skip",
        )
        self.assertEqual(multiple.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(multiple.reason, "ambiguous_classification")
        self.assertEqual(multiple.citations, ("ev-page-1",))
        self.assertFalse(multiple.is_follow_up)

    def test_explicit_classification_selects_only_reviewed_branches(self):
        result = select_answer_branch(
            self.config,
            "好像是那只狗做的",
            explicit_branch=BranchType.CORRECT,
        )
        self.assertEqual(result.branch_type, BranchType.CORRECT)
        self.assertEqual(result.hint_text, "答对啦，你找到了关键线索。")
        self.assertTrue(result.ended)

        partial = select_answer_branch(
            self.config,
            "我也不知道该怎么说",
            classification="partially-relevant",
        )
        self.assertEqual(partial.branch_type, BranchType.PARTIALLY_RELEVANT)
        self.assertEqual(
            partial.hint_text,
            "你说到了球，那再看看是谁把球拿走的？",
        )
        self.assertTrue(partial.is_follow_up)
        self.assertFalse(partial.ended)

        skipped = select_answer_branch(
            self.config,
            "嗯",
            semantic_branch={"branch": "skip"},
        )
        self.assertEqual(skipped.branch_type, BranchType.SKIP)
        self.assertTrue(skipped.ended)

    def test_explicit_classification_cannot_generate_unreviewed_text(self):
        minimal_config = BranchConfig(
            book_edition=BOOK,
            main_question_id=QUESTION,
            allowed_citations=ALLOWED,
            branches={
                BranchType.UNCERTAIN: BranchSpec(
                    hint_text="只使用审核过的提示。",
                    citations=("ev-page-1",),
                ),
            },
        )
        result = select_answer_branch(
            minimal_config,
            "我认为这是一个新生成的答案",
            explicit_branch="correct",
        )

        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.hint_text, "只使用审核过的提示。")
        self.assertEqual(result.citations, ("ev-page-1",))
        self.assertFalse(result.ended)
        self.assertFalse(result.is_follow_up)
        self.assertEqual(result.reason, "missing_branch")

        invalid = select_answer_branch(
            self.config,
            "任何回答",
            explicit_branch="free_form_generated_answer",
        )
        self.assertEqual(invalid.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(invalid.reason, "invalid_classification")
        self.assertEqual(
            invalid.hint_text,
            "我们一起看看图里的小动物和球，再想一想吧。",
        )

    def test_cross_edition_context_is_rejected(self):
        result = select_answer_branch(
            self.config,
            "小狗把球叼走了",
            book_edition="book-v2",
        )

        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.hint_text, SAFE_UNCERTAIN_HINT)
        self.assertEqual(result.citations, ())
        self.assertTrue(result.ended)
        self.assertFalse(result.is_follow_up)
        self.assertEqual(result.reason, "cross_edition")

    def test_cross_edition_branch_citation_is_rejected(self):
        raw_config = {
            "book_edition": BOOK,
            "main_question_id": QUESTION,
            "allowed_citations": list(ALLOWED),
            "reviewed": True,
            "branches": {
                "correct": {
                    "hint_text": "正确",
                    "citations": [EvidenceRef("book-v2", "ev-page-1")],
                    "examples": ["正确回答"],
                },
                "uncertain": {
                    "hint_text": "不确定",
                    "citations": ["ev-page-1"],
                },
            },
        }
        result = select_answer_branch(raw_config, "正确回答")

        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.hint_text, SAFE_UNCERTAIN_HINT)
        self.assertEqual(result.citations, ())
        self.assertTrue(result.ended)
        self.assertEqual(result.reason, "cross_edition")

    def test_cross_edition_allowed_citation_is_rejected(self):
        raw_config = {
            "book_edition": BOOK,
            "main_question_id": QUESTION,
            "allowed_citations": [EvidenceRef("book-v2", "ev-page-1")],
            "reviewed": True,
            "branches": {
                "uncertain": {
                    "hint_text": "不确定",
                    "citations": ["ev-page-1"],
                },
            },
        }
        result = select_answer_branch(raw_config, "回答")

        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.hint_text, SAFE_UNCERTAIN_HINT)
        self.assertEqual(result.citations, ())
        self.assertTrue(result.ended)
        self.assertEqual(result.reason, "cross_edition")

    def test_illegal_branch_citation_falls_back_safely(self):
        branches = dict(self.config.branches)
        branches[BranchType.CORRECT] = BranchSpec(
            hint_text="答对",
            citations=("ev-not-allowed",),
            examples=("小狗把球叼走了",),
        )
        config = BranchConfig(
            book_edition=BOOK,
            main_question_id=QUESTION,
            allowed_citations=ALLOWED,
            branches=branches,
        )
        result = select_answer_branch(config, "小狗把球叼走了")

        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(
            result.hint_text,
            "我们一起看看图里的小动物和球，再想一想吧。",
        )
        self.assertEqual(result.citations, ("ev-page-1",))
        self.assertNotIn("ev-not-allowed", result.citations)
        self.assertFalse(result.is_follow_up)
        self.assertFalse(result.ended)
        self.assertEqual(result.reason, "invalid_citation")

        bad_uncertain = dict(self.config.branches)
        bad_uncertain[BranchType.UNCERTAIN] = BranchSpec(
            hint_text="不能使用的提示",
            citations=("ev-not-allowed",),
        )
        config2 = BranchConfig(
            book_edition=BOOK,
            main_question_id=QUESTION,
            allowed_citations=ALLOWED,
            branches=bad_uncertain,
        )
        result2 = select_answer_branch(config2, "完全未覆盖的回答")
        self.assertEqual(result2.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result2.hint_text, SAFE_UNCERTAIN_HINT)
        self.assertEqual(result2.citations, ())
        self.assertTrue(result2.ended)
        self.assertEqual(result2.reason, "invalid_citation")

    def test_illegal_skip_citation_does_not_end_as_skip(self):
        branches = dict(self.config.branches)
        branches[BranchType.SKIP] = BranchSpec(
            hint_text="跳过",
            citations=("ev-not-allowed",),
            examples=("跳过",),
        )
        config = BranchConfig(
            book_edition=BOOK,
            main_question_id=QUESTION,
            allowed_citations=ALLOWED,
            branches=branches,
        )
        result = select_answer_branch(config, "跳过")

        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.citations, ("ev-page-1",))
        self.assertFalse(result.ended)
        self.assertFalse(result.is_follow_up)
        self.assertEqual(result.reason, "invalid_citation")

    def test_question_binding_mismatch_is_rejected(self):
        mismatch = select_answer_branch(
            self.config,
            "小狗把球叼走了",
            question_id="q-other",
        )
        self.assertEqual(mismatch.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(mismatch.hint_text, SAFE_UNCERTAIN_HINT)
        self.assertEqual(mismatch.citations, ())
        self.assertTrue(mismatch.ended)
        self.assertEqual(mismatch.reason, "question_mismatch")

        conflicting = select_answer_branch(
            self.config,
            "小狗把球叼走了",
            question_id=QUESTION,
            main_question_id="q-other",
        )
        self.assertEqual(conflicting.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(conflicting.reason, "question_mismatch")

        matched = select_answer_branch(
            self.config,
            "小狗把球叼走了",
            question_id=QUESTION,
            main_question_id=QUESTION,
        )
        self.assertEqual(matched.branch_type, BranchType.CORRECT)

    def test_dict_configuration_and_top_level_examples_are_supported(self):
        raw_config = {
            "book_edition": BOOK,
            "main_question_id": QUESTION,
            "allowed_citations": ["ev-1", "ev-2"],
            "reviewed": True,
            "branches": {
                "correct": {
                    "hint": "答对了。",
                    "citations": ["ev-1"],
                },
                "partial": {
                    "prompt_text": "再想一想？",
                    "citations": ["ev-2"],
                },
                "uncertain": {
                    "message": "不确定的提示。",
                    "citations": ["ev-1"],
                },
                "skip": {
                    "text": "先跳过吧。",
                    "citations": [],
                },
            },
            "examples": [
                {"answer": " reviewed correct answer ", "branch": "correct"},
                {
                    "answer": "reviewed partial answer",
                    "branch": "partially_relevant",
                },
                {"answer": "reviewed skip answer", "branch": "skip"},
            ],
        }

        correct = select_answer_branch(raw_config, "Reviewed correct answer！")
        self.assertEqual(correct.branch_type, BranchType.CORRECT)
        self.assertEqual(correct.hint_text, "答对了。")
        self.assertEqual(correct.citations, ("ev-1",))
        self.assertTrue(correct.ended)

        partial = select_answer_branch(raw_config, "reviewed partial answer")
        self.assertEqual(partial.branch_type, BranchType.PARTIALLY_RELEVANT)
        self.assertEqual(partial.hint_text, "再想一想？")
        self.assertEqual(partial.citations, ("ev-2",))
        self.assertTrue(partial.is_follow_up)
        self.assertFalse(partial.ended)

        skipped = select_answer_branch(raw_config, "reviewed skip answer")
        self.assertEqual(skipped.branch_type, BranchType.SKIP)
        self.assertTrue(skipped.ended)

    def test_examples_bound_to_other_edition_or_question_are_not_matched(self):
        raw_config = {
            "book_edition": BOOK,
            "main_question_id": QUESTION,
            "allowed_citations": list(ALLOWED),
            "reviewed": True,
            "branches": {
                "correct": {
                    "hint_text": "正确",
                    "citations": ["ev-page-1"],
                },
                "uncertain": {
                    "hint_text": "不确定提示",
                    "citations": ["ev-page-1"],
                },
            },
            "examples": [
                {
                    "answer": "跨版示例",
                    "branch": "correct",
                    "book_edition": "book-v2",
                },
                {
                    "answer": "跨题示例",
                    "branch": "correct",
                    "question_id": "q-other",
                },
            ],
        }

        cross_edition = select_answer_branch(raw_config, "跨版示例")
        self.assertEqual(cross_edition.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(cross_edition.hint_text, "不确定提示")
        self.assertEqual(cross_edition.reason, "uncovered_answer")

        cross_question = select_answer_branch(raw_config, "跨题示例")
        self.assertEqual(cross_question.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(cross_question.hint_text, "不确定提示")
        self.assertEqual(cross_question.reason, "uncovered_answer")

    def test_edition_qualified_citations_are_normalized_to_allowed_ids(self):
        raw_config = {
            "book_edition": BOOK,
            "main_question_id": QUESTION,
            "allowed_citations": [
                EvidenceRef(BOOK, "ev-1"),
                "ev-2",
            ],
            "reviewed": True,
            "branches": {
                "correct": {
                    "hint_text": "对",
                    "citations": ["book-v1::ev-1"],
                    "examples": ["对答案"],
                },
                "uncertain": {
                    "hint_text": "不确定",
                    "citations": [EvidenceRef(BOOK, "ev-2")],
                },
            },
        }

        result = select_answer_branch(raw_config, "对答案")
        self.assertEqual(result.branch_type, BranchType.CORRECT)
        self.assertEqual(result.citations, ("ev-1",))
        self.assertTrue(result.ended)

    def test_unreviewed_and_malformed_configs_fall_back_safely(self):
        unreviewed = {
            "book_edition": BOOK,
            "main_question_id": QUESTION,
            "allowed_citations": list(ALLOWED),
            "reviewed": False,
            "branches": {
                "uncertain": {"hint_text": "未审核提示"},
            },
        }
        result = select_answer_branch(unreviewed, "小狗把球叼走了")
        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.hint_text, SAFE_UNCERTAIN_HINT)
        self.assertEqual(result.citations, ())
        self.assertTrue(result.ended)
        self.assertEqual(result.reason, "unreviewed_config")

        draft_status = dict(unreviewed)
        draft_status["reviewed"] = True
        draft_status["status"] = "draft"
        result2 = select_answer_branch(draft_status, "回答")
        self.assertEqual(result2.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result2.hint_text, SAFE_UNCERTAIN_HINT)
        self.assertEqual(result2.reason, "unreviewed_config")

        malformed_inputs = (
            None,
            123,
            {},
            {
                "book_edition": BOOK,
                "main_question_id": QUESTION,
                "branches": {},
            },
            {
                "book_edition": BOOK,
                "main_question_id": QUESTION,
                "branches": {"correct": {"citations": ["ev-page-1"]}},
            },
        )
        for bad_config in malformed_inputs:
            with self.subTest(bad_config=bad_config):
                fallback = select_answer_branch(bad_config, "回答")
                self.assertEqual(fallback.branch_type, BranchType.UNCERTAIN)
                self.assertEqual(fallback.hint_text, SAFE_UNCERTAIN_HINT)
                self.assertEqual(fallback.citations, ())
                self.assertTrue(fallback.ended)
                self.assertEqual(fallback.reason, "invalid_config")

    def test_invalid_state_falls_back_safely(self):
        result = select_answer_branch(
            self.config,
            "我看到球在地上",
            state=object(),
        )
        self.assertEqual(result.branch_type, BranchType.UNCERTAIN)
        self.assertEqual(result.hint_text, SAFE_UNCERTAIN_HINT)
        self.assertEqual(result.citations, ())
        self.assertTrue(result.ended)
        self.assertEqual(result.reason, "invalid_config")

    def test_result_and_configuration_are_immutable(self):
        result = select_answer_branch(self.config, "小狗把球叼走了")

        self.assertIsInstance(result, AnswerBranchResult)
        self.assertIsInstance(result, BranchResult)
        self.assertIsInstance(result.citations, tuple)
        self.assertIsInstance(self.config.branches, type(self.config.branches))
        with self.assertRaises(FrozenInstanceError):
            result.hint_text = "changed"  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            self.config.book_edition = "book-v2"  # type: ignore[misc]
        with self.assertRaises(TypeError):
            self.config.branches[BranchType.CORRECT] = self.config.branches[  # type: ignore[index]
                BranchType.UNCERTAIN
            ]

        spec = self.config.branches[BranchType.CORRECT]
        with self.assertRaises(FrozenInstanceError):
            spec.citations = ()  # type: ignore[misc]

        example = ReviewedExample("示例", branch_type="correct")
        self.assertEqual(example.answer, "示例")
        self.assertEqual(example.branch, BranchType.CORRECT)
        with self.assertRaises(FrozenInstanceError):
            example.answer_text = "changed"  # type: ignore[misc]

        self.assertEqual(result.prompt, result.hint_text)
        self.assertEqual(result.message, result.hint_text)
        self.assertEqual(result.refs, result.citations)


if __name__ == "__main__":
    unittest.main()
