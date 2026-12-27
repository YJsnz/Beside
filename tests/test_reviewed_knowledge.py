"""AI-01 tests for reviewed reader knowledge.

Database tests are gated on ``BESIDE_TEST_DATABASE_URL``.  When it is set, an
isolated PostgreSQL schema is created and migrations 001 and 005 are applied
(005 is independent of the unavailable 002/003 files).  Run with:

    BESIDE_TEST_DATABASE_URL=postgresql://... \
        python -m unittest tests/test_reviewed_knowledge.py
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import threading
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
SERVER_ROOT = ROOT / "software" / "server"
DB_DIR = SERVER_ROOT / "db"
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.ai.reader_qa import reviewed_knowledge as rk  # noqa: E402


DATABASE_URL = os.environ.get("BESIDE_TEST_DATABASE_URL")

try:
    import psycopg
except Exception:  # pragma: no cover - import is optional without a DB
    psycopg = None


DEFAULT_TEXT = "The sky is blue and grass is green."
DEFAULT_QUOTE = "The sky is blue"


class NormalizationTests(unittest.TestCase):
    def test_normalize_question_matches_device_rules(self):
        cases = [
            ("What color is the sky?", "What color is the sky"),
            ("  What   color   is   the sky ？ ", "What color is the sky"),
            ("What color is the sky？？", "What color is the sky"),
            ("ＡＢＣ？", "ABC"),
            ("  ＡＢＣ　是什么？？ ", "ABC 是什么"),
            ("a\tb\nc", "a b c"),
            ("???", ""),
            ("？", ""),
            ("   ", ""),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(rk.normalize_question(raw), expected)
                self.assertEqual(rk.normalize_question_key(raw), expected)

    def test_non_string_question_is_rejected(self):
        with self.assertRaises(TypeError):
            rk.normalize_question(None)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            rk.normalize_question(123)  # type: ignore[arg-type]


@unittest.skipUnless(DATABASE_URL, "BESIDE_TEST_DATABASE_URL is not set")
class ReviewedKnowledgeDatabaseTests(unittest.TestCase):
    schema: str

    @classmethod
    def setUpClass(cls):
        if psycopg is None:
            raise unittest.SkipTest("psycopg3 is required for database tests")
        cls.schema = "ai01_test_" + uuid.uuid4().hex[:12]
        cls.admin = psycopg.connect(DATABASE_URL, autocommit=True)
        cls.admin.execute(f'CREATE SCHEMA "{cls.schema}"')
        cls.admin.execute(f'SET search_path TO "{cls.schema}", public')
        cls._apply_sql(DB_DIR / "001_core.sql")
        cls._apply_sql(DB_DIR / "005_reviewed_reader_knowledge.sql")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "admin", None) is None:
            return
        try:
            cls.admin.execute(f'DROP SCHEMA IF EXISTS "{cls.schema}" CASCADE')
        finally:
            cls.admin.close()

    @classmethod
    def _apply_sql(cls, path: Path) -> None:
        cls.admin.execute(path.read_text(encoding="utf-8"))

    def setUp(self):
        self.db = self._connect(autocommit=True)
        self.db.execute(
            "TRUNCATE reviewed_reader_knowledge_questions, "
            "reviewed_reader_knowledge, reviewed_reader_segments, "
            "story_packs CASCADE"
        )
        self._insert_pack("pack-a")
        self._insert_pack("pack-b")

    def tearDown(self):
        self.db.close()

    def _connect(self, *, autocommit: bool = True):
        conn = psycopg.connect(DATABASE_URL, autocommit=autocommit)
        with conn.cursor() as cur:
            cur.execute(f'SET search_path TO "{self.schema}", public')
        if not autocommit:
            conn.commit()
        return conn

    def _execute(self, sql: str, params=(), db=None):
        conn = db or self.db
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur

    def _fetchone(self, sql: str, params=(), db=None):
        conn = db or self.db
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()

    def _fetchall(self, sql: str, params=(), db=None):
        conn = db or self.db
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def _scalar(self, sql: str, params=(), db=None):
        return self._fetchone(sql, params, db=db)[0]

    def _insert_pack(self, pack_id: str) -> None:
        self._execute(
            "INSERT INTO story_packs "
            "(id, book_id, edition_id, revision, manifest_key) "
            "VALUES (%s, %s, %s, %s, %s)",
            (
                pack_id,
                f"book-{pack_id}",
                "edition-1",
                1,
                f"manifest-{pack_id}",
            ),
        )

    def _publish(
        self,
        entry_id: str,
        *,
        pack_id: str = "pack-a",
        segment_id: str = "seg-1",
        segment_text: str = DEFAULT_TEXT,
        quote: str = DEFAULT_QUOTE,
        answer: str = "Blue.",
        questions=("What color is the sky?",),
        review_reference: str = "review-1",
        db=None,
        published_at=None,
    ):
        return rk.publish_reviewed_knowledge(
            db or self.db,
            entry_id=entry_id,
            pack_id=pack_id,
            segment_id=segment_id,
            segment_text=segment_text,
            quote=quote,
            answer=answer,
            questions=list(questions),
            review_reference=review_reference,
            published_at=published_at,
        )

    def _retrieve(
        self,
        query: str,
        *,
        pack_id: str = "pack-a",
        segment_id: str = "seg-1",
        db=None,
    ):
        return rk.retrieve_reviewed_knowledge(
            db or self.db,
            pack_id=pack_id,
            current_segment_id=segment_id,
            query=query,
        )

    def test_publish_stores_normalized_keys_and_returns_evidence(self):
        published = self._publish(
            "e1",
            questions=("What color is the sky?", "  Sky   colour ？ "),
            review_reference="review-ticket-42",
        )
        self.assertEqual(published, "e1")

        rows = self._fetchall(
            "SELECT question_key FROM reviewed_reader_knowledge_questions "
            "WHERE entry_id = %s ORDER BY question_key",
            ("e1",),
        )
        self.assertEqual(
            [row[0] for row in rows],
            ["Sky colour", "What color is the sky"],
        )

        row = self._fetchone(
            "SELECT pack_id, segment_id, quote, quote_start, quote_end, "
            "answer, review_reference, revoked_at "
            "FROM reviewed_reader_knowledge WHERE id = %s",
            ("e1",),
        )
        self.assertEqual(
            row,
            (
                "pack-a",
                "seg-1",
                DEFAULT_QUOTE,
                0,
                len(DEFAULT_QUOTE),
                "Blue.",
                "review-ticket-42",
                None,
            ),
        )

        for query in (
            "  What   color is the sky？？ ",
            "Ｗhat color is the sky?",
            "What color is the sky",
            "Sky colour?",
        ):
            with self.subTest(query=query):
                result = self._retrieve(query)
                self.assertEqual(result.status, rk.RetrievalStatus.ANSWERED)
                self.assertEqual(result.status, "answered")
                self.assertEqual(result.answer, "Blue.")
                self.assertEqual(result.candidate_answers, ("Blue.",))
                self.assertEqual(len(result.matches), 1)
                match = result.matches[0]
                self.assertEqual(match.entry_id, "e1")
                self.assertEqual(match.pack_id, "pack-a")
                self.assertEqual(match.segment_id, "seg-1")
                self.assertEqual(match.review_reference, "review-ticket-42")
                self.assertEqual(match.answer, "Blue.")
                self.assertEqual(match.quote, DEFAULT_QUOTE)
                self.assertEqual(match.quote_start, 0)
                self.assertEqual(match.quote_end, len(DEFAULT_QUOTE))
                # quote_end is an exclusive index into the original segment text.
                self.assertEqual(
                    DEFAULT_TEXT[match.quote_start:match.quote_end], DEFAULT_QUOTE
                )
                self.assertTrue(match.in_current_segment)
                self.assertEqual(result.quotes, (DEFAULT_QUOTE,))

    def test_invalid_publish_inputs_and_invalid_quote_are_rejected(self):
        with self.assertRaises(psycopg.Error):
            self._publish("bad-quote", quote="The sky is purple.")
        with self.assertRaises(psycopg.Error):
            self._publish(
                "bad-quote-case", quote="The sky is BLUE."
            )
        with self.assertRaises(psycopg.Error):
            self._publish("empty-quote", quote="   ")
        with self.assertRaises(psycopg.Error):
            self._publish("empty-answer", answer="   ")
        with self.assertRaises(psycopg.Error):
            self._publish("empty-ref", review_reference="  ")
        with self.assertRaises(psycopg.Error):
            self._publish("empty-text", segment_text=" \n ")
        with self.assertRaises(psycopg.Error):
            self._publish("no-questions", questions=())
        with self.assertRaises(psycopg.Error):
            self._publish("blank-question", questions=("   ",))
        with self.assertRaises(psycopg.Error):
            self._publish("marks-only-question", questions=("??？ ",))
        with self.assertRaises(psycopg.Error):
            self._publish("unknown-pack", pack_id="pack-missing")

        # The first publish registers the exact original manifest segment text.
        self._publish("e1")
        # A later entry for the same pack/segment must supply identical text.
        with self.assertRaises(psycopg.Error):
            self._publish(
                "e2",
                segment_text="A different segment text.",
                quote="A different segment text.",
                answer="Different.",
                questions=("Different question?",),
            )
        # Same exact text may be reused for another entry.
        self._publish(
            "e3",
            quote="grass is green",
            answer="Green.",
            questions=("What color is grass?",),
        )
        result = self._retrieve("What color is grass?")
        self.assertEqual(result.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(result.answer, "Green.")
        self.assertEqual(result.matches[0].quote, "grass is green")
        self.assertEqual(result.matches[0].quote_start, 20)
        self.assertEqual(result.matches[0].quote_end, 34)
        self.assertEqual(
            DEFAULT_TEXT[
                result.matches[0].quote_start:result.matches[0].quote_end
            ],
            "grass is green",
        )

        # Direct inserts still enforce quote substring and offset checks.
        with self.assertRaises(psycopg.Error):
            self._execute(
                "INSERT INTO reviewed_reader_knowledge "
                "(id, pack_id, segment_id, review_reference, answer, quote, "
                "quote_start, quote_end) "
                "VALUES ('direct-bad', 'pack-a', 'seg-1', 'ref', 'A', "
                "'not in segment', 0, 14)"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "INSERT INTO reviewed_reader_knowledge "
                "(id, pack_id, segment_id, review_reference, answer, quote, "
                "quote_start, quote_end) "
                "VALUES ('direct-bad-offset', 'pack-a', 'seg-1', 'ref', 'A', "
                "%s, 1, %s)",
                (DEFAULT_QUOTE, 1 + len(DEFAULT_QUOTE)),
            )

    def test_duplicate_question_keys_are_rejected(self):
        with self.assertRaises(psycopg.Error):
            self._publish(
                "dup-punct", questions=("What color is the sky?", "What color is the sky？")
            )
        with self.assertRaises(psycopg.Error):
            self._publish(
                "dup-space", questions=("What  color is the sky?", "What color is the sky")
            )
        with self.assertRaises(psycopg.Error):
            self._publish(
                "dup-nfkc", questions=("ＡＢＣ？", "ABC")
            )
        # The failed publishes left nothing behind.
        self.assertEqual(
            self._scalar("SELECT count(*) FROM reviewed_reader_knowledge"), 0
        )
        self.assertEqual(
            self._scalar(
                "SELECT count(*) FROM reviewed_reader_knowledge_questions"
            ),
            0,
        )
        # A valid publish with distinct normalized keys succeeds, and adding a
        # duplicate question to an already-published entry is refused.
        self._publish(
            "e1", questions=("What color is the sky?", "Sky colour？")
        )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "INSERT INTO reviewed_reader_knowledge_questions "
                "(entry_id, pack_id, question_key) "
                "VALUES ('e1', 'pack-a', 'What color is the sky')"
            )
        # Duplicate entry id (new revision requires a new id).
        with self.assertRaises(psycopg.Error):
            self._publish("e1", answer="Another.")

    def test_cross_pack_scope_and_binding(self):
        self._publish(
            "e-a",
            pack_id="pack-a",
            segment_id="seg-1",
            segment_text="The sky is blue.",
            quote="The sky is blue.",
            answer="Blue.",
            questions=("What color is the sky?",),
        )
        self._publish(
            "e-b",
            pack_id="pack-b",
            segment_id="seg-1",
            segment_text="The sea is green.",
            quote="The sea is green.",
            answer="Green.",
            questions=("What color is the sky?",),
        )
        self._insert_pack("pack-empty")

        result_a = self._retrieve("What color is the sky?", pack_id="pack-a")
        self.assertEqual(result_a.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(result_a.answer, "Blue.")
        self.assertEqual([m.entry_id for m in result_a.matches], ["e-a"])

        result_b = self._retrieve("What color is the sky?", pack_id="pack-b")
        self.assertEqual(result_b.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(result_b.answer, "Green.")
        self.assertEqual([m.entry_id for m in result_b.matches], ["e-b"])
        self.assertEqual(result_b.matches[0].quote, "The sea is green.")

        empty = self._retrieve("What color is the sky?", pack_id="pack-empty")
        self.assertEqual(empty.status, rk.RetrievalStatus.PENDING)
        self.assertIsNone(empty.answer)
        self.assertEqual(empty.matches, ())
        self.assertEqual(empty.candidate_answers, ())

        with self.assertRaises(psycopg.Error):
            self._retrieve("What color is the sky?", pack_id="pack-missing")

        # A quote must come from the exact pack/segment binding.
        with self.assertRaises(psycopg.Error):
            self._publish(
                "e-bad",
                pack_id="pack-b",
                segment_id="seg-1",
                segment_text="The sea is green.",
                quote="The sky is blue.",
                answer="Nope.",
                questions=("Another question?",),
            )

    def test_current_segment_preferred_then_other_same_pack_segments(self):
        self._publish(
            "e-current",
            segment_id="seg-1",
            segment_text="Current segment text.",
            quote="Current segment text.",
            answer="Current.",
            questions=("Is it true?",),
        )
        self._publish(
            "e-other",
            segment_id="seg-2",
            segment_text="Other segment text.",
            quote="Other segment text.",
            answer="Other.",
            questions=("Is it true?",),
        )

        at_seg_1 = self._retrieve("Is it true?", segment_id="seg-1")
        self.assertEqual(at_seg_1.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(at_seg_1.answer, "Current.")
        self.assertEqual([m.entry_id for m in at_seg_1.matches], ["e-current"])
        self.assertTrue(at_seg_1.matches[0].in_current_segment)

        at_seg_2 = self._retrieve("Is it true?", segment_id="seg-2")
        self.assertEqual(at_seg_2.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(at_seg_2.answer, "Other.")
        self.assertEqual([m.entry_id for m in at_seg_2.matches], ["e-other"])
        self.assertTrue(at_seg_2.matches[0].in_current_segment)

        # A different pack with only one matching entry in another segment
        # falls back within that pack and never leaks across packs.
        self._insert_pack("pack-fallback")
        self._publish(
            "e-fallback",
            pack_id="pack-fallback",
            segment_id="seg-away",
            segment_text="Fallback source text.",
            quote="Fallback source text.",
            answer="Fallback.",
            questions=("Is it true?",),
        )
        fallback = self._retrieve(
            "Is it true?", pack_id="pack-fallback", segment_id="seg-now"
        )
        self.assertEqual(fallback.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(fallback.answer, "Fallback.")
        self.assertEqual([m.entry_id for m in fallback.matches], ["e-fallback"])
        self.assertFalse(fallback.matches[0].in_current_segment)

        # When the current segment has no match, conflicting answers in other
        # same-pack segments require clarification.
        fallback_conflict = self._retrieve("Is it true?", segment_id="seg-3")
        self.assertEqual(
            fallback_conflict.status, rk.RetrievalStatus.NEEDS_CLARIFICATION
        )
        self.assertIsNone(fallback_conflict.answer)
        self.assertEqual(
            set(fallback_conflict.candidate_answers), {"Current.", "Other."}
        )
        self.assertEqual(
            {m.entry_id for m in fallback_conflict.matches},
            {"e-current", "e-other"},
        )
        self.assertTrue(
            all(not m.in_current_segment for m in fallback_conflict.matches)
        )

    def test_conflicting_and_consistent_answers(self):
        text = "Alpha fact. Beta fact."
        self._publish(
            "e-one",
            segment_text=text,
            quote="Alpha fact.",
            answer="One.",
            questions=("What is it?",),
        )
        self._publish(
            "e-two",
            segment_text=text,
            quote="Beta fact.",
            answer="Two.",
            questions=("What is it？",),
        )
        conflict = self._retrieve("  What   is it？？ ")
        self.assertEqual(
            conflict.status, rk.RetrievalStatus.NEEDS_CLARIFICATION
        )
        self.assertEqual(conflict.status, "needs_clarification")
        self.assertIsNone(conflict.answer)
        self.assertEqual(conflict.candidate_answers, ("One.", "Two."))
        self.assertEqual([m.entry_id for m in conflict.matches], ["e-one", "e-two"])

        # A second entry with the same answer does not create a conflict.
        self._insert_pack("pack-same")
        self._publish(
            "same-1",
            pack_id="pack-same",
            segment_text=text,
            quote="Alpha fact.",
            answer="Same.",
            questions=("What is it?",),
        )
        self._publish(
            "same-2",
            pack_id="pack-same",
            segment_text=text,
            quote="Beta fact.",
            answer="Same.",
            questions=("What is it?",),
        )
        same = self._retrieve("What is it?", pack_id="pack-same")
        self.assertEqual(same.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(same.answer, "Same.")
        self.assertEqual(same.candidate_answers, ("Same.",))
        self.assertEqual(len(same.matches), 2)

        # Revoking the conflicting entry resolves ambiguity to the survivor.
        with self.db.cursor() as cur:
            cur.execute(
                "SELECT revoke_reviewed_reader_knowledge(%s)", ("e-two",)
            )
            self.assertEqual(cur.fetchone()[0], True)
        resolved = self._retrieve("What is it?")
        self.assertEqual(resolved.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(resolved.answer, "One.")
        self.assertEqual([m.entry_id for m in resolved.matches], ["e-one"])

    def test_future_published_entries_are_not_retrieved(self):
        now = datetime.now(timezone.utc)
        future = now + timedelta(hours=1)
        past = now - timedelta(hours=1)

        # A future entry in the current segment is invisible.
        self._publish(
            "e-future-current",
            segment_id="seg-future",
            segment_text="Scheduled fact.",
            quote="Scheduled fact.",
            answer="Later.",
            questions=("What happens later?",),
            published_at=future,
        )
        current = self._retrieve(
            "What happens later?", segment_id="seg-future"
        )
        self.assertEqual(current.status, rk.RetrievalStatus.PENDING)
        self.assertIsNone(current.answer)
        self.assertEqual(current.matches, ())
        self.assertEqual(current.candidate_answers, ())

        # A future entry in another same-pack segment must not appear via fallback.
        self._publish(
            "e-future-other",
            segment_id="seg-other",
            segment_text="Other scheduled fact.",
            quote="Other scheduled fact.",
            answer="Elsewhere later.",
            questions=("What happens elsewhere?",),
            published_at=future,
        )
        other = self._retrieve(
            "What happens elsewhere?", segment_id="seg-current"
        )
        self.assertEqual(other.status, rk.RetrievalStatus.PENDING)
        self.assertIsNone(other.answer)
        self.assertEqual(other.matches, ())

        # A future entry is ignored for conflicts until its published_at arrives.
        self._publish(
            "e-past",
            segment_id="seg-mixed",
            segment_text="Mixed fact.",
            quote="Mixed fact.",
            answer="Ready.",
            questions=("Is it time?",),
            published_at=past,
        )
        self._publish(
            "e-future-conflict",
            segment_id="seg-mixed",
            segment_text="Mixed fact.",
            quote="Mixed fact.",
            answer="Not yet.",
            questions=("Is it time?",),
            published_at=future,
        )
        mixed = self._retrieve("Is it time?", segment_id="seg-mixed")
        self.assertEqual(mixed.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(mixed.answer, "Ready.")
        self.assertEqual(mixed.candidate_answers, ("Ready.",))
        self.assertEqual([m.entry_id for m in mixed.matches], ["e-past"])

    def test_future_entry_can_be_revoked_before_publish_time(self):
        now = datetime.now(timezone.utc)
        future = now + timedelta(hours=1)
        self._publish(
            "e-future-revoke",
            segment_id="seg-future-revoke",
            segment_text="Scheduled fact.",
            quote="Scheduled fact.",
            answer="Later.",
            questions=("What happens later?",),
            published_at=future,
        )
        before = self._retrieve(
            "What happens later?", segment_id="seg-future-revoke"
        )
        self.assertEqual(before.status, rk.RetrievalStatus.PENDING)

        # Default revocation time is now(), which is before published_at.
        self.assertTrue(
            rk.revoke_reviewed_knowledge(self.db, "e-future-revoke")
        )
        row = self._fetchone(
            "SELECT revoked_at, published_at FROM reviewed_reader_knowledge "
            "WHERE id = 'e-future-revoke'"
        )
        self.assertIsNotNone(row[0])
        self.assertLess(row[0], row[1])

        # Repeated revocation of the cancelled entry returns False.
        self.assertFalse(
            rk.revoke_reviewed_knowledge(self.db, "e-future-revoke")
        )
        self.assertFalse(
            rk.revoke_reviewed_knowledge(self.db, "e-future-revoke")
        )

        # The revoked future entry is terminal and cannot be reactivated or
        # otherwise modified.
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_knowledge SET revoked_at = NULL "
                "WHERE id = 'e-future-revoke'"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_knowledge SET revoked_at = %s "
                "WHERE id = 'e-future-revoke'",
                (future,),
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_knowledge SET answer = 'Changed.' "
                "WHERE id = 'e-future-revoke'"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "DELETE FROM reviewed_reader_knowledge "
                "WHERE id = 'e-future-revoke'"
            )
        after = self._retrieve(
            "What happens later?", segment_id="seg-future-revoke"
        )
        self.assertEqual(after.status, rk.RetrievalStatus.PENDING)
        self.assertIsNone(after.answer)
        self.assertEqual(after.matches, ())

    def test_revoked_future_entry_stays_unretrievable_after_publish_time(self):
        due = self._scalar("SELECT now() + interval '1 second'")
        self._publish(
            "e-cancelled-current",
            segment_id="seg-cancelled",
            segment_text="Cancelled current fact.",
            quote="Cancelled current fact.",
            answer="Cancelled current.",
            questions=("Is it due?",),
            published_at=due,
        )
        self._publish(
            "e-cancelled-other",
            segment_id="seg-cancelled-other",
            segment_text="Cancelled other fact.",
            quote="Cancelled other fact.",
            answer="Cancelled other.",
            questions=("Is it due?",),
            published_at=due,
        )
        self.assertTrue(
            rk.revoke_reviewed_knowledge(self.db, "e-cancelled-current")
        )
        self.assertTrue(
            rk.revoke_reviewed_knowledge(self.db, "e-cancelled-other")
        )
        # Both were cancelled before their scheduled publication time.
        for entry_id in ("e-cancelled-current", "e-cancelled-other"):
            row = self._fetchone(
                "SELECT revoked_at < published_at "
                "FROM reviewed_reader_knowledge WHERE id = %s",
                (entry_id,),
            )
            self.assertTrue(row[0], f"{entry_id} was not revoked early")
        # Repeated revocation still returns False.
        self.assertFalse(
            rk.revoke_reviewed_knowledge(self.db, "e-cancelled-current")
        )

        # Wait until the scheduled publication time has actually arrived.
        for _ in range(200):
            if self._scalar("SELECT now() >= %s", (due,)):
                break
            self._execute("SELECT pg_sleep(0.02)")
        else:  # pragma: no cover - timing guard
            self.fail("timed out waiting for published_at")
        self.assertTrue(
            self._scalar(
                "SELECT published_at <= now() FROM reviewed_reader_knowledge "
                "WHERE id = 'e-cancelled-current'"
            )
        )

        # Even after it is due, a cancelled entry is never retrieved, either
        # in its own segment or through same-pack fallback.
        current = self._retrieve("Is it due?", segment_id="seg-cancelled")
        self.assertEqual(current.status, rk.RetrievalStatus.PENDING)
        self.assertIsNone(current.answer)
        self.assertEqual(current.matches, ())
        self.assertEqual(current.candidate_answers, ())
        fallback = self._retrieve("Is it due?", segment_id="seg-now")
        self.assertEqual(fallback.status, rk.RetrievalStatus.PENDING)
        self.assertIsNone(fallback.answer)
        self.assertEqual(fallback.matches, ())
        self.assertEqual(fallback.candidate_answers, ())

    def test_published_entry_revocation_keeps_time_order(self):
        published_at = datetime.now(timezone.utc) - timedelta(hours=1)
        self._publish("e-published", published_at=published_at)
        earlier = published_at - timedelta(minutes=1)

        # An already-published entry cannot be revoked before published_at.
        with self.assertRaises(psycopg.Error):
            rk.revoke_reviewed_knowledge(
                self.db, "e-published", revoked_at=earlier
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_knowledge SET revoked_at = %s "
                "WHERE id = 'e-published'",
                (earlier,),
            )
        self.assertIsNone(
            self._scalar(
                "SELECT revoked_at FROM reviewed_reader_knowledge "
                "WHERE id = 'e-published'"
            )
        )

        # Revocation at or after published_at still works and stays terminal.
        self.assertTrue(rk.revoke_reviewed_knowledge(self.db, "e-published"))
        self.assertFalse(rk.revoke_reviewed_knowledge(self.db, "e-published"))
        self.assertIsNotNone(
            self._scalar(
                "SELECT revoked_at FROM reviewed_reader_knowledge "
                "WHERE id = 'e-published'"
            )
        )

    def test_revocation_is_terminal_and_revision_needs_new_id(self):
        self._publish("e1", answer="Old.")
        self.assertEqual(self._retrieve("What color is the sky?").answer, "Old.")

        self.assertTrue(rk.revoke_reviewed_knowledge(self.db, "e1"))
        self.assertFalse(rk.revoke_reviewed_knowledge(self.db, "e1"))
        self.assertFalse(rk.revoke_reviewed_knowledge(self.db, "no-such-id"))

        pending = self._retrieve("What color is the sky?")
        self.assertEqual(pending.status, rk.RetrievalStatus.PENDING)
        self.assertIsNone(pending.answer)
        self.assertEqual(pending.matches, ())

        # Revoked history is retained, never reactivated.
        row = self._fetchone(
            "SELECT revoked_at FROM reviewed_reader_knowledge WHERE id = 'e1'"
        )
        self.assertIsNotNone(row[0])
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_knowledge SET revoked_at = NULL "
                "WHERE id = 'e1'"
            )

        # A new revision requires a new id and can reuse the reviewed question.
        self._publish("e2", answer="New.")
        revised = self._retrieve("What color is the sky?")
        self.assertEqual(revised.status, rk.RetrievalStatus.ANSWERED)
        self.assertEqual(revised.answer, "New.")
        self.assertEqual([m.entry_id for m in revised.matches], ["e2"])

        with self.assertRaises(psycopg.Error):
            self._publish("e1", answer="Reused id.")

        # Immutable content/scope and terminal revision cannot be changed.
        for column, value in (
            ("answer", "Tampered."),
            ("review_reference", "other-ref"),
            ("quote", "grass is green"),
            ("segment_id", "seg-2"),
            ("pack_id", "pack-b"),
        ):
            with self.subTest(column=column):
                with self.assertRaises(psycopg.Error):
                    self._execute(
                        f"UPDATE reviewed_reader_knowledge SET {column} = %s "
                        "WHERE id = 'e2'",
                        (value,),
                    )
        self._execute(
            "UPDATE reviewed_reader_knowledge SET revoked_at = now() "
            "WHERE id = 'e2' AND revoked_at IS NULL"
        )
        # Now e2 is revoked; any further change is rejected.
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_knowledge SET answer = 'Again.' "
                "WHERE id = 'e2'"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_knowledge SET revoked_at = NULL "
                "WHERE id = 'e2'"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "DELETE FROM reviewed_reader_knowledge WHERE id = 'e2'"
            )

        # Question rows and segment bindings are immutable too.
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_knowledge_questions "
                "SET question_key = 'Changed' WHERE entry_id = 'e2'"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "DELETE FROM reviewed_reader_knowledge_questions "
                "WHERE entry_id = 'e2'"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "INSERT INTO reviewed_reader_knowledge_questions "
                "(entry_id, pack_id, question_key) "
                "VALUES ('e1', 'pack-a', 'Brand new question')"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "UPDATE reviewed_reader_segments SET source_text = 'Changed.' "
                "WHERE pack_id = 'pack-a' AND segment_id = 'seg-1'"
            )
        with self.assertRaises(psycopg.Error):
            self._execute(
                "DELETE FROM reviewed_reader_segments "
                "WHERE pack_id = 'pack-a' AND segment_id = 'seg-1'"
            )

    def test_retrieval_never_stores_or_returns_raw_child_question(self):
        self._publish("e1")
        before = tuple(
            self._scalar(f"SELECT count(*) FROM {table}")
            for table in (
                "story_packs",
                "reviewed_reader_segments",
                "reviewed_reader_knowledge",
                "reviewed_reader_knowledge_questions",
            )
        )
        raw = "  child secret unique phrase 987654？ "
        pending = self._retrieve(raw)
        self.assertEqual(pending.status, rk.RetrievalStatus.PENDING)
        self.assertIsNone(pending.answer)
        answered = self._retrieve("What color is the sky?")
        self.assertEqual(answered.status, rk.RetrievalStatus.ANSWERED)
        after = tuple(
            self._scalar(f"SELECT count(*) FROM {table}")
            for table in (
                "story_packs",
                "reviewed_reader_segments",
                "reviewed_reader_knowledge",
                "reviewed_reader_knowledge_questions",
            )
        )
        self.assertEqual(before, after)
        for table, column in (
            ("reviewed_reader_segments", "source_text"),
            ("reviewed_reader_knowledge", "answer"),
            ("reviewed_reader_knowledge", "quote"),
            ("reviewed_reader_knowledge", "review_reference"),
            ("reviewed_reader_knowledge_questions", "question_key"),
        ):
            found = self._scalar(
                f"SELECT count(*) FROM {table} WHERE {column} ILIKE %s",
                ("%secret unique phrase 987654%",),
            )
            self.assertEqual(found, 0, f"{table}.{column} stored raw query")

        # Empty/only-question-mark queries never match reviewed entries.
        for blank in ("", "   ", "？？", "? ?"):
            with self.subTest(blank=blank):
                result = self._retrieve(blank)
                self.assertEqual(result.status, rk.RetrievalStatus.PENDING)
                self.assertIsNone(result.answer)

    def test_concurrent_revoke_is_serialized(self):
        self._publish("e-concurrent-revoke", answer="Old.")

        holder = self._connect(autocommit=False)
        worker_conn = None
        try:
            with holder.cursor() as cur:
                cur.execute(
                    "SELECT revoke_reviewed_reader_knowledge(%s)",
                    ("e-concurrent-revoke",),
                )
                self.assertTrue(cur.fetchone()[0])

            started = threading.Event()
            outcome = {}

            def worker():
                nonlocal worker_conn
                conn = self._connect(autocommit=False)
                worker_conn = conn
                try:
                    started.set()
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT revoke_reviewed_reader_knowledge(%s)",
                            ("e-concurrent-revoke",),
                        )
                        outcome["value"] = cur.fetchone()[0]
                    conn.commit()
                except Exception as exc:  # pragma: no cover - surfaced by assert
                    outcome["error"] = exc
                    conn.rollback()
                finally:
                    conn.close()

            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(started.wait(5))
            time.sleep(0.25)
            self.assertTrue(
                thread.is_alive(),
                "second revoke should wait for the first transaction",
            )
            holder.commit()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertNotIn("error", outcome)
            self.assertIs(outcome.get("value"), False)
        finally:
            if worker_conn is not None:
                try:
                    worker_conn.close()
                except Exception:
                    pass
            holder.close()

    def test_concurrent_publish_same_id_requires_new_id(self):
        holder = self._connect(autocommit=False)
        worker_conn = None
        try:
            self._publish("e-concurrent-publish", answer="First.", db=holder)

            started = threading.Event()
            outcome = {}

            def worker():
                nonlocal worker_conn
                conn = self._connect(autocommit=False)
                worker_conn = conn
                try:
                    started.set()
                    rk.publish_reviewed_knowledge(
                        conn,
                        entry_id="e-concurrent-publish",
                        pack_id="pack-a",
                        segment_id="seg-1",
                        segment_text=DEFAULT_TEXT,
                        quote=DEFAULT_QUOTE,
                        answer="Second.",
                        questions=["What color is the sky?"],
                        review_reference="review-2",
                    )
                    conn.commit()
                    outcome["published"] = True
                except psycopg.Error as exc:
                    outcome["error"] = exc
                    conn.rollback()
                except Exception as exc:  # pragma: no cover
                    outcome["unexpected"] = exc
                    conn.rollback()
                finally:
                    conn.close()

            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(started.wait(5))
            time.sleep(0.25)
            self.assertTrue(
                thread.is_alive(),
                "second publish should wait for the first transaction",
            )
            holder.commit()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertNotIn("unexpected", outcome)
            self.assertNotIn("published", outcome)
            self.assertIsInstance(outcome.get("error"), psycopg.Error)

            self.assertEqual(
                self._scalar(
                    "SELECT count(*) FROM reviewed_reader_knowledge "
                    "WHERE id = 'e-concurrent-publish'"
                ),
                1,
            )
            result = self._retrieve("What color is the sky?")
            self.assertEqual(result.status, rk.RetrievalStatus.ANSWERED)
            self.assertEqual(result.answer, "First.")
        finally:
            if worker_conn is not None:
                try:
                    worker_conn.close()
                except Exception:
                    pass
            holder.close()

    def test_normalized_keys_match_sql_normalization(self):
        samples = [
            "What color is the sky?",
            "  What   color   is   the sky ？ ",
            "ＡＢＣ？",
            "  ＡＢＣ　是什么？？ ",
            "a\tb\nc",
            "???",
            "line\u0085separator",
            "em\u2003space",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                sql_key = self._scalar(
                    "SELECT normalize_reviewed_question(%s)", (sample,)
                )
                self.assertEqual(sql_key, rk.normalize_question(sample))


if __name__ == "__main__":
    unittest.main()
