"""Tests for R04-02 reviewed evidence retrieval (standard library only)."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from device.reader.dialogue.evidence import (  # noqa: E402
    DuplicateIdError,
    EvidenceIndex,
    EvidenceValidationError,
    InvalidCitationError,
    InvalidKnowledgeEntryError,
    KnowledgeEntry,
    RetrievalStatus,
    Segment,
    normalize_question,
    retrieve_evidence,
)


BOOK_ID = "book-device-guide"
EDITION_ID = "edition-2025-03"


def make_segment(
    segment_id: str,
    text: str,
    *,
    book_id: str = BOOK_ID,
    edition_id: str = EDITION_ID,
    include_version: bool = True,
) -> dict:
    segment = {"id": segment_id, "text": text}
    if include_version:
        segment["bookId"] = book_id
        segment["editionId"] = edition_id
    return segment


def make_entry(
    entry_id: str,
    segment_id: str,
    questions: list[str] | tuple[str, ...],
    answer: str,
    quote: str,
    **extra: object,
) -> dict:
    entry = {
        "id": entry_id,
        "segmentId": segment_id,
        "questions": list(questions),
        "answer": answer,
        "quote": quote,
    }
    entry.update(extra)
    return entry


class NormalizationAndRetrievalTests(unittest.TestCase):
    def test_normalization_collapses_whitespace_and_removes_question_marks(self):
        self.assertEqual(
            normalize_question("  如何\t重启\n设备？  "),
            "如何 重启 设备",
        )
        self.assertEqual(normalize_question("如何重启设备?"), "如何重启设备")
        self.assertEqual(
            normalize_question("如何重启设备？"),
            normalize_question("如何重启设备"),
        )

    def test_current_segment_is_preferred_over_other_segments(self):
        segments = [
            make_segment("seg-current", "长按电源键三秒可重启设备。"),
            make_segment("seg-other", "进入设置页面可恢复出厂设置。"),
        ]
        entries = [
            make_entry(
                "k-current",
                "seg-current",
                ["如何重启设备？"],
                "长按电源键三秒。",
                "长按电源键三秒可重启设备。",
            ),
            make_entry(
                "k-other",
                "seg-other",
                ["如何重启设备?"],
                "进入设置页面。",
                "进入设置页面可恢复出厂设置。",
            ),
        ]
        index = EvidenceIndex(segments, entries)

        result = index.retrieve(
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            current_segment_id="seg-current",
            query="  如何重启设备 ？ ",
        )

        self.assertEqual(result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(result.answer, "长按电源键三秒。")
        self.assertEqual(result.candidate_answers, ("长按电源键三秒。",))
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.entry_id, "k-current")
        self.assertEqual(match.segment_id, "seg-current")
        self.assertEqual(match.book_id, BOOK_ID)
        self.assertEqual(match.edition_id, EDITION_ID)
        self.assertTrue(match.in_current_segment)
        self.assertEqual(match.quote, "长按电源键三秒可重启设备。")
        self.assertEqual(match.quote_start, 0)
        self.assertEqual(match.quote_end, len(match.quote))
        self.assertEqual(match.matched_questions, ("如何重启设备？",))

    def test_falls_back_to_other_segment_in_same_book_and_edition(self):
        segments = [
            make_segment(
                "seg-current",
                "本页只介绍指示灯颜色。",
                include_version=False,
            ),
            make_segment(
                "seg-other",
                "按住电源键五秒可强制关机。",
                include_version=False,
            ),
        ]
        entries = [
            make_entry(
                "k-other",
                "seg-other",
                ["如何强制关机？"],
                "按住电源键五秒。",
                "按住电源键五秒可强制关机。",
            )
        ]

        result = retrieve_evidence(
            segments,
            entries,
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            current_segment_id="seg-current",
            query=" 如何强制关机? ",
        )

        self.assertEqual(result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(result.answer, "按住电源键五秒。")
        self.assertEqual(len(result.matches), 1)
        match = result.matches[0]
        self.assertEqual(match.entry_id, "k-other")
        self.assertEqual(match.segment_id, "seg-other")
        self.assertEqual(match.book_id, BOOK_ID)
        self.assertEqual(match.edition_id, EDITION_ID)
        self.assertFalse(match.in_current_segment)
        self.assertEqual(
            (match.quote_start, match.quote_end),
            (0, len("按住电源键五秒可强制关机。")),
        )
        self.assertEqual(match.matched_questions, ("如何强制关机？",))

    def test_multiple_distinct_answers_require_clarification(self):
        current_text = "设备过热时请停止使用并联系售后。请勿自行拆机。"
        other_text = "设备过热时请联系售后。"
        segments = [
            make_segment("seg-current", current_text),
            make_segment("seg-other", other_text),
        ]
        entries = [
            make_entry(
                "k-stop",
                "seg-current",
                ["设备过热怎么办？"],
                "停止使用并联系售后。",
                "设备过热时请停止使用并联系售后。",
            ),
            make_entry(
                "k-open",
                "seg-current",
                ["设备过热怎么办?"],
                "请勿自行拆机。",
                "请勿自行拆机。",
            ),
            make_entry(
                "k-other",
                "seg-other",
                ["设备过热怎么办？"],
                "送修。",
                "设备过热时请联系售后。",
            ),
        ]
        index = EvidenceIndex(segments, entries)

        result = index.retrieve(
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            current_segment_id="seg-current",
            query=" 设备过热怎么办 ？ ",
        )

        self.assertEqual(result.status, RetrievalStatus.NEEDS_CLARIFICATION)
        self.assertIsNone(result.answer)
        self.assertEqual(
            result.candidate_answers,
            ("停止使用并联系售后。", "请勿自行拆机。"),
        )
        self.assertEqual(
            tuple(match.entry_id for match in result.matches),
            ("k-stop", "k-open"),
        )
        self.assertTrue(all(match.in_current_segment for match in result.matches))

    def test_same_answer_from_multiple_matches_is_answered(self):
        text = "长按电源键可重启。也可在设置中选择重启。"
        segments = [
            Segment(
                id="seg-1",
                text=text,
                book_id=BOOK_ID,
                edition_id=EDITION_ID,
            )
        ]
        entries = [
            KnowledgeEntry(
                id="k-hardware",
                segment_id="seg-1",
                questions=("怎么重启？",),
                answer="长按电源键或在设置中重启。",
                quote="长按电源键可重启。",
            ),
            KnowledgeEntry(
                id="k-settings",
                segment_id="seg-1",
                questions=("怎么重启?",),
                answer="长按电源键或在设置中重启。",
                quote="也可在设置中选择重启。",
            ),
        ]
        index = EvidenceIndex(segments, entries)

        result = index.retrieve(
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            current_segment_id="seg-1",
            query="怎么重启？",
        )

        self.assertEqual(result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(result.answer, "长按电源键或在设置中重启。")
        self.assertEqual(
            result.candidate_answers,
            ("长按电源键或在设置中重启。",),
        )
        self.assertEqual(
            tuple(match.entry_id for match in result.matches),
            ("k-hardware", "k-settings"),
        )
        second_match = result.matches[1]
        expected_start = text.index("也可在设置中选择重启。")
        self.assertEqual(second_match.quote_start, expected_start)
        self.assertEqual(
            second_match.quote_end,
            expected_start + len("也可在设置中选择重启。"),
        )

    def test_unmatched_or_blank_query_returns_pending_without_answer(self):
        text = "长按电源键三秒可重启设备。"
        segments = [make_segment("seg-1", text)]
        entries = [
            make_entry(
                "k-restart",
                "seg-1",
                ["如何重启设备？"],
                "长按电源键三秒。",
                text,
            )
        ]
        index = EvidenceIndex(segments, entries)

        for query in ("如何清洁屏幕？", "   ？ "):
            with self.subTest(query=query):
                result = index.retrieve(
                    book_id=BOOK_ID,
                    edition_id=EDITION_ID,
                    current_segment_id="seg-1",
                    query=query,
                )
                self.assertEqual(result.status, RetrievalStatus.PENDING)
                self.assertIsNone(result.answer)
                self.assertEqual(result.matches, ())
                self.assertEqual(result.candidate_answers, ())


class ValidationTests(unittest.TestCase):
    def test_rejects_quote_that_is_missing_or_from_another_segment(self):
        segments = [
            make_segment("seg-a", "本页说明指示灯颜色。"),
            make_segment("seg-b", "按住电源键五秒可强制关机。"),
        ]

        with self.assertRaises(InvalidCitationError):
            EvidenceIndex(
                segments,
                [
                    make_entry(
                        "k-missing",
                        "seg-a",
                        ["如何强制关机？"],
                        "按住五秒。",
                        "不存在的原文。",
                    )
                ],
            )

        with self.assertRaises(InvalidCitationError):
            EvidenceIndex(
                segments,
                [
                    make_entry(
                        "k-cross",
                        "seg-a",
                        ["如何强制关机？"],
                        "按住五秒。",
                        "按住电源键五秒可强制关机。",
                    )
                ],
            )

    def test_rejects_out_of_bounds_or_mismatched_quote_offsets(self):
        text = "按住电源键五秒可强制关机。"
        quote = "按住电源键五秒"
        segments = [make_segment("seg-1", text)]

        invalid_entries = [
            make_entry(
                "k-too-far",
                "seg-1",
                ["如何强制关机？"],
                "按住五秒。",
                quote,
                quoteStart=0,
                quoteEnd=len(text) + 1,
            ),
            make_entry(
                "k-wrong-range",
                "seg-1",
                ["如何强制关机？"],
                "按住五秒。",
                quote,
                quoteStart=1,
                quoteEnd=1 + len(quote),
            ),
            make_entry(
                "k-half-range",
                "seg-1",
                ["如何强制关机？"],
                "按住五秒。",
                quote,
                quoteStart=0,
            ),
        ]
        for entry in invalid_entries:
            with self.subTest(entry_id=entry["id"]):
                with self.assertRaises(InvalidCitationError):
                    EvidenceIndex(segments, [entry])

        valid = make_entry(
            "k-exact-range",
            "seg-1",
            ["如何强制关机？"],
            "按住五秒。",
            quote,
            quoteStart=0,
            quoteEnd=len(quote),
        )
        result = EvidenceIndex(segments, [valid]).retrieve(
            book_id=BOOK_ID,
            edition_id=EDITION_ID,
            current_segment_id="seg-1",
            query="如何强制关机？",
        )
        self.assertEqual(result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(
            (result.matches[0].quote_start, result.matches[0].quote_end),
            (0, len(quote)),
        )

    def test_rejects_duplicate_ids_and_invalid_entries(self):
        text = "按住电源键五秒可强制关机。"
        segment = make_segment("seg-1", text)
        base_entry = make_entry(
            "k-base",
            "seg-1",
            ["如何强制关机？"],
            "按住电源键五秒。",
            text,
        )

        with self.assertRaises(DuplicateIdError):
            EvidenceIndex([segment, dict(segment)], [base_entry])

        with self.assertRaises(DuplicateIdError):
            EvidenceIndex([segment], [base_entry, dict(base_entry)])

        missing_questions = {
            key: value for key, value in base_entry.items() if key != "questions"
        }
        invalid_entries = [
            missing_questions,
            {**base_entry, "id": "k-empty-questions", "questions": []},
            {
                **base_entry,
                "id": "k-string-questions",
                "questions": "如何强制关机？",
            },
            {
                **base_entry,
                "id": "k-blank-question",
                "questions": ["   ？ "],
            },
            {**base_entry, "id": "k-blank-answer", "answer": "   "},
            {
                **base_entry,
                "id": "k-unknown-segment",
                "segmentId": "seg-404",
            },
            {**base_entry, "id": "k-empty-id", "id": ""},
            {
                **base_entry,
                "id": "k-wrong-version",
                "bookId": "another-book",
            },
        ]
        for entry in invalid_entries:
            with self.subTest(entry_id=entry["id"]):
                with self.assertRaises(EvidenceValidationError):
                    EvidenceIndex([segment], [entry])

    def test_rejects_unknown_current_segment_and_unknown_version(self):
        text = "按住电源键五秒可强制关机。"
        index = EvidenceIndex(
            [make_segment("seg-1", text)],
            [
                make_entry(
                    "k-1",
                    "seg-1",
                    ["如何强制关机？"],
                    "按住电源键五秒。",
                    text,
                )
            ],
        )

        with self.assertRaises(EvidenceValidationError):
            index.retrieve(
                book_id=BOOK_ID,
                edition_id=EDITION_ID,
                current_segment_id="seg-missing",
                query="如何强制关机？",
            )

        with self.assertRaises(EvidenceValidationError):
            index.retrieve(
                book_id=BOOK_ID,
                edition_id="edition-missing",
                current_segment_id="seg-1",
                query="如何强制关机？",
            )


class VersionIsolationTests(unittest.TestCase):
    def test_versions_are_isolated_by_explicit_book_and_edition(self):
        old_text = "旧版说明：长按电源键十秒可重启设备。"
        new_text = "新版说明：长按电源键三秒可重启设备。"
        other_book_text = "其他书：长按电源键八秒可重启设备。"
        segments = [
            make_segment(
                "seg-1",
                old_text,
                book_id="book-x",
                edition_id="ed-old",
            ),
            make_segment(
                "seg-1",
                new_text,
                book_id="book-x",
                edition_id="ed-new",
            ),
            make_segment(
                "seg-1",
                other_book_text,
                book_id="book-y",
                edition_id="ed-old",
            ),
        ]
        entries = [
            make_entry(
                "k-old",
                "seg-1",
                ["如何重启设备？"],
                "长按十秒。",
                old_text,
                bookId="book-x",
                editionId="ed-old",
            ),
            make_entry(
                "k-new",
                "seg-1",
                ["如何重启设备？"],
                "长按三秒。",
                new_text,
                bookId="book-x",
                editionId="ed-new",
            ),
            make_entry(
                "k-other-book",
                "seg-1",
                ["如何重启设备？"],
                "长按八秒。",
                other_book_text,
                bookId="book-y",
                editionId="ed-old",
            ),
        ]
        index = EvidenceIndex(segments, entries)

        old_result = index.retrieve(
            book_id="book-x",
            edition_id="ed-old",
            current_segment_id="seg-1",
            query="如何重启设备？",
        )
        self.assertEqual(old_result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(old_result.answer, "长按十秒。")
        self.assertEqual(
            tuple(match.entry_id for match in old_result.matches),
            ("k-old",),
        )
        self.assertEqual(old_result.matches[0].book_id, "book-x")
        self.assertEqual(old_result.matches[0].edition_id, "ed-old")

        new_result = index.retrieve(
            book_id="book-x",
            edition_id="ed-new",
            current_segment_id="seg-1",
            query="如何重启设备？",
        )
        self.assertEqual(new_result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(new_result.answer, "长按三秒。")
        self.assertEqual(
            tuple(match.entry_id for match in new_result.matches),
            ("k-new",),
        )

        other_result = index.retrieve(
            book_id="book-y",
            edition_id="ed-old",
            current_segment_id="seg-1",
            query="如何重启设备？",
        )
        self.assertEqual(other_result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(other_result.answer, "长按八秒。")
        self.assertEqual(
            tuple(match.entry_id for match in other_result.matches),
            ("k-other-book",),
        )

        with self.assertRaises(EvidenceValidationError):
            index.retrieve(
                book_id="book-x",
                edition_id="ed-unknown",
                current_segment_id="seg-1",
                query="如何重启设备？",
            )

        with self.assertRaises(DuplicateIdError):
            EvidenceIndex(
                segments[:2],
                [entries[0], {**entries[1], "id": "k-old"}],
            )

    def test_versionless_entry_must_not_guess_between_versions(self):
        old_text = "旧版：长按电源键十秒可重启。"
        new_text = "新版：长按电源键三秒可重启。"
        segments = [
            make_segment(
                "seg-1",
                old_text,
                book_id="book-x",
                edition_id="ed-old",
            ),
            make_segment(
                "seg-1",
                new_text,
                book_id="book-x",
                edition_id="ed-new",
            ),
        ]
        versionless_entry = make_entry(
            "k-ambiguous-version",
            "seg-1",
            ["如何重启？"],
            "长按十秒。",
            old_text,
        )

        with self.assertRaises(InvalidKnowledgeEntryError):
            EvidenceIndex(segments, [versionless_entry])

        explicit_entry = {
            **versionless_entry,
            "bookId": "book-x",
            "editionId": "ed-old",
        }
        result = EvidenceIndex(segments, [explicit_entry]).retrieve(
            book_id="book-x",
            edition_id="ed-old",
            current_segment_id="seg-1",
            query="如何重启？",
        )
        self.assertEqual(result.status, RetrievalStatus.ANSWERED)
        self.assertEqual(result.answer, "长按十秒。")


if __name__ == "__main__":
    unittest.main()
