import logging
import sys
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from software.server.app.ai.reader_qa.idle_questions import (  # noqa: E402
    Answer,
    Citation,
    ErrorCode,
    IdleQuestionHandler,
    IdleQuestionResult,
    IdleQuestionStatus,
    QuestionCategory,
    RefusalReason,
    ReviewedEvidence,
    handle_idle_question,
)


class SpyRetriever:
    """Records calls and returns a configured result or raises an error."""

    def __init__(self, result=None, error=None):
        self.calls = []
        self._result = result
        self._error = error

    def __call__(self, question):
        self.calls.append(question)
        if self._error is not None:
            raise self._error
        return self._result


def make_citation(source_id="kb-001", title="审核知识条目"):
    return Citation(
        source_id=source_id,
        title=title,
        url="https://example.invalid/knowledge/" + source_id,
    )


class IdleQuestionHandlerTests(unittest.TestCase):
    def test_three_allowed_categories_return_structured_answer_with_citations(self):
        cases = (
            (
                QuestionCategory.LITERACY,
                "“明”字怎么写？",
                "“明”字由“日”和“月”组成。",
            ),
            (
                QuestionCategory.SCIENCE,
                "为什么天空是蓝色的？",
                "大气散射使波长较短的蓝光更容易到达地面。",
            ),
            (
                QuestionCategory.COMMON_SENSE,
                "煮熟的鸡蛋怎么剥壳更容易？",
                "把煮熟的鸡蛋放入冷水中冷却后再剥壳更容易。",
            ),
        )

        for category, question, content in cases:
            with self.subTest(category=category):
                citation = make_citation(source_id="kb-" + category.value)
                evidence = ReviewedEvidence(
                    scope=category,
                    content=content,
                    citations=(citation,),
                )
                retriever = SpyRetriever(result=[evidence])

                result = IdleQuestionHandler(retriever).handle(
                    question,
                    category,
                )

                self.assertEqual(result.status, IdleQuestionStatus.ANSWERED)
                self.assertEqual(result.category, category)
                self.assertEqual(len(result.answers), 1)
                self.assertIsInstance(result.answers[0], Answer)
                self.assertEqual(result.answers[0].text, content)
                self.assertEqual(result.answers[0].scope, category)
                self.assertEqual(result.answers[0].citations, (citation,))
                self.assertEqual(result.citations, (citation,))
                self.assertIsNone(result.refusal_reason)
                self.assertIsNone(result.error_code)
                self.assertFalse(result.ticket_created)
                self.assertFalse(result.requires_authorization)
                self.assertEqual(retriever.calls, [question])

    def test_wrapper_returns_reviewed_answer_verbatim(self):
        evidence = ReviewedEvidence(
            scope=QuestionCategory.SCIENCE,
            content="水在标准大气压下约 100 摄氏度沸腾。",
            citations=(make_citation(),),
        )
        retriever = SpyRetriever(result=evidence)

        result = handle_idle_question(
            "水的沸点是多少？",
            QuestionCategory.SCIENCE,
            retrieve=retriever,
        )

        self.assertEqual(result.status, IdleQuestionStatus.ANSWERED)
        self.assertEqual(
            result.answer.text,
            "水在标准大气压下约 100 摄氏度沸腾。",
        )
        self.assertEqual(retriever.calls, ["水的沸点是多少？"])

    def test_chat_and_uncertain_are_refused_without_retrieval_or_ticket(self):
        evidence = ReviewedEvidence(
            scope=QuestionCategory.SCIENCE,
            content="不应被返回的内容。",
            citations=(make_citation(),),
        )
        cases = (
            (QuestionCategory.CHAT, RefusalReason.CHAT, "为什么天空是蓝色的？"),
            (QuestionCategory.UNCERTAIN, RefusalReason.UNCERTAIN, "这是什么字？"),
        )

        for category, reason, question in cases:
            with self.subTest(category=category):
                retriever = SpyRetriever(result=[evidence])

                result = IdleQuestionHandler(retriever).handle(
                    question,
                    category,
                )

                self.assertEqual(result.status, IdleQuestionStatus.REFUSED)
                self.assertEqual(result.category, category)
                self.assertEqual(result.refusal_reason, reason)
                self.assertEqual(result.answers, ())
                self.assertEqual(result.citations, ())
                self.assertIsNone(result.answer)
                self.assertFalse(result.ticket_created)
                self.assertFalse(result.requires_authorization)
                self.assertEqual(retriever.calls, [])

    def test_out_of_scope_and_invalid_classification_do_not_call_retriever(self):
        cases = (
            (QuestionCategory.OUT_OF_SCOPE, RefusalReason.OUT_OF_SCOPE),
            ("体育赛事", RefusalReason.INVALID_CLASSIFICATION),
            (None, RefusalReason.INVALID_CLASSIFICATION),
        )

        for classification, reason in cases:
            with self.subTest(classification=classification):
                retriever = SpyRetriever(
                    result=ReviewedEvidence(
                        scope=QuestionCategory.COMMON_SENSE,
                        content="不应被返回。",
                        citations=(make_citation(),),
                    )
                )

                result = IdleQuestionHandler(retriever).handle(
                    "今天有什么新闻？",
                    classification,
                )

                self.assertEqual(result.status, IdleQuestionStatus.REFUSED)
                self.assertEqual(result.refusal_reason, reason)
                self.assertEqual(result.answers, ())
                self.assertFalse(result.ticket_created)
                self.assertEqual(retriever.calls, [])

    def test_blank_question_does_not_call_retriever(self):
        retriever = SpyRetriever(result=None)

        result = IdleQuestionHandler(retriever).handle(
            "   ",
            QuestionCategory.LITERACY,
        )

        self.assertEqual(result.status, IdleQuestionStatus.REFUSED)
        self.assertEqual(result.refusal_reason, RefusalReason.INVALID_QUESTION)
        self.assertEqual(result.answers, ())
        self.assertFalse(result.ticket_created)
        self.assertEqual(retriever.calls, [])

    def test_classification_is_taken_from_caller_not_question_text(self):
        retriever = SpyRetriever(result=None)

        result = handle_idle_question(
            "请给我讲一个笑话",
            QuestionCategory.SCIENCE,
            retrieve=retriever,
        )

        self.assertEqual(
            result.status,
            IdleQuestionStatus.PENDING_AUTHORIZATION,
        )
        self.assertEqual(retriever.calls, ["请给我讲一个笑话"])

    def test_missing_evidence_returns_pending_for_authorization(self):
        for raw_result in (None, (), []):
            with self.subTest(raw_result=raw_result):
                question = "为什么会打雷？"
                retriever = SpyRetriever(result=raw_result)

                result = IdleQuestionHandler(retriever).handle(
                    question,
                    QuestionCategory.SCIENCE,
                )

                self.assertEqual(
                    result.status,
                    IdleQuestionStatus.PENDING_AUTHORIZATION,
                )
                self.assertEqual(result.category, QuestionCategory.SCIENCE)
                self.assertEqual(result.answers, ())
                self.assertEqual(result.citations, ())
                self.assertIsNone(result.answer)
                self.assertIsNone(result.refusal_reason)
                self.assertIsNone(result.error_code)
                self.assertFalse(result.ticket_created)
                self.assertTrue(result.requires_authorization)
                self.assertEqual(retriever.calls, [question])

    def test_illegal_citations_are_refused_without_answer(self):
        cases = (
            (
                (),
                RefusalReason.MISSING_CITATIONS,
            ),
            (
                None,
                RefusalReason.MISSING_CITATIONS,
            ),
            (
                (Citation(source_id="", title="标题"),),
                RefusalReason.INVALID_CITATION,
            ),
            (
                (Citation(source_id="kb-1", title="   "),),
                RefusalReason.INVALID_CITATION,
            ),
            (
                (Citation(source_id="kb-1", title="标题", url="   "),),
                RefusalReason.INVALID_CITATION,
            ),
            (
                ("not-a-citation",),
                RefusalReason.INVALID_CITATION,
            ),
        )

        for citations, reason in cases:
            with self.subTest(reason=reason, citations=citations):
                question = "“人”字有几画？"
                evidence = ReviewedEvidence(
                    scope=QuestionCategory.LITERACY,
                    content="“人”字有两画。",
                    citations=citations,
                )
                retriever = SpyRetriever(result=[evidence])

                result = IdleQuestionHandler(retriever).handle(
                    question,
                    QuestionCategory.LITERACY,
                )

                self.assertEqual(result.status, IdleQuestionStatus.REFUSED)
                self.assertEqual(result.refusal_reason, reason)
                self.assertEqual(result.answers, ())
                self.assertEqual(result.citations, ())
                self.assertIsNone(result.answer)
                self.assertFalse(result.ticket_created)
                self.assertEqual(retriever.calls, [question])

    def test_cross_scope_evidence_is_refused_without_partial_answer(self):
        literacy_evidence = ReviewedEvidence(
            scope=QuestionCategory.LITERACY,
            content="识字内容。",
            citations=(make_citation(source_id="kb-lit"),),
        )
        science_evidence = ReviewedEvidence(
            scope=QuestionCategory.SCIENCE,
            content="科普内容。",
            citations=(make_citation(source_id="kb-sci"),),
        )

        cases = (
            (QuestionCategory.LITERACY, [science_evidence]),
            (
                QuestionCategory.SCIENCE,
                [science_evidence, literacy_evidence],
            ),
        )

        for category, raw_result in cases:
            with self.subTest(category=category):
                retriever = SpyRetriever(result=raw_result)

                result = IdleQuestionHandler(retriever).handle(
                    "跨范围问题",
                    category,
                )

                self.assertEqual(result.status, IdleQuestionStatus.REFUSED)
                self.assertEqual(
                    result.refusal_reason,
                    RefusalReason.CROSS_SCOPE,
                )
                self.assertEqual(result.answers, ())
                self.assertEqual(result.citations, ())
                self.assertFalse(result.ticket_created)
                self.assertEqual(retriever.calls, ["跨范围问题"])

    def test_invalid_or_empty_evidence_is_refused_without_free_generation(self):
        cases = (
            ("not-evidence", RefusalReason.INVALID_EVIDENCE),
            (
                [
                    ReviewedEvidence(
                        scope=QuestionCategory.COMMON_SENSE,
                        content="   ",
                        citations=(make_citation(),),
                    )
                ],
                RefusalReason.INVALID_EVIDENCE,
            ),
            (
                [
                    {
                        "scope": QuestionCategory.COMMON_SENSE,
                        "content": "未审核内容",
                        "citations": [make_citation()],
                    }
                ],
                RefusalReason.INVALID_EVIDENCE,
            ),
        )

        for raw_result, reason in cases:
            with self.subTest(raw_result=raw_result):
                retriever = SpyRetriever(result=raw_result)

                result = IdleQuestionHandler(retriever).handle(
                    "常见问题",
                    QuestionCategory.COMMON_SENSE,
                )

                self.assertEqual(result.status, IdleQuestionStatus.REFUSED)
                self.assertEqual(result.refusal_reason, reason)
                self.assertEqual(result.answers, ())
                self.assertIsNone(result.answer)
                self.assertFalse(result.ticket_created)
                self.assertEqual(retriever.calls, ["常见问题"])

    def test_retrieval_exception_is_handled_safely_and_traceably(self):
        question = "为什么水会结冰？"
        secret_message = "database password should never leak"
        retriever = SpyRetriever(error=RuntimeError(secret_message))
        logger = logging.getLogger("test.idle_questions.exception")

        with self.assertLogs(logger, level="WARNING") as captured:
            result = IdleQuestionHandler(
                retriever,
                logger=logger,
            ).handle(question, QuestionCategory.SCIENCE)

        self.assertEqual(result.status, IdleQuestionStatus.ERROR)
        self.assertEqual(result.error_code, ErrorCode.RETRIEVAL_ERROR)
        self.assertEqual(result.category, QuestionCategory.SCIENCE)
        self.assertEqual(result.answers, ())
        self.assertEqual(result.citations, ())
        self.assertIsNone(result.answer)
        self.assertIsNone(result.refusal_reason)
        self.assertFalse(result.ticket_created)
        self.assertTrue(result.trace_id)
        self.assertEqual(retriever.calls, [question])

        log_output = "\n".join(captured.output)
        self.assertIn(result.trace_id, log_output)
        self.assertIn("RuntimeError", log_output)
        self.assertNotIn(secret_message, log_output)
        self.assertTrue(
            any(record.trace_id == result.trace_id for record in captured.records)
        )


if __name__ == "__main__":
    unittest.main()
