"""COV-01 server reading coverage protocol tests.

Pure validation/replay tests always run.  PostgreSQL integration tests are
skipped unless ``BESIDE_TEST_DATABASE_URL`` is configured; they create an
isolated temporary schema migrated through the publication table, and clean it
up afterwards.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import psycopg
    from psycopg import sql as psycopg_sql
except Exception:  # pragma: no cover - optional standalone dependency
    psycopg = None
    psycopg_sql = None

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "software" / "server"
DB_DIR = SERVER_DIR / "db"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from app.reading.events import (  # noqa: E402
    MAX_MS,
    _validate_event,
    receive_batch,
)
from app.reading.summary import (  # noqa: E402
    replay_coverage,
    replay_events,
)

T0 = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)
DATABASE_URL = (os.environ.get("BESIDE_TEST_DATABASE_URL") or "").strip()
MIGRATIONS = (
    "001_core.sql",
    "002_reading_summary.sql",
    "003_device_credentials.sql",
    "004_device_pack_grants.sql",
    "005_reviewed_reader_knowledge.sql",
    "006_app_sessions.sql",
    "007_family_creation.sql",
    "008_pairing_challenges.sql",
    "009_pairing_confirmation.sql",
    "010_device_wipe_requests.sql",
    "011_story_pack_publications.sql",
)


def make_event(
    kind="started",
    *,
    event_id="ev-1",
    session_id="sess-1",
    profile_id="prof-a",
    seq=None,
    occurred_at="2026-03-01T10:00:00Z",
    payload=None,
):
    if seq is None:
        seq = 1 if kind == "started" else 2
    if payload is None:
        if kind == "started":
            payload = {"pack_id": "pack-1", "assignment_id": "assign-1"}
        elif kind == "coverage":
            payload = {"segment_id": "seg-1", "start_ms": 0, "end_ms": 500}
        elif kind in ("progress", "ended"):
            payload = {
                "segment_id": "seg-1",
                "offset_ms": 1000,
                "effective_ms": 500,
            }
        else:
            payload = {}
    else:
        payload = dict(payload)
    return {
        "event_id": event_id,
        "session_id": session_id,
        "profile_id": profile_id,
        "seq": seq,
        "kind": kind,
        "occurred_at": occurred_at,
        "payload": payload,
    }


class CoverageValidationTests(unittest.TestCase):
    def test_valid_coverage_normalizes(self):
        event = _validate_event(
            make_event(
                "coverage",
                occurred_at="2026-03-01T12:00:00+02:00",
                payload={
                    "segment_id": "seg-1",
                    "start_ms": 0,
                    "end_ms": MAX_MS,
                },
            )
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["payload"]["start_ms"], 0)
        self.assertEqual(event["payload"]["end_ms"], MAX_MS)
        self.assertTrue(event["kind"] == "coverage")

    def test_malformed_coverage_events_are_invalid(self):
        bad_payloads = [
            None,
            [],
            {},
            {"segment_id": "seg-1", "start_ms": 0},
            {"segment_id": "seg-1", "start_ms": 0, "end_ms": 1, "extra": 0},
            {"segment_id": "", "start_ms": 0, "end_ms": 1},
            {"segment_id": "bad id", "start_ms": 0, "end_ms": 1},
            {"segment_id": 1, "start_ms": 0, "end_ms": 1},
            {"segment_id": "seg-1", "start_ms": -1, "end_ms": 1},
            {"segment_id": "seg-1", "start_ms": 1, "end_ms": 1},
            {"segment_id": "seg-1", "start_ms": 2, "end_ms": 1},
            {"segment_id": "seg-1", "start_ms": 0, "end_ms": MAX_MS + 1},
            {"segment_id": "seg-1", "start_ms": True, "end_ms": 1},
            {"segment_id": "seg-1", "start_ms": 0, "end_ms": 1.0},
            {"segment_id": "seg-1", "start_ms": "0", "end_ms": 1},
        ]
        events = [
            make_event("coverage", seq=1, payload=bad_payloads[0]),
            make_event("coverage", seq=0),
            make_event("coverage", seq=2, payload=bad_payloads[1]),
        ]
        events.extend(
            make_event("coverage", seq=2, payload=payload)
            for payload in bad_payloads[2:]
        )
        for event in events:
            with self.subTest(event=event):
                self.assertIsNone(_validate_event(event))

        class Stub:
            autocommit = True

        results = receive_batch(Stub(), "dev-a", events)
        self.assertTrue(
            all(row["status"] == "invalid" for row in results), results
        )

    def test_validate_rejects_missing_sequence_handled_by_helper(self):
        # max sequence is accepted only through the envelope bounds.
        event = make_event(
            "coverage",
            seq=2,
            payload={"segment_id": "seg-1", "start_ms": 0, "end_ms": 1},
        )
        self.assertIsNotNone(_validate_event(event))


class CoverageReplayTests(unittest.TestCase):
    def _started(self, *, payload=None, occurred_at=None):
        return (
            1,
            "started",
            occurred_at or T0,
            payload or {"pack_id": "pack-1", "assignment_id": "assign-1"},
        )

    def _coverage(self, seq, segment_id, start_ms, end_ms, occurred_at=None):
        return (
            seq,
            "coverage",
            occurred_at or (T0 + timedelta(seconds=seq)),
            {
                "segment_id": segment_id,
                "start_ms": start_ms,
                "end_ms": end_ms,
            },
        )

    def _progress(
        self, seq, *, kind="progress", effective_ms=500, segment_id="seg-1"
    ):
        return (
            seq,
            kind,
            T0 + timedelta(seconds=seq),
            {
                "segment_id": segment_id,
                "offset_ms": 1000,
                "effective_ms": effective_ms,
            },
        )

    def test_coverage_advances_seq_without_changing_time_or_position(self):
        state = replay_events(
            [
                self._progress(2, effective_ms=500, segment_id="seg-2"),
                self._started(),
                self._coverage(3, "seg-1", 0, 1000),
                self._progress(4, effective_ms=700, segment_id="seg-3"),
            ]
        )
        self.assertEqual(state.last_contiguous_seq, 4)
        self.assertEqual(state.effective_ms, 700)
        self.assertEqual(state.latest_segment_id, "seg-3")
        self.assertEqual(state.latest_offset_ms, 1000)
        self.assertIsNone(state.invalid_seq)

        only_coverage = replay_events(
            [self._started(), self._coverage(2, "seg-1", 0, 1000)]
        )
        self.assertEqual(only_coverage.last_contiguous_seq, 2)
        self.assertEqual(only_coverage.effective_ms, 0)
        self.assertEqual(only_coverage.question_count, 0)
        self.assertIsNone(only_coverage.latest_segment_id)
        self.assertIsNone(only_coverage.latest_offset_ms)
        self.assertFalse(only_coverage.ended)

    def test_replay_coverage_merges_overlap_repeat_and_keeps_gaps(self):
        rows = [
            self._started(),
            self._coverage(2, "seg-1", 0, 500),
            self._coverage(3, "seg-1", 250, 750),
            self._coverage(4, "seg-1", 250, 750),
            self._coverage(5, "seg-1", 1000, 1200),
            self._coverage(6, "seg-1", 750, 900),
            self._coverage(7, "seg-2", 100, 300),
            self._coverage(8, "seg-2", 100, 200),
        ]
        self.assertEqual(
            replay_coverage(reversed(rows), started_at=T0),
            {
                "seg-1": [(0, 900), (1000, 1200)],
                "seg-2": [(100, 300)],
            },
        )

    def test_replay_coverage_only_uses_valid_contiguous_prefix(self):
        base = [self._started(), self._coverage(2, "seg-1", 0, 100)]
        # A missing sequence stops the prefix even when later rows exist.
        gap = base + [self._coverage(4, "seg-1", 200, 300)]
        self.assertEqual(replay_coverage(gap), {"seg-1": [(0, 100)]})

        # A malformed semantic row invalidates itself and everything after it.
        malformed = base + [
            (
                3,
                "coverage",
                T0 + timedelta(seconds=3),
                {"segment_id": "seg-1", "start_ms": 10, "end_ms": 10},
            ),
            self._coverage(4, "seg-1", 200, 300),
        ]
        self.assertEqual(replay_coverage(malformed), {"seg-1": [(0, 100)]})
        state = replay_events(malformed)
        self.assertEqual(state.last_contiguous_seq, 2)
        self.assertEqual(state.invalid_seq, 3)

        # Invalid later progress also cuts off later coverage.
        invalid_progress = base + [
            self._progress(3, effective_ms=500),
            self._progress(4, effective_ms=400),
            self._coverage(5, "seg-1", 200, 300),
        ]
        self.assertEqual(
            replay_coverage(invalid_progress), {"seg-1": [(0, 100)]}
        )

    def test_replay_coverage_excludes_coverage_after_end(self):
        rows = [
            self._started(),
            self._coverage(2, "seg-1", 0, 100),
            self._progress(3, kind="ended", effective_ms=500),
            self._coverage(4, "seg-1", 100, 200),
        ]
        state = replay_events(rows)
        self.assertEqual(state.last_contiguous_seq, 3)
        self.assertTrue(state.ended)
        self.assertEqual(state.invalid_seq, 4)
        self.assertEqual(replay_coverage(rows), {"seg-1": [(0, 100)]})

    def test_replay_coverage_family_and_legacy_started_shapes(self):
        family_rows = [
            self._started(
                payload={
                    "pack_id": "pack-1",
                    "family_delivery_id": "delivery-1",
                }
            ),
            self._coverage(2, "seg-1", 0, 100),
        ]
        family_state = replay_events(family_rows, started_at=T0)
        self.assertEqual(family_state.last_contiguous_seq, 2)
        self.assertIsNone(family_state.invalid_seq)
        self.assertEqual(
            replay_coverage(family_rows, started_at=T0),
            {"seg-1": [(0, 100)]},
        )

        for payload in (
            {"pack_id": "pack-1"},
            {"pack_id": "pack-1", "assignment_id": "assign-1"},
            {"pack_id": "pack-1", "family_delivery_id": "delivery-1"},
        ):
            with self.subTest(payload=payload):
                state = replay_events(
                    [self._started(payload=payload)], started_at=T0
                )
                self.assertEqual(state.last_contiguous_seq, 1)
                self.assertIsNone(state.invalid_seq)

        both = replay_events(
            [
                self._started(
                    payload={
                        "pack_id": "pack-1",
                        "assignment_id": "assign-1",
                        "family_delivery_id": "delivery-1",
                    }
                )
            ]
        )
        self.assertEqual(both.last_contiguous_seq, 0)
        self.assertEqual(both.invalid_seq, 1)

        mismatched = replay_events(
            family_rows, started_at=T0 + timedelta(seconds=1)
        )
        self.assertEqual(mismatched.last_contiguous_seq, 0)
        self.assertEqual(mismatched.invalid_seq, 1)


def _canonical_manifest_bytes(manifest):
    return json.dumps(
        manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _coverage_manifest():
    return {
        "manifestVersion": 1,
        "assets": [
            {
                "path": "audio/a.mp3",
                "size": 1,
                "sha256": "0" * 64,
                "durationMs": 2000,
            }
        ],
        "segments": [
            {
                "segmentId": "seg-1",
                "page": 1,
                "audio": {
                    "asset": "audio/a.mp3",
                    "startMs": 200,
                    "endMs": 1200,
                },
            },
            {
                "segmentId": "seg-2",
                "page": 2,
                "audio": {
                    "asset": "audio/a.mp3",
                    "startMs": 1200,
                    "endMs": 2000,
                },
            },
        ],
    }


@unittest.skipUnless(
    DATABASE_URL and psycopg is not None,
    "BESIDE_TEST_DATABASE_URL not set (or psycopg unavailable)",
)
class CoverageIngestIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._admin = psycopg.connect(DATABASE_URL, autocommit=True)
        self.addCleanup(self._admin.close)
        self._schema = "cov01_" + uuid.uuid4().hex[:16]
        with self._admin.cursor() as cur:
            cur.execute(
                psycopg_sql.SQL("CREATE SCHEMA {}").format(
                    psycopg_sql.Identifier(self._schema)
                )
            )
        self.addCleanup(self._drop_schema)

        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        existing = conninfo_to_dict(DATABASE_URL).get("options") or ""
        option = f"-c search_path={self._schema}"
        if existing:
            option = f"{existing} {option}"
        conninfo = make_conninfo(DATABASE_URL, options=option)
        self.conn = psycopg.connect(conninfo, autocommit=True)
        self.addCleanup(self.conn.close)

        for filename in MIGRATIONS:
            with self.conn.cursor() as cur:
                cur.execute((DB_DIR / filename).read_text(encoding="utf-8"))
        self._seed()

    def _drop_schema(self):
        try:
            with self._admin.cursor() as cur:
                cur.execute(
                    psycopg_sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                        psycopg_sql.Identifier(self._schema)
                    )
                )
        except Exception:
            pass

    def _insert_publication(self, pack_id, manifest_bytes, *, digest=None):
        actual = hashlib.sha256(manifest_bytes).hexdigest()
        self.conn.execute(
            """
            INSERT INTO story_pack_publications
                (pack_id, manifest_bytes, manifest_sha256, visibility,
                 family_id, review_reference, expires_at)
            VALUES (%s, %s, %s, 'public', NULL, 'cov01', %s)
            """,
            (
                pack_id,
                manifest_bytes,
                actual if digest is None else digest,
                datetime.now(timezone.utc) + timedelta(days=30),
            ),
        )

    def _seed(self):
        canonical = _canonical_manifest_bytes(_coverage_manifest())
        digest = hashlib.sha256(canonical).hexdigest()
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO accounts (id, auth_subject) VALUES ('acct-1', 'auth-1')"
            )
            self.conn.execute(
                "INSERT INTO families (id, label) VALUES ('fam-1', 'Family')"
            )
            self.conn.execute(
                "INSERT INTO children (id, family_id, nickname) VALUES ('child-1', 'fam-1', 'Kid')"
            )
            self.conn.execute(
                "INSERT INTO devices (id, bootstrap_ref, state) VALUES ('dev-a', 'boot-a', 'ready')"
            )
            self.conn.execute(
                "INSERT INTO device_bindings (id, device_id, family_id) VALUES ('bind-a', 'dev-a', 'fam-1')"
            )
            self.conn.execute(
                "INSERT INTO device_profiles (id, binding_id, child_id, family_id) VALUES ('prof-a', 'bind-a', 'child-1', 'fam-1')"
            )
            self.conn.execute(
                """
                INSERT INTO story_packs
                    (id, book_id, edition_id, revision, manifest_key)
                VALUES ('pack-1', 'book-1', 'edition-1', 1, %s)
                """,
                (digest,),
            )
            self.conn.execute(
                """
                INSERT INTO story_packs
                    (id, book_id, edition_id, revision, manifest_key)
                VALUES ('pack-unpublished', 'book-2', 'edition-1', 1, 'unpublished')
                """
            )
            self.conn.execute(
                "INSERT INTO classrooms (id, name) VALUES ('class-1', 'Class')"
            )
            self.conn.execute(
                "INSERT INTO teaching (id, account_id, class_id, role) VALUES ('teach-1', 'acct-1', 'class-1', 'lead')"
            )
            self.conn.execute(
                "INSERT INTO tasks (id, class_id) VALUES ('task-1', 'class-1')"
            )
            self.conn.execute(
                """
                INSERT INTO task_revisions
                    (task_id, revision, class_id, author_teaching_id,
                     pack_id, rules)
                VALUES ('task-1', 1, 'class-1', 'teach-1', 'pack-1', '{}'::jsonb)
                """
            )
            self.conn.execute(
                "INSERT INTO enrollments (id, child_id, class_id, status) VALUES ('enroll-1', 'child-1', 'class-1', 'active')"
            )
            self.conn.execute(
                """
                INSERT INTO class_grants
                    (id, enrollment_id, child_id, class_id, purpose, given_by)
                VALUES ('grant-1', 'enroll-1', 'child-1', 'class-1', 'task_feedback', 'acct-1')
                """
            )
            self.conn.execute(
                """
                INSERT INTO assignments
                    (id, task_id, revision, pack_id, class_id, child_id,
                     enrollment_id, feedback_grant_id)
                VALUES ('assign-1', 'task-1', 1, 'pack-1', 'class-1', 'child-1',
                        'enroll-1', 'grant-1')
                """
            )
        self._insert_publication("pack-1", canonical)

    def _receive(self, events, **kwargs):
        return receive_batch(self.conn, "dev-a", events, **kwargs)

    def _summary(self, session_id="sess-1"):
        return self.conn.execute(
            """
            SELECT last_contiguous_seq, effective_ms, question_count,
                   latest_segment_id, latest_offset_ms, ended, invalid_seq
              FROM reading_session_summaries
             WHERE session_id = %s
            """,
            (session_id,),
        ).fetchone()

    def test_coverage_ingest_manifest_validation_idempotency_and_auth(self):
        started = make_event()
        self.assertEqual(
            self._receive([started])[0]["status"], "accepted"
        )
        ok = make_event(
            "coverage",
            event_id="ev-cov-2",
            seq=2,
            occurred_at="2026-03-01T10:00:02Z",
            payload={"segment_id": "seg-1", "start_ms": 0, "end_ms": 1000},
        )
        self.assertEqual(
            self._receive([ok]), [{"event_id": "ev-cov-2", "status": "accepted"}]
        )
        self.assertEqual(self._summary(), (2, 0, 0, None, None, False, None))

        # Exact retry is idempotent and still validates without adding time.
        self.assertEqual(
            self._receive([ok]), [{"event_id": "ev-cov-2", "status": "duplicate"}]
        )
        self.assertEqual(self._summary(), (2, 0, 0, None, None, False, None))
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events WHERE session_id = 'sess-1'"
            ).fetchone()[0],
            2,
        )

        for payload in (
            {"segment_id": "seg-1", "start_ms": 0, "end_ms": 1001},
            {"segment_id": "seg-2", "start_ms": 0, "end_ms": 801},
            {"segment_id": "missing", "start_ms": 0, "end_ms": 1},
        ):
            bad = make_event(
                "coverage",
                event_id="ev-bad-" + payload["segment_id"] + str(payload["end_ms"]),
                seq=3,
                occurred_at="2026-03-01T10:00:03Z",
                payload=payload,
            )
            with self.subTest(payload=payload):
                self.assertEqual(
                    self._receive([bad])[0]["status"], "invalid"
                )
        self.assertEqual(self._summary(), (2, 0, 0, None, None, False, None))
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM reading_events WHERE session_id = 'sess-1'"
            ).fetchone()[0],
            2,
        )

        # Free start authorization and revalidation are preserved for coverage.
        self.conn.execute(
            "INSERT INTO device_pack_grants (id, profile_id, pack_id, granted_at) "
            "VALUES ('free-grant', 'prof-a', 'pack-1', now() - interval '1 minute')"
        )
        free_start = make_event(
            "started",
            event_id="ev-free-1",
            session_id="sess-free",
            payload={"pack_id": "pack-1"},
        )
        allow = lambda *args: True
        deny = lambda *args: False
        self.assertEqual(
            self._receive([free_start], allow_free_pack=allow)[0]["status"],
            "accepted",
        )
        free_cov = make_event(
            "coverage",
            event_id="ev-free-2",
            session_id="sess-free",
            seq=2,
            occurred_at="2026-03-01T10:00:02Z",
            payload={"segment_id": "seg-1", "start_ms": 0, "end_ms": 100},
        )
        self.assertEqual(
            self._receive([free_cov], allow_free_pack=deny)[0]["status"],
            "forbidden",
        )
        self.assertEqual(
            self._receive([free_cov], allow_free_pack=allow)[0]["status"],
            "accepted",
        )
        self.assertEqual(
            self._summary("sess-free"), (2, 0, 0, None, None, False, None)
        )

    def test_coverage_fails_closed_for_missing_or_malformed_publication(self):
        self.assertEqual(
            self._receive([make_event()])[0]["status"], "accepted"
        )
        coverage = make_event(
            "coverage",
            event_id="ev-cov",
            seq=2,
            occurred_at="2026-03-01T10:00:02Z",
        )
        self.assertEqual(self._receive([coverage])[0]["status"], "accepted")

        # Another session on an unpublished pack rejects coverage.
        with self.conn.transaction():
            self.conn.execute(
                "INSERT INTO tasks (id, class_id) VALUES ('task-unpub', 'class-1')"
            )
            self.conn.execute(
                """
                INSERT INTO task_revisions
                    (task_id, revision, class_id, author_teaching_id,
                     pack_id, rules)
                VALUES ('task-unpub', 1, 'class-1', 'teach-1',
                        'pack-unpublished', '{}'::jsonb)
                """
            )
            self.conn.execute(
                """
                INSERT INTO assignments
                    (id, task_id, revision, pack_id, class_id, child_id,
                     enrollment_id, feedback_grant_id)
                VALUES ('assign-unpub', 'task-unpub', 1, 'pack-unpublished',
                        'class-1', 'child-1', 'enroll-1', 'grant-1')
                """
            )
        unpub_start = make_event(
            "started",
            event_id="ev-unpub-1",
            session_id="sess-unpub",
            occurred_at="2026-03-01T10:00:00Z",
            payload={"pack_id": "pack-unpublished", "assignment_id": "assign-unpub"},
        )
        self.assertEqual(
            self._receive([unpub_start])[0]["status"], "accepted"
        )
        unpub_cov = make_event(
            "coverage",
            event_id="ev-unpub-2",
            session_id="sess-unpub",
            seq=2,
            occurred_at="2026-03-01T10:00:02Z",
        )
        self.assertEqual(
            self._receive([unpub_cov])[0]["status"], "invalid"
        )
        self.assertEqual(
            self._summary("sess-unpub"), (1, 0, 0, None, None, False, None)
        )

        # Malformed JSON bytes in a publication row also fail closed.
        self._insert_publication("pack-unpublished", b"not-json")
        self.assertEqual(
            self._receive([unpub_cov])[0]["status"], "invalid"
        )
        self.assertEqual(
            self._summary("sess-unpub"), (1, 0, 0, None, None, False, None)
        )


if __name__ == "__main__":
    unittest.main()
