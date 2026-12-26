"""Tests for R18-01 server-side question drafts and review."""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from software.server.app.ai.followup.question_drafts import (
    BookEdition,
    ConflictError,
    DraftNotFoundError,
    DraftStatus,
    EditionMismatchError,
    EvidenceParagraphNotFoundError,
    InsertionParagraphNotFoundError,
    InvalidCandidateError,
    InvalidModelOutputError,
    Paragraph,
    QuestionCandidate,
    QuestionDraftService,
    QuoteMismatchError,
    RejectedDraftError,
    ReviewDecision,
    UnreviewedDraftError,
    ValidationError,
    validate_candidate,
)


class QuestionDraftTests(unittest.TestCase):
    def setUp(self) -> None:
        self.edition = BookEdition(
            edition_id="book-001",
            version="v1",
            paragraphs=(
                Paragraph("p1", "人工智能是研究如何让机器表现出智能行为的学科。"),
                Paragraph("p2", "机器学习是人工智能的重要分支，通过数据训练模型。"),
                Paragraph("p3", "监督学习使用带标签的数据进行训练。"),
            ),
        )
        self.candidate_data = {
            "question": "什么是机器学习？",
            "reference_answer": "机器学习是人工智能的重要分支，通过数据训练模型。",
            "evidence_paragraph_id": "p2",
            "evidence_quote": "机器学习是人工智能的重要分支",
            "insertion_paragraph_id": "p3",
            "edition_id": "book-001",
            "version": "v1",
        }
        self.service = QuestionDraftService()

    def test_valid_review_and_publish_exposes_only_published_drafts(self) -> None:
        draft = self.service.create_draft(self.edition, self.candidate_data)
        self.assertEqual(draft.status, DraftStatus.DRAFT)
        self.assertIsNone(draft.reviewer_id)
        self.assertIsNone(draft.review_decision)
        self.assertEqual(draft.revision, 1)
        self.assertEqual(draft.question, self.candidate_data["question"])
        self.assertEqual(
            draft.reference_answer, self.candidate_data["reference_answer"]
        )
        self.assertEqual(draft.edition_id, "book-001")
        self.assertEqual(draft.version, "v1")
        self.assertEqual(self.service.published_drafts(), ())

        reviewed = self.service.review(
            draft.draft_id,
            decision="approve",
            reviewer_id="reviewer-1",
            expected_revision=1,
        )
        self.assertEqual(reviewed.status, DraftStatus.APPROVED)
        self.assertEqual(reviewed.reviewer_id, "reviewer-1")
        self.assertEqual(reviewed.review_decision, ReviewDecision.APPROVE)
        self.assertEqual(reviewed.revision, 2)
        self.assertEqual(self.service.published_drafts(), ())

        published = self.service.publish(
            draft.draft_id,
            expected_revision=2,
        )
        self.assertEqual(published.status, DraftStatus.PUBLISHED)
        self.assertEqual(published.reviewer_id, "reviewer-1")
        self.assertEqual(published.revision, 3)
        self.assertEqual(self.service.get_draft(draft.draft_id), published)
        self.assertEqual(self.service.published_drafts(), (published,))
        self.assertEqual(
            self.service.published_drafts(edition_id="book-001", version="v1"),
            (published,),
        )
        self.assertEqual(self.service.published_drafts(version="v2"), ())

    def test_unreviewed_draft_cannot_publish(self) -> None:
        draft = self.service.create_draft(self.edition, self.candidate_data)
        with self.assertRaises(UnreviewedDraftError):
            self.service.publish(draft.draft_id)
        self.assertEqual(
            self.service.get_draft(draft.draft_id).status, DraftStatus.DRAFT
        )
        self.assertEqual(self.service.published_drafts(), ())

    def test_rejected_draft_cannot_publish(self) -> None:
        draft = self.service.create_draft(self.edition, self.candidate_data)
        rejected = self.service.review(
            draft.draft_id,
            decision=ReviewDecision.REJECT,
            reviewer_id="reviewer-2",
        )
        self.assertEqual(rejected.status, DraftStatus.REJECTED)
        self.assertEqual(rejected.reviewer_id, "reviewer-2")
        self.assertEqual(rejected.review_decision, ReviewDecision.REJECT)
        self.assertEqual(rejected.revision, 2)

        with self.assertRaises(RejectedDraftError):
            self.service.publish(draft.draft_id)
        self.assertEqual(
            self.service.get_draft(draft.draft_id).status, DraftStatus.REJECTED
        )
        self.assertEqual(self.service.published_drafts(), ())

    def test_wrong_quote_is_rejected(self) -> None:
        candidate = dict(
            self.candidate_data,
            evidence_quote="这句话不在证据段原文中",
        )
        with self.assertRaises(QuoteMismatchError):
            self.service.create_draft(self.edition, candidate)

        # Quote must be in the evidence paragraph itself, not just anywhere.
        candidate = dict(
            self.candidate_data,
            evidence_paragraph_id="p1",
            evidence_quote="机器学习是人工智能的重要分支",
            insertion_paragraph_id="p3",
        )
        with self.assertRaises(QuoteMismatchError):
            self.service.create_draft(self.edition, candidate)

    def test_missing_evidence_or_insertion_paragraph_is_rejected(self) -> None:
        bad_evidence = dict(self.candidate_data, evidence_paragraph_id="missing")
        with self.assertRaises(EvidenceParagraphNotFoundError):
            self.service.create_draft(self.edition, bad_evidence)

        bad_insertion = dict(
            self.candidate_data, insertion_paragraph_id="missing"
        )
        with self.assertRaises(InsertionParagraphNotFoundError):
            self.service.create_draft(self.edition, bad_insertion)

        self.assertEqual(self.service.published_drafts(), ())

    def test_cross_edition_and_version_are_rejected(self) -> None:
        wrong_version = dict(self.candidate_data, version="v2")
        with self.assertRaises(EditionMismatchError):
            self.service.create_draft(self.edition, wrong_version)

        wrong_edition = dict(self.candidate_data, edition_id="book-999")
        with self.assertRaises(EditionMismatchError):
            self.service.create_draft(self.edition, wrong_edition)

        other_edition = BookEdition(
            edition_id="book-002",
            version="v2",
            paragraphs=(
                Paragraph("p1", "另一版的段落原文。"),
                Paragraph("p2", "另一版中机器学习相关内容已改写。"),
                Paragraph("p3", "另一版的插入段。"),
            ),
        )
        cross_edition_candidate = {
            "question": "什么是机器学习？",
            "reference_answer": "机器学习是人工智能的重要分支。",
            "evidence_paragraph_id": "p2",
            "evidence_quote": "机器学习是人工智能的重要分支",
            "insertion_paragraph_id": "p3",
        }
        with self.assertRaises(QuoteMismatchError):
            validate_candidate(other_edition, cross_edition_candidate)

        # A candidate carrying the other edition's version still fails version check.
        with self.assertRaises(EditionMismatchError):
            validate_candidate(
                other_edition,
                dict(cross_edition_candidate, version="v1"),
            )

    def test_records_are_immutable_and_snapshots_are_preserved(self) -> None:
        candidate = QuestionCandidate.from_mapping(self.candidate_data)
        draft = self.service.create_draft(self.edition, candidate)

        with self.assertRaises(FrozenInstanceError):
            draft.status = DraftStatus.APPROVED
        with self.assertRaises(FrozenInstanceError):
            candidate.question = "被篡改的题目"
        with self.assertRaises(FrozenInstanceError):
            self.edition.version = "v2"

        reviewed = self.service.review(
            draft.draft_id,
            decision="approve",
            reviewer_id="reviewer-1",
        )
        self.assertIsNot(reviewed, draft)
        self.assertEqual(draft.status, DraftStatus.DRAFT)
        self.assertIsNone(draft.reviewer_id)
        self.assertEqual(draft.revision, 1)
        self.assertEqual(reviewed.status, DraftStatus.APPROVED)
        self.assertEqual(reviewed.revision, 2)

        published = self.service.publish(draft.draft_id)
        self.assertIsNot(published, reviewed)
        self.assertEqual(reviewed.status, DraftStatus.APPROVED)
        self.assertEqual(reviewed.revision, 2)
        self.assertEqual(published.status, DraftStatus.PUBLISHED)
        self.assertEqual(published.revision, 3)

    def test_duplicate_review_and_publish_are_idempotent(self) -> None:
        draft = self.service.create_draft(self.edition, self.candidate_data)
        reviewed = self.service.review(
            draft.draft_id,
            decision="approve",
            reviewer_id="reviewer-1",
            expected_revision=1,
        )
        duplicate_review = self.service.review(
            draft.draft_id,
            decision="approve",
            reviewer_id="reviewer-1",
            expected_revision=1,
        )
        self.assertIs(duplicate_review, reviewed)
        self.assertEqual(duplicate_review.revision, 2)
        self.assertEqual(self.service.get_draft(draft.draft_id), reviewed)

        published = self.service.publish(draft.draft_id, expected_revision=2)
        duplicate_publish = self.service.publish(
            draft.draft_id, expected_revision=2
        )
        self.assertIs(duplicate_publish, published)
        self.assertEqual(duplicate_publish.revision, 3)

        # Retried approval after publication is still the same logical review.
        repeated_approval = self.service.review(
            draft.draft_id,
            decision="approve",
            reviewer_id="reviewer-1",
            expected_revision=1,
        )
        self.assertIs(repeated_approval, published)
        self.assertEqual(
            self.service.get_draft(draft.draft_id).status, DraftStatus.PUBLISHED
        )

        rejected_draft = self.service.create_draft(
            self.edition, self.candidate_data
        )
        rejected = self.service.review(
            rejected_draft.draft_id,
            decision="reject",
            reviewer_id="reviewer-2",
        )
        duplicate_rejection = self.service.review(
            rejected_draft.draft_id,
            decision="reject",
            reviewer_id="reviewer-2",
        )
        self.assertIs(duplicate_rejection, rejected)
        self.assertEqual(duplicate_rejection.revision, 2)

    def test_conflicting_review_and_publish_are_rejected(self) -> None:
        draft = self.service.create_draft(self.edition, self.candidate_data)

        with self.assertRaises(ConflictError):
            self.service.review(
                draft.draft_id,
                decision="approve",
                reviewer_id="reviewer-1",
                expected_revision=99,
            )
        self.assertEqual(
            self.service.get_draft(draft.draft_id).status, DraftStatus.DRAFT
        )
        self.assertEqual(self.service.get_draft(draft.draft_id).revision, 1)

        approved = self.service.review(
            draft.draft_id,
            decision="approve",
            reviewer_id="reviewer-1",
        )
        with self.assertRaises(ConflictError):
            self.service.review(
                draft.draft_id,
                decision="reject",
                reviewer_id="reviewer-1",
            )
        with self.assertRaises(ConflictError):
            self.service.review(
                draft.draft_id,
                decision="approve",
                reviewer_id="another-reviewer",
            )
        with self.assertRaises(ConflictError):
            self.service.publish(draft.draft_id, expected_revision=1)
        self.assertEqual(self.service.get_draft(draft.draft_id), approved)

        rejected_draft = self.service.create_draft(
            self.edition, self.candidate_data
        )
        self.service.review(
            rejected_draft.draft_id,
            decision="reject",
            reviewer_id="reviewer-2",
        )
        with self.assertRaises(ConflictError):
            self.service.review(
                rejected_draft.draft_id,
                decision="approve",
                reviewer_id="reviewer-2",
            )
        with self.assertRaises(ConflictError):
            self.service.review(
                rejected_draft.draft_id,
                decision="reject",
                reviewer_id="reviewer-3",
            )

    def test_invalid_inputs_are_rejected(self) -> None:
        candidate = QuestionCandidate.from_mapping(self.candidate_data)
        self.service.create_draft(
            self.edition, candidate, draft_id="fixed-draft"
        )
        with self.assertRaises(ConflictError):
            self.service.create_draft(
                self.edition, candidate, draft_id="fixed-draft"
            )

        with self.assertRaises(InvalidCandidateError):
            self.service.create_draft(self.edition, "not a mapping")
        with self.assertRaises(InvalidCandidateError):
            self.service.create_draft(self.edition, None)

        missing_answer = dict(self.candidate_data)
        del missing_answer["reference_answer"]
        with self.assertRaises(InvalidCandidateError):
            self.service.create_draft(self.edition, missing_answer)

        with self.assertRaises(InvalidCandidateError):
            QuestionCandidate(
                question="题目",
                reference_answer="",
                evidence_paragraph_id="p2",
                evidence_quote="机器学习",
                insertion_paragraph_id="p3",
            )

        with self.assertRaises(InvalidCandidateError):
            self.service.create_draft(
                self.edition, dict(self.candidate_data, question="   ")
            )
        with self.assertRaises(InvalidCandidateError):
            self.service.create_draft(
                self.edition, dict(self.candidate_data, extra="unexpected")
            )
        with self.assertRaises(InvalidCandidateError):
            self.service.create_draft(
                self.edition, dict(self.candidate_data, edition_id=123)
            )

        with self.assertRaises(ValidationError):
            self.service.create_draft(
                {"edition_id": "book-001"}, self.candidate_data
            )
        with self.assertRaises(ValidationError):
            BookEdition(
                edition_id="book-001",
                version="v1",
                paragraphs=(
                    Paragraph("p1", "第一段。"),
                    Paragraph("p1", "重复段落 ID。"),
                ),
            )
        with self.assertRaises(ValidationError):
            BookEdition.from_mapping(
                {"edition_id": "book-001", "version": "v1", "paragraphs": []}
            )
        with self.assertRaises(ValidationError):
            Paragraph.from_mapping({"paragraph_id": "p1"})
        with self.assertRaises(ValidationError):
            Paragraph.from_mapping({"paragraph_id": 1, "text": "x"})

        draft = self.service.create_draft(self.edition, self.candidate_data)
        with self.assertRaises(ValidationError):
            self.service.review(
                draft.draft_id,
                decision="maybe",
                reviewer_id="reviewer-1",
            )
        with self.assertRaises(ValidationError):
            self.service.review(
                draft.draft_id,
                decision="approve",
                reviewer_id="  ",
            )
        with self.assertRaises(ValidationError):
            self.service.review(
                draft.draft_id,
                decision="approve",
                reviewer_id="reviewer-1",
                expected_revision=0,
            )
        with self.assertRaises(ValidationError):
            self.service.review(
                draft.draft_id,
                decision="approve",
                reviewer_id="reviewer-1",
                expected_revision=True,
            )
        with self.assertRaises(ValidationError):
            self.service.publish(draft.draft_id, expected_revision="2")
        with self.assertRaises(DraftNotFoundError):
            self.service.get_draft("does-not-exist")
        with self.assertRaises(DraftNotFoundError):
            self.service.review(
                "does-not-exist",
                decision="approve",
                reviewer_id="reviewer-1",
            )
        self.assertEqual(
            self.service.get_draft(draft.draft_id).status, DraftStatus.DRAFT
        )


class AsyncFakeProvider:
    def __init__(self, response=None, *, error=None, delay=None, gate=None):
        self.response = response
        self.error = error
        self.delay = delay
        self.gate = gate
        self.calls = []
        self.started = asyncio.Event()

    async def generate(self, messages, stream=False):
        self.calls.append((messages, stream))
        self.started.set()
        if self.error is not None:
            raise self.error
        if self.gate is not None:
            await self.gate.wait()
        if self.delay is not None:
            await asyncio.sleep(self.delay)
        return self.response


class QuestionGenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.edition = BookEdition(
            edition_id="book-001",
            version="v1",
            paragraphs=(
                Paragraph("p1", "人工智能是研究如何让机器表现出智能行为的学科。"),
                Paragraph("p2", "机器学习是人工智能的重要分支，通过数据训练模型。"),
                Paragraph("p3", "监督学习使用带标签的数据进行训练。"),
            ),
        )
        self.candidate_data = {
            "question": "什么是机器学习？",
            "reference_answer": "机器学习是人工智能的重要分支，通过数据训练模型。",
            "evidence_paragraph_id": "p2",
            "evidence_quote": "机器学习是人工智能的重要分支",
            "insertion_paragraph_id": "p3",
            "edition_id": "book-001",
            "version": "v1",
        }
        self.service = QuestionDraftService()

    def _response_json(self, *candidates) -> str:
        if not candidates:
            candidates = (self.candidate_data,)
        return json.dumps(list(candidates), ensure_ascii=False)

    async def test_generation_success_creates_only_pending_drafts(self) -> None:
        second_candidate = dict(
            self.candidate_data,
            question="监督学习使用什么数据训练？",
            reference_answer="监督学习使用带标签的数据进行训练。",
            evidence_paragraph_id="p3",
            evidence_quote="监督学习使用带标签的数据进行训练",
            insertion_paragraph_id="p3",
        )
        provider = AsyncFakeProvider(
            self._response_json(self.candidate_data, second_candidate)
        )

        drafts = await self.service.generate_drafts(self.edition, provider)

        self.assertEqual(len(provider.calls), 1)
        messages, stream = provider.calls[0]
        self.assertIs(stream, False)
        self.assertIsInstance(messages, list)
        prompt_text = "\n".join(
            message["content"] for message in messages
        )
        self.assertIn("book-001", prompt_text)
        self.assertIn("v1", prompt_text)
        self.assertIn("JSON", prompt_text)
        for paragraph in self.edition.paragraphs:
            self.assertIn(paragraph.paragraph_id, prompt_text)
            self.assertIn(paragraph.text, prompt_text)

        self.assertEqual(len(drafts), 2)
        for draft, expected in zip(drafts, (self.candidate_data, second_candidate)):
            self.assertEqual(draft.status, DraftStatus.DRAFT)
            self.assertIsNone(draft.reviewer_id)
            self.assertIsNone(draft.review_decision)
            self.assertEqual(draft.revision, 1)
            self.assertEqual(draft.edition_id, "book-001")
            self.assertEqual(draft.version, "v1")
            self.assertEqual(draft.question, expected["question"])
            self.assertEqual(
                draft.reference_answer, expected["reference_answer"]
            )
            self.assertEqual(
                draft.evidence_paragraph_id, expected["evidence_paragraph_id"]
            )
            self.assertEqual(draft.evidence_quote, expected["evidence_quote"])
            self.assertEqual(
                draft.insertion_paragraph_id,
                expected["insertion_paragraph_id"],
            )

        self.assertEqual(self.service.published_drafts(), ())
        with self.assertRaises(UnreviewedDraftError):
            self.service.publish(drafts[0].draft_id)
        self.assertEqual(
            self.service.get_draft(drafts[0].draft_id).status,
            DraftStatus.DRAFT,
        )

    async def test_generated_draft_requires_explicit_review_to_publish(self) -> None:
        provider = AsyncFakeProvider(self._response_json())
        drafts = await self.service.generate_drafts(self.edition, provider)
        draft = drafts[0]

        with self.assertRaises(UnreviewedDraftError):
            self.service.publish(draft.draft_id)
        self.assertEqual(self.service.published_drafts(), ())

        reviewed = self.service.review(
            draft.draft_id,
            decision="approve",
            reviewer_id="reviewer-1",
        )
        self.assertEqual(reviewed.status, DraftStatus.APPROVED)
        self.assertEqual(self.service.published_drafts(), ())

        published = self.service.publish(draft.draft_id)
        self.assertEqual(published.status, DraftStatus.PUBLISHED)
        self.assertEqual(self.service.published_drafts(), (published,))

    async def test_provider_errors_and_timeouts_propagate_without_drafts(self) -> None:
        error = RuntimeError("upstream model failed")
        provider = AsyncFakeProvider(error=error)
        with self.assertRaises(RuntimeError) as caught:
            await self.service.generate_drafts(self.edition, provider)
        self.assertIs(caught.exception, error)

        timeout_error = TimeoutError("upstream timed out")
        provider = AsyncFakeProvider(error=timeout_error)
        with self.assertRaises(TimeoutError) as caught_timeout:
            await self.service.generate_drafts(self.edition, provider)
        self.assertIs(caught_timeout.exception, timeout_error)

        slow_provider = AsyncFakeProvider(
            self._response_json(), delay=1.0
        )
        with self.assertRaises((TimeoutError, asyncio.TimeoutError)):
            await self.service.generate_drafts(
                self.edition, slow_provider, timeout=0.01
            )

        self.assertEqual(self.service.published_drafts(), ())
        with self.assertRaises(DraftNotFoundError):
            self.service.get_draft("draft-0001")

    async def test_cancellation_propagates_without_creating_drafts(self) -> None:
        gate = asyncio.Event()
        provider = AsyncFakeProvider(
            self._response_json(), gate=gate
        )
        task = asyncio.create_task(
            self.service.generate_drafts(self.edition, provider)
        )
        await provider.started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        cancelled_provider = AsyncFakeProvider(error=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            await self.service.generate_drafts(
                self.edition, cancelled_provider
            )

        self.assertEqual(self.service.published_drafts(), ())
        with self.assertRaises(DraftNotFoundError):
            self.service.get_draft("draft-0001")

    async def test_invalid_json_and_malformed_candidates_are_rejected(self) -> None:
        for bad_output in (
            "not json",
            '{"question": "不是候选列表"}',
            "[]",
            "[1, 2]",
            "",
        ):
            provider = AsyncFakeProvider(bad_output)
            with self.assertRaises(InvalidModelOutputError):
                await self.service.generate_drafts(self.edition, provider)

        missing_field = {"question": "缺少字段的候选"}
        provider = AsyncFakeProvider(
            json.dumps([missing_field], ensure_ascii=False)
        )
        with self.assertRaises(InvalidCandidateError):
            await self.service.generate_drafts(self.edition, provider)

        self.assertEqual(self.service.published_drafts(), ())
        with self.assertRaises(DraftNotFoundError):
            self.service.get_draft("draft-0001")

    async def test_cross_edition_and_invalid_candidates_reject_all_drafts(self) -> None:
        wrong_version = dict(self.candidate_data, version="v2")
        provider = AsyncFakeProvider(
            self._response_json(self.candidate_data, wrong_version)
        )
        with self.assertRaises(EditionMismatchError):
            await self.service.generate_drafts(self.edition, provider)

        wrong_edition = dict(self.candidate_data, edition_id="book-999")
        provider = AsyncFakeProvider(self._response_json(wrong_edition))
        with self.assertRaises(EditionMismatchError):
            await self.service.generate_drafts(self.edition, provider)

        cross_edition_quote = dict(
            self.candidate_data,
            evidence_quote="另一版中机器学习相关内容已改写",
        )
        del cross_edition_quote["edition_id"]
        del cross_edition_quote["version"]
        provider = AsyncFakeProvider(
            self._response_json(cross_edition_quote)
        )
        with self.assertRaises(QuoteMismatchError):
            await self.service.generate_drafts(self.edition, provider)

        self.assertEqual(self.service.published_drafts(), ())
        with self.assertRaises(DraftNotFoundError):
            self.service.get_draft("draft-0001")


if __name__ == "__main__":
    unittest.main()
